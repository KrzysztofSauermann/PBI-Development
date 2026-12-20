"""`pbi init` — scaffold a new Power BI report folder and starter pipeline."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.markup import escape

from pbi_cli.action_log import record_action_detail
from pbi_cli.config import find_project_root, resolve_app_subdir
from pbi_cli.context import PbiCliError
from pbi_cli.pbip import scaffold_pbip
from pbi_cli.pbip_adopt import adopt_existing_report
from pbi_cli.report_docs import scaffold_report_docs

console = Console()

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-_]{0,63}$")

_PIPELINE_TEMPLATES = {
    "local_file": """name: {name}
description: Data preparation pipeline for the {name} Power BI report.
report: {name}

params:
  input_glob: data/01_raw/{name}/*.xlsx

datasets:
  - name: main
    description: Replace with your fact_* or dim_* table definition.
    source:
      type: local_file
      path: "{{{{input_glob}}}}"
      # sheet_name: 0
      # table_name: tbl_data
      # skip_rows: 0
      # unmerge_cells: false
      as_strings: true
      add_source_column: _source_file

    transforms:
      - op: clean_columns
      - op: trim
      # - op: python
      #   module: transforms.py
      #   function: transform_main
      - op: add_metadata

    checks:
      - rule: not_empty

    outputs:
      - format: xlsx
        path: data/03_curated/{name}/main.xlsx
        sheet_name: main
        table_name: main
      # - format: csv
      #   path: data/03_curated/{name}/main.csv
      #   separator: ";"
      #   encoding: utf-8-sig
      # - format: parquet
      #   path: data/03_curated/{name}/main.parquet
""",
    "sharepoint": """name: {name}
description: SharePoint (local OneDrive sync) pipeline for the {name} Power BI report.
report: {name}

datasets:
  - name: main
    source:
      type: sharepoint
      auth: local_sync   # Uses SHAREPOINT_SYNC_DIR from .env (Graph API also supported later)
      remote_path: 00_inbox/{name}
      pattern: "*.xlsx"
      as_strings: true
      add_source_column: _source_file

    transforms:
      - op: clean_columns
      - op: trim
      - op: add_metadata

    checks:
      - rule: not_empty

    outputs:
      - format: xlsx
        path: data/03_curated/{name}/main.xlsx
        sheet_name: main
        table_name: main
      # - format: csv
      #   path: data/03_curated/{name}/main.csv
      #   separator: ";"
      #   encoding: utf-8-sig
""",
    "database": """name: {name}
description: PostgreSQL-backed pipeline for the {name} Power BI report.
report: {name}

datasets:
  - name: main
    source:
      type: database
      connection_env: DB_POSTGRES_URL
      query_file: sql/main.sql
      # params:
      #   from_date: "2026-01-01"

    transforms:
      - op: clean_columns
      - op: add_metadata

    checks:
      - rule: not_empty

    outputs:
      - format: csv
        path: data/03_curated/{name}/main.csv
        separator: ";"
        encoding: utf-8-sig
      # - format: xlsx
      #   path: data/03_curated/{name}/main.xlsx
      #   sheet_name: main
      #   table_name: main
""",
}

_TRANSFORMS_TEMPLATE = '''"""Custom Polars transforms for the `{name}` pipeline."""

from __future__ import annotations

import polars as pl

from pbi_cli.runner import RunContext


def transform_main(df: pl.DataFrame, ctx: RunContext) -> pl.DataFrame:
    """Example custom hook referenced from `pipelines/main.yaml`."""
    return df
'''

_README_TEMPLATE = """# {name}

## Informacje ogólne

- **Właściciel:** TODO
- **Harmonogram odświeżania:** TODO (np. Harmonogram zadań Windows lub lokalny `pbi run {name}`)
- **Workspace Power BI:** TODO
- **Projekt roboczy dla agentów:** `pbip/{name}.pbip` (TMDL + PBIR)
- **Finalny plik do publikacji / dystrybucji:** `pbix/{name}.pbix` (eksport z Power BI Desktop)

## Źródła danych

| Dataset | Źródło | Częstotliwość | Uwagi |
| :--- | :--- | :--- | :--- |
| `main` | `data/01_raw/{name}/` | wg potrzeb | Bazy można też podpinać wprost w PBI |

## Obieg pracy (agent + Power BI Desktop)

1. Wrzuć surowe pliki wejściowe do `data/01_raw/{name}/`.
2. Uruchom przygotowanie danych:
   ```powershell
   pbi validate {name}
   pbi run {name}
   ```
3. Podepnij wygenerowaną tabelę do modelu TMDL w `.pbip`:
   ```powershell
   pbi pbip add-table {name} data/03_curated/{name}/main.xlsx
   pbi pbip validate {name}
   ```
4. Pozwól agentowi rozwijać miary DAX (`_Measures.tmdl`), relacje
   (`relationships.tmdl`) oraz strony/wizualizacje (`*.Report/definition/pages/`).
5. Otwórz `pbip/{name}.pbip` w **Power BI Desktop (Windows)** → **Odśwież**
   → **Opublikuj** (albo *Plik → Zapisz jako → `.pbix`* do `pbix/`).
"""


_RECIPE_TEMPLATE = """name: {name}
description: Preprocessing recipe for external Excel/CSV files (`pbi transform`).

params:
  input_file: data/01_raw/{name}/input.xlsx
  output_dir: data/03_curated/{name}
  output_stem: "{name}_clean"
  output_file: data/03_curated/{name}/{name}_clean.xlsx

source:
  type: local_file
  path: "{{{{input_file}}}}"
  # sheet_name: 0
  # skip_rows: 0
  # unmerge_cells: false
  as_strings: true
  add_source_column: _source_file

transforms:
  - op: clean_columns
  - op: trim
  # 1. Normalize keys before lookup
  # - op: normalize_text
  #   columns: [external_id]
  #   case: upper
  #   strip_accents: true

  # 2. Remap ID from Excel mapping workbook (or PostgreSQL via `from_database`)
  # - op: lookup
  #   from_file: data/mappings/{name}_map.xlsx
  #   left_on: [external_id]
  #   right_on: [external_id]
  #   value_column: canonical_id
  #   target_column: client_id
  #   normalize_keys: true
  #   strip_accents: true
  #   on_missing: null
  #   match_column: _id_match
  #   match_label: by_mapping_file

  # 3. Multi-criteria conditional fallback rules
  # - op: replace_when
  #   target: client_id
  #   only_if_null: true
  #   rule_column: _id_match
  #   rules:
  #     - label: vip_rule
  #       when:
  #         all:
  #           - column: country
  #             operator: ieq
  #             value: PL
  #           - column: customer_name
  #             operator: icontains
  #             value: acme
  #       then: CLI-VIP-001

  # 4. Export unmapped rows so missing IDs can be added to the mapping workbook
  # - op: quarantine
  #   when:
  #     column: client_id
  #     operator: is_null
  #   output: data/02_staging/{name}_unmapped.xlsx
  #   reason: Brak dopasowania ID
  #   deduplicate: true
  #   drop_from_main: false

  - op: add_metadata

checks:
  - rule: not_empty

outputs:
  - format: xlsx
    path: "{{{{output_file}}}}"
    sheet_name: data
    table_name: "{name}"
"""


def init_report(
    name: Annotated[str, typer.Argument(help="Report or recipe slug, e.g. `vendor-orders`.")],
    kind: Annotated[
        str,
        typer.Option("--type", "-t", help="Scaffold type: report (default) or recipe."),
    ] = "report",
    source_type: Annotated[
        str,
        typer.Option(
            "--source",
            help="Starter source (reports): local_file (default), sharepoint, or database.",
        ),
    ] = "local_file",
    with_pbip: Annotated[
        bool,
        typer.Option(
            "--pbip/--no-pbip",
            help="Scaffold a `.pbip` (TMDL + PBIR) Power BI Project for agent-assisted editing.",
        ),
    ] = True,
    from_existing: Annotated[
        Path | None,
        typer.Option(
            "--from",
            "-f",
            help=(
                "Adopt an existing working report (`.pbip` file/folder or `.pbix` file) "
                "instead of creating a blank report."
            ),
        ),
    ] = None,
    prd: Annotated[
        Path | None,
        typer.Option(
            "--prd",
            help=(
                "Optional requirements file (.md, .txt, .pdf, .docx, .xlsx, .png) copied into "
                "`app/reports/<name>/docs/` and linked/embedded in `PRD.md`."
            ),
        ),
    ] = None,
    requirements: Annotated[
        str | None,
        typer.Option(
            "--requirements",
            "-r",
            help="Optional initial requirements text written directly into `PRD.md`.",
        ),
    ] = None,
    force: Annotated[bool, typer.Option(help="Overwrite existing files if target exists.")] = False,
) -> None:
    """Scaffold a new report (`reports/<name>/`), adopt an existing `.pbip`/`.pbix`, or recipe."""
    if not _NAME_RE.fullmatch(name):
        console.print(
            "[red]Invalid name.[/red] Use lowercase letters, digits, '-' or '_' "
            "(starting with a letter or digit)."
        )
        raise typer.Exit(code=1)

    if kind not in {"report", "recipe"}:
        console.print(f"[red]Unsupported --type '{kind}'.[/red] Use: report or recipe.")
        raise typer.Exit(code=1)

    root = find_project_root()

    if kind == "recipe":
        recipes_dir = resolve_app_subdir(root, "recipes")
        recipes_dir.mkdir(parents=True, exist_ok=True)
        recipe_file = recipes_dir / f"{name}.yaml"
        if recipe_file.exists() and not force:
            console.print(
                f"[red]Recipe already exists:[/red] {recipe_file} (pass --force to overwrite)."
            )
            raise typer.Exit(code=1)
        recipe_file.write_text(_RECIPE_TEMPLATE.format(name=name), encoding="utf-8")
        console.print(f"[green]Created recipe:[/green] {recipe_file}")
        console.print("Next: edit the YAML rules and run on any external Excel/CSV:")
        console.print(f"  pbi transform path/to/file.xlsx --recipe {name}")
        return

    if source_type not in _PIPELINE_TEMPLATES:
        console.print(
            f"[red]Unsupported --source '{source_type}'.[/red] "
            "Use: local_file, sharepoint, database."
        )
        raise typer.Exit(code=1)

    prd_resolved: Path | None = None
    if prd is not None:
        cand = (
            prd.expanduser().resolve()
            if prd.expanduser().is_absolute()
            else (Path.cwd() / prd).resolve()
        )
        if not cand.exists():
            alt_prd = (root / prd).resolve()
            if alt_prd.exists():
                cand = alt_prd
        prd_resolved = cand

    if from_existing is not None:
        src_resolved = (
            from_existing.expanduser().resolve()
            if from_existing.expanduser().is_absolute()
            else (Path.cwd() / from_existing).resolve()
        )
        if not src_resolved.exists():
            alt = (root / from_existing).resolve()
            if alt.exists():
                src_resolved = alt
        try:
            adopted = adopt_existing_report(
                name=name,
                source_path=src_resolved,
                project_root=root,
                pipeline_template=_PIPELINE_TEMPLATES[source_type],
                transforms_template=_TRANSFORMS_TEMPLATE,
                source_type=source_type,
                requirements_text=requirements,
                prd_file=prd_resolved,
                force=force,
            )
        except PbiCliError as exc:
            console.print(f"[red]{escape(str(exc))}[/red]", soft_wrap=True)
            raise typer.Exit(code=1) from exc

        record_action_detail(
            summary=f"Adopted existing {adopted['mode']} report '{name}'",
            outputs=[p for p in (adopted["pbip_file"], adopted["pbix_file"]) if p],
            metrics={
                "mode": adopted["mode"],
                "tmdl_ready": adopted["tmdl_ready"],
                "pbir_ready": adopted["pbir_ready"],
            },
        )
        console.print(
            f"[green]Zaadoptowano istniejący raport ({adopted['mode'].upper()}):[/green] "
            f"{adopted['report_dir']}",
            soft_wrap=True,
        )
        console.print(f"  • Folder na surowe pliki: {adopted['raw_dir']}", soft_wrap=True)
        console.print(
            f"  • Wymagania i historia sesji: {adopted['prd_file']} · {adopted['changelog_file']}",
            soft_wrap=True,
        )
        if adopted.get("attached_doc"):
            console.print(f"  • Załączony plik wymagań: {adopted['attached_doc']}", soft_wrap=True)
        if adopted["pbip_file"]:
            console.print(
                "  • Projekt `.pbip` (zachowano oryginalne lineageTag): "
                f"{adopted['pbip_file']}",
                soft_wrap=True,
            )
        if adopted["pbix_file"]:
            console.print(f"  • Kopia bazowa `.pbix`: {adopted['pbix_file']}", soft_wrap=True)
            pbix_m = adopted.get("pbix_meta") or {}
            console.print(
                f"  • Odczytano strony: {len(pbix_m.get('pages') or [])}, "
                f"wizualizacje: {pbix_m.get('total_visuals', 0)}"
            )
        if adopted.get("pbip_meta"):
            pm = adopted["pbip_meta"]
            n_measures = sum(len(t.get("measures") or []) for t in pm.get("tables") or [])
            console.print(
                f"  • Inwentaryzacja TMDL/PBIR: {len(pm.get('tables') or [])} tabel, "
                f"{n_measures} miar DAX, {len(pm.get('pages') or [])} stron"
            )
        for warn in adopted.get("validation_warnings") or []:
            console.print(f"  [yellow]![/yellow] {escape(warn)}", soft_wrap=True)
        for err in adopted.get("validation_errors") or []:
            console.print(f"  [red]✗[/red] {escape(err)}", soft_wrap=True)

        console.print("\nNastępne kroki:")
        if adopted["mode"] == "pbix":
            console.print(
                f"  1. Otwórz {adopted['pbix_file']} w Power BI Desktop (Windows).", soft_wrap=True
            )
            console.print(
                f"  2. Zrób File → Save As → Power BI Project (.pbip) (z włączonym TMDL + PBIR) "
                f"do: {Path(adopted['report_dir']) / 'pbip'}",
                soft_wrap=True,
            )
            console.print(
                f"  3. Uruchom `pbi pbip validate {name}` i zapisz lokalny commit bazowy "
                "PRZED zmianami agenta."
            )
        else:
            console.print(
                f"  1. Zapisz lokalny commit bazowy PRZED edycją (`git add app/reports/{name} && "
                f'git commit -m "chore: adopt {name} baseline"`), aby `pbi pbip diff {name}` '
                "wykrywał każdą regresję względem oryginału."
            )
            console.print(f"  2. Obejrzyj strukturę: `pbi pbip inspect {name}`")
            console.print(
                f"  3. Wprowadź zmiany z GitHub Copilot i sprawdź: `pbi pbip diff {name}`"
            )
        return

    report_dir = resolve_app_subdir(root, "reports") / name
    if report_dir.exists() and not force:
        console.print(
            f"[red]Report folder already exists:[/red] {report_dir} (pass --force to overwrite)."
        )
        raise typer.Exit(code=1)

    (report_dir / "pbix").mkdir(parents=True, exist_ok=True)
    (report_dir / "pipelines" / "sql").mkdir(parents=True, exist_ok=True)
    (report_dir / "pbix" / ".gitkeep").touch()
    (report_dir / "pipelines" / "sql" / ".gitkeep").touch()

    raw_drop_dir = root / "data" / "01_raw" / name
    raw_drop_dir.mkdir(parents=True, exist_ok=True)

    pbip_file = None
    if with_pbip:
        template_dir = resolve_app_subdir(root, "templates") / "pbip-base"
        pbip_file = scaffold_pbip(
            report_dir / "pbip",
            name,
            data_root=str((root / "data" / "03_curated").resolve()),
            template_dir=template_dir if template_dir.is_dir() else None,
            force=force,
        )

    (report_dir / "pipelines" / "main.yaml").write_text(
        _PIPELINE_TEMPLATES[source_type].format(name=name), encoding="utf-8"
    )
    (report_dir / "pipelines" / "transforms.py").write_text(
        _TRANSFORMS_TEMPLATE.format(name=name), encoding="utf-8"
    )
    (report_dir / "README.md").write_text(_README_TEMPLATE.format(name=name), encoding="utf-8")
    try:
        docs_info = scaffold_report_docs(
            report_dir,
            name=name,
            mode="new",
            requirements_text=requirements,
            prd_file=prd_resolved,
            force=force,
        )
    except PbiCliError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]", soft_wrap=True)
        raise typer.Exit(code=1) from exc

    if source_type == "database":
        (report_dir / "pipelines" / "sql" / "main.sql").write_text(
            "-- Parameterized PostgreSQL SELECT query (use :param_name syntax)\n"
            "SELECT 1 AS example_id;\n",
            encoding="utf-8",
        )

    console.print(f"[green]Utworzono nowy raport:[/green] {report_dir}", soft_wrap=True)
    console.print(f"  • Folder na surowe pliki wejściowe: {raw_drop_dir}", soft_wrap=True)
    console.print(
        f"  • Wymagania (PRD) i historia zmian: {docs_info['prd_file']} · "
        f"{docs_info['changelog_file']}",
        soft_wrap=True,
    )
    if docs_info.get("attached_doc"):
        console.print(f"  • Załączony plik wymagań: {docs_info['attached_doc']}", soft_wrap=True)
    if pbip_file:
        console.print(f"  • Projekt Power BI dla agentów (TMDL+PBIR): {pbip_file}", soft_wrap=True)
    console.print(
        f"  • Folder na finalny eksport `.pbix`: {report_dir / 'pbix'}", soft_wrap=True
    )
    console.print("\nNastępne kroki:")
    console.print(f"  1. Wrzuć pliki Excel/CSV do: {raw_drop_dir}", soft_wrap=True)
    console.print(f"  2. pbi run {name}")
    if pbip_file:
        console.print(f"  3. pbi pbip add-table {name} data/03_curated/{name}/main.xlsx")
        console.print(f"  4. pbi pbip validate {name}")
