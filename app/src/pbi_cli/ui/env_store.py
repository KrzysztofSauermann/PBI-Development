"""Safe, comment-preserving `.env` reader/writer with secret masking for the local UI."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from dotenv import dotenv_values

from pbi_cli.io_utils import atomic_write_path

EDITABLE_ENV_KEYS: tuple[str, ...] = (
    "PBI_ENV",
    "PBI_DEFAULT_OUTPUT_DIR",
    "PBI_RAW_DIR",
    "PBI_SQLITE_PATH",
    "PBI_LOG_LEVEL",
    "SHAREPOINT_SYNC_DIR",
    "SHAREPOINT_TENANT_ID",
    "SHAREPOINT_CLIENT_ID",
    "SHAREPOINT_SITE_URL",
    "SHAREPOINT_DRIVE_NAME",
    "SHAREPOINT_TOKEN_CACHE",
    "DB_POSTGRES_URL",
    "DB_MAIN_URL",
)

SECRET_ENV_KEYS: frozenset[str] = frozenset(
    {
        "SHAREPOINT_CLIENT_SECRET",
        "PBI_CLIENT_SECRET",
    }
)

_KEY_LINE_RE = re.compile(r"^(\s*#?\s*)([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")
_MASK_SENTINEL = "••••••••"


def mask_connection_url(raw: str) -> str:
    """Mask password inside a SQLAlchemy/Postgres URL while keeping host/user/db visible."""
    if not raw or "://" not in raw:
        return raw
    try:
        parts = urlsplit(raw)
        if parts.password is None:
            return raw
        user = parts.username or ""
        host = parts.hostname or ""
        port = f":{parts.port}" if parts.port else ""
        netloc = f"{user}:{_MASK_SENTINEL}@{host}{port}"
        return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    except ValueError:
        return _MASK_SENTINEL


def _needs_quoting(value: str) -> bool:
    if not value:
        return False
    return any(ch in value for ch in (' ', '#', '"', "'", "\n", "\r", "\t"))


def _format_env_value(value: str) -> str:
    clean = value.replace("\r", "").replace("\n", "")
    if _needs_quoting(clean):
        escaped = clean.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return clean


def read_env_config(project_root: Path) -> dict[str, Any]:
    """Return workspace `.env` fields with masked secrets and live path diagnostics."""
    env_file = project_root / ".env"
    example_file = project_root / ".env.example"

    raw_values: dict[str, str] = {}
    if example_file.is_file():
        for k, v in dotenv_values(example_file).items():
            if v is not None:
                raw_values[k] = v
    if env_file.is_file():
        for k, v in dotenv_values(env_file).items():
            if v is not None:
                raw_values[k] = v

    fields: dict[str, Any] = {}
    for key in EDITABLE_ENV_KEYS:
        val = raw_values.get(key, "")
        if key == "DB_POSTGRES_URL":
            fields[key] = mask_connection_url(val)
        else:
            fields[key] = val

    sync_dir_raw = raw_values.get("SHAREPOINT_SYNC_DIR", "").strip()
    sync_path = Path(sync_dir_raw).expanduser() if sync_dir_raw else None
    sync_exists = bool(sync_path and sync_path.is_dir())
    sync_sample_count = 0
    if sync_exists and sync_path is not None:
        try:
            sync_sample_count = sum(1 for _ in sync_path.iterdir())
        except OSError:
            sync_sample_count = 0

    return {
        "env_file_exists": env_file.is_file(),
        "env_file_path": str(env_file),
        "values": fields,
        "has_postgres_password": (
            "://" in raw_values.get("DB_POSTGRES_URL", "")
            and urlsplit(raw_values.get("DB_POSTGRES_URL", "")).password is not None
        ),
        "sharepoint_sync_status": {
            "configured": bool(sync_dir_raw),
            "exists": sync_exists,
            "path": str(sync_path) if sync_path else "",
            "entries_count": sync_sample_count,
        },
    }


def save_env_config(project_root: Path, updates: dict[str, Any]) -> dict[str, Any]:
    """Safely update allowlisted keys in `.env`, preserving comments and untouched passwords."""
    env_file = project_root / ".env"
    example_file = project_root / ".env.example"

    allowed = set(EDITABLE_ENV_KEYS)
    clean_updates: dict[str, str] = {}
    for key, val in updates.items():
        if key not in allowed:
            continue
        str_val = "" if val is None else str(val).strip()
        # If user left masked DB_POSTGRES_URL unchanged, preserve the existing value in `.env`
        if key == "DB_POSTGRES_URL" and _MASK_SENTINEL in str_val:
            continue
        # Normalize Windows backslashes in SHAREPOINT_SYNC_DIR to forward slashes for YAML/dotenv
        if key == "SHAREPOINT_SYNC_DIR" and str_val:
            str_val = str_val.replace("\\", "/").rstrip("/")
        clean_updates[key] = str_val

    if env_file.is_file():
        lines = env_file.read_text(encoding="utf-8").splitlines()
    elif example_file.is_file():
        lines = example_file.read_text(encoding="utf-8").splitlines()
    else:
        lines = ["# Lokalna konfiguracja pbi-development (nigdy nie commituj tego pliku)."]

    remaining = dict(clean_updates)
    out_lines: list[str] = []

    for line in lines:
        match = _KEY_LINE_RE.match(line)
        if match:
            prefix, key, _ = match.groups()
            is_commented = "#" in prefix
            if key in remaining and not is_commented:
                out_lines.append(f"{key}={_format_env_value(remaining.pop(key))}")
                continue
        out_lines.append(line)

    if remaining:
        out_lines.append("")
        for key, value in remaining.items():
            out_lines.append(f"{key}={_format_env_value(value)}")

    content = "\n".join(out_lines).rstrip("\n") + "\n"
    with atomic_write_path(env_file) as tmp:
        tmp.write_text(content, encoding="utf-8")

    return read_env_config(project_root)
