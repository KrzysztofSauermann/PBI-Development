"""Optional local Power BI Desktop E2E testing helpers (non-blocking, zero-admin).

Supports three complementary layers on Windows (plus an always-available offline manual
visual checklist on any OS):
1. `probe`: Read-only environment check (Power BI Desktop binary, bundled AdomdClient.dll,
   active local `msmdsrv.exe` ports, WebView2 CDP port, and optional Python extras).
2. `dax`: Deterministic live DAX smoke tests & YAML assertions against an open Power BI
   Desktop model via PowerShell + Power BI Desktop's own bundled `AdomdClient.dll`
   (no admin rights, no ODBC driver installs).
3. `ui`: Optional Playwright WebView2 CDP canvas checks (broken visual detection, page
   switching, screenshots + visual diff) with `pywinauto` UIA fallback and graceful
   degradation to a manual visual verification checklist when E2E tools or corporate
   policies don't allow UI automation.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from pbi_cli.config import resolve_app_subdir
from pbi_cli.context import ConfigError
from pbi_cli.io_utils import atomic_write_path
from pbi_cli.pbip import inspect_pbip, resolve_pbip_dir
from pbi_cli.pbip_audit import audit_pbip_against_git

DEFAULT_CDP_PORT = 9222
_SAFE_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")

_BROKEN_VISUAL_PATTERNS = (
    "couldn't load the data for this visual",
    "could not load the data for this visual",
    "something's wrong with one or more fields",
    "nie można załadować danych dla tej wizualizacji",
    "wystąpił problem z co najmniej jednym polem",
    "see details",
    "zobacz szczegóły",
)

# Read-only PowerShell script (encoded as UTF-16LE base64 at runtime so it does not require
# `.ps1` script execution policy changes). Reads inputs via environment variables.
_PS_ADOMD_BATCH_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

$dllPath = $env:PBI_E2E_ADOMD_DLL
$port = $env:PBI_E2E_PORT
$queriesFile = $env:PBI_E2E_QUERIES_FILE
$timeoutSec = [int]($env:PBI_E2E_TIMEOUT)

if (-not (Test-Path -LiteralPath $dllPath)) {
    throw "AdomdClient DLL not found: $dllPath"
}

Add-Type -Path $dllPath

$queries = Get-Content -LiteralPath $queriesFile -Raw -Encoding UTF8 | ConvertFrom-Json
if ($queries -isnot [System.Array]) {
    $queries = @($queries)
}

$connStr = "Data Source=localhost:$port;"
$conn = New-Object Microsoft.AnalysisServices.AdomdClient.AdomdConnection($connStr)
$conn.Open()

$results = @()
try {
    foreach ($q in $queries) {
        $sw = [System.Diagnostics.Stopwatch]::StartNew()
        try {
            $cmd = $conn.CreateCommand()
            $cmd.CommandText = [string]$q.dax
            if ($timeoutSec -gt 0) { $cmd.CommandTimeout = $timeoutSec }
            $reader = $cmd.ExecuteReader()
            $val = $null
            $hasRow = $false
            try {
                if ($reader.Read()) {
                    $hasRow = $true
                    if ($reader.FieldCount -gt 0 -and -not $reader.IsDBNull(0)) {
                        $raw = $reader.GetValue(0)
                        if ($raw -is [decimal] -or $raw -is [double] -or $raw -is [float]) {
                            $val = [double]$raw
                        } elseif ($raw -is [int] -or $raw -is [long]) {
                            $val = [int64]$raw
                        } elseif ($raw -is [bool]) {
                            $val = [bool]$raw
                        } else {
                            $val = [string]$raw
                        }
                    }
                }
            } finally {
                $reader.Close()
            }
            $sw.Stop()
            $results += [pscustomobject]@{
                id = [string]$q.id
                ok = $true
                has_row = $hasRow
                value = $val
                error = $null
                duration_ms = [int]$sw.ElapsedMilliseconds
            }
        } catch {
            $sw.Stop()
            $results += [pscustomobject]@{
                id = [string]$q.id
                ok = $false
                has_row = $false
                value = $null
                error = $_.Exception.Message
                duration_ms = [int]$sw.ElapsedMilliseconds
            }
        }
    }
} finally {
    $conn.Close()
}

ConvertTo-Json -InputObject @($results) -Depth 6 -Compress
"""


def _safe_slug(text: str) -> str:
    cleaned = _SAFE_SLUG_RE.sub("_", text.strip().lower()).strip("._-")
    return cleaned or "page"


def _escape_dax_table(name: str) -> str:
    return name.replace("'", "''")


def _escape_dax_measure(name: str) -> str:
    return name.replace("]", "]]")


def _package_installed(module_name: str) -> bool:
    try:
        return importlib.util.find_spec(module_name) is not None
    except (ImportError, ValueError):
        return False


def _read_msmdsrv_port_file(port_file: Path) -> int | None:
    """Parse Power BI Desktop's `msmdsrv.port.txt` (UTF-16LE or UTF-8)."""
    try:
        raw = port_file.read_bytes()
    except OSError:
        return None
    if not raw:
        return None
    for encoding in ("utf-16", "utf-16-le", "utf-8-sig", "utf-8"):
        try:
            text = raw.decode(encoding, errors="ignore").replace("\x00", "").strip()
        except UnicodeError:
            continue
        digits = re.search(r"\b(\d{4,5})\b", text)
        if digits:
            port = int(digits.group(1))
            if 1024 <= port <= 65535:
                return port
    return None


def _check_tcp_open(host: str, port: int, *, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def find_pbi_desktop_exe() -> Path | None:
    """Locate `PBIDesktop.exe` on Windows without requiring admin permissions."""
    env_override = os.environ.get("PBI_DESKTOP_EXE", "").strip()
    if env_override:
        p = Path(env_override).expanduser()
        if p.is_file():
            return p

    which_hit = shutil.which("PBIDesktop.exe")
    if which_hit:
        return Path(which_hit)

    if sys.platform != "win32":
        return None

    candidates: list[Path] = []
    for root_var in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(root_var, "").strip()
        if not base:
            continue
        b = Path(base)
        candidates.append(b / "Microsoft Power BI Desktop" / "bin" / "PBIDesktop.exe")
        if root_var == "LOCALAPPDATA":
            candidates.append(b / "Microsoft" / "WindowsApps" / "PBIDesktop.exe")

    for cand in candidates:
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


def find_adomd_dll(pbi_exe: Path | None = None) -> Path | None:
    """Locate `Microsoft.AnalysisServices.AdomdClient.dll` shipped with Power BI Desktop."""
    env_override = os.environ.get("PBI_ADOMD_DLL", "").strip()
    if env_override:
        p = Path(env_override).expanduser()
        if p.is_file():
            return p

    candidates: list[Path] = []
    if pbi_exe is not None:
        candidates.append(pbi_exe.parent / "Microsoft.AnalysisServices.AdomdClient.dll")

    if sys.platform == "win32":
        for root_var in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            base = os.environ.get(root_var, "").strip()
            if not base:
                continue
            b = Path(base)
            candidates.extend(
                [
                    b
                    / "Microsoft Power BI Desktop"
                    / "bin"
                    / "Microsoft.AnalysisServices.AdomdClient.dll",
                    b / "DAX Studio" / "bin" / "Microsoft.AnalysisServices.AdomdClient.dll",
                ]
            )
        # Check Store package folder only if readable (never fail on PermissionError)
        pf = os.environ.get("PROGRAMFILES", "").strip()
        if pf:
            win_apps = Path(pf) / "WindowsApps"
            try:
                if win_apps.is_dir():
                    for pkg in sorted(win_apps.glob("Microsoft.MicrosoftPowerBIDesktop_*")):
                        candidates.append(
                            pkg / "bin" / "Microsoft.AnalysisServices.AdomdClient.dll"
                        )
            except OSError:
                pass

    for cand in candidates:
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


def find_powershell_exe() -> str | None:
    """Find PowerShell executable (`pwsh` or Windows PowerShell)."""
    for name in ("powershell.exe", "pwsh.exe", "pwsh"):
        hit = shutil.which(name)
        if hit:
            return hit
    if sys.platform == "win32":
        sys_root = os.environ.get("SYSTEMROOT", r"C:\Windows")
        cand = Path(sys_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        if cand.is_file():
            return str(cand)
    return None


def discover_msmdsrv_instances(
    *,
    local_appdata: Path | None = None,
    verify_live_port: bool = True,
) -> list[dict[str, Any]]:
    """Discover local Power BI Desktop Analysis Services instances from `msmdsrv.port.txt`."""
    base_dir = local_appdata
    if base_dir is None:
        raw = os.environ.get("LOCALAPPDATA", "").strip()
        if not raw:
            return []
        base_dir = Path(raw)

    workspace_roots: list[Path] = [
        base_dir / "Microsoft" / "Power BI Desktop" / "AnalysisServicesWorkspaces",
    ]
    packages_dir = base_dir / "Packages"
    try:
        if packages_dir.is_dir():
            for pkg in sorted(packages_dir.glob("Microsoft.MicrosoftPowerBIDesktop_*")):
                workspace_roots.append(
                    pkg
                    / "LocalCache"
                    / "Local"
                    / "Microsoft"
                    / "Power BI Desktop"
                    / "AnalysisServicesWorkspaces"
                )
    except OSError:
        pass

    found: list[dict[str, Any]] = []
    seen_ports: set[int] = set()
    for ws_root in workspace_roots:
        try:
            if not ws_root.is_dir():
                continue
            port_files = sorted(ws_root.glob("AnalysisServicesWorkspace*/Data/msmdsrv.port.txt"))
        except OSError:
            continue

        for pf in port_files:
            port = _read_msmdsrv_port_file(pf)
            if port is None or port in seen_ports:
                continue
            seen_ports.add(port)
            live = _check_tcp_open("127.0.0.1", port) if verify_live_port else True
            try:
                mtime = datetime.fromtimestamp(pf.stat().st_mtime, tz=UTC).isoformat(
                    timespec="seconds"
                )
            except OSError:
                mtime = ""
            found.append(
                {
                    "port": port,
                    "live": live,
                    "workspace": pf.parent.parent.name,
                    "port_file": str(pf),
                    "updated_utc": mtime,
                }
            )

    found.sort(key=lambda item: (not item["live"], item.get("updated_utc", "")), reverse=False)
    return found


def probe_webview2_cdp(port: int = DEFAULT_CDP_PORT, *, timeout: float = 0.8) -> dict[str, Any]:
    """Probe localhost Edge WebView2 remote debugging endpoint without modifying state."""
    base = f"http://127.0.0.1:{port}"
    result: dict[str, Any] = {
        "port": port,
        "reachable": False,
        "browser": "",
        "targets_count": 0,
        "page_titles": [],
        "error": None,
    }
    try:
        with urllib.request.urlopen(f"{base}/json/version", timeout=timeout) as resp:
            ver_data = json.loads(resp.read().decode("utf-8", errors="replace"))
        result["reachable"] = True
        result["browser"] = str(ver_data.get("Browser") or "")
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        return result

    try:
        with urllib.request.urlopen(f"{base}/json/list", timeout=timeout) as resp:
            targets = json.loads(resp.read().decode("utf-8", errors="replace"))
        if isinstance(targets, list):
            result["targets_count"] = len(targets)
            titles = [
                str(t.get("title") or "").strip()
                for t in targets
                if isinstance(t, dict) and str(t.get("title") or "").strip()
            ]
            result["page_titles"] = titles[:12]
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        pass
    return result


def probe_e2e_environment(
    project_root: Path,
    *,
    cdp_port: int = DEFAULT_CDP_PORT,
    check_cdp: bool = True,
) -> dict[str, Any]:
    """Inspect local machine for optional Power BI Desktop E2E capabilities (read-only)."""
    is_win = sys.platform == "win32"
    pbi_exe = find_pbi_desktop_exe()
    adomd_dll = find_adomd_dll(pbi_exe)
    ps_exe = find_powershell_exe()
    msmdsrv = discover_msmdsrv_instances() if is_win else []
    live_msmdsrv = [m for m in msmdsrv if m["live"]]
    cdp = (
        probe_webview2_cdp(cdp_port)
        if check_cdp
        else {"port": cdp_port, "reachable": False, "skipped": True}
    )

    pkgs = {
        "playwright": _package_installed("playwright"),
        "pywinauto": _package_installed("pywinauto"),
        "pillow": _package_installed("PIL"),
    }

    # Compute high-level capability statuses
    if not is_win:
        dax_status = "unavailable"
        dax_reason = "Power BI Desktop (msmdsrv.exe) działa wyłącznie na Windows."
    elif not adomd_dll:
        dax_status = "unavailable"
        dax_reason = (
            "Nie znaleziono `Microsoft.AnalysisServices.AdomdClient.dll` "
            "(ustaw `PBI_ADOMD_DLL` w `.env`, jeśli PBI Desktop jest w niestandardowej ścieżce)."
        )
    elif not ps_exe:
        dax_status = "unavailable"
        dax_reason = "Nie znaleziono PowerShell (`powershell.exe` / `pwsh`)."
    elif not live_msmdsrv:
        dax_status = "needs_open_desktop"
        dax_reason = "Środowisko gotowe — otwórz raport w Power BI Desktop, aby wykryć port."
    else:
        dax_status = "ready"
        dax_reason = f"Wykryto aktywny port lokalnego silnika DAX: {live_msmdsrv[0]['port']}"

    if not is_win:
        pw_status = "unavailable"
        pw_reason = "WebView2 CDP dotyczy lokalnego Power BI Desktop na Windows."
    elif not pkgs["playwright"]:
        pw_status = "needs_package"
        pw_reason = 'Opcjonalnie zainstaluj: pip install -e ".[e2e-playwright]"'
    elif cdp.get("reachable"):
        pw_status = "ready"
        pw_reason = (
            f"WebView2 CDP odpowiada na porcie {cdp_port} "
            f"({cdp.get('targets_count', 0)} celów)."
        )
    else:
        pw_status = "needs_cdp_launch"
        pw_reason = (
            f"Port WebView2 CDP {cdp_port} nie odpowiada "
            "(uruchom `pbi e2e launch <raport>` lub sprawdź polityki IT; "
            "zawsze możesz sprawdzać ręcznie)."
        )

    if not is_win:
        uia_status = "unavailable"
        uia_reason = "Windows UI Automation (`pywinauto`) działa wyłącznie na Windows."
    elif pkgs["pywinauto"]:
        uia_status = "ready"
        uia_reason = "pywinauto (backend='uia') gotowy jako fallback bez praw admina."
    else:
        uia_status = "needs_package"
        uia_reason = 'Opcjonalnie zainstaluj: pip install -e ".[e2e-win]"'

    visual_status = "ready" if pkgs["pillow"] else "basic_exact_only"
    visual_reason = (
        "Pillow zainstalowany — pełny pixel-diff + mapa zmian PNG."
        if pkgs["pillow"]
        else (
            'Podstawowe porównanie binarne SHA-256 '
            '(opcjonalnie: pip install -e ".[e2e-visual]").'
        )
    )

    recommendations: list[str] = []
    if not is_win:
        recommendations.append(
            "Na macOS/Linux używaj statycznego audytu `pbi pbip diff` i checklisty "
            "`pbi e2e checklist <raport>`. Testy E2E na żywo uruchom na firmowym Windowsie."
        )
    else:
        if dax_status == "needs_open_desktop":
            recommendations.append(
                "Otwórz raport w Power BI Desktop, a następnie uruchom `pbi e2e dax <raport>` "
                "(działa bez instalacji dodatkowych pakietów i bez praw admina)."
            )
        if pw_status == "needs_package":
            recommendations.append(
                'Aby przetestować Playwright na WebView2: `pip install -e ".[e2e-playwright]"` '
                "(nie wymaga `playwright install chromium`, bo używa WebView2 z PBI Desktop)."
            )
        if pw_status == "needs_cdp_launch" and uia_status == "needs_package":
            recommendations.append(
                "Jeśli firmowe GPO blokuje WebView2 CDP, możesz opcjonalnie użyć `pywinauto` "
                "albo po prostu pozostać przy ręcznej kontroli wizualnej + `pbi pbip diff`."
            )
    recommendations.append(
        "E2E jest w 100% opcjonalne — brak któregokolwiek narzędzia nigdy nie blokuje "
        "`pbi run`, `pbi ui` ani `local-ci`."
    )

    return {
        "probed_at_utc": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "project_root": str(project_root.resolve()),
        "platform": sys.platform,
        "platform_detail": platform.platform(),
        "is_windows": is_win,
        "pbi_desktop_exe": str(pbi_exe) if pbi_exe else None,
        "adomd_dll": str(adomd_dll) if adomd_dll else None,
        "powershell_exe": ps_exe,
        "msmdsrv_instances": msmdsrv,
        "live_msmdsrv_ports": [m["port"] for m in live_msmdsrv],
        "webview2_cdp": cdp,
        "packages": pkgs,
        "capabilities": {
            "dax_live": {"status": dax_status, "reason": dax_reason},
            "ui_playwright_cdp": {"status": pw_status, "reason": pw_reason},
            "ui_pywinauto": {"status": uia_status, "reason": uia_reason},
            "visual_diff": {"status": visual_status, "reason": visual_reason},
            "manual_checklist": {
                "status": "ready",
                "reason": (
                    "Zawsze dostępne offline — wskazuje zmienione strony/miary "
                    "do ręcznej weryfikacji."
                ),
            },
        },
        "recommendations": recommendations,
    }


def _resolve_report_dir(report: str, project_root: Path) -> tuple[str, Path]:
    reports_root = resolve_app_subdir(project_root, "reports")
    cand = reports_root / report
    if cand.is_dir():
        return report, cand
    # Also accept direct path to report or pbip dir
    raw = Path(report).expanduser()
    for p in (raw, project_root / raw):
        if p.is_file() and p.suffix.lower() == ".pbip":
            rep_dir = p.parent.parent if p.parent.name == "pbip" else p.parent
            return rep_dir.name, rep_dir.resolve()
        if p.is_dir():
            rep_dir = p.parent if p.name == "pbip" else p
            return rep_dir.name, rep_dir.resolve()
    raise ConfigError(
        f"Nie znaleziono raportu '{report}' w `app/reports/`. "
        "Utwórz go przez `pbi init <nazwa>` lub zaadoptuj istniejący "
        "przez `pbi init <nazwa> --from <ścieżka>`."
    )


def _try_inspect_report_pbip(report_dir: Path, project_root: Path) -> dict[str, Any] | None:
    pbip_dir = report_dir / "pbip"
    if not pbip_dir.is_dir() or not list(pbip_dir.glob("*.pbip")):
        return None
    try:
        return inspect_pbip(resolve_pbip_dir(pbip_dir, project_root))
    except Exception:
        return None


def scaffold_e2e_tests(
    report: str,
    project_root: Path,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Create optional E2E config files (`dax_assertions.yaml`, `ui_checks.yaml`, checklist)."""
    slug, report_dir = _resolve_report_dir(report, project_root)
    tests_dir = report_dir / "tests"
    tests_dir.mkdir(parents=True, exist_ok=True)

    pbip_info = _try_inspect_report_pbip(report_dir, project_root)
    tables = [t["name"] for t in (pbip_info or {}).get("tables", [])]
    measures = [
        (t["name"], m)
        for t in (pbip_info or {}).get("tables", [])
        for m in t.get("measures", [])
    ]
    pages = [
        p.get("displayName") or p.get("id")
        for p in (pbip_info or {}).get("pages", [])
    ]

    dax_file = tests_dir / "dax_assertions.yaml"
    ui_file = tests_dir / "ui_checks.yaml"
    checklist_file = tests_dir / "manual_checklist.md"

    created: list[str] = []
    skipped: list[str] = []

    example_assertions: list[dict[str, Any]] = []
    if tables:
        first_tbl = _escape_dax_table(tables[0])
        example_assertions.append(
            {
                "name": f"Tabela {tables[0]} ma wiersze po odświeżeniu",
                "dax": f"EVALUATE ROW(\"val\", COUNTROWS('{first_tbl}'))",
                "op": "gt",
                "expected": 0,
            }
        )
    if measures:
        _, first_m = measures[0]
        example_assertions.append(
            {
                "name": f"Miara [{first_m}] zwraca wartość bez błędu",
                "dax": f"EVALUATE ROW(\"val\", [{_escape_dax_measure(first_m)}])",
                "op": "not_null",
            }
        )

    dax_payload = {
        "version": 1,
        "report": slug,
        "smoke_all_measures": True,
        "check_non_empty_tables": True,
        "exclude_tables": [],
        "exclude_measures": [],
        "assertions": example_assertions,
    }
    if force or not dax_file.exists():
        dax_header = (
            f"# Opcjonalne asercje DAX dla raportu '{slug}' (lokalny msmdsrv.exe)\n"
            f"# Uruchom: pbi e2e dax {slug}\n"
            "# Operatory: gt, gte, lt, lte, eq, ne, between (min/max), "
            "not_null, is_null, no_error\n\n"
        )
        with atomic_write_path(dax_file) as tmp:
            tmp.write_text(
                dax_header + yaml.safe_dump(dax_payload, sort_keys=False, allow_unicode=True),
                encoding="utf-8",
            )
        created.append(str(dax_file))
    else:
        skipped.append(str(dax_file))

    ui_payload = {
        "version": 1,
        "report": slug,
        "check_broken_visuals": True,
        "visual_diff_threshold_pct": 1.0,
        "pages": [
            {"name": pg, "expected_texts": [], "screenshot": True}
            for pg in (pages or ["Overview"])
        ],
    }
    if force or not ui_file.exists():
        ui_header = (
            f"# Opcjonalne testy UI/wizualne dla raportu '{slug}' "
            "(Playwright WebView2 CDP / pywinauto)\n"
            f"# Uruchom: pbi e2e ui {slug} "
            "(zawsze bezpieczny fallback na ręczną checklistę!)\n\n"
        )
        with atomic_write_path(ui_file) as tmp:
            tmp.write_text(
                ui_header + yaml.safe_dump(ui_payload, sort_keys=False, allow_unicode=True),
                encoding="utf-8",
            )
        created.append(str(ui_file))
    else:
        skipped.append(str(ui_file))

    if force or not checklist_file.exists():
        lines = [
            f"# Checklista ręcznej weryfikacji wizualnej — `{slug}`",
            "",
            "Używaj tej listy po zmianach agenta lub gdy automatyczne E2E nie jest uruchomione.",
            "",
            "## 1. Strony raportu do przejrzenia",
        ]
        if pages:
            for pg in pages:
                lines.append(
                    f"- [ ] Strona **{pg}** — brak ikon błędów (*See details*), "
                    "układ spójny z firmowym stylem UI/UX"
                )
        else:
            lines.append(
                "- [ ] Wszystkie strony raportu — brak ikon błędów (*See details*), "
                "poprawny układ i kontrast"
            )
        lines.extend(
            [
                "",
                "## 2. Miary i dane po odświeżeniu",
            ]
        )
        if measures:
            for tbl, meas in measures[:15]:
                lines.append(
                    f"- [ ] `{tbl}[{meas}]` — sensowna wartość, "
                    "poprawne formatowanie liczb/waluty"
                )
        else:
            lines.append(
                "- [ ] Kluczowe KPI i karty zgadzają się z danymi w `data/03_curated/`"
            )
        lines.extend(
            [
                "",
                "## 3. Interakcje i standard firmowy UI/UX",
                "- [ ] Slicery i filtry krzyżowe działają płynnie bez pustych wizualizacji",
                "- [ ] Etykiety, tytuły i jednostki w spójnym języku (PL/EN zgodnie z ustaleniem)",
                f"- [ ] Brak zduplikowanych miar (`pbi pbip diff {slug}` bez regresji)",
                "",
            ]
        )
        with atomic_write_path(checklist_file) as tmp:
            tmp.write_text("\n".join(lines), encoding="utf-8")
        created.append(str(checklist_file))
    else:
        skipped.append(str(checklist_file))

    return {
        "report": slug,
        "tests_dir": str(tests_dir),
        "created": created,
        "skipped": skipped,
        "tables_seeded": len(tables),
        "measures_seeded": len(measures),
        "pages_seeded": len(pages),
    }


def build_manual_checklist(report: str, project_root: Path) -> dict[str, Any]:
    """Generate a tailored offline manual inspection checklist (highlights Git-changed items)."""
    slug, report_dir = _resolve_report_dir(report, project_root)
    pbip_info = _try_inspect_report_pbip(report_dir, project_root)

    changed_pages: list[str] = []
    changed_visuals: list[str] = []
    changed_measures: list[str] = []
    pbip_regressions: list[dict[str, Any]] = []

    if pbip_info is not None:
        try:
            diff = audit_pbip_against_git(slug, project_root, ref="HEAD")
            ch = diff.get("changes") or {}
            for bucket in ("added", "modified"):
                changed_pages.extend(ch.get("pages", {}).get(bucket, []))
                changed_visuals.extend(ch.get("visuals", {}).get(bucket, []))
                changed_measures.extend(ch.get("measures", {}).get(bucket, []))
            pbip_regressions = list(diff.get("regressions") or [])
        except Exception:
            pass

    pages = [
        {
            "id": p.get("id", ""),
            "name": p.get("displayName") or p.get("id", ""),
            "visuals_count": len(p.get("visuals") or []),
            "changed_since_head": (p.get("displayName") or p.get("id", "")) in changed_pages,
        }
        for p in (pbip_info or {}).get("pages", [])
    ]

    steps = [
        "Otwórz raport w Power BI Desktop i kliknij Odśwież (Refresh), "
        "jeśli zmieniły się dane wejściowe.",
    ]
    if pbip_regressions:
        steps.append(
            f"UWAGA: statyczny audyt `pbi pbip diff {slug}` wykrył "
            f"{len(pbip_regressions)} ostrzeżeń/błędów — napraw błędy przed ręcznym testem."
        )
    if changed_pages or changed_visuals:
        steps.append(
            "Sprawdź najpierw zmodyfikowane elementy od HEAD — "
            f"strony: {', '.join(changed_pages) or 'brak'}, "
            f"wizualizacje: {', '.join(changed_visuals[:8]) or 'brak'}."
        )
    if changed_measures:
        steps.append(
            f"Zweryfikuj wartości zmienionych/nowych miar: {', '.join(changed_measures[:10])}."
        )
    steps.extend(
        [
            "Przejdź po każdej zakładce raportu i upewnij się, że żadna wizualizacja "
            "nie ma ikony błędu ('See details').",
            "Przeklikaj główne slicery/filtry i sprawdź spójność liczb, formatowania "
            "oraz układu UI/UX.",
        ]
    )

    custom_checklist = report_dir / "tests" / "manual_checklist.md"
    return {
        "report": slug,
        "has_pbip": pbip_info is not None,
        "pages": pages,
        "changed_pages": changed_pages,
        "changed_visuals": changed_visuals,
        "changed_measures": changed_measures,
        "static_regressions_count": len(pbip_regressions),
        "checklist_file": str(custom_checklist) if custom_checklist.is_file() else None,
        "steps": steps,
    }


def build_dax_test_cases(
    pbip_info: dict[str, Any] | None,
    config: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Expand `.pbip` model metadata + `dax_assertions.yaml` into executable DAX queries."""
    cfg = config or {}
    smoke_measures = bool(cfg.get("smoke_all_measures", True))
    check_tables = bool(cfg.get("check_non_empty_tables", True))
    exclude_tables = {str(t) for t in (cfg.get("exclude_tables") or [])}
    exclude_measures = {str(m) for m in (cfg.get("exclude_measures") or [])}

    cases: list[dict[str, Any]] = []
    idx = 0

    if pbip_info:
        for tbl in pbip_info.get("tables", []):
            t_name = str(tbl.get("name") or "")
            if not t_name or t_name in exclude_tables or t_name.startswith("LocalDateTable_"):
                continue
            if check_tables:
                idx += 1
                cases.append(
                    {
                        "id": f"table_{idx}",
                        "kind": "table_non_empty",
                        "name": f"Tabela '{t_name}' > 0 wierszy",
                        "dax": f"EVALUATE ROW(\"val\", COUNTROWS('{_escape_dax_table(t_name)}'))",
                        "op": "gt",
                        "expected": 0,
                    }
                )
            if smoke_measures:
                for m_name in tbl.get("measures", []):
                    m_str = str(m_name)
                    if m_str in exclude_measures or f"{t_name}[{m_str}]" in exclude_measures:
                        continue
                    idx += 1
                    cases.append(
                        {
                            "id": f"measure_{idx}",
                            "kind": "measure_smoke",
                            "name": f"Smoke miary [{m_str}] ({t_name})",
                            "dax": f"EVALUATE ROW(\"val\", [{_escape_dax_measure(m_str)}])",
                            "op": "no_error",
                        }
                    )

    for raw_a in cfg.get("assertions") or []:
        if not isinstance(raw_a, dict) or not raw_a.get("dax"):
            continue
        idx += 1
        cases.append(
            {
                "id": f"assert_{idx}",
                "kind": "assertion",
                "name": str(raw_a.get("name") or f"DAX assertion #{idx}"),
                "dax": str(raw_a["dax"]),
                "op": str(raw_a.get("op") or "not_null").lower(),
                "expected": raw_a.get("expected"),
                "min": raw_a.get("min"),
                "max": raw_a.get("max"),
                "tolerance": float(raw_a.get("tolerance", 1e-6)),
            }
        )

    return cases


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    try:
        return float(str(val).replace(",", "."))
    except ValueError:
        return None


def evaluate_dax_assertion(
    case: dict[str, Any],
    *,
    query_ok: bool,
    value: Any,
    query_error: str | None = None,
) -> dict[str, Any]:
    """Evaluate a single DAX test case result into pass/fail with human-readable message."""
    op = str(case.get("op") or "no_error").lower()
    if not query_ok:
        return {
            "id": case["id"],
            "kind": case["kind"],
            "name": case["name"],
            "passed": False,
            "actual": None,
            "op": op,
            "detail": f"Błąd wykonania DAX: {query_error or 'nieznany błąd'}",
        }

    if op == "no_error":
        return {
            "id": case["id"],
            "kind": case["kind"],
            "name": case["name"],
            "passed": True,
            "actual": value,
            "op": op,
            "detail": f"OK (wartość: {value!r})",
        }

    if op == "not_null":
        ok = value is not None and str(value) != ""
        return {
            "id": case["id"],
            "kind": case["kind"],
            "name": case["name"],
            "passed": ok,
            "actual": value,
            "op": op,
            "detail": (
                f"OK ({value!r})"
                if ok
                else "Oczekiwano wartości niepustej, otrzymano BLANK/null."
            ),
        }

    if op == "is_null":
        ok = value is None or str(value) == ""
        return {
            "id": case["id"],
            "kind": case["kind"],
            "name": case["name"],
            "passed": ok,
            "actual": value,
            "op": op,
            "detail": "OK (BLANK/null)" if ok else f"Oczekiwano BLANK/null, otrzymano {value!r}.",
        }

    expected = case.get("expected")
    tol = float(case.get("tolerance", 1e-6))

    if op in {"eq", "ne"}:
        num_a, num_e = _to_float(value), _to_float(expected)
        if num_a is not None and num_e is not None:
            equal = abs(num_a - num_e) <= tol
        else:
            equal = value == expected
        ok = equal if op == "eq" else not equal
        return {
            "id": case["id"],
            "kind": case["kind"],
            "name": case["name"],
            "passed": ok,
            "actual": value,
            "op": op,
            "detail": (
                f"OK ({value!r})"
                if ok
                else f"Oczekiwano {op} {expected!r}, otrzymano {value!r}."
            ),
        }

    num_val = _to_float(value)
    if op == "between":
        lo = _to_float(case.get("min"))
        hi = _to_float(case.get("max"))
        if num_val is None or lo is None or hi is None:
            ok = False
            msg = f"Brak wartości liczbowej dla 'between' [{lo}, {hi}]: otrzymano {value!r}."
        else:
            ok = lo <= num_val <= hi
            msg = (
                f"OK ({num_val} w [{lo}, {hi}])"
                if ok
                else f"Wartość {num_val} poza zakresem [{lo}, {hi}]."
            )
        return {
            "id": case["id"],
            "kind": case["kind"],
            "name": case["name"],
            "passed": ok,
            "actual": value,
            "op": op,
            "detail": msg,
        }

    num_exp = _to_float(expected)
    if num_val is None or num_exp is None:
        return {
            "id": case["id"],
            "kind": case["kind"],
            "name": case["name"],
            "passed": False,
            "actual": value,
            "op": op,
            "detail": f"Nie można porównać liczbowo ({value!r} {op} {expected!r}).",
        }

    ops_map = {
        "gt": num_val > num_exp,
        "gte": num_val >= num_exp,
        "lt": num_val < num_exp,
        "lte": num_val <= num_exp,
    }
    if op not in ops_map:
        return {
            "id": case["id"],
            "kind": case["kind"],
            "name": case["name"],
            "passed": False,
            "actual": value,
            "op": op,
            "detail": f"Nieobsługiwany operator asercji DAX: '{op}'.",
        }
    ok = ops_map[op]
    return {
        "id": case["id"],
        "kind": case["kind"],
        "name": case["name"],
        "passed": ok,
        "actual": value,
        "op": op,
        "detail": (
            f"OK ({num_val} {op} {num_exp})"
            if ok
            else f"Oczekiwano {op} {num_exp}, otrzymano {num_val}."
        ),
    }


def _execute_dax_batch_powershell(
    *,
    powershell_exe: str,
    adomd_dll: Path,
    port: int,
    cases: list[dict[str, Any]],
    timeout_sec: int = 30,
) -> tuple[list[dict[str, Any]] | None, str | None]:
    """Execute DAX queries against local `msmdsrv.exe` using PowerShell + bundled AdomdClient."""
    encoded_cmd = base64.b64encode(_PS_ADOMD_BATCH_SCRIPT.encode("utf-16-le")).decode("ascii")
    payload = [{"id": c["id"], "dax": c["dax"]} for c in cases]

    tmp_file: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            suffix=".json",
            prefix="pbi_e2e_dax_",
            encoding="utf-8",
            delete=False,
        ) as fh:
            json.dump(payload, fh, ensure_ascii=False)
            tmp_file = Path(fh.name)

        env = os.environ.copy()
        env["PBI_E2E_ADOMD_DLL"] = str(adomd_dll)
        env["PBI_E2E_PORT"] = str(port)
        env["PBI_E2E_QUERIES_FILE"] = str(tmp_file)
        env["PBI_E2E_TIMEOUT"] = str(timeout_sec)

        total_timeout = max(timeout_sec * max(len(cases), 1), 30)
        proc = subprocess.run(
            [
                powershell_exe,
                "-NoProfile",
                "-NonInteractive",
                "-EncodedCommand",
                encoded_cmd,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=min(total_timeout, 300),
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, f"Przekroczono limit czasu wykonywania zapytań DAX ({timeout_sec}s)."
    except OSError as exc:
        return None, f"Nie udało się uruchomić PowerShell: {exc}"
    finally:
        if tmp_file and tmp_file.exists():
            tmp_file.unlink(missing_ok=True)

    if proc.returncode != 0:
        err_out = (proc.stderr or proc.stdout or "").strip()
        if "ConstrainedLanguage" in err_out or "Add-Type" in err_out:
            return None, (
                "PowerShell Constrained Language Mode (polityka firmowa) zablokował `Add-Type` "
                f"dla AdomdClient.dll. Szczegóły: {err_out[:300]}"
            )
        return None, f"PowerShell zakończył się kodem {proc.returncode}: {err_out[:400]}"

    raw_out = (proc.stdout or "").strip()
    if not raw_out:
        return [], None
    try:
        parsed = json.loads(raw_out)
    except json.JSONDecodeError as exc:
        return None, f"Nieprawidłowy JSON z PowerShell ({exc}): {raw_out[:250]}"
    if isinstance(parsed, dict):
        parsed = [parsed]
    return parsed if isinstance(parsed, list) else [], None


def run_dax_e2e(
    report: str,
    project_root: Path,
    *,
    port: int | None = None,
    assertions_path: Path | None = None,
    timeout_sec: int = 30,
) -> dict[str, Any]:
    """Run live DAX smoke tests & YAML assertions against an open Power BI Desktop instance."""
    slug, report_dir = _resolve_report_dir(report, project_root)
    pbip_info = _try_inspect_report_pbip(report_dir, project_root)

    cfg_path = assertions_path or (report_dir / "tests" / "dax_assertions.yaml")
    config: dict[str, Any] = {}
    if cfg_path.is_file():
        loaded = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            config = loaded

    cases = build_dax_test_cases(pbip_info, config)
    checklist = build_manual_checklist(slug, project_root)

    # Check Windows runtime prerequisites gracefully (never blocks manual workflow!)
    if sys.platform != "win32":
        return {
            "report": slug,
            "status": "skipped",
            "reason": (
                "Lokalny silnik Power BI Desktop (msmdsrv.exe) jest dostępny wyłącznie na Windows."
            ),
            "cases_planned": len(cases),
            "passed": 0,
            "failed": 0,
            "results": [],
            "manual_checklist": checklist,
        }

    ps_exe = find_powershell_exe()
    pbi_exe = find_pbi_desktop_exe()
    adomd_dll = find_adomd_dll(pbi_exe)
    if not ps_exe or not adomd_dll:
        missing = "PowerShell" if not ps_exe else "Microsoft.AnalysisServices.AdomdClient.dll"
        return {
            "report": slug,
            "status": "skipped",
            "reason": (
                f"Nie wykryto `{missing}` — pominięto testy DAX na żywo "
                "(możesz sprawdzić raport ręcznie lub ustawić `PBI_ADOMD_DLL` w `.env`)."
            ),
            "cases_planned": len(cases),
            "passed": 0,
            "failed": 0,
            "results": [],
            "manual_checklist": checklist,
        }

    target_port = port
    if target_port is None:
        instances = discover_msmdsrv_instances(verify_live_port=True)
        live = [i for i in instances if i["live"]]
        if not live:
            return {
                "report": slug,
                "status": "skipped",
                "reason": (
                    "Nie wykryto otwartego raportu w Power BI Desktop "
                    "(brak aktywnego portu `msmdsrv.port.txt`). Otwórz raport w PBI Desktop "
                    "i ponów `pbi e2e dax`, albo zweryfikuj zmiany ręcznie."
                ),
                "cases_planned": len(cases),
                "passed": 0,
                "failed": 0,
                "results": [],
                "manual_checklist": checklist,
            }
        target_port = int(live[0]["port"])

    if not cases:
        return {
            "report": slug,
            "status": "skipped",
            "reason": (
                "Brak zapytań do wykonania (brak tabel/miar w `.pbip` i brak "
                "`tests/dax_assertions.yaml`). "
                f"Uruchom `pbi e2e init {slug}`, aby wygenerować szablon asercji."
            ),
            "port": target_port,
            "cases_planned": 0,
            "passed": 0,
            "failed": 0,
            "results": [],
            "manual_checklist": checklist,
        }

    raw_results, exec_error = _execute_dax_batch_powershell(
        powershell_exe=ps_exe,
        adomd_dll=adomd_dll,
        port=target_port,
        cases=cases,
        timeout_sec=timeout_sec,
    )
    if exec_error is not None or raw_results is None:
        return {
            "report": slug,
            "status": "skipped",
            "reason": exec_error or "Nie udało się połączyć z lokalnym msmdsrv.exe.",
            "port": target_port,
            "cases_planned": len(cases),
            "passed": 0,
            "failed": 0,
            "results": [],
            "manual_checklist": checklist,
        }

    by_id = {str(r.get("id")): r for r in raw_results if isinstance(r, dict)}
    evaluated: list[dict[str, Any]] = []
    for case in cases:
        raw = by_id.get(case["id"])
        if raw is None:
            evaluated.append(
                evaluate_dax_assertion(
                    case,
                    query_ok=False,
                    value=None,
                    query_error="Brak odpowiedzi z silnika DAX dla tego zapytania.",
                )
            )
        else:
            ev = evaluate_dax_assertion(
                case,
                query_ok=bool(raw.get("ok")),
                value=raw.get("value"),
                query_error=raw.get("error"),
            )
            ev["duration_ms"] = int(raw.get("duration_ms") or 0)
            evaluated.append(ev)

    passed_n = sum(1 for r in evaluated if r["passed"])
    failed_n = len(evaluated) - passed_n
    return {
        "report": slug,
        "status": "passed" if failed_n == 0 else "failed",
        "port": target_port,
        "adomd_dll": str(adomd_dll),
        "cases_planned": len(cases),
        "passed": passed_n,
        "failed": failed_n,
        "results": evaluated,
        "manual_checklist": checklist,
    }


def compare_screenshots(
    baseline: Path,
    current: Path,
    diff_out: Path | None = None,
    *,
    threshold_pct: float = 1.0,
    update_baseline: bool = False,
) -> dict[str, Any]:
    """Compare two PNG screenshots (uses Pillow pixel diff if available, else SHA-256 fallback)."""
    if not current.is_file():
        return {"status": "error", "passed": False, "detail": f"Brak zrzutu: {current}"}

    if update_baseline or not baseline.is_file():
        baseline.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(current, baseline)
        return {
            "status": "baseline_updated" if update_baseline else "baseline_created",
            "passed": True,
            "diff_pct": 0.0,
            "engine": "copy",
            "baseline": str(baseline),
            "current": str(current),
            "detail": (
                "Zaktualizowano zrzut bazowy (baseline)."
                if update_baseline
                else "Utworzono pierwszy zrzut bazowy (baseline) do przyszłych porównań."
            ),
        }

    try:
        from PIL import Image, ImageChops  # type: ignore[import-not-found]
    except ImportError:
        same = (
            hashlib.sha256(baseline.read_bytes()).hexdigest()
            == hashlib.sha256(current.read_bytes()).hexdigest()
        )
        return {
            "status": "passed" if same else "changed",
            "passed": same,
            "diff_pct": 0.0 if same else 100.0,
            "engine": "sha256_fallback",
            "baseline": str(baseline),
            "current": str(current),
            "detail": (
                "Obrazy identyczne binarnie (SHA-256)."
                if same
                else (
                    "Wykryto różnicę binarną (zainstaluj "
                    '`pip install -e ".[e2e-visual]"` dla dokładnego % pikseli).'
                )
            ),
        }

    with Image.open(baseline) as img_a, Image.open(current) as img_b:
        rgb_a = img_a.convert("RGB")
        rgb_b = img_b.convert("RGB")
        if rgb_a.size != rgb_b.size:
            return {
                "status": "failed",
                "passed": False,
                "diff_pct": 100.0,
                "engine": "pillow",
                "baseline": str(baseline),
                "current": str(current),
                "detail": f"Zmieniony rozmiar okna/strony: {rgb_a.size} -> {rgb_b.size}.",
            }
        diff = ImageChops.difference(rgb_a, rgb_b)
        raw_pixels = diff.tobytes()
        total_pixels = rgb_a.width * rgb_a.height
        changed = 0
        # Count pixels where any RGB channel differs by > 8 (ignores minor font AA jitter)
        for i in range(0, len(raw_pixels), 3):
            if raw_pixels[i] > 8 or raw_pixels[i + 1] > 8 or raw_pixels[i + 2] > 8:
                changed += 1
        diff_pct = round((changed / total_pixels) * 100.0, 3) if total_pixels else 0.0
        passed = diff_pct <= threshold_pct

        saved_diff: str | None = None
        if diff_out is not None and changed > 0:
            diff_out.parent.mkdir(parents=True, exist_ok=True)
            diff.save(diff_out)
            saved_diff = str(diff_out)

    return {
        "status": "passed" if passed else "failed",
        "passed": passed,
        "diff_pct": diff_pct,
        "threshold_pct": threshold_pct,
        "engine": "pillow",
        "baseline": str(baseline),
        "current": str(current),
        "diff_image": saved_diff,
        "detail": (
            f"OK — różnica wizualna {diff_pct}% (próg {threshold_pct}%)."
            if passed
            else f"Regresja wizualna: różnica {diff_pct}% przekracza próg {threshold_pct}%."
        ),
    }


def launch_pbi_desktop_for_e2e(
    report: str,
    project_root: Path,
    *,
    cdp_port: int = DEFAULT_CDP_PORT,
    profile_dir: Path | None = None,
    wait_seconds: int = 8,
) -> dict[str, Any]:
    """Launch Power BI Desktop on Windows with isolated WebView2 CDP args (best-effort)."""
    slug, report_dir = _resolve_report_dir(report, project_root)
    if sys.platform != "win32":
        return {
            "report": slug,
            "status": "skipped",
            "reason": "Uruchamianie Power BI Desktop działa wyłącznie na Windows.",
        }

    pbi_exe = find_pbi_desktop_exe()
    if not pbi_exe:
        return {
            "report": slug,
            "status": "skipped",
            "reason": (
                "Nie znaleziono `PBIDesktop.exe`. Ustaw `PBI_DESKTOP_EXE` w `.env` "
                "lub otwórz raport ręcznie w Power BI Desktop."
            ),
        }

    # Prefer `.pbip` file, fallback to `.pbix`
    target_file: Path | None = None
    pbip_dir = report_dir / "pbip"
    pbip_files = sorted(pbip_dir.glob("*.pbip")) if pbip_dir.is_dir() else []
    if pbip_files:
        target_file = pbip_files[0]
    else:
        pbix_dir = report_dir / "pbix"
        pbix_files = sorted(pbix_dir.glob("*.pbix")) if pbix_dir.is_dir() else []
        if pbix_files:
            target_file = pbix_files[0]

    user_data = profile_dir or (Path(tempfile.gettempdir()) / f"pbi_e2e_profile_{cdp_port}")
    user_data.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = f"--remote-debugging-port={cdp_port}"
    env["WEBVIEW2_USER_DATA_FOLDER"] = str(user_data)

    cmd = [str(pbi_exe)]
    if target_file:
        cmd.append(str(target_file))

    try:
        proc = subprocess.Popen(cmd, env=env)
    except OSError as exc:
        return {
            "report": slug,
            "status": "skipped",
            "reason": f"Nie udało się uruchomić PBIDesktop.exe: {exc}",
        }

    cdp_info: dict[str, Any] = {"port": cdp_port, "reachable": False}
    deadline = time.monotonic() + max(0, wait_seconds)
    while time.monotonic() < deadline:
        cdp_info = probe_webview2_cdp(cdp_port, timeout=0.6)
        if cdp_info.get("reachable"):
            break
        time.sleep(0.8)

    return {
        "report": slug,
        "status": "ok",
        "pid": proc.pid,
        "target_file": str(target_file) if target_file else None,
        "cdp_port": cdp_port,
        "cdp_reachable": bool(cdp_info.get("reachable")),
        "cdp": cdp_info,
        "note": (
            f"Power BI Desktop uruchomiony z portem WebView2 CDP {cdp_port} — "
            f"gotowy do `pbi e2e ui {slug}`."
            if cdp_info.get("reachable")
            else (
                "Power BI Desktop został otwarty, ale port WebView2 CDP jeszcze nie odpowiada "
                "(poczekaj aż raport się załaduje albo firmowe GPO blokuje CDP — w obu przypadkach "
                "możesz użyć `pbi e2e dax` lub sprawdzić raport ręcznie)."
            )
        ),
    }


def _run_playwright_cdp_checks(
    slug: str,
    project_root: Path,
    ui_config: dict[str, Any],
    *,
    cdp_port: int,
    threshold_pct: float,
    update_baseline: bool,
) -> dict[str, Any]:
    from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]

    out_root = project_root / "logs" / "e2e" / slug
    latest_dir = out_root / "latest"
    baseline_dir = out_root / "baseline"
    diff_dir = out_root / "diff"
    latest_dir.mkdir(parents=True, exist_ok=True)

    pages_cfg = ui_config.get("pages") or []
    check_broken = bool(ui_config.get("check_broken_visuals", True))
    page_results: list[dict[str, Any]] = []

    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{cdp_port}")
        all_pages = [p for ctx in browser.contexts for p in ctx.pages]
        if not all_pages:
            return {
                "report": slug,
                "mode": "playwright",
                "status": "skipped",
                "reason": "Połączono z WebView2 CDP, ale nie znaleziono otwartych kart raportu.",
                "pages": [],
            }

        # Pick page most likely hosting the Power BI report canvas
        canvas_page = all_pages[0]
        for candidate in all_pages:
            try:
                if candidate.locator(
                    ".visualContainer, [data-testid='visual-container'], pv-canvas"
                ).count() > 0:
                    canvas_page = candidate
                    break
            except Exception:
                continue

        targets = pages_cfg if pages_cfg else [{"name": "active_page", "screenshot": True}]
        for item in targets:
            p_name = str(item.get("name") or "page")
            p_slug = _safe_slug(p_name)
            errors: list[str] = []

            if p_name != "active_page":
                try:
                    tab = canvas_page.get_by_role("tab", name=p_name)
                    if tab.count() > 0:
                        tab.first.click(timeout=3000)
                        canvas_page.wait_for_timeout(700)
                except Exception:
                    pass

            if check_broken:
                try:
                    err_loc = canvas_page.locator(
                        ".visualError, .pbi-glyph-error, [aria-label*='See details'], "
                        "[aria-label*='Zobacz szczegóły']"
                    )
                    err_cnt = err_loc.count()
                    if err_cnt > 0:
                        errors.append(
                            f"Wykryto {err_cnt} zepsutych wizualizacji "
                            "(ikona błędu / See details)."
                        )
                    body_low = (canvas_page.inner_text("body", timeout=3000) or "").lower()
                    for pat in _BROKEN_VISUAL_PATTERNS:
                        if pat in body_low:
                            errors.append(f"Wykryto komunikat błędu wizualizacji: '{pat}'.")
                            break
                except Exception as exc:
                    errors.append(f"Błąd inspekcji DOM: {exc}")

            for expected_txt in item.get("expected_texts") or []:
                try:
                    body = canvas_page.inner_text("body", timeout=3000) or ""
                    if str(expected_txt) not in body:
                        errors.append(f"Nie znaleziono oczekiwanego tekstu: '{expected_txt}'.")
                except Exception as exc:
                    errors.append(f"Błąd sprawdzania tekstu '{expected_txt}': {exc}")

            visual_cmp: dict[str, Any] | None = None
            if item.get("screenshot", True):
                cur_png = latest_dir / f"{p_slug}.png"
                base_png = baseline_dir / f"{p_slug}.png"
                diff_png = diff_dir / f"{p_slug}_diff.png"
                try:
                    canvas_page.screenshot(path=str(cur_png), full_page=False)
                    visual_cmp = compare_screenshots(
                        base_png,
                        cur_png,
                        diff_png,
                        threshold_pct=threshold_pct,
                        update_baseline=update_baseline,
                    )
                    if not visual_cmp["passed"]:
                        errors.append(str(visual_cmp["detail"]))
                except Exception as exc:
                    errors.append(f"Nie udało się zapisać zrzutu strony: {exc}")

            page_results.append(
                {
                    "page": p_name,
                    "passed": len(errors) == 0,
                    "errors": errors,
                    "visual_diff": visual_cmp,
                }
            )

    failed = sum(1 for r in page_results if not r["passed"])
    return {
        "report": slug,
        "mode": "playwright",
        "status": "passed" if failed == 0 else "failed",
        "passed": len(page_results) - failed,
        "failed": failed,
        "pages": page_results,
    }


def _run_pywinauto_checks(
    slug: str,
    project_root: Path,
    *,
    threshold_pct: float,
    update_baseline: bool,
) -> dict[str, Any]:
    from pywinauto import Desktop  # type: ignore[import-not-found]

    out_root = project_root / "logs" / "e2e" / slug
    latest_png = out_root / "latest" / "window.png"
    base_png = out_root / "baseline" / "window.png"
    diff_png = out_root / "diff" / "window_diff.png"
    latest_png.parent.mkdir(parents=True, exist_ok=True)

    desktop = Desktop(backend="uia")
    windows = [w for w in desktop.windows() if "Power BI Desktop" in (w.window_text() or "")]
    if not windows:
        return {
            "report": slug,
            "mode": "pywinauto",
            "status": "skipped",
            "reason": "Nie znaleziono otwartego okna `Power BI Desktop`.",
            "pages": [],
        }

    win = windows[0]
    errors: list[str] = []
    try:
        for child in win.descendants(control_type="Window"):
            title = (child.window_text() or "").lower()
            if any(tok in title for tok in ("error", "błąd", "cannot", "nie można")):
                errors.append(f"Wykryto okno błędu Power BI Desktop: '{child.window_text()}'.")
    except Exception:
        pass

    visual_cmp: dict[str, Any] | None = None
    try:
        img = win.capture_as_image()
        if img is not None:
            img.save(latest_png)
            visual_cmp = compare_screenshots(
                base_png,
                latest_png,
                diff_png,
                threshold_pct=threshold_pct,
                update_baseline=update_baseline,
            )
            if not visual_cmp["passed"]:
                errors.append(str(visual_cmp["detail"]))
    except Exception as exc:
        errors.append(f"Nie udało się przechwycić zrzutu okna (pywinauto): {exc}")

    return {
        "report": slug,
        "mode": "pywinauto",
        "status": "passed" if not errors else "failed",
        "passed": 1 if not errors else 0,
        "failed": 0 if not errors else 1,
        "pages": [
            {
                "page": win.window_text() or "Power BI Desktop",
                "passed": not errors,
                "errors": errors,
                "visual_diff": visual_cmp,
            }
        ],
    }


def run_ui_e2e(
    report: str,
    project_root: Path,
    *,
    mode: str = "auto",
    cdp_port: int = DEFAULT_CDP_PORT,
    threshold_pct: float | None = None,
    update_baseline: bool = False,
) -> dict[str, Any]:
    """Run optional UI/visual checks with automatic graceful fallback to manual checklist."""
    slug, report_dir = _resolve_report_dir(report, project_root)
    checklist = build_manual_checklist(slug, project_root)

    ui_cfg_path = report_dir / "tests" / "ui_checks.yaml"
    ui_config: dict[str, Any] = {}
    if ui_cfg_path.is_file():
        loaded = yaml.safe_load(ui_cfg_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            ui_config = loaded

    eff_threshold = (
        threshold_pct
        if threshold_pct is not None
        else float(ui_config.get("visual_diff_threshold_pct", 1.0))
    )

    chosen = mode.strip().lower()
    if chosen == "manual":
        return {
            "report": slug,
            "mode": "manual",
            "status": "skipped",
            "reason": "Wybrano ręczną weryfikację wizualną (manual checklist).",
            "pages": [],
            "manual_checklist": checklist,
        }

    probe = probe_e2e_environment(
        project_root, cdp_port=cdp_port, check_cdp=(chosen in {"auto", "playwright"})
    )
    pw_ready = probe["capabilities"]["ui_playwright_cdp"]["status"] == "ready"
    uia_ready = probe["capabilities"]["ui_pywinauto"]["status"] == "ready"

    if chosen == "playwright" or (chosen == "auto" and pw_ready):
        if not pw_ready:
            return {
                "report": slug,
                "mode": "manual_fallback",
                "status": "skipped",
                "reason": probe["capabilities"]["ui_playwright_cdp"]["reason"],
                "pages": [],
                "manual_checklist": checklist,
            }
        try:
            res = _run_playwright_cdp_checks(
                slug,
                project_root,
                ui_config,
                cdp_port=cdp_port,
                threshold_pct=eff_threshold,
                update_baseline=update_baseline,
            )
            res["manual_checklist"] = checklist
            return res
        except Exception as exc:
            return {
                "report": slug,
                "mode": "manual_fallback",
                "status": "skipped",
                "reason": (
                    f"Playwright CDP nie powiódł się ({type(exc).__name__}: {exc}) "
                    "— użyj ręcznej checklisty."
                ),
                "pages": [],
                "manual_checklist": checklist,
            }

    if chosen == "pywinauto" or (chosen == "auto" and uia_ready):
        if not uia_ready:
            return {
                "report": slug,
                "mode": "manual_fallback",
                "status": "skipped",
                "reason": probe["capabilities"]["ui_pywinauto"]["reason"],
                "pages": [],
                "manual_checklist": checklist,
            }
        try:
            res = _run_pywinauto_checks(
                slug,
                project_root,
                threshold_pct=eff_threshold,
                update_baseline=update_baseline,
            )
            res["manual_checklist"] = checklist
            return res
        except Exception as exc:
            return {
                "report": slug,
                "mode": "manual_fallback",
                "status": "skipped",
                "reason": (
                    f"pywinauto nie powiódł się ({type(exc).__name__}: {exc}) "
                    "— użyj ręcznej checklisty."
                ),
                "pages": [],
                "manual_checklist": checklist,
            }

    reasons = [
        f"Playwright CDP: {probe['capabilities']['ui_playwright_cdp']['reason']}",
        f"pywinauto UIA: {probe['capabilities']['ui_pywinauto']['reason']}",
    ]
    return {
        "report": slug,
        "mode": "manual_fallback",
        "status": "skipped",
        "reason": " | ".join(reasons),
        "pages": [],
        "manual_checklist": checklist,
    }
