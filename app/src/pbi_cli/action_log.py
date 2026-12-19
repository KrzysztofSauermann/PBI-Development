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
        log_file.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(event, ensure_ascii=False) + "\n"
        with _WRITE_LOCK, log_file.open("a", encoding="utf-8") as fh:
            fh.write(line)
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
            "pbi.flow.list",
            "pbi.flow.init",
            "pbi.flow.run",
            "pbi.flow.watch",
            "pbi.pbip.init",
            "pbi.pbip.inspect",
            "pbi.pbip.validate",
            "pbi.pbip.set-param",
            "pbi.pbip.add-table",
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
) -> dict[str, Any]:
    """Aggregate tool-usage analytics, actor/surface breakdowns, failures, and unused tools."""
    events = read_action_events(project_root, since_days=since_days, newest_first=False)
    total = len(events)
    ok_count = sum(1 for e in events if e.get("status") == "ok")
    failed_count = sum(1 for e in events if e.get("status") == "failed")
    agent_count = sum(1 for e in events if e.get("actor") == "agent")

    by_tool_raw: dict[str, dict[str, Any]] = {}
    by_actor: Counter[str] = Counter()
    by_actor_detail: Counter[str] = Counter()
    by_surface: Counter[str] = Counter()
    by_category: Counter[str] = Counter()
    recent_errors: list[dict[str, Any]] = []

    for ev in events:
        t = str(ev.get("tool") or "unknown")
        st = str(ev.get("status") or "ok")
        dur = int(ev.get("duration_ms") or 0)
        ts = str(ev.get("timestamp_utc") or "")
        cat = str(ev.get("category") or tool_category(t))

        by_actor[str(ev.get("actor") or "unknown")] += 1
        by_actor_detail[str(ev.get("actor_detail") or ev.get("actor") or "unknown")] += 1
        by_surface[str(ev.get("surface") or "cli")] += 1
        by_category[cat] += 1

        bucket = by_tool_raw.setdefault(
            t,
            {
                "tool": t,
                "category": cat,
                "calls": 0,
                "ok": 0,
                "failed": 0,
                "agent_calls": 0,
                "durations": [],
                "last_used_utc": "",
            },
        )
        bucket["calls"] += 1
        if st == "ok":
            bucket["ok"] += 1
        elif st == "failed":
            bucket["failed"] += 1
            recent_errors.append(
                {
                    "timestamp_utc": ts,
                    "tool": t,
                    "actor": ev.get("actor_detail") or ev.get("actor"),
                    "surface": ev.get("surface"),
                    "error_type": ev.get("error_type"),
                    "error": ev.get("error"),
                }
            )
        if ev.get("actor") == "agent":
            bucket["agent_calls"] += 1
        bucket["durations"].append(dur)
        if ts > bucket["last_used_utc"]:
            bucket["last_used_utc"] = ts

    tool_rows: list[dict[str, Any]] = []
    for bucket in by_tool_raw.values():
        durs = sorted(bucket["durations"])
        avg_ms = round(sum(durs) / len(durs), 1) if durs else 0.0
        p95_idx = min(len(durs) - 1, int(len(durs) * 0.95)) if durs else 0
        p95_ms = durs[p95_idx] if durs else 0
        calls = bucket["calls"]
        tool_rows.append(
            {
                "tool": bucket["tool"],
                "category": bucket["category"],
                "calls": calls,
                "ok": bucket["ok"],
                "failed": bucket["failed"],
                "success_rate_pct": round((bucket["ok"] / calls) * 100, 1) if calls else 0.0,
                "agent_calls": bucket["agent_calls"],
                "avg_ms": avg_ms,
                "p95_ms": p95_ms,
                "last_used_utc": bucket["last_used_utc"],
            }
        )
    tool_rows.sort(key=lambda r: (-r["calls"], r["tool"]))

    catalog = known_tool_catalog(registered_tools)
    used_set = set(by_tool_raw.keys())
    unused_tools = [t for t in catalog if t not in used_set]

    return {
        "log_file": str(action_log_path(project_root)),
        "since_days": since_days,
        "total_calls": total,
        "ok_calls": ok_count,
        "failed_calls": failed_count,
        "success_rate_pct": round((ok_count / total) * 100, 1) if total else 0.0,
        "agent_calls": agent_count,
        "unique_tools_used": len(used_set),
        "total_catalog_tools": len(catalog),
        "unused_tools_count": len(unused_tools),
        "tools": tool_rows,
        "unused_tools": unused_tools,
        "by_actor": dict(by_actor.most_common()),
        "by_actor_detail": dict(by_actor_detail.most_common()),
        "by_surface": dict(by_surface.most_common()),
        "by_category": dict(by_category.most_common()),
        "recent_errors": list(reversed(recent_errors[-15:])),
    }


def clear_action_log(project_root: Path) -> bool:
    """Truncate/delete the local `logs/actions/actions.jsonl` file."""
    log_file = action_log_path(project_root)
    if log_file.is_file():
        log_file.unlink()
        return True
    return False
