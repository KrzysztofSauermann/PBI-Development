"""`pbi list` — list discovered pipelines or registered components."""

from __future__ import annotations

from typing import Annotated

import typer
import yaml
from rich.console import Console
from rich.table import Table

from pbi_cli.config import discover_pipeline_paths, discover_recipe_paths, find_project_root
from pbi_cli.registry import CONNECTORS, TRANSFORMS, VALIDATORS, WRITERS, discover_plugins

console = Console()


def list_items(
    kind: Annotated[
        str,
        typer.Argument(
            help="What to list: pipelines, recipes, connectors, transforms, validators, writers."
        ),
    ] = "pipelines",
) -> None:
    """List discovered pipelines or registered CLI components."""
    root = find_project_root()
    discover_plugins(root)

    if kind in {"pipelines", "recipes"}:
        paths = (
            discover_pipeline_paths(root) if kind == "pipelines" else discover_recipe_paths(root)
        )
        table = Table(title="Pipelines" if kind == "pipelines" else "Recipes")
        table.add_column("Name", style="cyan")
        table.add_column("Datasets", justify="right")
        table.add_column("Path", style="dim")
        table.add_column("Description")

        for path in paths:
            rel = path.relative_to(root)
            try:
                raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
                name = str(raw.get("name", path.stem))
                desc = str(raw.get("description", ""))
                ds_count = (
                    str(len(raw["datasets"]))
                    if isinstance(raw.get("datasets"), list)
                    else ("1" if "source" in raw else "0")
                )
            except yaml.YAMLError:
                name = f"[red]{path.stem} (invalid YAML)[/red]"
                desc = ""
                ds_count = "?"
            table.add_row(name, ds_count, str(rel), desc)

        if not paths:
            where = "shared/ or reports/" if kind == "pipelines" else "recipes/"
            console.print(f"[yellow]No {kind} found under {where}.[/yellow]")
            return
        console.print(table)
        return

    buckets = {
        "connectors": CONNECTORS,
        "transforms": TRANSFORMS,
        "validators": VALIDATORS,
        "writers": WRITERS,
    }
    if kind not in buckets:
        console.print(
            f"[red]Unknown kind '{kind}'.[/red] "
            "Choose from: pipelines, recipes, connectors, transforms, validators, writers."
        )
        raise typer.Exit(code=1)

    bucket = buckets[kind]
    table = Table(title=f"Registered {kind}")
    table.add_column("Name", style="cyan")
    table.add_column("Source", style="dim")
    table.add_column("Summary")

    for name in sorted(bucket):
        entry = bucket[name]
        table.add_row(name, entry.source, entry.summary)
    console.print(table)
