"""Sanitized diagnostic dump generator (`pbi log dump` and Local UI export).

Produces a compact, paste-ready Markdown or JSON bundle combining:
- Runtime environment, installed optional extras, configured `.env` key names (NEVER values)
- Optional Power BI Desktop & E2E capability probe (read-only, non-blocking)
- Git branch/status (code paths only — never raw data filenames) and `.pbip` audit status
- Permanent cumulative tool-usage stats (`tool_stats.json`)
- Recent failures (with full sanitized args, errors, metrics) + chronological action timeline
- Recent `pbi flow` summaries

Privacy & security guarantee:
- Zero secrets, tokens, passwords, cookies, DPAPI payloads, or raw `.env` values.
- Redacts OS usernames inside Windows/POSIX home paths (`C:\\Users\\<user>`, `/Users/<user>`)
  and strips email addresses before output so the dump can be safely pasted into chat.
"""

from __future__ import annotations

import importlib.util
import json
import platform
import re
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pbi_cli import __version__
from pbi_cli.action_log import compute_action_stats, read_action_events, scrub_text
from pbi_cli.e2e import probe_e2e_environment
from pbi_cli.io_utils import atomic_write_path
from pbi_cli.pbip import resolve_pbip_dir, validate_pbip
from pbi_cli.pbip_audit import audit_pbip_against_git, discover_pbip_reports
from pbi_cli.readiness import run_readiness_checks
from pbi_cli.registry import LOADED_PLUGINS, PLUGIN_ERRORS, discover_plugins

_WIN_USER_PATH_RE = re.compile(r"([A-Za-z]:[\\/]+Users[\\/]+)([^\\/\s'\"`]+)", re.IGNORECASE)
_POSIX_USER_PATH_RE = re.compile(r"(/(?:Users|home)/)([^/\s'\"`]+)")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

_OPTIONAL_PACKAGES = (
    "psycopg",
    "sqlalchemy",
    "msal",
    "httpx",
    "pyodbc",
    "duckdb",
    "fastexcel",
    "pandas",
    "playwright",
    "pywinauto",
    "PIL",
    "pytest",
    "ruff",
)

_SAFE_GIT_PREFIXES = (
    "app/",
    ".github/",
    ".vscode/",
    ".agents/",
    "docs/",
    "pyproject.toml",
    "README.md",
    "AGENTS.md",
)


def redact_for_dump(text: str, *, max_len: int = 450) -> str:
    """Scrub secrets, emails, and OS user profile names from text safe for external sharing."""
    if not text:
        return ""
    cleaned = scrub_text(text, max_len=max_len)
    cleaned = _WIN_USER_PATH_RE.sub(r"\1<user>", cleaned)
    cleaned = _POSIX_USER_PATH_RE.sub(r"\1<user>", cleaned)
    cleaned = _EMAIL_RE.sub("<redacted-email>", cleaned)
    return cleaned


def _deep_redact(value: Any, *, depth: int = 0) -> Any:
    if depth > 6:
        return "[...]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, Path):
        return redact_for_dump(str(value))
    if isinstance(value, str):
        return redact_for_dump(value)
    if isinstance(value, list):
        return [_deep_redact(v, depth=depth + 1) for v in value]
    if isinstance(value, dict):
        return {str(k): _deep_redact(v, depth=depth + 1) for k, v in value.items()}
    return redact_for_dump(str(value))


def _read_env_key_presence(project_root: Path) -> tuple[bool, dict[str, bool]]:
    """Return `(env_exists, {KEY: is_non_empty})` — NEVER reads or returns secret values."""
    env_file = project_root / ".env"
    if not env_file.is_file():
        return False, {}
    presence: dict[str, bool] = {}
    try:
        for raw_line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            k = key.strip()
            if not k or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k):
                continue
            v = val.strip().strip('"').strip("'")
            presence[k] = bool(v)
    except OSError:
        return True, {}
    return True, dict(sorted(presence.items()))


def _collect_git_summary(project_root: Path) -> dict[str, Any]:
    """Collect safe Git branch, HEAD commit, and dirty code paths (excludes `data/`)."""
    def _run_git(args: list[str]) -> str | None:
        try:
            proc = subprocess.run(
                ["git", *args],
                cwd=str(project_root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3,
                check=False,
            )
            return proc.stdout.strip() if proc.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired):
            return None

    head = _run_git(["rev-parse", "--short", "HEAD"])
    if head is None:
        return {"available": False}
    branch = _run_git(["rev-parse", "--abbrev-ref", "HEAD"]) or ""
    status_raw = _run_git(["status", "--porcelain"]) or ""
    all_lines = [ln for ln in status_raw.splitlines() if ln.strip()]
    safe_dirty: list[str] = []
    for ln in all_lines:
        path_part = ln[3:].strip() if len(ln) > 3 else ln.strip()
        norm = path_part.replace("\\", "/")
        if any(norm == p or norm.startswith(p) for p in _SAFE_GIT_PREFIXES):
            safe_dirty.append(ln[:2].strip() + " " + norm)
    return {
        "available": True,
        "branch": branch,
        "head_short": head,
        "dirty_total": len(all_lines),
        "dirty_code_files": safe_dirty[:25],
    }


def _collect_pbip_summary(project_root: Path) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    for slug in discover_pbip_reports(project_root):
        entry: dict[str, Any] = {"report": slug}
        try:
            pbip_dir = resolve_pbip_dir(slug, project_root)
            errs, warns = validate_pbip(pbip_dir)
            entry["valid"] = len(errs) == 0
            entry["validation_errors"] = errs[:8]
            entry["validation_warnings"] = warns[:8]
        except Exception as exc:
            entry["valid"] = False
            entry["validation_errors"] = [str(exc)]
            entry["validation_warnings"] = []

        try:
            audit = audit_pbip_against_git(slug, project_root, ref="HEAD")
            entry["diff_status"] = audit.get("status")
            entry["diff_summary"] = audit.get("summary")
            entry["regressions"] = [
                {
                    "severity": r.get("severity"),
                    "code": r.get("code"),
                    "message": r.get("message"),
                }
                for r in (audit.get("regressions") or [])[:8]
            ]
        except Exception as exc:
            entry["diff_status"] = "unavailable"
            entry["diff_summary"] = str(exc)
            entry["regressions"] = []

        summaries.append(entry)
    return summaries


def _collect_recent_flows(project_root: Path, *, limit: int = 5) -> list[dict[str, Any]]:
    flows_dir = project_root / "logs" / "flows"
    if not flows_dir.is_dir():
        return []
    files = sorted(flows_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    out: list[dict[str, Any]] = []
    for f in files[:limit]:
        try:
            data = json.loads(f.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        steps = data.get("steps") or []
        failed_steps = [
            {
                "id": s.get("id"),
                "name": s.get("name"),
                "type": s.get("type"),
                "detail": s.get("detail"),
            }
            for s in steps
            if isinstance(s, dict) and s.get("status") == "failed"
        ]
        out.append(
            {
                "flow": data.get("flow"),
                "run_id": data.get("run_id"),
                "started_at_utc": data.get("started_at_utc"),
                "status": data.get("status"),
                "steps_total": len(steps),
                "failed_steps": failed_steps,
            }
        )
    return out


def build_diagnostic_dump(
    project_root: Path,
    *,
    limit: int = 40,
    include_e2e_probe: bool = True,
    include_pbip: bool = True,
    include_readiness: bool = True,
    registered_tools: list[str] | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Assemble a complete, strictly redacted diagnostic dump for troubleshooting."""
    root = project_root.resolve()
    if on_progress:
        on_progress("Zbieram informacje o środowisku, .env i Git...")
    discover_plugins(root)
    env_exists, env_keys = _read_env_key_presence(root)

    opt_pkgs = {pkg: (importlib.util.find_spec(pkg) is not None) for pkg in _OPTIONAL_PACKAGES}

    readiness: dict[str, Any] | None = None
    if include_readiness:
        def _step_cb(item: dict[str, Any]) -> None:
            if on_progress:
                st = str(item.get("status", "info")).upper()
                on_progress(
                    f"[{item['step']}/{item['total']}] {item['title']} -> {st}"
                )

        readiness = run_readiness_checks(root, on_step_done=_step_cb)

    e2e_probe: dict[str, Any] | None = None
    if include_e2e_probe:
        if on_progress:
            on_progress("Sprawdzam opcjonalną sondę Power BI Desktop & E2E...")
        try:
            e2e_probe = probe_e2e_environment(root, check_cdp=True)
        except Exception as exc:
            e2e_probe = {"error": f"{type(exc).__name__}: {exc}"}

    if on_progress:
        on_progress("Zbieram status raportów .pbip, statystyki narzędzi i dziennik akcji...")
    stats = compute_action_stats(root, registered_tools=registered_tools)
    all_recent = read_action_events(root, limit=max(limit, 80), newest_first=True)
    recent_failures = [ev for ev in all_recent if ev.get("status") == "failed"][:15]
    recent_timeline = [
        {
            "timestamp_utc": ev.get("timestamp_utc"),
            "tool": ev.get("tool"),
            "actor": ev.get("actor_detail") or ev.get("actor"),
            "surface": ev.get("surface"),
            "status": ev.get("status"),
            "exit_code": ev.get("exit_code"),
            "duration_ms": ev.get("duration_ms"),
            "args": ev.get("args") or {},
            "summary": ev.get("summary") or "",
            "error_type": ev.get("error_type"),
            "error": ev.get("error"),
            "metrics": ev.get("metrics") or {},
        }
        for ev in all_recent[:limit]
    ]

    raw_dump: dict[str, Any] = {
        "dump_version": 2,
        "generated_at_utc": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "privacy_guarantee": (
            "Redacted: zero secrets, tokens, passwords, raw .env values, "
            "data rows, email addresses, or OS usernames."
        ),
        "environment": {
            "pbi_version": __version__,
            "python_version": sys.version.split()[0],
            "platform": sys.platform,
            "platform_detail": platform.platform(),
            "project_root": str(root),
            "env_file_exists": env_exists,
            "env_keys_configured": env_keys,
            "optional_packages": opt_pkgs,
            "plugins_loaded": sorted(LOADED_PLUGINS),
            "plugin_errors": list(PLUGIN_ERRORS),
        },
        "readiness": readiness,
        "git": _collect_git_summary(root),
        "e2e_probe": e2e_probe,
        "pbip_reports": _collect_pbip_summary(root) if include_pbip else [],
        "tool_stats": {
            "source": stats.get("source"),
            "tracking_since_utc": stats.get("tracking_since_utc"),
            "total_calls": stats.get("total_calls", 0),
            "ok_calls": stats.get("ok_calls", 0),
            "failed_calls": stats.get("failed_calls", 0),
            "success_rate_pct": stats.get("success_rate_pct", 0.0),
            "agent_calls": stats.get("agent_calls", 0),
            "unique_tools_used": stats.get("unique_tools_used", 0),
            "total_catalog_tools": stats.get("total_catalog_tools", 0),
            "unused_tools_count": stats.get("unused_tools_count", 0),
            "by_actor_detail": stats.get("by_actor_detail") or {},
            "by_surface": stats.get("by_surface") or {},
            "by_month": stats.get("by_month") or {},
            "top_tools": [
                {
                    "tool": t["tool"],
                    "calls": t["calls"],
                    "failed": t["failed"],
                    "avg_ms": t["avg_ms"],
                    "last_used_utc": t["last_used_utc"],
                }
                for t in (stats.get("tools") or [])[:12]
            ],
        },
        "recent_failures": recent_failures,
        "recent_actions": recent_timeline,
        "recent_flows": _collect_recent_flows(root, limit=5),
    }

    return _deep_redact(raw_dump)


def format_diagnostic_dump_markdown(dump: dict[str, Any]) -> str:
    """Render a diagnostic dump as clean, compact Markdown ready to paste into chat."""
    env = dump.get("environment") or {}
    readiness = dump.get("readiness") or {}
    git = dump.get("git") or {}
    e2e = dump.get("e2e_probe") or {}
    stats = dump.get("tool_stats") or {}
    failures = dump.get("recent_failures") or []
    actions = dump.get("recent_actions") or []
    pbips = dump.get("pbip_reports") or []
    flows = dump.get("recent_flows") or []

    lines: list[str] = [
        "# pbi-development — Zrzut diagnostyczny",
        f"- **Wygenerowano (UTC):** `{dump.get('generated_at_utc', '')}`",
        f"- **Prywatność:** {dump.get('privacy_guarantee', '')}",
        "",
        "## 1. Środowisko",
        f"- **pbi-cli:** `{env.get('pbi_version')}` · "
        f"**Python:** `{env.get('python_version')}` · "
        f"**OS:** `{env.get('platform_detail')}`",
        f"- **Project root:** `{env.get('project_root')}`",
        f"- **`.env`:** `{'obecny' if env.get('env_file_exists') else 'brak'}`",
    ]

    env_keys = env.get("env_keys_configured") or {}
    if env_keys:
        set_keys = [k for k, v in env_keys.items() if v]
        empty_keys = [k for k, v in env_keys.items() if not v]
        lines.append(
            f"- **Klucze `.env` (bez wartości):** ustawione ({len(set_keys)}): "
            f"`{', '.join(set_keys) or 'brak'}` · puste ({len(empty_keys)}): "
            f"`{', '.join(empty_keys) or 'brak'}`"
        )

    pkgs = env.get("optional_packages") or {}
    installed = [k for k, v in pkgs.items() if v]
    missing = [k for k, v in pkgs.items() if not v]
    lines.append(f"- **Zainstalowane opcjonalne pakiety:** `{', '.join(installed) or 'brak'}`")
    lines.append(f"- **Niezainstalowane opcjonalne:** `{', '.join(missing) or 'brak'}`")

    if env.get("plugins_loaded") or env.get("plugin_errors"):
        lines.append(
            f"- **Pluginy:** załadowane `{', '.join(env.get('plugins_loaded') or []) or 'brak'}`"
        )
        for pe in env.get("plugin_errors") or []:
            lines.append(f"  - Błąd pluginu: `{pe}`")

    if git.get("available"):
        lines.append(
            f"- **Git:** gałąź `{git.get('branch')}` @ `{git.get('head_short')}` "
            f"(zmienione pliki ogółem: {git.get('dirty_total', 0)})"
        )
        if git.get("dirty_code_files"):
            lines.append(
                f"  - Zmodyfikowane pliki kodu: `{', '.join(git['dirty_code_files'][:12])}`"
            )

    if readiness and readiness.get("checks"):
        lines.extend(
            [
                "",
                "## 2. Wymagania środowiska i gotowość Windows (nieblokujące)",
                f"- **Podsumowanie:** `{readiness.get('ok_count', 0)} OK` · "
                f"`{readiness.get('warn_count', 0)} WARN` · "
                f"`{readiness.get('info_count', 0)} INFO`",
                "",
                "| # | Sprawdzenie | Status | Wynik | Jak zareagować |",
                "| ---: | :--- | :--- | :--- | :--- |",
            ]
        )
        for chk in readiness["checks"]:
            t_clean = str(chk.get("title") or "").replace("|", "/")
            s_clean = str(chk.get("summary") or "").replace("|", "/")
            a_clean = str(chk.get("action") or "-").replace("|", "/")
            lines.append(
                f"| {chk.get('step')} | {t_clean} | `{str(chk.get('status', '')).upper()}` | "
                f"{s_clean} | {a_clean} |"
            )

    if e2e:
        lines.extend(["", "## 3. Diagnostyka Power BI Desktop & E2E (opcjonalne)"])
        if e2e.get("error"):
            lines.append(f"- Błąd sondy E2E: `{e2e['error']}`")
        else:
            cdp = e2e.get("webview2_cdp") or {}
            lines.append(
                f"- **PBIDesktop.exe:** `{e2e.get('pbi_desktop_exe') or 'nie wykryto'}` · "
                f"**AdomdClient.dll:** `{e2e.get('adomd_dll') or 'nie wykryto'}` · "
                f"**PowerShell:** `{e2e.get('powershell_exe') or 'nie wykryto'}`"
            )
            lines.append(
                f"- **Aktywne porty msmdsrv:** `{e2e.get('live_msmdsrv_ports') or []}` · "
                f"**WebView2 CDP ({cdp.get('port', 9222)}):** "
                f"`{'OK' if cdp.get('reachable') else 'niedostępny'}`"
                + (
                    f" (`{cdp.get('error')}`)"
                    if not cdp.get("reachable") and cdp.get("error")
                    else ""
                )
            )
            caps = e2e.get("capabilities") or {}
            if caps:
                lines.append("")
                lines.append("| Warstwa E2E | Status | Szczegóły |")
                lines.append("| :--- | :--- | :--- |")
                for k, v in caps.items():
                    reason_clean = str(v.get("reason") or "").replace("|", "/")
                    lines.append(f"| `{k}` | `{v.get('status')}` | {reason_clean} |")

    if pbips:
        lines.extend(["", "## 4. Raporty `.pbip`"])
        for rep in pbips:
            st = "OK" if rep.get("valid") else "ERROR"
            lines.append(
                f"- **`{rep['report']}`** — walidacja: `{st}`, "
                f"diff vs HEAD: `{rep.get('diff_status')}`"
            )
            for err in rep.get("validation_errors") or []:
                lines.append(f"  - Walidacja: `{err}`")
            for reg in rep.get("regressions") or []:
                lines.append(
                    f"  - Regresja [{reg.get('severity')}/{reg.get('code')}]: {reg.get('message')}"
                )

    lines.extend(
        [
            "",
            "## 5. Statystyki narzędzi (stały rejestr)",
            f"- **Wywołania:** `{stats.get('total_calls', 0)}` · "
            f"**Sukces:** `{stats.get('success_rate_pct', 0)}%` · "
            f"**Błędy:** `{stats.get('failed_calls', 0)}` · "
            f"**Agenci AI:** `{stats.get('agent_calls', 0)}` · "
            f"**Użyte narzędzia:** "
            f"`{stats.get('unique_tools_used', 0)}/{stats.get('total_catalog_tools', 0)}`",
        ]
    )
    if stats.get("top_tools"):
        top_txt = ", ".join(
            f"{t['tool']} ({t['calls']}x, err:{t['failed']})" for t in stats["top_tools"][:8]
        )
        lines.append(f"- **Top narzędzia:** {top_txt}")

    lines.extend(["", f"## 6. Ostatnie błędy ({len(failures)})"])
    if not failures:
        lines.append("_Brak błędów w ostatnich zdarzeniach dziennika akcji._")
    else:
        for ev in failures:
            ts = str(ev.get("timestamp_utc") or "")[:19].replace("T", " ")
            lines.append(
                f"- **`{ts}` `{ev.get('tool')}`** ({ev.get('actor_detail') or ev.get('actor')} / "
                f"{ev.get('surface')}, exit={ev.get('exit_code')}, {ev.get('duration_ms')}ms)"
            )
            if ev.get("error"):
                lines.append(f"  - **Błąd ({ev.get('error_type')}):** `{ev['error']}`")
            if ev.get("args"):
                lines.append(f"  - **Args:** `{json.dumps(ev['args'], ensure_ascii=False)}`")
            if ev.get("metrics"):
                lines.append(f"  - **Metrics:** `{json.dumps(ev['metrics'], ensure_ascii=False)}`")

    lines.extend(["", f"## 7. Ostatnie akcje chronologicznie ({len(actions)})"])
    if not actions:
        lines.append("_Brak zarejestrowanych akcji._")
    else:
        lines.append("| Czas UTC | Tool | Aktor | Pow. | Status | ms | Szczegóły |")
        lines.append("| :--- | :--- | :--- | :--- | :--- | ---: | :--- |")
        for ev in actions:
            ts = str(ev.get("timestamp_utc") or "")[5:19].replace("T", " ")
            detail_parts = []
            if ev.get("summary"):
                detail_parts.append(str(ev["summary"]))
            if ev.get("error"):
                detail_parts.append(f"ERR: {ev['error']}")
            detail = " · ".join(detail_parts).replace("|", "/").replace("\n", " ")
            if len(detail) > 160:
                detail = detail[:159] + "…"
            lines.append(
                f"| `{ts}` | `{ev.get('tool')}` | `{ev.get('actor')}` | `{ev.get('surface')}` | "
                f"`{ev.get('status')}` | {ev.get('duration_ms', 0)} | {detail} |"
            )

    if flows:
        lines.extend(["", f"## 8. Ostatnie przebiegi `pbi flow` ({len(flows)})"])
        for fl in flows:
            lines.append(
                f"- `{fl.get('started_at_utc')}` **`{fl.get('flow')}`** -> `{fl.get('status')}` "
                f"({fl.get('steps_total')} kroków)"
            )
            for fs in fl.get("failed_steps") or []:
                lines.append(
                    f"  - Błąd kroku `{fs.get('id')}` ({fs.get('type')}): "
                    f"`{fs.get('detail')}`"
                )

    lines.append("")
    return "\n".join(lines)


def write_diagnostic_dump(
    project_root: Path,
    *,
    fmt: str = "markdown",
    output_path: Path | None = None,
    limit: int = 40,
    include_e2e_probe: bool = True,
    include_readiness: bool = True,
    registered_tools: list[str] | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[Path, dict[str, Any], str]:
    """Generate and persist a sanitized diagnostic dump to `logs/diagnostics/` (or custom path)."""
    dump = build_diagnostic_dump(
        project_root,
        limit=limit,
        include_e2e_probe=include_e2e_probe,
        include_readiness=include_readiness,
        registered_tools=registered_tools,
        on_progress=on_progress,
    )
    is_json = fmt.strip().lower() == "json"
    content = (
        json.dumps(dump, indent=2, ensure_ascii=False) + "\n"
        if is_json
        else format_diagnostic_dump_markdown(dump)
    )
    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    ext = ".json" if is_json else ".md"
    dest = (
        output_path.expanduser().resolve()
        if output_path is not None
        else (project_root.resolve() / "logs" / "diagnostics" / f"diag_{stamp}{ext}")
    )
    with atomic_write_path(dest) as tmp:
        tmp.write_text(content, encoding="utf-8")
    return dest, dump, content
