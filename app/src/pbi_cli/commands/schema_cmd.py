"""`pbi schema` — generate JSON Schema for VS Code YAML autocomplete & validation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console

from pbi_cli.config import find_project_root, resolve_app_subdir
from pbi_cli.io_utils import atomic_write_path, resolve_path
from pbi_cli.models import PipelineSpec
from pbi_cli.registry import CONNECTORS, TRANSFORMS, VALIDATORS, WRITERS, discover_plugins

console = Console()


def build_pipeline_json_schema(project_root: Path) -> dict[str, Any]:
    """Build JSON Schema enriched with all registered components (including extensions)."""
    discover_plugins(project_root)
    schema = PipelineSpec.model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["title"] = "pbi-development Pipeline / Recipe"

    # Allow single-dataset shorthand (`source`, `transforms`, `checks`, `outputs` at root)
    defs = schema.get("$defs", {})
    props = schema.setdefault("properties", {})
    props.setdefault("source", {"$ref": "#/$defs/SourceSpec"})
    props.setdefault("transforms", {"type": "array", "items": {"$ref": "#/$defs/TransformSpec"}})
    props.setdefault("checks", {"type": "array", "items": {"$ref": "#/$defs/CheckSpec"}})
    props.setdefault("outputs", {"type": "array", "items": {"$ref": "#/$defs/OutputSpec"}})
    props.setdefault("dataset_name", {"type": "string"})
    schema["additionalProperties"] = False

    def _inject_enum(def_name: str, prop_name: str, bucket: dict[str, Any]) -> None:
        if def_name in defs and prop_name in defs[def_name].get("properties", {}):
            names = sorted(bucket)
            defs[def_name]["properties"][prop_name]["enum"] = names
            defs[def_name]["properties"][prop_name]["markdownDescription"] = (
                "Registered options:\n"
                + "\n".join(f"- `{n}` — {bucket[n].summary}" for n in names)
            )

    _inject_enum("SourceSpec", "type", CONNECTORS)
    _inject_enum("TransformSpec", "op", TRANSFORMS)
    _inject_enum("CheckSpec", "rule", VALIDATORS)
    _inject_enum("OutputSpec", "format", WRITERS)
    return schema


def export_schema(
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Destination JSON Schema file (defaults to schemas/pipeline.schema.json).",
        ),
    ] = None,
) -> None:
    """Regenerate `schemas/pipeline.schema.json` for VS Code YAML autocomplete & validation."""
    root = find_project_root()
    target = (
        resolve_path(output, Path.cwd())
        if output is not None
        else resolve_app_subdir(root, "schemas") / "pipeline.schema.json"
    )
    schema = build_pipeline_json_schema(root)
    with atomic_write_path(target) as tmp:
        tmp.write_text(json.dumps(schema, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    console.print(f"[green]Wrote JSON Schema:[/green] {target}")
    console.print(
        f"Includes {len(CONNECTORS)} connectors, {len(TRANSFORMS)} transforms, "
        f"{len(VALIDATORS)} validators, {len(WRITERS)} writers."
    )
