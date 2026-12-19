"""`pbi flow` — local CI/CD workflow orchestration and folder watch automation."""

from __future__ import annotations

import fnmatch
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Annotated

import typer
import yaml
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from pbi_cli.config import (
    find_project_root,
    parse_param_overrides,
    resolve_app_subdir,
    resolve_recipe_path,
)
from pbi_cli.context import PbiCliError
from pbi_cli.flows import discover_flow_paths, resolve_flow_path, run_flow
from pbi_cli.io_utils import resolve_path

console = Console()
flow_app = typer.Typer(
    help="Run local CI/CD workflows (`flows/*.yaml`) and watch folders for new files.",
    no_args_is_help=True,
)

_FLOW_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-_]{0,63}$")

_FLOW_TEMPLATE = """name: {name}
description: Local automation workflow executed via `pbi flow run {name}`.

params:
  env: dev

steps:
  - id: validate
    name: Validate all pipelines and recipes
    type: validate

  # - id: download_sp
  #   name: Fetch latest Excel files from SharePoint (local_sync or interactive DPAPI)
  #   type: sharepoint_download
  #   path: 00_inbox/sales
  #   pattern: "*.xlsx"
  #   auth: local_sync

  # - id: run_report
  #   name: Build curated report outputs
  #   type: pipeline
  #   target: sales-demo

  # - id: export_sqlite
  #   name: Export local SQLite warehouse to multi-sheet Excel for Power BI
  #   type: db_export
  #   all: true
  #   single_workbook: data/03_curated/sqlite/pbi_model.xlsx

  - id: summary_on_failure
    name: Print hint when a step fails
    type: shell
    when: on_failure
    command: ["python", "-c", "print('Flow failed — check logs/flows/ for details.')"]
"""


@flow_app.command("list")
def flow_list() -> None:
    """List discovered local automation workflows under `flows/`."""
    root = find_project_root()
    paths = discover_flow_paths(root)
    if not paths:
        console.print("[yellow]No flows found under flows/.[/yellow]")
        return

    table = Table(title="Local Flows")
    table.add_column("Name", style="cyan")
    table.add_column("Steps", justify="right")
    table.add_column("Path", style="dim")
    table.add_column("Description")

    for path in paths:
        rel = path.relative_to(root)
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            name = str(raw.get("name", path.stem))
            desc = str(raw.get("description", ""))
            steps_n = str(len(raw.get("steps") or []))
        except yaml.YAMLError:
            name = f"[red]{path.stem} (invalid YAML)[/red]"
            desc = ""
            steps_n = "?"
        table.add_row(name, steps_n, str(rel), desc)
    console.print(table)


@flow_app.command("init")
def flow_init(
    name: Annotated[str, typer.Argument(help="Flow slug, e.g. `monthly-close` or `daily-bi`.")],
    force: Annotated[bool, typer.Option(help="Overwrite if flow file already exists.")] = False,
) -> None:
    """Create a starter local automation flow in `flows/<name>.yaml`."""
    if not _FLOW_NAME_RE.fullmatch(name):
        console.print("[red]Invalid flow name.[/red] Use lowercase letters, digits, '-' or '_'.")
        raise typer.Exit(code=1)

    root = find_project_root()
    flows_dir = resolve_app_subdir(root, "flows")
    flows_dir.mkdir(parents=True, exist_ok=True)
    target = flows_dir / f"{name}.yaml"
    if target.exists() and not force:
        console.print(f"[red]Flow already exists:[/red] {target} (pass --force to overwrite).")
        raise typer.Exit(code=1)

    target.write_text(_FLOW_TEMPLATE.format(name=name), encoding="utf-8")
    console.print(f"[green]Created flow:[/green] {target}")
    console.print(f"Run with: [cyan]pbi flow run {name}[/cyan]")


@flow_app.command("run")
def flow_run(
    target: Annotated[str, typer.Argument(help="Flow name in `flows/` or path to YAML.")],
    param: Annotated[
        list[str] | None, typer.Option("--param", "-p", help="Override flow param as key=value.")
    ] = None,
    only: Annotated[
        str | None, typer.Option("--only", help="Comma-separated step IDs to run exclusively.")
    ] = None,
    from_step: Annotated[
        str | None, typer.Option("--from-step", help="Resume flow starting at this step ID.")
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Show execution plan without running steps.")
    ] = False,
) -> None:
    """Execute a local CI/CD workflow defined in `flows/<name>.yaml`."""
    root = find_project_root()
    try:
        flow_path = resolve_flow_path(target, root)
        overrides = parse_param_overrides(param or [])
        only_list = [s.strip() for s in only.split(",") if s.strip()] if only else None
        result = run_flow(
            flow_path,
            root,
            param_overrides=overrides,
            only=only_list,
            from_step=from_step,
            dry_run=dry_run,
        )
    except PbiCliError as exc:
        console.print(f"[red]Flow error:[/red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc

    style = "green" if result.status == "ok" else ("cyan" if result.status == "dry_run" else "red")
    tbl = Table(
        title=f"[{style}]flow: {result.flow}[/{style}] — {result.status} (run_id: {result.run_id})"
    )
    tbl.add_column("Step ID", style="cyan")
    tbl.add_column("Type", style="dim")
    tbl.add_column("Status")
    tbl.add_column("Time", justify="right")
    tbl.add_column("Detail", overflow="fold")

    for step in result.steps:
        badge = {
            "ok": "[green]ok[/green]",
            "failed": "[red]failed[/red]",
            "skipped": "[yellow]skipped[/yellow]",
            "dry_run": "[cyan]dry_run[/cyan]",
        }[step.status]
        short_detail = step.detail.splitlines()[-1] if step.detail else ""
        tbl.add_row(step.id, step.type, badge, f"{step.duration_ms} ms", escape(short_detail))

    console.print(tbl)
    if result.log_path:
        p = Path(result.log_path)
        try:
            display_log = str(p.relative_to(root))
        except ValueError:
            display_log = result.log_path
        console.print(f"Run log: [dim]{display_log}[/dim]")

    if result.status == "failed":
        for step in result.steps:
            if step.status == "failed" and step.detail:
                console.print(f"\n[red]Step '{step.id}' output:[/red]\n{escape(step.detail)}")
        raise typer.Exit(code=1)


def _scan_watch_dir(folder: Path, pattern: str) -> dict[Path, tuple[int, int]]:
    snapshot: dict[Path, tuple[int, int]] = {}
    if not folder.is_dir():
        return snapshot
    for p in sorted(folder.iterdir()):
        if not p.is_file() or p.name.startswith("~$") or p.name.startswith("."):
            continue
        if fnmatch.fnmatch(p.name, pattern):
            stat = p.stat()
            snapshot[p] = (stat.st_mtime_ns, stat.st_size)
    return snapshot


@flow_app.command("watch")
def flow_watch(
    folder: Annotated[Path, typer.Argument(help="Folder to monitor (e.g. OneDrive inbox folder).")],
    recipe: Annotated[
        str | None, typer.Option("--recipe", "-r", help="Recipe to run via `pbi transform`.")
    ] = None,
    flow: Annotated[
        str | None,
        typer.Option("--flow", "-f", help="Flow to run (receives `--param input_file=<file>`)."),
    ] = None,
    pattern: Annotated[str, typer.Option("--pattern", help="Filename glob to watch.")] = "*.xlsx",
    interval: Annotated[
        float, typer.Option("--interval", help="Polling interval in seconds.")
    ] = 5.0,
    process_existing: Annotated[
        bool,
        typer.Option("--process-existing", help="Also process matching files already present."),
    ] = False,
    once: Annotated[
        bool,
        typer.Option("--once", help="Run a single scan pass and exit (useful for Task Scheduler)."),
    ] = False,
) -> None:
    """Watch a folder for new/updated Excel or CSV files and trigger a recipe or flow locally."""
    if bool(recipe) == bool(flow):
        console.print("[red]Specify exactly one of --recipe or --flow.[/red]")
        raise typer.Exit(code=1)

    root = find_project_root()
    watch_dir = resolve_path(folder, Path.cwd())
    if not watch_dir.is_dir():
        console.print(f"[red]Watch folder not found:[/red] {watch_dir}")
        raise typer.Exit(code=1)

    try:
        if recipe:
            resolve_recipe_path(recipe, root)
        if flow:
            resolve_flow_path(flow, root)
    except PbiCliError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(code=1) from exc

    seen = {} if process_existing else _scan_watch_dir(watch_dir, pattern)
    console.print(
        f"[cyan]Watching[/cyan] {watch_dir} (pattern={pattern}, interval={interval}s). "
        "Press Ctrl+C to stop."
    )

    def _trigger(file_path: Path) -> None:
        console.print(f"\n[bold]Detected:[/bold] {file_path.name}")
        if recipe:
            cmd = [
                sys.executable, "-m", "pbi_cli.main",
                "transform", str(file_path), "--recipe", recipe,
            ]
        else:
            assert flow is not None
            cmd = [
                sys.executable, "-m", "pbi_cli.main",
                "flow", "run", flow, "--param", f"input_file={file_path}",
            ]
        proc = subprocess.run(cmd, cwd=str(root))
        if proc.returncode == 0:
            console.print(f"[green]Processed OK:[/green] {file_path.name}")
        else:
            console.print(f"[red]Processing failed ({proc.returncode}):[/red] {file_path.name}")

    try:
        while True:
            current = _scan_watch_dir(watch_dir, pattern)
            for path, sig in current.items():
                if seen.get(path) != sig:
                    # Wait briefly to verify file size is stable (e.g. OneDrive finished syncing).
                    if not once:
                        time.sleep(min(1.0, max(0.2, interval / 4)))
                        if not path.is_file() or path.stat().st_size != sig[1]:
                            continue
                    seen[path] = sig
                    _trigger(path)
            if once:
                break
            time.sleep(max(0.5, interval))
    except KeyboardInterrupt:
        console.print("\n[yellow]Watcher stopped.[/yellow]")
