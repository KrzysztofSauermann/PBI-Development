"""`pbi doctor` — user-friendly, non-blocking environment & Windows readiness check."""

from __future__ import annotations

import importlib.util
import json
import sys
from typing import Annotated

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from pbi_cli import __version__
from pbi_cli.action_log import record_action_detail
from pbi_cli.config import find_project_root, load_settings
from pbi_cli.readiness import run_readiness_checks
from pbi_cli.registry import (
    CONNECTORS,
    LOADED_PLUGINS,
    PLUGIN_ERRORS,
    TRANSFORMS,
    VALIDATORS,
    WRITERS,
    discover_plugins,
)

console = Console()

_EXTRAS: list[tuple[str, str, str]] = [
    ("postgres *", "psycopg", 'pip install -e ".[postgres]"'),
    ("postgres / db *", "sqlalchemy", 'pip install -e ".[postgres]"'),
    ("sharepoint / pbi", "msal", 'pip install -e ".[sharepoint]"'),
    ("sharepoint / pbi", "httpx", 'pip install -e ".[sharepoint]"'),
    ("mssql", "pyodbc", 'pip install -e ".[mssql]"'),
    ("duckdb", "duckdb", 'pip install -e ".[duckdb]"'),
    ("fastexcel", "fastexcel", 'pip install -e ".[fastexcel]"'),
    ("pandas", "pandas", 'pip install -e ".[pandas]"'),
    ("e2e-playwright (opt.)", "playwright", 'pip install -e ".[e2e-playwright]"'),
    ("e2e-win (opt., Win)", "pywinauto", 'pip install -e ".[e2e-win]"'),
    ("e2e-visual (opt.)", "PIL", 'pip install -e ".[e2e-visual]"'),
    ("dev", "pytest", 'pip install -e ".[dev]"'),
    ("dev", "ruff", 'pip install -e ".[dev]"'),
]


def _status_tag(status: str) -> str:
    if status == "ok":
        return "[green]OK  [/green]"
    if status == "warn":
        return "[yellow]WARN[/yellow]"
    return "[cyan]INFO[/cyan]"


def doctor(
    json_output: Annotated[
        bool, typer.Option("--json", help="Emit machine-readable JSON readiness report.")
    ] = False,
) -> None:
    """Inspect Python, VS Code extensions, Git hooks, Windows readiness, and optional extras."""
    root = find_project_root()
    discover_plugins(root)
    settings, _ = load_settings(root)

    if not json_output:
        console.print(f"[bold]pbi-development[/bold] v{__version__} — diagnostyka środowiska")
        console.print(f"Python:       {sys.version.split()[0]} ({sys.executable})")
        console.print(f"Project root: {root}")
        console.print(f"Environment:  {settings.pbi_env}")
        console.print(
            f"Registry:     {len(CONNECTORS)} connectors, {len(TRANSFORMS)} transforms, "
            f"{len(VALIDATORS)} validators, {len(WRITERS)} writers"
        )
        console.print(f"Plugins:      {len(LOADED_PLUGINS)} loaded")
        for plugin_id in sorted(LOADED_PLUGINS):
            console.print(f"  [green]•[/green] {plugin_id}")
        for err in PLUGIN_ERRORS:
            console.print(f"  [red]![/red] {err}")
        console.print(
            "\n[bold]Sprawdzanie wymagań środowiska (tryb nieblokujący — ostrzeżenia nie "
            "zatrzymują pracy):[/bold]"
        )

    def _on_step_done(item: dict[str, object]) -> None:
        if json_output:
            return
        step = item["step"]
        total = item["total"]
        status = str(item["status"])
        title = escape(str(item["title"]))
        summary = escape(str(item["summary"]))
        console.print(
            f"  [{step:>2}/{total}] {_status_tag(status)} [bold]{title}[/bold] — {summary}",
            soft_wrap=True,
        )
        action = str(item.get("action") or "")
        if status == "warn" and action:
            console.print(
                f"          [yellow]↳ Co zrobić:[/yellow] {escape(action)}", soft_wrap=True
            )

    readiness = run_readiness_checks(root, on_step_done=_on_step_done)

    extras_rows = []
    for extra, pkg, hint in _EXTRAS:
        installed = importlib.util.find_spec(pkg) is not None
        extras_rows.append(
            {"extra": extra, "package": pkg, "installed": installed, "install_hint": hint}
        )

    record_action_detail(
        summary=(
            f"Readiness check: {readiness['ok_count']} OK, "
            f"{readiness['warn_count']} WARN, {readiness['info_count']} INFO"
        ),
        metrics={
            "ok_count": readiness["ok_count"],
            "warn_count": readiness["warn_count"],
            "info_count": readiness["info_count"],
            "warning_ids": [w["id"] for w in readiness["warnings"]],
        },
    )

    if json_output:
        typer.echo(
            json.dumps(
                {
                    "version": __version__,
                    "python": sys.version.split()[0],
                    "project_root": str(root),
                    "environment": settings.pbi_env,
                    "plugins_loaded": sorted(LOADED_PLUGINS),
                    "plugin_errors": list(PLUGIN_ERRORS),
                    "readiness": readiness,
                    "optional_extras": extras_rows,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return

    console.print()
    if readiness["warn_count"] == 0:
        console.print(
            f"[bold green]Podsumowanie:[/bold green] wszystkie wymagania spełnione "
            f"({readiness['ok_count']} OK, {readiness['info_count']} INFO)."
        )
    else:
        console.print(
            f"[bold yellow]Podsumowanie (nieblokujące):[/bold yellow] "
            f"{readiness['ok_count']} OK · [yellow]{readiness['warn_count']} ostrzeżeń[/yellow] · "
            f"{readiness['info_count']} INFO."
        )
        console.print(
            "[dim]Możesz normalnie pracować dalej — powyższe ostrzeżenia pokazują zalecane kroki, "
            "które warto wykonać dla pełnej wygody (np. rozszerzenia VS Code, hook Git).[/dim]",
            soft_wrap=True,
        )

    table = Table(title="Opcjonalne pakiety Python (* zalecane dla tego repo)", show_lines=False)
    table.add_column("Extra", style="cyan")
    table.add_column("Package")
    table.add_column("Status")
    table.add_column("Install hint", style="dim")

    for row in extras_rows:
        status = (
            "[green]installed[/green]" if row["installed"] else "[yellow]not installed[/yellow]"
        )
        table.add_row(
            row["extra"],
            row["package"],
            status,
            "" if row["installed"] else escape(row["install_hint"]),
        )

    console.print()
    console.print(table)
