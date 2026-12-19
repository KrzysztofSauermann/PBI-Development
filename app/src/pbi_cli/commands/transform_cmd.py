"""`pbi transform` — preprocess an external Excel/CSV file using a reusable recipe."""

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
    find_project_root,
    parse_param_overrides,
    resolve_recipe_path,
)
from pbi_cli.context import PbiCliError
from pbi_cli.reporting import print_generated_files
from pbi_cli.runner import run_pipeline

console = Console()


def _clean_stem(input_arg: str) -> str:
    if any(ch in input_arg for ch in "*?["):
        return "batch"
    return Path(input_arg).stem or "output"


def transform_file(
    input_path: Annotated[
        str,
        typer.Argument(help="External Excel/CSV/Parquet file path or glob pattern to transform."),
    ],
    recipe: Annotated[
        str,
        typer.Option("--recipe", "-r", help="Recipe name in `recipes/` or path to a recipe YAML."),
    ],
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Optional output file path (or directory) overriding `output_file`/`output_dir`.",
        ),
    ] = None,
    param: Annotated[
        list[str] | None,
        typer.Option("--param", "-p", help="Extra template parameters as key=value."),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Preview plan without reading/writing files."),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit machine-readable JSON summary (for agents/scripts)."),
    ] = False,
) -> None:
    """Transform an external Excel/CSV file using a reusable recipe from `recipes/`."""
    root = find_project_root()
    try:
        recipe_path = resolve_recipe_path(recipe, root)
        overrides = parse_param_overrides(param or [])
    except PbiCliError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(code=1) from exc

    stem = _clean_stem(input_path)
    recipe_slug = recipe_path.stem
    default_dir = Path("data") / "03_curated" / recipe_slug

    if output is not None:
        if output.suffix:
            out_dir = str(output.parent) if str(output.parent) != "" else "."
            out_file = str(output)
            out_stem = output.stem
        else:
            out_dir = str(output)
            out_file = str(output / f"{stem}_clean.xlsx")
            out_stem = f"{stem}_clean"
    else:
        out_dir = str(default_dir)
        out_file = str(default_dir / f"{stem}_clean.xlsx")
        out_stem = f"{stem}_clean"

    merged_params = {
        "input_file": input_path,
        "input_stem": stem,
        "output_dir": out_dir,
        "output_file": out_file,
        "output_stem": out_stem,
        **overrides,
    }

    try:
        result = run_pipeline(
            recipe_path,
            root,
            param_overrides=merged_params,
            dry_run=dry_run,
            fail_fast=True,
        )
    except PbiCliError as exc:
        console.print(f"[red]Transform failed:[/red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc

    rows_in = sum(d.rows_in for d in result.datasets)
    rows_out = sum(d.rows_out for d in result.datasets)
    out_files = [o for d in result.datasets for o in d.outputs]
    record_action_detail(
        summary=f"transform {recipe_slug}: {result.status} ({rows_in} -> {rows_out} rows)",
        outputs=out_files,
        metrics={"recipe": recipe_slug, "rows_in": rows_in, "rows_out": rows_out},
    )

    if json_output:
        typer.echo(json.dumps(result.model_dump(), indent=2, ensure_ascii=False))
        if result.status == "failed":
            raise typer.Exit(code=1)
        return

    def _short(raw_p: str) -> str:
        p = Path(raw_p)
        try:
            return str(p.relative_to(root))
        except ValueError:
            return raw_p

    style = "green" if result.status == "ok" else ("cyan" if result.status == "dry_run" else "red")
    table = Table(
        title=f"[{style}]transform: {result.pipeline}[/{style}] — {result.status} ({input_path})"
    )
    table.add_column("Dataset", style="cyan")
    table.add_column("Status")
    table.add_column("Rows (in → out)", justify="right")
    table.add_column("Time", justify="right")
    table.add_column("Outputs / Error", overflow="fold")

    for ds in result.datasets:
        badge = (
            "[green]ok[/green]"
            if ds.status == "ok"
            else ("[cyan]dry_run[/cyan]" if ds.status == "dry_run" else "[red]failed[/red]")
        )
        rows_str = "-" if ds.status == "dry_run" else f"{ds.rows_in} → {ds.rows_out}"
        detail = (
            f"[red]{escape(ds.error)}[/red]"
            if ds.error
            else "\n".join(_short(p) for p in ds.outputs)
        )
        table.add_row(ds.name, badge, rows_str, f"{ds.duration_ms} ms", detail)

    console.print(table)

    generated: list[str] = []
    manifests: list[Path] = []
    for ds in result.datasets:
        if ds.status == "ok":
            generated.extend(ds.outputs)
            for p in ds.outputs:
                manifests.append(Path(p).parent / "_manifest.json")
        if ds.audit:
            console.print(f"\n[bold]Raport transformacji ({ds.name}):[/bold]")
            for item in ds.audit:
                console.print(
                    f"  [cyan]{item['step']}[/cyan]: {escape(str(item['message']))}",
                    soft_wrap=True,
                )
        for chk in ds.checks:
            if not chk.passed:
                color = "yellow" if chk.severity == "warn" else "red"
                console.print(
                    f"  [{color}][{chk.severity.upper()}][/{color}] "
                    f"{ds.name}.{chk.rule}: {escape(chk.message)}"
                )

    if not dry_run and generated:
        print_generated_files(console, generated, manifests=manifests)

    if result.status == "failed":
        raise typer.Exit(code=1)
