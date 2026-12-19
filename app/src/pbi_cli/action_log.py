"""Local MCP-style action & tool-call log (`logs/actions/actions.jsonl`) with strict redaction.

Every CLI command and local UI operation is recorded as a structured tool invocation
(`pbi.<command>[.<subcommand>]`) so developers can trace chronologically what humans,
AI agents (GitHub Copilot / Antigravity), or local flows executed, diagnose failures,
and compute tool adoption statistics (used vs unused tools).

Security guarantee: secrets, passwords, tokens, cookies, DPAPI payloads, raw `.env`
values, and auth account PII are NEVER written to the log. Auth operations record only
the sanitized operational fact (e.g. `pbi.auth.login` succeeded/failed).
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import uuid
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

_WRITE_LOCK = threading.Lock()
_CURRENT_ACTION: ContextVar[ActionContext | None] = ContextVar("pbi_current_action", default=None)
_CLI_ACTOR_OVERRIDE: ContextVar[str | None] = ContextVar("pbi_cli_actor_override", default=None)

ACTION_LOG_REL = Path("logs") / "actions" / "actions.jsonl"
TOOL_STATS_REL = Path("logs") / "actions" / "tool_stats.json"
DEFAULT_MAX_LOG_BYTES = 5 * 1024 * 1024  # 5 MB automatic rotation for raw events
_DORMANT_DAYS_THRESHOLD = 30

# Tools that touch security/auth state — arguments are replaced with safe minimal metadata only.
_SECURITY_MINIMAL_TOOLS = frozenset(
    {
        "pbi.auth.login",
        "pbi.auth.logout",
        "pbi.auth.status",
        "pbi.settings.update",
    }
)

# Case-insensitive key fragments that must ALWAYS be redacted.
_SENSITIVE_KEY_TOKENS = (
    "password",
    "passwd",
    "secret",
    "token",
    "cookie",
    "credential",
    "bearer",
    "apikey",
    "api_key",
    "csrf",
    "dpapi",
    "private_key",
    "client_id",
    "tenant_id",
    "login_hint",
    "authorization",
    "session",
    "jwt",
    "sas",
    "pem",
)

# Value-level scrubbing patterns (defense in depth).
_URL_WITH_CREDS_RE = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s@'\"`]+:[^\s@'\"`]+@[^\s'\"`]+")
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")
_QS_SECRET_RE = re.compile(
    r"(?i)([?&](?:sig|token|access_token|refresh_token|password|passwd|secret|client_secret|key|apikey|api_key)=)[^&\s'\"`]+"
)
_KV_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|client_secret|access_token|refresh_token|api_key|apikey)\s*[:=]\s*([^\s,;'\"]+)"
)

_MAX_STR_LEN = 300
_MAX_LIST_ITEMS = 25

# Category mapping by tool prefix for analytics grouping.
_TOOL_CATEGORIES: dict[str, str] = {
    "pbi.run": "etl",
    "pbi.transform": "etl",
    "pbi.join": "etl",
    "pbi.validate": "quality",
    "pbi.inspect": "inspection",
    "pbi.profile": "inspection",
    "pbi.diff": "inspection",
    "pbi.doctor": "workspace",
    "pbi.list": "workspace",
    "pbi.init": "scaffold",
    "pbi.schema": "workspace",
    "pbi.ui": "ui",
    "pbi.upload": "files",
    "pbi.files": "files",
    "pbi.db": "sqlite",
    "pbi.e2e": "e2e",
    "pbi.pbip": "pbip",
    "pbi.flow": "flow",
    "pbi.auth": "auth",
    "pbi.sharepoint": "sharepoint",
    "pbi.settings": "settings",
    "pbi.log": "diagnostics",
}


class ActionContext:
    """Mutable details attached by a running command/handler before the log event is flushed."""

    def __init__(self, tool: str) -> None:
        self.tool = tool
        self.summary: str = ""
        self.outputs: list[str] = []
        self.metrics: dict[str, Any] = {}


def set_cli_actor_override(actor: str | None) -> None:
    """Set per-invocation actor override (e.g. from `--actor copilot`)."""
    _CLI_ACTOR_OVERRIDE.set(actor.strip() if actor and actor.strip() else None)


def record_action_detail(
    *,
    summary: str | None = None,
    outputs: list[str] | None = None,
    metrics: dict[str, Any] | None = None,
) -> None:
    """Enrich the currently executing CLI/UI action log entry with safe structured details."""
    ctx = _CURRENT_ACTION.get()
    if ctx is None:
        return
    if summary:
        ctx.summary = summary
    if outputs:
        for out in outputs:
            if out and out not in ctx.outputs:
                ctx.outputs.append(str(out))
    if metrics:
        ctx.metrics.update(metrics)


def action_log_path(project_root: Path) -> Path:
    """Return path to the workspace JSONL action log."""
    override = os.environ.get("PBI_ACTION_LOG_PATH", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return project_root.resolve() / ACTION_LOG_REL


def tool_stats_path(project_root: Path) -> Path:
    """Return path to the permanent cumulative tool-usage stats file (`tool_stats.json`)."""
    override = os.environ.get("PBI_TOOL_STATS_PATH", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    log_override = os.environ.get("PBI_ACTION_LOG_PATH", "").strip()
    if log_override:
        p = Path(log_override).expanduser().resolve()
        return p.with_name(f"{p.stem}_stats.json")
    return project_root.resolve() / TOOL_STATS_REL


def _empty_stats_ledger(now_iso: str = "") -> dict[str, Any]:
    return {
        "schema_version": 1,
        "tracking_since_utc": now_iso,
        "updated_at_utc": now_iso,
        "total_calls": 0,
        "ok_calls": 0,
        "failed_calls": 0,
        "interrupted_calls": 0,
        "agent_calls": 0,
        "human_calls": 0,
        "automation_calls": 0,
        "by_actor": {},
        "by_actor_detail": {},
        "by_surface": {},
        "by_category": {},
        "by_month": {},
        "tools": {},
    }


def _apply_event_to_ledger(ledger: dict[str, Any], ev: dict[str, Any]) -> None:
    ts = str(ev.get("timestamp_utc") or "")
    month = ts[:7] if len(ts) >= 7 else "unknown"
    tool = str(ev.get("tool") or "unknown")
    cat = str(ev.get("category") or tool_category(tool))
    status = str(ev.get("status") or "ok")
    actor = str(ev.get("actor") or "unknown")
    actor_detail = str(ev.get("actor_detail") or actor)
    surface = str(ev.get("surface") or "cli")
    dur = max(0, int(ev.get("duration_ms") or 0))

    if not ledger.get("tracking_since_utc") or (ts and ts < str(ledger["tracking_since_utc"])):
        ledger["tracking_since_utc"] = ts
    if ts and ts >= str(ledger.get("updated_at_utc") or ""):
        ledger["updated_at_utc"] = ts

    ledger["total_calls"] = int(ledger.get("total_calls", 0)) + 1
    if status == "ok":
        ledger["ok_calls"] = int(ledger.get("ok_calls", 0)) + 1
    elif status == "interrupted":
        ledger["interrupted_calls"] = int(ledger.get("interrupted_calls", 0)) + 1
    else:
        ledger["failed_calls"] = int(ledger.get("failed_calls", 0)) + 1

    if actor == "agent":
        ledger["agent_calls"] = int(ledger.get("agent_calls", 0)) + 1
    elif actor == "automation":
        ledger["automation_calls"] = int(ledger.get("automation_calls", 0)) + 1
    else:
        ledger["human_calls"] = int(ledger.get("human_calls", 0)) + 1

    for bucket_key, key_val in (
        ("by_actor", actor),
        ("by_actor_detail", actor_detail),
        ("by_surface", surface),
        ("by_category", cat),
    ):
        d = ledger.setdefault(bucket_key, {})
        d[key_val] = int(d.get(key_val, 0)) + 1

    m_bucket = ledger.setdefault("by_month", {}).setdefault(
        month, {"calls": 0, "ok": 0, "failed": 0, "agent_calls": 0}
    )
    m_bucket["calls"] = int(m_bucket.get("calls", 0)) + 1
    if status == "ok":
        m_bucket["ok"] = int(m_bucket.get("ok", 0)) + 1
    elif status == "failed":
        m_bucket["failed"] = int(m_bucket.get("failed", 0)) + 1
    if actor == "agent":
        m_bucket["agent_calls"] = int(m_bucket.get("agent_calls", 0)) + 1

    t_entry = ledger.setdefault("tools", {}).setdefault(
        tool,
        {
            "tool": tool,
            "category": cat,
            "calls": 0,
            "ok": 0,
            "failed": 0,
            "agent_calls": 0,
            "human_calls": 0,
            "automation_calls": 0,
            "total_duration_ms": 0,
            "max_ms": 0,
            "first_used_utc": ts,
            "last_used_utc": ts,
            "by_surface": {},
            "by_month": {},
        },
    )
    t_entry["category"] = cat
    t_entry["calls"] = int(t_entry.get("calls", 0)) + 1
    if status == "ok":
        t_entry["ok"] = int(t_entry.get("ok", 0)) + 1
    elif status == "failed":
        t_entry["failed"] = int(t_entry.get("failed", 0)) + 1
    if actor == "agent":
        t_entry["agent_calls"] = int(t_entry.get("agent_calls", 0)) + 1
    elif actor == "automation":
        t_entry["automation_calls"] = int(t_entry.get("automation_calls", 0)) + 1
    else:
        t_entry["human_calls"] = int(t_entry.get("human_calls", 0)) + 1

    t_entry["total_duration_ms"] = int(t_entry.get("total_duration_ms", 0)) + dur
    t_entry["max_ms"] = max(int(t_entry.get("max_ms", 0)), dur)
    if ts:
        if not t_entry.get("first_used_utc") or ts < str(t_entry["first_used_utc"]):
            t_entry["first_used_utc"] = ts
        if ts >= str(t_entry.get("last_used_utc") or ""):
            t_entry["last_used_utc"] = ts

    surf_d = t_entry.setdefault("by_surface", {})
    surf_d[surface] = int(surf_d.get(surface, 0)) + 1
    t_month = t_entry.setdefault("by_month", {})
    t_month[month] = int(t_month.get(month, 0)) + 1


def _load_stats_ledger(stats_file: Path) -> dict[str, Any] | None:
    if not stats_file.is_file():
        return None
    try:
        data = json.loads(stats_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _save_stats_ledger(stats_file: Path, ledger: dict[str, Any]) -> None:
    stats_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = stats_file.with_name(f".{stats_file.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(json.dumps(ledger, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, stats_file)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _rotate_log_if_needed(log_file: Path) -> None:
    raw_limit = os.environ.get("PBI_ACTION_LOG_MAX_BYTES", "").strip()
    max_bytes = (
        int(raw_limit) if raw_limit.isdigit() and int(raw_limit) > 0 else DEFAULT_MAX_LOG_BYTES
    )
    try:
        if log_file.is_file() and log_file.stat().st_size >= max_bytes:
            prev = log_file.with_name(f"{log_file.stem}.prev{log_file.suffix}")
            os.replace(log_file, prev)
    except OSError:
        pass


def _days_since_iso(ts_raw: str) -> int | None:
    if not ts_raw:
        return None
    try:
        ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
        delta = datetime.now(UTC) - ts
        return max(0, int(delta.total_seconds() // 86400))
    except ValueError:
        return None


def tool_category(tool: str) -> str:
    """Classify a `pbi.*` tool name into a high-level analytics category."""
    if tool in _TOOL_CATEGORIES:
        return _TOOL_CATEGORIES[tool]
    parts = tool.split(".")
    if len(parts) >= 2:
        prefix = ".".join(parts[:2])
        if prefix in _TOOL_CATEGORIES:
            return _TOOL_CATEGORIES[prefix]
    return "extension"


def detect_actor(*, surface: str = "cli", explicit_actor: str | None = None) -> tuple[str, str]:
    """Detect `(actor, actor_detail)` using explicit flags, env vars, or local runtime hints."""
    chosen = (
        explicit_actor
        or _CLI_ACTOR_OVERRIDE.get()
        or os.environ.get("PBI_ACTOR")
        or ""
    ).strip()
    if chosen:
        low = chosen.lower()
        if any(
            k in low
            for k in ("copilot", "agent", "antigravity", "claude", "codex", "cursor", "ai", "bot")
        ):
            return "agent", chosen
        if low in {"flow", "pbi-flow", "scheduler", "task-scheduler", "ci"}:
            return "automation", chosen
        if low in {"ui", "local-ui"}:
            return "human", "local-ui"
        return "human" if low in {"human", "user", "dev"} else low, chosen

    if surface == "ui":
        return "human", "local-ui"
    if surface == "flow":
        return "automation", "pbi-flow"

    # Detect well-known local AI coding agent environments automatically
    env = os.environ
    agent_env_hints = (
        ("GITHUB_COPILOT", "github-copilot"),
        ("COPILOT_", "github-copilot"),
        ("ANTIGRAVITY", "antigravity"),
        ("CLAUDECODE", "claude-code"),
        ("CLAUDE_CODE", "claude-code"),
        ("CURSOR_AGENT", "cursor-agent"),
        ("CODEX_", "codex"),
        ("AIDER_", "aider"),
    )
    for key in env:
        upper = key.upper()
        for prefix, label in agent_env_hints:
            if upper.startswith(prefix):
                return "agent", label

    if env.get("TERM_PROGRAM") == "vscode":
        if not sys.stdin.isatty():
            return "agent", "vscode-non-tty"
        return "human", "vscode-terminal"

    if not sys.stdin.isatty() and not sys.stdout.isatty():
        return "agent", "non-interactive"

    return "human", "terminal"


def _mask_url_creds(raw: str) -> str:
    try:
        parts = urlsplit(raw)
        if parts.password is None:
            return raw
        user = parts.username or ""
        host = parts.hostname or ""
        port = f":{parts.port}" if parts.port else ""
        netloc = f"{user}:[REDACTED]@{host}{port}"
        return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    except ValueError:
        return "[REDACTED_URL]"


def scrub_text(text: str, *, max_len: int = _MAX_STR_LEN) -> str:
    """Remove any credentials, JWTs, bearer tokens, or secret query params from text."""
    if not text:
        return ""
    cleaned = _URL_WITH_CREDS_RE.sub(lambda m: _mask_url_creds(m.group(0)), text)
    cleaned = _JWT_RE.sub("[REDACTED_TOKEN]", cleaned)
    cleaned = _BEARER_RE.sub("Bearer [REDACTED]", cleaned)
    cleaned = _QS_SECRET_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _KV_SECRET_RE.sub(r"\1=[REDACTED]", cleaned)
    if len(cleaned) > max_len:
        return cleaned[: max_len - 1] + "…"
    return cleaned


def _is_sensitive_key(key: str) -> bool:
    low = key.lower().replace("-", "_")
    return any(tok in low for tok in _SENSITIVE_KEY_TOKENS)


def sanitize_value(value: Any, *, key_name: str = "", depth: int = 0) -> Any:
    """Recursively convert values into JSON-safe, secret-free telemetry structures."""
    if key_name and _is_sensitive_key(key_name):
        return "[REDACTED]"
    if depth > 4:
        return "[...]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, Path):
        return scrub_text(str(value))
    if isinstance(value, bytes):
        return f"<bytes:{len(value)}>"
    if isinstance(value, str):
        return scrub_text(value)
    if isinstance(value, (list, tuple, set)):
        items = list(value)
        sanitized = [sanitize_value(v, depth=depth + 1) for v in items[:_MAX_LIST_ITEMS]]
        if len(items) > _MAX_LIST_ITEMS:
            sanitized.append(f"... (+{len(items) - _MAX_LIST_ITEMS} more)")
        return sanitized
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for idx, (k, v) in enumerate(value.items()):
            if idx >= 40:
                out["_truncated"] = f"+{len(value) - 40} keys"
                break
            ks = str(k)
            out[ks] = sanitize_value(v, key_name=ks, depth=depth + 1)
        return out
    return scrub_text(str(value))


def sanitize_tool_args(tool: str, args: dict[str, Any] | None) -> dict[str, Any]:
    """Sanitize arguments with extra minimal-logging rules for auth and settings tools."""
    raw = args or {}
    if tool == "pbi.auth.login":
        method = str(raw.get("method") or "interactive")
        return {"method": method if method in {"interactive", "device_code"} else "custom"}
    if tool in {"pbi.auth.logout", "pbi.auth.status"}:
        return {}
    if tool == "pbi.settings.update":
        keys = raw.get("updated_keys")
        if isinstance(keys, list):
            return {"updated_keys": [str(k) for k in keys]}
        return {"updated_keys": sorted(str(k) for k in raw)}
    sanitized = sanitize_value(raw)
    return sanitized if isinstance(sanitized, dict) else {}


def _default_security_summary(tool: str, status: str) -> str:
    if tool == "pbi.auth.login":
        return "Microsoft 365 login completed" if status == "ok" else "Microsoft 365 login failed"
    if tool == "pbi.auth.logout":
        return "Microsoft 365 logout completed" if status == "ok" else "Microsoft 365 logout failed"
    if tool == "pbi.auth.status":
        return "Auth status checked"
    if tool == "pbi.settings.update":
        return "Workspace .env settings updated" if status == "ok" else "Settings update failed"
    return ""


def append_action_event(
    project_root: Path,
    *,
    tool: str,
    surface: str = "cli",
    status: str = "ok",
    exit_code: int = 0,
    duration_ms: int = 0,
    args: dict[str, Any] | None = None,
    summary: str = "",
    outputs: list[str] | None = None,
    metrics: dict[str, Any] | None = None,
    error_type: str | None = None,
    error: str | None = None,
    actor: str | None = None,
    actor_detail: str | None = None,
) -> dict[str, Any]:
    """Append one sanitized MCP-style action record to `logs/actions/actions.jsonl`."""
    now = datetime.now(UTC)
    resolved_actor, resolved_detail = (
        (actor, actor_detail or actor)
        if actor
        else detect_actor(surface=surface)
    )

    clean_args = sanitize_tool_args(tool, args)
    if tool in _SECURITY_MINIMAL_TOOLS:
        clean_summary = _default_security_summary(tool, status)
        clean_outputs: list[str] = []
        clean_metrics: dict[str, Any] = {}
        clean_error = (
            f"{error_type or 'AuthError'} (details omitted for security)"
            if status != "ok" and (error or error_type)
            else None
        )
    else:
        clean_summary = scrub_text(summary, max_len=360)
        clean_outputs = [scrub_text(str(o), max_len=260) for o in (outputs or [])[:20]]
        clean_metrics = sanitize_value(metrics or {}) if metrics else {}
        if not isinstance(clean_metrics, dict):
            clean_metrics = {}
        clean_error = scrub_text(error, max_len=400) if error else None

    event: dict[str, Any] = {
        "event_id": f"{now.strftime('%Y%m%dT%H%M%SZ')}_{uuid.uuid4().hex[:6]}",
        "timestamp_utc": now.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "tool": tool,
        "category": tool_category(tool),
        "surface": surface,
        "actor": resolved_actor,
        "actor_detail": scrub_text(resolved_detail, max_len=64),
        "status": status,
        "exit_code": int(exit_code),
        "duration_ms": max(0, int(duration_ms)),
        "args": clean_args,
        "summary": clean_summary,
        "outputs": clean_outputs,
        "metrics": clean_metrics,
        "error_type": error_type if status != "ok" else None,
        "error": clean_error,
    }

    try:
        log_file = action_log_path(project_root)
        stats_file = tool_stats_path(project_root)
        log_file.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(event, ensure_ascii=False) + "\n"
        with _WRITE_LOCK:
            _rotate_log_if_needed(log_file)
            with log_file.open("a", encoding="utf-8") as fh:
                fh.write(line)
            ledger = _load_stats_ledger(stats_file) or _empty_stats_ledger(event["timestamp_utc"])
            _apply_event_to_ledger(ledger, event)
            _save_stats_ledger(stats_file, ledger)
    except OSError:
        # Never fail user/agent operations due to telemetry disk write errors.
        pass

    return event


@contextmanager
def track_action(
    project_root: Path,
    *,
    tool: str,
    surface: str = "cli",
    args: dict[str, Any] | None = None,
    actor: str | None = None,
    actor_detail: str | None = None,
):
    """Context manager measuring duration, capturing errors, and writing an action log event."""
    t0 = time.perf_counter()
    ctx = ActionContext(tool)
    token = _CURRENT_ACTION.set(ctx)
    status = "ok"
    exit_code = 0
    error_type: str | None = None
    error_msg: str | None = None
    try:
        yield ctx
    except BaseException as exc:
        # Click/Typer exit(0) is a clean exit, not an error.
        code = getattr(exc, "exit_code", None)
        if code is None and isinstance(exc, SystemExit):
            code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
        if code == 0:
            status = "ok"
            exit_code = 0
        elif isinstance(exc, KeyboardInterrupt):
            status = "interrupted"
            exit_code = 130
            error_type = "KeyboardInterrupt"
            error_msg = "Interrupted by user"
        else:
            status = "failed"
            exit_code = int(code) if isinstance(code, int) and code != 0 else 1
            error_type = type(exc).__name__
            error_msg = str(exc) or error_type
        raise
    finally:
        _CURRENT_ACTION.reset(token)
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        append_action_event(
            project_root,
            tool=tool,
            surface=surface,
            status=status,
            exit_code=exit_code,
            duration_ms=elapsed_ms,
            args=args,
            summary=ctx.summary,
            outputs=ctx.outputs,
            metrics=ctx.metrics,
            error_type=error_type,
            error=error_msg,
            actor=actor,
            actor_detail=actor_detail,
        )


def read_action_events(
    project_root: Path,
    *,
    limit: int | None = None,
    tool: str | None = None,
    actor: str | None = None,
    surface: str | None = None,
    status: str | None = None,
    search: str | None = None,
    since_days: int | None = None,
    newest_first: bool = True,
) -> list[dict[str, Any]]:
    """Load and filter recorded action events from `logs/actions/actions.jsonl`."""
    log_file = action_log_path(project_root)
    if not log_file.is_file():
        return []

    cutoff: datetime | None = None
    if since_days is not None and since_days > 0:
        cutoff = datetime.now(UTC) - timedelta(days=since_days)

    q_tool = tool.strip().lower() if tool else ""
    q_actor = actor.strip().lower() if actor else ""
    q_surface = surface.strip().lower() if surface else ""
    q_status = status.strip().lower() if status else ""
    q_search = search.strip().lower() if search else ""

    events: list[dict[str, Any]] = []
    for raw_line in log_file.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(ev, dict):
            continue

        if cutoff is not None:
            ts_raw = str(ev.get("timestamp_utc") or "")
            try:
                ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
                if ts < cutoff:
                    continue
            except ValueError:
                pass

        if q_tool and q_tool not in str(ev.get("tool", "")).lower():
            continue
        if q_actor:
            a = str(ev.get("actor", "")).lower()
            ad = str(ev.get("actor_detail", "")).lower()
            if q_actor not in a and q_actor not in ad:
                continue
        if q_surface and str(ev.get("surface", "")).lower() != q_surface:
            continue
        if q_status and str(ev.get("status", "")).lower() != q_status:
            continue
        if q_search:
            hay = json.dumps(ev, ensure_ascii=False).lower()
            if q_search not in hay:
                continue

        events.append(ev)

    if newest_first:
        events.reverse()
    if limit is not None and limit > 0:
        return events[:limit]
    return events


def known_tool_catalog(cli_tool_names: list[str] | None = None) -> list[str]:
    """Return canonical catalog of all known `pbi.*` tools (CLI + UI-only actions)."""
    catalog = set(cli_tool_names or [])
    catalog.update(
        {
            "pbi.doctor",
            "pbi.list",
            "pbi.inspect",
            "pbi.init",
            "pbi.validate",
            "pbi.run",
            "pbi.transform",
            "pbi.join",
            "pbi.diff",
            "pbi.profile",
            "pbi.schema",
            "pbi.ui",
            "pbi.auth.login",
            "pbi.auth.status",
            "pbi.auth.logout",
            "pbi.db.import",
            "pbi.db.export",
            "pbi.db.query",
            "pbi.db.tables",
            "pbi.db.drop",
            "pbi.e2e.probe",
            "pbi.e2e.init",
            "pbi.e2e.launch",
            "pbi.e2e.dax",
            "pbi.e2e.ui",
            "pbi.e2e.checklist",
            "pbi.flow.list",
            "pbi.flow.init",
            "pbi.flow.run",
            "pbi.flow.watch",
            "pbi.pbip.init",
            "pbi.pbip.inspect",
            "pbi.pbip.validate",
            "pbi.pbip.set-param",
            "pbi.pbip.add-table",
            "pbi.pbip.diff",
            "pbi.pbip.agent_edit",
            "pbi.pbip.agent_turn_audit",
            "pbi.sharepoint.list",
            "pbi.sharepoint.download",
            "pbi.sharepoint.sites",
            "pbi.sharepoint.shared",
            "pbi.sharepoint.copy",
            "pbi.upload",
            "pbi.files.delete",
            "pbi.settings.update",
        }
    )
    return sorted(catalog)


def compute_action_stats(
    project_root: Path,
    *,
    since_days: int | None = None,
    registered_tools: list[str] | None = None,
    dormant_days: int = _DORMANT_DAYS_THRESHOLD,
) -> dict[str, Any]:
    """Aggregate tool-usage analytics, monthly trends, failures, dormant & unused tools.

    When `since_days` is None (default), lifetime totals come from the permanent
    `logs/actions/tool_stats.json` ledger (surviving log clears and rotation).
    When `since_days` is set, windowed stats are computed from `actions.jsonl`.
    """
    catalog = known_tool_catalog(registered_tools)
    stats_file = tool_stats_path(project_root)
    recent_events = read_action_events(
        project_root, since_days=since_days, newest_first=False
    )

    recent_errors = [
        {
            "timestamp_utc": str(ev.get("timestamp_utc") or ""),
            "tool": str(ev.get("tool") or "unknown"),
            "actor": ev.get("actor_detail") or ev.get("actor"),
            "surface": ev.get("surface"),
            "error_type": ev.get("error_type"),
            "error": ev.get("error"),
        }
        for ev in recent_events
        if ev.get("status") == "failed"
    ]

    use_permanent = since_days is None
    ledger: dict[str, Any] | None = _load_stats_ledger(stats_file) if use_permanent else None

    # Auto-backfill ledger from actions.jsonl if ledger does not exist yet
    if use_permanent and ledger is None and recent_events:
        ledger = _empty_stats_ledger()
        for ev in recent_events:
            _apply_event_to_ledger(ledger, ev)
        try:
            with _WRITE_LOCK:
                _save_stats_ledger(stats_file, ledger)
        except OSError:
            pass

    if use_permanent and ledger is not None:
        total = int(ledger.get("total_calls", 0))
        ok_count = int(ledger.get("ok_calls", 0))
        failed_count = int(ledger.get("failed_calls", 0))
        agent_count = int(ledger.get("agent_calls", 0))

        tool_rows: list[dict[str, Any]] = []
        used_set: set[str] = set()
        dormant_tools: list[dict[str, Any]] = []

        for t_name, entry in (ledger.get("tools") or {}).items():
            used_set.add(t_name)
            calls = int(entry.get("calls", 0))
            ok_c = int(entry.get("ok", 0))
            fail_c = int(entry.get("failed", 0))
            tot_ms = int(entry.get("total_duration_ms", 0))
            avg_ms = round(tot_ms / calls, 1) if calls else 0.0
            last_ts = str(entry.get("last_used_utc") or "")
            days_ago = _days_since_iso(last_ts)
            row = {
                "tool": t_name,
                "category": str(entry.get("category") or tool_category(t_name)),
                "calls": calls,
                "ok": ok_c,
                "failed": fail_c,
                "success_rate_pct": round((ok_c / calls) * 100, 1) if calls else 0.0,
                "agent_calls": int(entry.get("agent_calls", 0)),
                "human_calls": int(entry.get("human_calls", 0)),
                "automation_calls": int(entry.get("automation_calls", 0)),
                "avg_ms": avg_ms,
                "max_ms": int(entry.get("max_ms", 0)),
                "first_used_utc": str(entry.get("first_used_utc") or ""),
                "last_used_utc": last_ts,
                "days_since_last_used": days_ago,
                "by_surface": dict(entry.get("by_surface") or {}),
            }
            tool_rows.append(row)
            if days_ago is not None and days_ago >= dormant_days:
                dormant_tools.append(
                    {
                        "tool": t_name,
                        "calls": calls,
                        "last_used_utc": last_ts,
                        "days_since_last_used": days_ago,
                    }
                )

        tool_rows.sort(key=lambda r: (-r["calls"], r["tool"]))
        dormant_tools.sort(key=lambda r: (-int(r["days_since_last_used"]), r["tool"]))
        unused_tools = [t for t in catalog if t not in used_set]

        by_actor = dict(
            sorted((ledger.get("by_actor") or {}).items(), key=lambda kv: (-kv[1], kv[0]))
        )
        by_actor_detail = dict(
            sorted((ledger.get("by_actor_detail") or {}).items(), key=lambda kv: (-kv[1], kv[0]))
        )
        by_surface = dict(
            sorted((ledger.get("by_surface") or {}).items(), key=lambda kv: (-kv[1], kv[0]))
        )
        by_category = dict(
            sorted((ledger.get("by_category") or {}).items(), key=lambda kv: (-kv[1], kv[0]))
        )
        by_month = dict(sorted((ledger.get("by_month") or {}).items()))

        return {
            "source": "permanent_ledger",
            "stats_file": str(stats_file),
            "log_file": str(action_log_path(project_root)),
            "tracking_since_utc": str(ledger.get("tracking_since_utc") or ""),
            "updated_at_utc": str(ledger.get("updated_at_utc") or ""),
            "since_days": None,
            "total_calls": total,
            "ok_calls": ok_count,
            "failed_calls": failed_count,
            "success_rate_pct": round((ok_count / total) * 100, 1) if total else 0.0,
            "agent_calls": agent_count,
            "unique_tools_used": len(used_set),
            "total_catalog_tools": len(catalog),
            "unused_tools_count": len(unused_tools),
            "dormant_tools_count": len(dormant_tools),
            "tools": tool_rows,
            "unused_tools": unused_tools,
            "dormant_tools": dormant_tools,
            "by_actor": by_actor,
            "by_actor_detail": by_actor_detail,
            "by_surface": by_surface,
            "by_category": by_category,
            "by_month": by_month,
            "recent_errors": list(reversed(recent_errors[-15:])),
        }

    # Windowed mode (`since_days` set) or completely empty workspace
    temp_ledger = _empty_stats_ledger()
    for ev in recent_events:
        _apply_event_to_ledger(temp_ledger, ev)

    total = int(temp_ledger["total_calls"])
    ok_count = int(temp_ledger["ok_calls"])
    failed_count = int(temp_ledger["failed_calls"])
    agent_count = int(temp_ledger["agent_calls"])
    tool_rows = []
    used_set = set()
    for t_name, entry in temp_ledger["tools"].items():
        used_set.add(t_name)
        calls = int(entry["calls"])
        ok_c = int(entry["ok"])
        last_ts = str(entry.get("last_used_utc") or "")
        tool_rows.append(
            {
                "tool": t_name,
                "category": str(entry.get("category") or tool_category(t_name)),
                "calls": calls,
                "ok": ok_c,
                "failed": int(entry["failed"]),
                "success_rate_pct": round((ok_c / calls) * 100, 1) if calls else 0.0,
                "agent_calls": int(entry["agent_calls"]),
                "human_calls": int(entry["human_calls"]),
                "automation_calls": int(entry["automation_calls"]),
                "avg_ms": round(int(entry["total_duration_ms"]) / calls, 1) if calls else 0.0,
                "max_ms": int(entry["max_ms"]),
                "first_used_utc": str(entry.get("first_used_utc") or ""),
                "last_used_utc": last_ts,
                "days_since_last_used": _days_since_iso(last_ts),
                "by_surface": dict(entry.get("by_surface") or {}),
            }
        )
    tool_rows.sort(key=lambda r: (-r["calls"], r["tool"]))
    unused_tools = [t for t in catalog if t not in used_set]

    return {
        "source": "windowed_log" if since_days is not None else "permanent_ledger",
        "stats_file": str(stats_file),
        "log_file": str(action_log_path(project_root)),
        "tracking_since_utc": str(temp_ledger.get("tracking_since_utc") or ""),
        "updated_at_utc": str(temp_ledger.get("updated_at_utc") or ""),
        "since_days": since_days,
        "total_calls": total,
        "ok_calls": ok_count,
        "failed_calls": failed_count,
        "success_rate_pct": round((ok_count / total) * 100, 1) if total else 0.0,
        "agent_calls": agent_count,
        "unique_tools_used": len(used_set),
        "total_catalog_tools": len(catalog),
        "unused_tools_count": len(unused_tools),
        "dormant_tools_count": 0,
        "tools": tool_rows,
        "unused_tools": unused_tools,
        "dormant_tools": [],
        "by_actor": dict(Counter(temp_ledger["by_actor"]).most_common()),
        "by_actor_detail": dict(Counter(temp_ledger["by_actor_detail"]).most_common()),
        "by_surface": dict(Counter(temp_ledger["by_surface"]).most_common()),
        "by_category": dict(Counter(temp_ledger["by_category"]).most_common()),
        "by_month": dict(sorted(temp_ledger["by_month"].items())),
        "recent_errors": list(reversed(recent_errors[-15:])),
    }


def clear_action_log(project_root: Path, *, reset_stats: bool = False) -> bool:
    """Clear `actions.jsonl` (keeping permanent `tool_stats.json` unless `reset_stats=True`)."""
    removed = False
    log_file = action_log_path(project_root)
    if log_file.is_file():
        log_file.unlink()
        removed = True
    prev_file = log_file.with_name(f"{log_file.stem}.prev{log_file.suffix}")
    if prev_file.is_file():
        prev_file.unlink()
        removed = True
    if reset_stats:
        stats_file = tool_stats_path(project_root)
        if stats_file.is_file():
            stats_file.unlink()
            removed = True
    return removed
