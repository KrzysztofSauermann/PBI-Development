"""`pbi run` — execute one or all Power BI data preparation pipelines."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from pbi_cli.action_log import record_action_detail
from pbi_cli.config import (
    discover_pipeline_paths,
    find_project_root,
    parse_param_overrides,
    resolve_pipeline_path,
)
from pbi_cli.context import PbiCliError
from pbi_cli.reporting import print_generated_files
from pbi_cli.runner import run_pipeline

console = Console()


def run(
    target: Annotated[
        str | None,
        typer.Argument(help="Pipeline name, report name, or YAML path (omit with --all)."),
    ] = None,
    all_pipelines: Annotated[
        bool, typer.Option("--all", help="Run all discovered pipelines.")
    ] = False,
    dataset: Annotated[
        list[str] | None,
        typer.Option("--dataset", "-d", help="Run specific dataset(s) and their dependencies."),
    ] = None,
    param: Annotated[
        list[str] | None, typer.Option("--param", "-p", help="Override param as key=value.")
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Show execution plan without reading/writing files.")
    ] = False,
    fail_fast: Annotated[
        bool, typer.Option("--fail-fast", help="Stop immediately on the first failing dataset.")
    ] = False,
    skip_missing: Annotated[
        bool,
        typer.Option(
            "--skip-missing",
            help="Skip datasets whose input file has not been dropped locally yet (don't fail).",
        ),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit machine-readable JSON summary (for agents/scripts)."),
    ] = False,
) -> None:
    """Execute one or more data preparation pipelines."""
    root = find_project_root()
    try:
        overrides = parse_param_overrides(param or [])
        if all_pipelines:
            paths = discover_pipeline_paths(root)
        elif target:
            paths = [resolve_pipeline_path(target, root)]
        else:
            console.print("[red]Provide a pipeline target or pass --all.[/red]")
            raise typer.Exit(code=1)
    except PbiCliError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    if not paths:
        console.print("[yellow]No pipelines found to run.[/yellow]")
        return

    any_failed = False
    json_results: list[dict[str, object]] = []
    all_generated_files: list[str] = []
    manifest_paths: list[Path] = []

    for path in paths:
        try:
            result = run_pipeline(
                path,
                root,
                datasets=dataset or None,
                param_overrides=overrides,
                dry_run=dry_run,
                fail_fast=fail_fast,
                skip_missing=skip_missing,
            )
        except PbiCliError as exc:
            any_failed = True
            if json_output:
                json_results.append({"pipeline": path.name, "status": "failed", "error": str(exc)})
            else:
                console.print(f"[red]Pipeline failed ({path.name}):[/red] {escape(str(exc))}")
            if fail_fast:
                break
            continue

        if json_output:
            json_results.append(result.model_dump())
            if result.status == "failed":
                any_failed = True
                if fail_fast:
                    break
            continue

        title_style = {
            "ok": "green",
            "dry_run": "cyan",
            "skipped": "yellow",
            "failed": "red",
        }[result.status]
        table = Table(
            title=f"[{title_style}]{result.pipeline}[/{title_style}] — "
            f"{result.status} (run_id: {result.run_id})"
        )
        table.add_column("Dataset", style="cyan")
        table.add_column("Status")
        table.add_column("Rows (in → out)", justify="right")
        table.add_column("Time", justify="right")
        table.add_column("Checks")
        table.add_column("Outputs / Error", overflow="fold")

        for ds in result.datasets:
            badge = {
                "ok": "[green]ok[/green]",
                "dry_run": "[cyan]dry_run[/cyan]",
                "skipped": "[yellow]skipped[/yellow]",
                "failed": "[red]failed[/red]",
            }[ds.status]
            passed = sum(1 for c in ds.checks if c.passed)
            warned = sum(1 for c in ds.checks if not c.passed and c.severity == "warn")
            failed = sum(1 for c in ds.checks if not c.passed and c.severity == "error")
            check_summary = f"{passed} ok"
            if warned:
                check_summary += f", [yellow]{warned} warn[/yellow]"
            if failed:
                check_summary += f", [red]{failed} fail[/red]"

            def _short_path(raw_p: str) -> str:
                p = Path(raw_p)
                try:
                    return str(p.relative_to(root))
                except ValueError:
                    return raw_p

            detail = (
                f"[yellow]{escape(ds.error)}[/yellow]"
                if ds.status == "skipped" and ds.error
                else (
                    f"[red]{escape(ds.error)}[/red]"
                    if ds.error
                    else "\n".join(_short_path(p) for p in ds.outputs)
                )
            )
            rows_str = (
                "-" if ds.status in {"dry_run", "skipped"} else f"{ds.rows_in} → {ds.rows_out}"
            )
            table.add_row(ds.name, badge, rows_str, f"{ds.duration_ms} ms", check_summary, detail)
            if ds.status == "ok":
                all_generated_files.extend(ds.outputs)
                for out_p in ds.outputs:
                    manifest_paths.append(Path(out_p).parent / "_manifest.json")

        console.print(table)
        for ds in result.datasets:
            for item in ds.audit:
                console.print(
                    f"  [cyan][{item['step']}][/cyan] {ds.name}: {escape(str(item['message']))}",
                    soft_wrap=True,
                )
            for chk in ds.checks:
                if not chk.passed:
                    color = "yellow" if chk.severity == "warn" else "red"
                    console.print(
                        f"  [{color}][{chk.severity.upper()}][/{color}] "
                        f"{ds.name}.{chk.rule}: {escape(chk.message)}"
                    )

        if result.status == "failed":
            any_failed = True
            if fail_fast:
                break

    if json_output:
        typer.echo(json.dumps(json_results, indent=2, ensure_ascii=False))
    elif not dry_run and all_generated_files:
        print_generated_files(console, all_generated_files, manifests=manifest_paths)

    record_action_detail(
        summary=(
            f"Ran {len(paths)} pipeline(s): "
            f"{'failed' if any_failed else ('dry_run' if dry_run else 'ok')}"
        ),
        outputs=all_generated_files,
        metrics={
            "pipelines_count": len(paths),
            "outputs_count": len(all_generated_files),
            "dry_run": dry_run,
            "skip_missing": skip_missing,
        },
    )

    if any_failed:
        raise typer.Exit(code=1)
