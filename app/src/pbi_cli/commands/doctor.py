"""`pbi doctor` — environment and configuration diagnostics."""

from __future__ import annotations

import importlib.util
import sys

from rich.console import Console
from rich.markup import escape
from rich.table import Table

from pbi_cli import __version__
from pbi_cli.config import find_project_root, load_settings
from pbi_cli.io_utils import resolve_path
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


def doctor() -> None:
    """Inspect Python environment, workspace layout, optional extras, and plugins."""
    root = find_project_root()
    discover_plugins(root)
    settings, _ = load_settings(root)

    console.print(f"[bold]pbi-development[/bold] v{__version__}")
    console.print(f"Python:       {sys.version.split()[0]} ({sys.executable})")
    console.print(f"Project root: {root}")
    console.print(f".env file:    {'found' if (root / '.env').is_file() else 'missing (optional)'}")
    console.print(f"Environment:  {settings.pbi_env}")
    if settings.sharepoint_sync_dir:
        sync_path = resolve_path(settings.sharepoint_sync_dir, root)
        sync_state = "[green]exists[/green]" if sync_path.is_dir() else "[red]not found[/red]"
        console.print(f"SP sync dir:  {sync_path} ({sync_state})")
    else:
        console.print("SP sync dir:  [yellow]not set[/yellow] (set SHAREPOINT_SYNC_DIR in .env)")
    console.print(
        f"Registry:     {len(CONNECTORS)} connectors, {len(TRANSFORMS)} transforms, "
        f"{len(VALIDATORS)} validators, {len(WRITERS)} writers"
    )
    console.print(f"Plugins:      {len(LOADED_PLUGINS)} loaded")
    for plugin_id in sorted(LOADED_PLUGINS):
        console.print(f"  [green]•[/green] {plugin_id}")
    for err in PLUGIN_ERRORS:
        console.print(f"  [red]![/red] {err}")

    table = Table(title="Optional Extras (* recommended for this workspace)", show_lines=False)
    table.add_column("Extra", style="cyan")
    table.add_column("Package")
    table.add_column("Status")
    table.add_column("Install hint", style="dim")

    for extra, pkg, hint in _EXTRAS:
        installed = importlib.util.find_spec(pkg) is not None
        status = "[green]installed[/green]" if installed else "[yellow]not installed[/yellow]"
        table.add_row(extra, pkg, status, "" if installed else escape(hint))

    console.print()
    console.print(table)
