"""`pbi validate` — validate pipeline YAML schemas, references, and hooks."""

from __future__ import annotations

from typing import Annotated

import typer
from rich.console import Console

from pbi_cli.config import (
    discover_pipeline_paths,
    discover_recipe_paths,
    find_project_root,
    parse_param_overrides,
    resolve_app_subdir,
    resolve_pipeline_path,
    resolve_recipe_path,
)
from pbi_cli.context import PbiCliError
from pbi_cli.pbip import validate_pbip
from pbi_cli.runner import validate_pipeline_file

console = Console()


def validate(
    target: Annotated[
        str | None,
        typer.Argument(help="Pipeline name, report name, or YAML path (omit with --all)."),
    ] = None,
    all_pipelines: Annotated[
        bool, typer.Option("--all", help="Validate all discovered pipelines.")
    ] = False,
    param: Annotated[
        list[str] | None, typer.Option("--param", "-p", help="Override param as key=value.")
    ] = None,
) -> None:
    """Validate one or all pipeline definitions without executing them."""
    root = find_project_root()
    try:
        overrides = parse_param_overrides(param or [])
        if all_pipelines:
            paths = discover_pipeline_paths(root) + discover_recipe_paths(root)
        elif target:
            try:
                paths = [resolve_pipeline_path(target, root)]
            except PbiCliError:
                paths = [resolve_recipe_path(target, root)]
        else:
            console.print("[red]Provide a pipeline target or pass --all.[/red]")
            raise typer.Exit(code=1)
    except PbiCliError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    if not paths:
        console.print("[yellow]No pipelines found to validate.[/yellow]")
        return

    had_errors = False
    for path in paths:
        spec, errors, warnings = validate_pipeline_file(path, root, param_overrides=overrides)
        label = spec.name if spec else str(path.relative_to(root))
        if errors:
            had_errors = True
            console.print(f"[red]FAIL[/red] {label} ({path.relative_to(root)})")
            for err in errors:
                console.print(f"  [red]✗[/red] {err}")
        else:
            console.print(f"[green]OK[/green]   {label} ({path.relative_to(root)})")
        for warn in warnings:
            console.print(f"  [yellow]![/yellow] {warn}")

    if all_pipelines:
        reports_dir = resolve_app_subdir(root, "reports")
        if reports_dir.is_dir():
            for rep in sorted(reports_dir.iterdir()):
                pbip_dir = rep / "pbip"
                if pbip_dir.is_dir() and list(pbip_dir.glob("*.pbip")):
                    p_errs, p_warns = validate_pbip(pbip_dir)
                    rel_pbip = pbip_dir.relative_to(root)
                    if p_errs:
                        had_errors = True
                        console.print(f"[red]FAIL[/red] pbip/{rep.name} ({rel_pbip})")
                        for err in p_errs:
                            console.print(f"  [red]✗[/red] {err}", soft_wrap=True)
                    else:
                        console.print(f"[green]OK[/green]   pbip/{rep.name} ({rel_pbip})")
                    for warn in p_warns:
                        console.print(f"  [yellow]![/yellow] {warn}", soft_wrap=True)

    if had_errors:
        raise typer.Exit(code=1)
