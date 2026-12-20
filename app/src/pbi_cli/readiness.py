"""Non-blocking, user-friendly environment & Windows readiness checker.

Shared by `pbi doctor`, `pbi log dump`, and `pbi ui` so developers on locked-down
corporate Windows workstations immediately see:
- What is currently being checked (step-by-step progress),
- Which prerequisites are already satisfied (`ok`),
- Which recommended steps are missing (`warn` — NEVER blocks work!),
- Exactly how to react or fix each warning in plain Polish.

Security guarantee: NEVER reads or emits `.env` secret values, tokens, passwords,
proxy credentials, or raw corporate data rows.
"""

from __future__ import annotations

import ctypes
import importlib.util
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pbi_cli.config import (
    discover_pipeline_paths,
    discover_recipe_paths,
    load_settings,
    resolve_app_subdir,
)
from pbi_cli.e2e import find_powershell_exe
from pbi_cli.io_utils import resolve_path
from pbi_cli.pbip import validate_pbip
from pbi_cli.runner import validate_pipeline_file

_BUILTIN_VSCODE_EXTENSIONS = frozenset(
    {
        "github.copilot",
        "github.copilot-chat",
    }
)

_CRITICAL_VSCODE_EXTENSIONS = (
    "ms-python.python",
    "analysis-services.tmdl",
    "redhat.vscode-yaml",
    "charliermarsh.ruff",
)

_PROXY_ENV_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "PIP_INDEX_URL",
    "REQUESTS_CA_BUNDLE",
    "SSL_CERT_FILE",
)

_EXT_DIR_VER_RE = re.compile(r"^([a-z0-9][a-z0-9\-]*\.[a-z0-9][a-z0-9\-._]*?)-\d+\.", re.IGNORECASE)


def _find_vscode_cli() -> str | None:
    """Locate VS Code CLI (`code` / `code.cmd`) across PATH and default install locations."""
    for name in ("code", "code.cmd", "code-insiders", "code-insiders.cmd"):
        hit = shutil.which(name)
        if hit:
            return hit
    if sys.platform == "win32":
        candidates = []
        for var in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)"):
            base = os.environ.get(var, "").strip()
            if base:
                candidates.append(
                    Path(base) / "Programs" / "Microsoft VS Code" / "bin" / "code.cmd"
                )
                candidates.append(Path(base) / "Microsoft VS Code" / "bin" / "code.cmd")
        for cand in candidates:
            try:
                if cand.is_file():
                    return str(cand)
            except OSError:
                continue
    elif sys.platform == "darwin":
        mac_cli = Path("/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code")
        if mac_cli.is_file():
            return str(mac_cli)
    return None


def _list_vscode_extensions_from_disk(home_dir: Path | None = None) -> set[str]:
    """Fallback extension discovery reading folder names under `~/.vscode/extensions`."""
    home = home_dir or Path.home()
    installed: set[str] = set()
    for folder_name in (".vscode", ".vscode-insiders"):
        ext_dir = home / folder_name / "extensions"
        try:
            if not ext_dir.is_dir():
                continue
            for entry in ext_dir.iterdir():
                if not entry.is_dir():
                    continue
                m = _EXT_DIR_VER_RE.match(entry.name)
                if m:
                    installed.add(m.group(1).lower())
        except OSError:
            continue
    return installed


def detect_installed_vscode_extensions(
    *, home_dir: Path | None = None
) -> tuple[set[str] | None, str]:
    """Return `(installed_lower_ids_or_None, detection_method)` without failing."""
    cli = _find_vscode_cli()
    if cli:
        try:
            proc = subprocess.run(
                [cli, "--list-extensions"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=4,
                check=False,
            )
            if proc.returncode == 0:
                ids = {
                    ln.strip().lower()
                    for ln in proc.stdout.splitlines()
                    if ln.strip() and "." in ln
                }
                if ids:
                    return ids, "vscode_cli"
        except (OSError, subprocess.TimeoutExpired):
            pass

    disk_ids = _list_vscode_extensions_from_disk(home_dir=home_dir)
    if disk_ids:
        return disk_ids, "vscode_extensions_dir"
    return None, "not_detected"


def _check_python_venv(root: Path) -> dict[str, Any]:
    ver = sys.version_info
    ver_str = f"{ver.major}.{ver.minor}.{ver.micro}"
    venv_py = (
        root / ".venv" / "Scripts" / "python.exe"
        if sys.platform == "win32"
        else root / ".venv" / "bin" / "python"
    )
    venv_pbi = (
        root / ".venv" / "Scripts" / "pbi.exe"
        if sys.platform == "win32"
        else root / ".venv" / "bin" / "pbi"
    )
    in_venv = sys.prefix != getattr(sys, "base_prefix", sys.prefix)
    venv_exists = venv_py.is_file()
    pbi_exists = venv_pbi.is_file()

    details = {
        "python_version": ver_str,
        "in_venv": in_venv,
        "project_venv_python_exists": venv_exists,
        "project_venv_pbi_exists": pbi_exists,
    }

    if ver < (3, 11):
        return {
            "status": "warn",
            "required": True,
            "summary": f"Python {ver_str} jest starszy niż zalecane 3.11+.",
            "action": (
                "Zainstaluj Python 3.11+ (zaznacz 'py launcher' i PATH) "
                "i uruchom `.\\app\\scripts\\setup.ps1`."
            ),
            "details": details,
        }
    if not venv_exists or not pbi_exists:
        return {
            "status": "warn",
            "required": True,
            "summary": (
                f"Python {ver_str} działa, ale brakuje lokalnego `.venv` projektu "
                "(wymaganego przez zadania VS Code i hooki GitHub Copilot)."
            ),
            "action": (
                "Uruchom jednorazowo `.\\app\\scripts\\setup.ps1` (Windows) "
                "lub `python -m venv .venv && pip install -e .[dev]`."
            ),
            "details": details,
        }
    if not in_venv:
        return {
            "status": "warn",
            "required": False,
            "summary": (
                f"Projekt ma `.venv`, ale bieżąca sesja korzysta z globalnego Pythona {ver_str}."
            ),
            "action": (
                "Aktywuj środowisko: `.\\.venv\\Scripts\\Activate.ps1` i wybierz `.venv` "
                "w VS Code (Python: Select Interpreter)."
            ),
            "details": details,
        }
    return {
        "status": "ok",
        "required": True,
        "summary": f"Python {ver_str} działa w aktywnym `.venv` projektu (`pbi` gotowe).",
        "action": "",
        "details": details,
    }


def _check_vscode_extensions(root: Path) -> dict[str, Any]:
    ext_json = root / ".vscode" / "extensions.json"
    recommended: list[str] = []
    if ext_json.is_file():
        try:
            data = json.loads(ext_json.read_text(encoding="utf-8"))
            recommended = [
                str(x)
                for x in (data.get("recommendations") or [])
                if str(x).strip()
                and str(x).strip().lower() not in _BUILTIN_VSCODE_EXTENSIONS
            ]
        except (OSError, json.JSONDecodeError):
            recommended = []

    if not recommended:
        return {
            "status": "info",
            "required": False,
            "summary": "Brak listy rozszerzeń w `.vscode/extensions.json`.",
            "action": "",
            "details": {"recommended_count": 0},
        }

    installed, method = detect_installed_vscode_extensions()
    if installed is None:
        return {
            "status": "warn",
            "required": False,
            "summary": (
                f"Nie wykryto listy rozszerzeń VS Code (zalecanych: {len(recommended)} — "
                "brak `code` w PATH lub brak katalogu `~/.vscode/extensions`)."
            ),
            "action": (
                "Otwórz projekt w VS Code → `Ctrl+Shift+X` → wpisz `@recommended` → "
                "kliknij ikonę chmurki (Install Workspace Recommended Extensions)."
            ),
            "details": {
                "detection_method": method,
                "recommended_count": len(recommended),
                "installed_count": None,
                "missing": recommended,
            },
        }

    missing = [ext for ext in recommended if ext.lower() not in installed]
    missing_critical = [ext for ext in missing if ext.lower() in _CRITICAL_VSCODE_EXTENSIONS]
    present_count = len(recommended) - len(missing)

    details = {
        "detection_method": method,
        "recommended_count": len(recommended),
        "installed_count": present_count,
        "missing": missing,
        "missing_critical": missing_critical,
    }

    if not missing:
        return {
            "status": "ok",
            "required": False,
            "summary": (
                f"Zainstalowano wszystkie {len(recommended)}/{len(recommended)} "
                f"zalecanych rozszerzeń VS Code (metoda: {method})."
            ),
            "action": "",
            "details": details,
        }

    crit_note = (
        f" (w tym kluczowe: {', '.join(missing_critical)})" if missing_critical else ""
    )
    return {
        "status": "warn",
        "required": False,
        "summary": (
            f"Zainstalowano {present_count}/{len(recommended)} rozszerzeń VS Code — "
            f"brakuje {len(missing)}: {', '.join(missing[:6])}"
            f"{'…' if len(missing) > 6 else ''}{crit_note}."
        ),
        "action": (
            "W VS Code wciśnij `Ctrl+Shift+X` → wpisz `@recommended` → kliknij "
            "„Install Workspace Recommended Extensions” (praca w CLI nadal działa bez blokady)."
        ),
        "details": details,
    }


def _check_copilot_settings(root: Path) -> dict[str, Any]:
    settings_path = root / ".vscode" / "settings.json"
    hook_path = root / ".github" / "hooks" / "pbip-guard.json"
    missing_flags: list[str] = []
    if settings_path.is_file():
        try:
            cfg = json.loads(settings_path.read_text(encoding="utf-8"))
            for key in (
                "chat.useAgentSkills",
                "chat.useAgentsMdFile",
                "github.copilot.chat.codeGeneration.useInstructionFiles",
            ):
                if cfg.get(key) is not True:
                    missing_flags.append(key)
        except (OSError, json.JSONDecodeError):
            missing_flags.append("invalid_json")
    else:
        missing_flags.append("missing_settings_json")

    skills_dir = root / ".agents" / "skills"
    skills_count = (
        len([p for p in skills_dir.iterdir() if p.is_dir() and (p / "SKILL.md").is_file()])
        if skills_dir.is_dir()
        else 0
    )
    hook_ok = hook_path.is_file()
    details = {
        "skills_count": skills_count,
        "pbip_guard_hook": hook_ok,
        "missing_settings": missing_flags,
    }
    if missing_flags or not hook_ok:
        return {
            "status": "warn",
            "required": False,
            "summary": (
                f"Konfiguracja GitHub Copilot niekompletna "
                f"(brak flag: {', '.join(missing_flags) or 'brak'}, hook .pbip: {hook_ok})."
            ),
            "action": (
                "Przywróć `.vscode/settings.json` i `.github/hooks/pbip-guard.json` "
                "z repozytorium Git."
            ),
            "details": details,
        }
    return {
        "status": "ok",
        "required": False,
        "summary": (
            f"GitHub Copilot & skille gotowe ({skills_count} skilli w `.agents/skills/`, "
            "beztokenowy hook `.pbip` aktywny)."
        ),
        "action": "",
        "details": details,
    }


def _check_git_and_hooks(root: Path) -> dict[str, Any]:
    git_exe = shutil.which("git")
    if not git_exe:
        return {
            "status": "warn",
            "required": True,
            "summary": "Nie znaleziono polecenia `git` w PATH.",
            "action": (
                "Zainstaluj Git for Windows, aby korzystać z lokalnych commitów "
                "i `pbi pbip diff`."
            ),
            "details": {"git_available": False},
        }
    try:
        in_repo = subprocess.run(
            [git_exe, "rev-parse", "--is-inside-work-tree"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if in_repo.returncode != 0:
            return {
                "status": "warn",
                "required": False,
                "summary": "Katalog projektu nie jest zainicjalizowany jako repozytorium Git.",
                "action": (
                    "Uruchom `git init` i `git config core.hooksPath .githooks`, "
                    "aby śledzić zmiany `.pbip`."
                ),
                "details": {"git_available": True, "is_repo": False},
            }
        hp = subprocess.run(
            [git_exe, "config", "--get", "core.hooksPath"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        hooks_path = hp.stdout.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {
            "status": "warn",
            "required": False,
            "summary": f"Nie udało się sprawdzić konfiguracji Git: {exc}",
            "action": "Sprawdź ręcznie: `git status` i `git config core.hooksPath`.",
            "details": {"git_available": True, "error": str(exc)},
        }

    hooks_ok = hooks_path in {".githooks", "./.githooks"}
    details = {"git_available": True, "is_repo": True, "core_hooks_path": hooks_path or None}
    if not hooks_ok:
        return {
            "status": "warn",
            "required": False,
            "summary": (
                "Git działa, ale lokalny hook `pre-commit` (`.githooks`) nie jest włączony "
                "(chroni przed commitem sekretów, danych i regresji `.pbip`)."
            ),
            "action": "Uruchom jednorazowo: `git config core.hooksPath .githooks`.",
            "details": details,
        }
    return {
        "status": "ok",
        "required": True,
        "summary": "Git działa i lokalny hook bezpieczeństwa `.githooks` jest aktywny.",
        "action": "",
        "details": details,
    }


def _check_powershell_policy() -> dict[str, Any]:
    if sys.platform != "win32":
        return {
            "status": "info",
            "required": False,
            "summary": "Kontrola PowerShell ExecutionPolicy/LanguageMode dotyczy systemu Windows.",
            "action": "",
            "details": {"applicable": False, "platform": sys.platform},
        }

    ps_exe = find_powershell_exe()
    if not ps_exe:
        return {
            "status": "warn",
            "required": False,
            "summary": "Nie znaleziono `powershell.exe` ani `pwsh`.",
            "action": (
                "Używaj `pbi` bezpośrednio z terminala VS Code; "
                "wrappery `.ps1` i `pbi e2e dax` wymagają PowerShell."
            ),
            "details": {"applicable": True, "powershell_found": False},
        }

    ps_cmd = (
        "$lm = $ExecutionContext.SessionState.LanguageMode.ToString(); "
        "$ep = (Get-ExecutionPolicy).ToString(); "
        "$cu = (Get-ExecutionPolicy -Scope CurrentUser).ToString(); "
        "Write-Output \"$lm|$ep|$cu\""
    )
    try:
        proc = subprocess.run(
            [ps_exe, "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=4,
            check=False,
        )
        out = (proc.stdout or "").strip().splitlines()
        parts = out[-1].split("|") if out else []
        lang_mode = parts[0].strip() if len(parts) >= 1 else "Unknown"
        eff_policy = parts[1].strip() if len(parts) >= 2 else "Unknown"
        cu_policy = parts[2].strip() if len(parts) >= 3 else "Unknown"
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {
            "status": "warn",
            "required": False,
            "summary": f"Nie udało się odpytać polityki PowerShell: {exc}",
            "action": "Sprawdź w PowerShell: `Get-ExecutionPolicy -List`.",
            "details": {"applicable": True, "error": str(exc)},
        }

    details = {
        "applicable": True,
        "language_mode": lang_mode,
        "effective_policy": eff_policy,
        "current_user_policy": cu_policy,
    }
    warnings: list[str] = []
    actions: list[str] = []
    if eff_policy in {"Restricted", "AllSigned"}:
        warnings.append(f"ExecutionPolicy={eff_policy} (blokuje lokalne skrypty `.ps1`)")
        actions.append("Uruchom jednorazowo: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`")
    if lang_mode == "ConstrainedLanguage":
        warnings.append(
            "LanguageMode=ConstrainedLanguage (polityka IT — `pbi` CLI działa, "
            "ale opcjonalny `pbi e2e dax` może nie załadować `AdomdClient.dll`)"
        )
        actions.append("Używaj ręcznej checklisty `pbi e2e checklist` zamiast `pbi e2e dax`")

    if warnings:
        return {
            "status": "warn",
            "required": False,
            "summary": "PowerShell: " + "; ".join(warnings) + ".",
            "action": " | ".join(actions),
            "details": details,
        }
    return {
        "status": "ok",
        "required": False,
        "summary": f"PowerShell gotowy (LanguageMode={lang_mode}, ExecutionPolicy={eff_policy}).",
        "action": "",
        "details": details,
    }


def _check_windows_long_paths(root: Path) -> dict[str, Any]:
    root_len = len(str(root.resolve()))
    if sys.platform != "win32":
        return {
            "status": "info",
            "required": False,
            "summary": f"Limit 260 znaków dotyczy Windows (długość ścieżki projektu: {root_len}).",
            "action": "",
            "details": {"applicable": False, "root_path_length": root_len},
        }

    long_paths_enabled: bool | None = None
    try:
        import winreg  # type: ignore[import-not-found]

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\FileSystem",
        ) as key:
            val, _ = winreg.QueryValueEx(key, "LongPathsEnabled")
            long_paths_enabled = bool(val == 1)
    except Exception:
        long_paths_enabled = None

    details = {
        "applicable": True,
        "root_path_length": root_len,
        "long_paths_enabled": long_paths_enabled,
    }
    if long_paths_enabled is True:
        return {
            "status": "ok",
            "required": False,
            "summary": f"Windows LongPathsEnabled=1 (ścieżka projektu: {root_len} znaków).",
            "action": "",
            "details": details,
        }
    if root_len > 75:
        return {
            "status": "warn",
            "required": False,
            "summary": (
                f"Ścieżka projektu ma {root_len} znaków, a Windows LongPathsEnabled "
                "nie jest włączone — głębokie pliki PBIR (`visual.json`) mogą "
                "przekroczyć limit 260 znaków."
            ),
            "action": "Przenieś klon repozytorium bliżej dysku, np. `C:\\repos\\pbi-development`.",
            "details": details,
        }
    return {
        "status": "ok",
        "required": False,
        "summary": (
            f"Ścieżka projektu jest krótka ({root_len} znaków) — bezpieczna nawet przy "
            "LongPathsEnabled=0."
        ),
        "action": "",
        "details": details,
    }


def _check_writable_dirs_and_sqlite(root: Path) -> dict[str, Any]:
    blocked: list[str] = []
    for rel in ("data/01_raw", "data/02_staging", "data/03_curated", "logs"):
        d = root / rel
        probe_file = d / f".pbi_write_probe_{uuid.uuid4().hex[:8]}.tmp"
        try:
            d.mkdir(parents=True, exist_ok=True)
            probe_file.write_text("ok", encoding="utf-8")
            probe_file.unlink(missing_ok=True)
        except OSError as exc:
            blocked.append(f"{rel} ({type(exc).__name__})")
        finally:
            try:
                if probe_file.exists():
                    probe_file.unlink(missing_ok=True)
            except OSError:
                pass

    sqlite_ok = False
    sqlite_ver = sqlite3.sqlite_version
    try:
        conn = sqlite3.connect(":memory:")
        cur = conn.execute("SELECT 1")
        sqlite_ok = cur.fetchone() == (1,)
        conn.close()
    except sqlite3.Error:
        sqlite_ok = False

    details = {
        "blocked_dirs": blocked,
        "sqlite_ok": sqlite_ok,
        "sqlite_version": sqlite_ver,
    }
    if blocked or not sqlite_ok:
        return {
            "status": "warn",
            "required": True,
            "summary": (
                f"Problem z zapisem lokalnym lub SQLite "
                f"(zablokowane: {', '.join(blocked) or 'brak'}, SQLite: {sqlite_ok})."
            ),
            "action": (
                "Upewnij się, że projekt leży w katalogu z prawem zapisu "
                "(najlepiej poza folderem OneDrive)."
            ),
            "details": details,
        }
    return {
        "status": "ok",
        "required": True,
        "summary": (
            f"Katalogi `data/` i `logs/` są zapisywalne; "
            f"lokalny SQLite {sqlite_ver} działa."
        ),
        "action": "",
        "details": details,
    }


def _check_localhost_loopback() -> dict[str, Any]:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        return {
            "status": "ok",
            "required": False,
            "summary": (
                "Lokalny loopback `127.0.0.1` działa "
                "(panel `pbi ui` i redirect OAuth są dostępne)."
            ),
            "action": "",
            "details": {"loopback_bind_ok": True, "test_port": port},
        }
    except OSError as exc:
        return {
            "status": "warn",
            "required": False,
            "summary": f"Firewall/EDR zablokował bind na `127.0.0.1`: {exc}",
            "action": (
                "Możesz normalnie używać CLI w terminalu oraz "
                "`pbi auth login --device-code` zamiast `pbi ui`."
            ),
            "details": {"loopback_bind_ok": False, "error": str(exc)},
        }


def _check_env_and_sharepoint(root: Path) -> dict[str, Any]:
    env_file = root / ".env"
    if not env_file.is_file():
        return {
            "status": "warn",
            "required": False,
            "summary": (
                "Brak lokalnego pliku `.env` "
                "(opcjonalny dla pracy offline, potrzebny dla SharePoint/Postgres)."
            ),
            "action": (
                "Skopiuj `.env.example` do `.env` lub zapisz ścieżki "
                "w `pbi ui` → zakładka Ustawienia."
            ),
            "details": {"env_exists": False, "sharepoint_sync_configured": False},
        }

    settings, _ = load_settings(root)
    sp_dir_raw = (settings.sharepoint_sync_dir or "").strip()
    if not sp_dir_raw:
        return {
            "status": "info",
            "required": False,
            "summary": (
                "Plik `.env` istnieje; `SHAREPOINT_SYNC_DIR` nie ustawione "
                "(opcjonalne dla pracy offline)."
            ),
            "action": (
                "Jeśli synchronizujesz pliki SharePoint/Teams przez OneDrive, "
                "wpisz ścieżkę w `.env` lub `pbi ui`."
            ),
            "details": {
                "env_exists": True,
                "sharepoint_sync_configured": False,
                "sharepoint_sync_exists": False,
            },
        }

    sp_path = resolve_path(sp_dir_raw, root)
    exists = sp_path.is_dir()
    readable = False
    if exists:
        try:
            next(sp_path.iterdir(), None)
            readable = True
        except OSError:
            readable = False

    details = {
        "env_exists": True,
        "sharepoint_sync_configured": True,
        "sharepoint_sync_exists": exists,
        "sharepoint_sync_readable": readable,
    }
    if not exists or not readable:
        return {
            "status": "warn",
            "required": False,
            "summary": (
                "Katalog z `SHAREPOINT_SYNC_DIR` w `.env` nie istnieje "
                "lub brak do niego dostępu."
            ),
            "action": (
                "Popraw ścieżkę folderu OneDrive w `.env` "
                "lub w `pbi ui` → Ustawienia & SharePoint."
            ),
            "details": details,
        }
    return {
        "status": "ok",
        "required": False,
        "summary": "Plik `.env` istnieje, a folder `SHAREPOINT_SYNC_DIR` (OneDrive) jest dostępny.",
        "action": "",
        "details": details,
    }


def _check_dpapi_and_auth() -> dict[str, Any]:
    msal_ok = importlib.util.find_spec("msal") is not None
    httpx_ok = importlib.util.find_spec("httpx") is not None

    if sys.platform != "win32":
        return {
            "status": "info",
            "required": False,
            "summary": (
                f"Windows DPAPI dotyczy Windows (msal={'OK' if msal_ok else 'brak'}, "
                f"httpx={'OK' if httpx_ok else 'brak'} — opcjonalne dla SharePoint Graph)."
            ),
            "action": "",
            "details": {
                "applicable": False,
                "msal_installed": msal_ok,
                "httpx_installed": httpx_ok,
            },
        }

    dpapi_ok = False
    try:
        dpapi_ok = hasattr(ctypes.windll, "crypt32") and hasattr(
            ctypes.windll.crypt32, "CryptProtectData"
        )
    except Exception:
        dpapi_ok = False

    details = {
        "applicable": True,
        "dpapi_available": dpapi_ok,
        "msal_installed": msal_ok,
        "httpx_installed": httpx_ok,
    }
    if not dpapi_ok:
        return {
            "status": "warn",
            "required": False,
            "summary": "Nie wykryto Windows DPAPI (`crypt32.CryptProtectData`).",
            "action": "Używaj synchronizacji OneDrive (`local_sync`) zamiast logowania Graph API.",
            "details": details,
        }
    if not (msal_ok and httpx_ok):
        return {
            "status": "info",
            "required": False,
            "summary": (
                "Windows DPAPI dostępne; pakiet `.[sharepoint]` nie jest zainstalowany "
                "(opcjonalny)."
            ),
            "action": (
                "Jeśli potrzebujesz logowania do SharePoint/Teams Graph API: "
                '`pip install -e ".[sharepoint]"`.'
            ),
            "details": details,
        }
    return {
        "status": "ok",
        "required": False,
        "summary": "Windows DPAPI oraz `msal`/`httpx` gotowe dla `pbi auth login`.",
        "action": "",
        "details": details,
    }


def _check_dev_and_cli_tools() -> dict[str, Any]:
    pytest_ok = importlib.util.find_spec("pytest") is not None
    ruff_ok = importlib.util.find_spec("ruff") is not None
    npm_ok = shutil.which("npm") is not None
    npx_ok = shutil.which("npx") is not None
    code_ok = _find_vscode_cli() is not None

    details = {
        "pytest": pytest_ok,
        "ruff": ruff_ok,
        "npm": npm_ok,
        "npx": npx_ok,
        "code_cli": code_ok,
    }
    if not (pytest_ok and ruff_ok):
        missing = [k for k, ok in (("pytest", pytest_ok), ("ruff", ruff_ok)) if not ok]
        return {
            "status": "warn",
            "required": False,
            "summary": (
                f"Brak narzędzi jakościowych `local-ci`: {', '.join(missing)} "
                f"(npm={'OK' if npm_ok else 'brak'}, code={'OK' if code_ok else 'brak'})."
            ),
            "action": (
                'Zainstaluj opcjonalny pakiet dev: `pip install -e ".[dev]"` '
                "(nie blokuje `pbi run`/`pbi ui`)."
            ),
            "details": details,
        }
    extras_note = (
        "npm/npx OK"
        if (npm_ok and npx_ok)
        else "brak npm/npx (opcjonalne — potrzebne tylko do skills.sh)"
    )
    return {
        "status": "ok",
        "required": False,
        "summary": (
            f"Narzędzia `pytest` i `ruff` gotowe dla `pbi flow run local-ci` ({extras_note})."
        ),
        "action": "",
        "details": details,
    }


def _check_network_proxy() -> dict[str, Any]:
    present = [
        k for k in _PROXY_ENV_KEYS if os.environ.get(k) or os.environ.get(k.lower())
    ]
    no_proxy = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
    has_proxy = any(k in present for k in ("HTTP_PROXY", "HTTPS_PROXY"))
    loopback_excluded = ("127.0.0.1" in no_proxy) or ("localhost" in no_proxy)

    details = {
        "proxy_vars_present": present,
        "corporate_proxy_detected": has_proxy,
        "loopback_in_no_proxy": loopback_excluded,
    }
    if has_proxy and not loopback_excluded:
        return {
            "status": "warn",
            "required": False,
            "summary": (
                f"Wykryto zmienne proxy firmowego ({', '.join(present)}), "
                "ale `NO_PROXY` nie wyklucza `127.0.0.1,localhost`."
            ),
            "action": (
                "Dodaj `NO_PROXY=127.0.0.1,localhost` w zmiennych użytkownika, "
                "aby przeglądarka nie kierowała lokalnego `pbi ui` przez firmowe proxy."
            ),
            "details": details,
        }
    if present:
        return {
            "status": "info",
            "required": False,
            "summary": (
                f"Wykryto ustawienia sieci/certyfikatów: {', '.join(present)} "
                "(bez zapisu wartości)."
            ),
            "action": "",
            "details": details,
        }
    return {
        "status": "ok",
        "required": False,
        "summary": "Brak niestandardowych zmiennych proxy blokujących `127.0.0.1`.",
        "action": "",
        "details": details,
    }


def _check_workspace_validation(root: Path) -> dict[str, Any]:
    yaml_files = discover_pipeline_paths(root) + discover_recipe_paths(root)
    yaml_errors: list[str] = []
    for path in yaml_files:
        _spec, errs, _warns = validate_pipeline_file(path, root)
        if errs:
            yaml_errors.append(f"{path.name}: {errs[0]}")

    reports_dir = resolve_app_subdir(root, "reports")
    pbip_dirs = sorted(
        d / "pbip"
        for d in (reports_dir.iterdir() if reports_dir.is_dir() else [])
        if d.is_dir() and (d / "pbip").is_dir() and list((d / "pbip").glob("*.pbip"))
    )
    pbip_errors: list[str] = []
    for pd in pbip_dirs:
        errs, _ = validate_pbip(pd)
        if errs:
            pbip_errors.append(f"{pd.parent.name}: {errs[0]}")

    details = {
        "yaml_checked": len(yaml_files),
        "yaml_errors": yaml_errors[:8],
        "pbip_checked": len(pbip_dirs),
        "pbip_errors": pbip_errors[:8],
    }
    if yaml_errors or pbip_errors:
        return {
            "status": "warn",
            "required": False,
            "summary": (
                f"Wykryto błędy walidacji: {len(yaml_errors)} w YAML, "
                f"{len(pbip_errors)} w `.pbip`."
            ),
            "action": (
                "Uruchom `pbi validate --all` oraz `pbi pbip diff --all`, "
                "aby zobaczyć szczegóły."
            ),
            "details": details,
        }
    return {
        "status": "ok",
        "required": True,
        "summary": (
            f"Wszystkie definicje poprawne ({len(yaml_files)} YAML + "
            f"{len(pbip_dirs)} projektów `.pbip`)."
        ),
        "action": "",
        "details": details,
    }


def run_readiness_checks(
    project_root: Path,
    *,
    on_step_start: Callable[[int, int, str], None] | None = None,
    on_step_done: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Execute all 12 non-blocking environment & Windows readiness checks in order."""
    root = project_root.resolve()
    plan: list[tuple[str, str, Callable[[], dict[str, Any]]]] = [
        ("python_venv", "Python 3.11+ i środowisko `.venv`", lambda: _check_python_venv(root)),
        (
            "vscode_extensions",
            "Rozszerzenia VS Code (`.vscode/extensions.json`)",
            lambda: _check_vscode_extensions(root),
        ),
        (
            "copilot_settings",
            "Konfiguracja GitHub Copilot, skilli i hooka `.pbip`",
            lambda: _check_copilot_settings(root),
        ),
        ("git_and_hooks", "Git i lokalny hook `pre-commit`", lambda: _check_git_and_hooks(root)),
        (
            "powershell_policy",
            "PowerShell (ExecutionPolicy i LanguageMode)",
            _check_powershell_policy,
        ),
        (
            "windows_long_paths",
            "Długie ścieżki Windows (limit 260 znaków)",
            lambda: _check_windows_long_paths(root),
        ),
        (
            "writable_dirs_sqlite",
            "Uprawnienia zapisu (`data/`, `logs/`) i SQLite",
            lambda: _check_writable_dirs_and_sqlite(root),
        ),
        (
            "localhost_loopback",
            "Lokalny port `127.0.0.1` (`pbi ui` i OAuth)",
            _check_localhost_loopback,
        ),
        (
            "env_and_sharepoint",
            "Plik `.env` i folder SharePoint (OneDrive)",
            lambda: _check_env_and_sharepoint(root),
        ),
        ("dpapi_and_auth", "Windows DPAPI i pakiety M365 Graph", _check_dpapi_and_auth),
        ("dev_cli_tools", "Narzędzia `pytest`, `ruff`, `npm` i `code`", _check_dev_and_cli_tools),
        ("network_proxy", "Wykrycie proxy korporacyjnego", _check_network_proxy),
        (
            "workspace_validation",
            "Walidacja YAML pipeline'ów i projektów `.pbip`",
            lambda: _check_workspace_validation(root),
        ),
    ]

    total = len(plan)
    checks: list[dict[str, Any]] = []
    for idx, (cid, title, fn) in enumerate(plan, start=1):
        if on_step_start is not None:
            on_step_start(idx, total, title)
        try:
            res = fn()
        except Exception as exc:  # pragma: no cover - defensive non-blocking guard
            res = {
                "status": "warn",
                "required": False,
                "summary": f"Nie udało się wykonać sprawdzenia ({type(exc).__name__}: {exc}).",
                "action": "Nie blokuje pracy — dołącz ten wynik w `pbi log dump`.",
                "details": {"error": str(exc)},
            }
        item: dict[str, Any] = {
            "id": cid,
            "step": idx,
            "total": total,
            "title": title,
            "status": str(res.get("status") or "info"),
            "required": bool(res.get("required", False)),
            "summary": str(res.get("summary") or ""),
            "action": str(res.get("action") or ""),
            "details": res.get("details") or {},
        }
        checks.append(item)
        if on_step_done is not None:
            on_step_done(item)

    ok_count = sum(1 for c in checks if c["status"] == "ok")
    warn_count = sum(1 for c in checks if c["status"] == "warn")
    info_count = sum(1 for c in checks if c["status"] == "info")
    warnings = [
        {"id": c["id"], "title": c["title"], "summary": c["summary"], "action": c["action"]}
        for c in checks
        if c["status"] == "warn"
    ]

    return {
        "total": total,
        "ok_count": ok_count,
        "warn_count": warn_count,
        "info_count": info_count,
        "blocking": False,
        "status": "ok" if warn_count == 0 else "warn",
        "checks": checks,
        "warnings": warnings,
    }
