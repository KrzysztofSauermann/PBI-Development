"""Actionable, human- and agent-friendly CLI diagnostic and summary helpers."""

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.markup import escape

_GLOB_CHARS = set("*?[")
_COMPACT_OUTPUT_OVERRIDE: ContextVar[bool | None] = ContextVar(
    "pbi_compact_output_override", default=None
)


def set_compact_output_override(compact: bool | None) -> None:
    """Set per-invocation compact JSON override (e.g. from `--compact`)."""
    _COMPACT_OUTPUT_OVERRIDE.set(compact)


def is_compact_output() -> bool:
    """Return True when CLI JSON should be minified (explicit flag, env, or AI agent actor)."""
    override = _COMPACT_OUTPUT_OVERRIDE.get()
    if override is not None:
        return override
    env_val = os.environ.get("PBI_COMPACT", "").strip().lower()
    if env_val in {"1", "true", "yes"}:
        return True
    if env_val in {"0", "false", "no"}:
        return False
    from pbi_cli.action_log import detect_actor

    actor, _ = detect_actor(surface="cli")
    return actor == "agent"


def dump_json(payload: Any, *, compact: bool | None = None) -> str:
    """Serialize JSON compactly for AI agents (~30% fewer tokens) or indented for humans."""
    use_compact = is_compact_output() if compact is None else compact
    if use_compact:
        return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    return json.dumps(payload, indent=2, ensure_ascii=False)


def format_missing_input_message(
    raw_pattern: str | Path,
    base_dir: Path,
    *,
    label: str = "pliku wejściowego",
) -> str:
    """Build an actionable missing-file message telling the user/agent exact drop location."""
    raw_str = str(raw_pattern)
    expanded = Path(raw_str).expanduser()
    full_path = expanded if expanded.is_absolute() else (base_dir / expanded)

    # Walk up past any glob segments to find the exact target drop directory.
    parts = full_path.parts
    static_parts: list[str] = []
    for part in parts:
        if any(ch in part for ch in _GLOB_CHARS):
            break
        static_parts.append(part)

    if any(ch in raw_str for ch in _GLOB_CHARS):
        drop_dir = Path(*static_parts).resolve() if static_parts else base_dir.resolve()
        filename_hint = full_path.name
        return (
            f"Nie znaleziono {label} dla wzorca '{filename_hint}'. "
            f"Wrzuć plik do lokalizacji: {drop_dir} (oczekiwana ścieżka: {full_path})."
        )

    resolved = full_path.resolve()
    return (
        f"Nie znaleziono {label}: '{resolved.name}'. "
        f"Wrzuć plik do lokalizacji: {resolved.parent} (oczekiwana ścieżka: {resolved})."
    )


def format_key_tuple(values: tuple[Any, ...]) -> str:
    """Format single or composite key values concisely for CLI/agent logs."""
    rendered = ["<brak>" if v is None or str(v).strip() == "" else str(v) for v in values]
    return rendered[0] if len(rendered) == 1 else f"({', '.join(rendered)})"


def print_generated_files(
    console: Console,
    files: Iterable[str | Path],
    *,
    manifests: Iterable[Path] = (),
) -> None:
    """Print a clear summary of all generated output file paths for humans and agents."""
    unique_files = list(dict.fromkeys(str(Path(f).resolve()) for f in files if f))
    if unique_files:
        console.print(
            "\n[bold green]Wygenerowano pliki — znajdziesz je w lokalizacji:[/bold green]"
        )
        for path_str in unique_files:
            console.print(f"  • {escape(path_str)}", soft_wrap=True)

    unique_manifests = list(dict.fromkeys(str(Path(m).resolve()) for m in manifests if m.is_file()))
    if unique_manifests:
        console.print("[dim]Manifest przebiegu (audyt JSON):[/dim]")
        for m_str in unique_manifests:
            console.print(f"  [dim]• {escape(m_str)}[/dim]", soft_wrap=True)
