---
name: pbi-cli-workflows
description: >-
  Complete operational runbook for agents using and extending the `pbi` CLI in
  this repository: inspecting/profiling files, scaffolding reports and recipes,
  transforming external Excel/CSV files, joining multi-source files, managing
  local SQLite staging databases, diffing outputs, SharePoint local sync,
  generating VS Code YAML schemas, and adding plugins in `extensions/`. Use
  whenever the user asks to run `pbi`, use any CLI command, create a recipe or
  report pipeline, extend `pbi_cli`, or troubleshoot a run.
---

# `pbi` CLI — Complete Agent Runbook

## 1. Command Map

| Command | Purpose |
| :--- | :--- |
| `pbi doctor` | Check Python, `.env`, `SHAREPOINT_SYNC_DIR`, plugins, and optional extras (`postgres`, etc.). |
| `pbi list [pipelines\|recipes\|connectors\|transforms\|validators\|writers]` | List discovered YAML pipelines, standalone recipes, or registered components. |
| `pbi inspect <file>` | Quick terminal preview of CSV, XLSX/XLSM (sheets & Excel Tables), Parquet, JSON, or SQLite (tables & row counts). |
| `pbi profile <file>` | Generate a self-contained offline HTML data quality & profiling report (supports single files or all tables in `.sqlite`). |
| `pbi init <name> [--type report\|recipe] [--source local_file\|sharepoint\|database] [--pbip\|--no-pbip]` | Scaffold `app/reports/<name>/` (with `.pbip` TMDL+PBIR, `pbix/`, `pipelines/`, and `data/01_raw/<name>/`) or `app/recipes/<name>.yaml`. |
| `pbi pbip init\|inspect\|validate\|set-param\|add-table` | Manage `.pbip` (TMDL + PBIR) Power BI Projects: inspect tables/measures/pages, validate TMDL tabs & JSON, update `pDataRoot`, or generate TMDL table + M partition from a curated XLSX/CSV. |
| `pbi validate <target> \| --all` | Validate YAML schema, duplicate keys, dependencies, SQL files, Python hooks, and all `.pbip` projects. |
| `pbi run <target> \| --all [--dataset X] [--param k=v] [--skip-missing] [--dry-run] [--json]` | Execute pipelines locally (pass `--skip-missing` to skip reports without dropped raw files yet), print generated paths & audit, write `_manifest.json`. |
| `pbi transform <file_or_glob> --recipe <name> [--output <path>] [--param k=v] [--json]` | Preprocess an external Excel/CSV file through `app/recipes/*.yaml` and print concrete ID changes, unmatched keys, quarantine path, and output locations. |
| `pbi join <left> <right> --how left\|right\|inner\|full\|semi\|anti\|cross ...` | Ad-hoc join of two sources (Excel, CSV, Parquet, SQLite) with column selection (`col:alias`) and output to XLSX/CSV/Parquet/SQLite. |
| `pbi diff <before> <after> [--key col1,col2]` | Compare schema, row delta, and key-level value changes (`Before → After`) between two files. |
| `pbi db import\|export\|query\|tables\|drop` | Full local file-based SQLite warehouse workflow (import Excel/CSV → SQL views/joins → export XLSX/CSV/multi-sheet workbook for Power BI). |
| `pbi flow list\|init\|run\|watch` | Local CI/CD automation runner (`app/flows/*.yaml`, `when: on_success\|on_failure\|always`, logs to `logs/flows/`) and folder file-watcher. |
| `pbi auth login\|status\|logout` | Interactive Microsoft 365 browser login storing the MSAL token cache encrypted via Windows DPAPI. |
| `pbi sharepoint list\|download\|sites\|shared` | Browse/download SharePoint & Microsoft Teams files (`local_sync` default or `interactive` DPAPI Graph API). |
| `pbi schema` | Regenerate `app/schemas/pipeline.schema.json` for VS Code YAML autocomplete (re-run after adding extensions). |

For deep join & SQLite instructions and YAML snippets, load the sibling skill `pbi-joins-and-sqlite`.

## 2. Registered Components Quick Reference

- **Connectors (`source.type`)**: `local_file`, `sharepoint`, `database` (SQLite built-in + PostgreSQL via `.[postgres]`), `calendar`.
- **Transforms (`transforms[].op`)**:
  - Structure: `clean_columns`, `rename`, `select`, `drop`, `sort`, `deduplicate`, `filter`, `unpivot`, `split_column`, `aggregate`.
  - Cleaning & typing: `trim`, `clean_numbers`, `cast`, `parse_dates`, `fill_nulls`, `normalize_text`, `replace_text`, `map_values`, `derive`, `add_metadata`.
  - ID remapping & joining: `lookup` (file/dataset/DB), `replace_when` (nested `all`/`any`/`not`), `quarantine`, `surrogate_key`, `join` (`left`/`right`/`inner`/`full`/`semi`/`anti`/`cross`).
  - Custom code: `python` (`module: transforms.py`, `function: my_fn`).
  - Project extension example: `normalize_nip` (`app/extensions/pl_helpers.py`).
- **Validators (`checks[].rule`)**: `not_empty`, `min_rows`, `required_columns`, `no_nulls`, `unique`, `accepted_values`, `value_range`, plus extension `valid_nip`.
- **Writers (`outputs[].format`)**: `xlsx` (named Excel Table, default), `csv` (`;` + `utf-8-sig`), `sqlite` (multi-table + indexes), `parquet`, `json`.

## 3. Standard Agent Workflow for External Files

1. **Inspect & profile**: `pbi inspect <file>` (and optionally `pbi profile <file>` for full null/distribution HTML).
2. **Choose approach**:
   - One-off 2-file combine → `pbi join`.
   - Repeatable external file cleaning / ID remapping → `pbi init <slug> --type recipe`, edit `app/recipes/<slug>.yaml`, run `pbi transform <file> --recipe <slug>` (pass `--json` if you need structured machine-readable audit output).
   - Multi-table report model → `pbi init <slug>`, edit `app/reports/<slug>/pipelines/main.yaml`, run `pbi run <slug>`.
   - Multi-table local SQL staging without DB install → `pbi db import` → `pbi db query` → `pbi db export` (separate XLSX/CSV or `--single-workbook`).
3. **Validate, verify & checkpoint commit**:
   - Run `pbi flow run local-ci` (or `pbi validate --all` + `pytest`).
   - Read the concrete CLI audit output (matched ID changes `X → Y`, unmatched keys, quarantine location, generated output paths) and `_manifest.json`.
   - Use `pbi diff <before> <after> --key <id>` to confirm expected ID replacements.
   - Make a clean local Git commit once verified.

## 4. Extending `pbi` Without Editing Core (`app/extensions/`)

Drop any `.py` file (not starting with `_`) into `app/extensions/` (or publish a pip package with `pbi_cli.plugins` entry point):

```python
import polars as pl
import typer
from pbi_cli.registry import (
    register_connector,
    register_transform,
    register_validator,
    register_writer,
)

@register_transform("strip_prefix")
def strip_prefix(df: pl.DataFrame, ctx, column: str, prefix: str) -> pl.DataFrame:
    return df.with_columns(pl.col(column).str.strip_prefix(prefix))

def register(app: typer.Typer) -> None:
    sub = typer.Typer(help="Custom subcommand group.")
    ...
    app.add_typer(sub, name="custom")
```

After adding an extension, run `pbi doctor`, `pbi schema` (to update VS Code YAML autocomplete), and `pytest`.
