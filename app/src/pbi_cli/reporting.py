"""Actionable, human- and agent-friendly CLI diagnostic and summary helpers."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.markup import escape

_GLOB_CHARS = set("*?[")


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
