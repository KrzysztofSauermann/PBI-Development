"""`pbi inspect` — quickly inspect CSV, Excel, Parquet, or JSON files."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from pbi_cli.connectors.database import inspect_sqlite_metadata, read_sqlite_table
from pbi_cli.connectors.local_file import inspect_excel_metadata, read_single_file
from pbi_cli.context import PbiCliError
from pbi_cli.reporting import format_missing_input_message

console = Console()


def inspect_file(
    path: Annotated[
        Path, typer.Argument(help="Path to CSV, XLSX/XLSM, Parquet, JSON, or SQLite file.")
    ],
    sheet: Annotated[str | None, typer.Option(help="Excel sheet name or 0-based index.")] = None,
    table: Annotated[
        str | None, typer.Option(help="Named Excel Table (ListObject) or SQLite table name.")
    ] = None,
    separator: Annotated[str, typer.Option(help="CSV delimiter.")] = ",",
    encoding: Annotated[str, typer.Option(help="CSV text encoding.")] = "utf-8-sig",
    skip_rows: Annotated[int, typer.Option(help="Rows to skip before header.")] = 0,
    unmerge_cells: Annotated[bool, typer.Option(help="Expand merged Excel cells.")] = False,
    rows: Annotated[int, typer.Option(help="Number of preview rows to show.")] = 8,
) -> None:
    """Inspect structure, sheets/tables, columns, nulls, and sample rows of a data file."""
    target = path.expanduser().resolve()
    if not target.is_file():
        console.print(
            f"[red]{escape(format_missing_input_message(path, Path.cwd()))}[/red]",
            soft_wrap=True,
        )
        raise typer.Exit(code=1)

    size_kb = target.stat().st_size / 1024
    console.print(f"[bold]{target.name}[/bold] ({size_kb:.1f} KB) — {target}")

    suffix = target.suffix.lower()
    read_opts: dict[str, object] = {}

    if suffix in {".sqlite", ".db"}:
        entries = inspect_sqlite_metadata(target)
        tbl_list = Table(title=f"SQLite Objects ({len(entries)})")
        tbl_list.add_column("Name", style="cyan")
        tbl_list.add_column("Type")
        tbl_list.add_column("Rows", justify="right")
        for entry in entries:
            tbl_list.add_row(entry["name"], entry["type"], str(entry["rows"]))
        console.print(tbl_list)

        selected_table = table or (entries[0]["name"] if len(entries) == 1 else None)
        if not selected_table:
            if entries:
                console.print("\nPass [cyan]--table <name>[/cyan] to inspect columns and rows.")
            return
        try:
            df = read_sqlite_table(target, selected_table)
        except (PbiCliError, Exception) as exc:
            console.print(f"[red]Failed to read SQLite table:[/red] {exc}")
            raise typer.Exit(code=1) from exc
        console.print(f"\nTable: [bold]{selected_table}[/bold]")
    else:
        if suffix in {".xlsx", ".xlsm"}:
            meta = inspect_excel_metadata(target)
            console.print(f"Sheets ({len(meta['sheets'])}): {', '.join(meta['sheets'])}")
            if meta["tables"]:
                tbl_desc = ", ".join(
                    f"{t['name']} ({t['sheet']}!{t['ref']})" for t in meta["tables"]
                )
                console.print(f"Tables ({len(meta['tables'])}): {tbl_desc}")
            else:
                console.print("Tables (0): none")

            if sheet is not None:
                read_opts["sheet_name"] = int(sheet) if sheet.isdigit() else sheet
            if table is not None:
                read_opts["table_name"] = table
            read_opts["skip_rows"] = skip_rows
            read_opts["unmerge_cells"] = unmerge_cells
        elif suffix in {".csv", ".tsv"}:
            read_opts["separator"] = "\t" if suffix == ".tsv" and separator == "," else separator
            read_opts["encoding"] = encoding
            read_opts["skip_rows"] = skip_rows

        try:
            df = read_single_file(target, **read_opts)
        except (PbiCliError, Exception) as exc:
            console.print(f"[red]Failed to read file:[/red] {exc}")
            raise typer.Exit(code=1) from exc

    console.print(f"Shape: [cyan]{df.height}[/cyan] rows × [cyan]{df.width}[/cyan] columns\n")

    schema_tbl = Table(title="Columns")
    schema_tbl.add_column("Column", style="cyan")
    schema_tbl.add_column("Type")
    schema_tbl.add_column("Nulls", justify="right")
    schema_tbl.add_column("Unique", justify="right")
    schema_tbl.add_column("Sample", style="dim")

    for col in df.columns:
        series = df[col]
        non_null = series.drop_nulls()
        sample_val = str(non_null[0]) if non_null.len() > 0 else "null"
        if len(sample_val) > 40:
            sample_val = sample_val[:37] + "..."
        schema_tbl.add_row(
            col,
            str(series.dtype),
            str(series.null_count()),
            str(series.n_unique()),
            sample_val,
        )
    console.print(schema_tbl)

    if rows > 0 and df.height > 0:
        preview = Table(title=f"Preview (first {min(rows, df.height)} rows)")
        for col in df.columns:
            preview.add_column(col, overflow="fold")
        for record in df.head(rows).iter_rows():
            preview.add_row(*["" if v is None else str(v) for v in record])
        console.print()
        console.print(preview)
