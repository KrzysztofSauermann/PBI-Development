"""`pbi join` — join two data sources (Excel, CSV, Parquet, JSON, SQLite) from the CLI."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import polars as pl
import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from pbi_cli.config import Settings, find_project_root
from pbi_cli.connectors.database import inspect_sqlite_metadata, read_sqlite_table
from pbi_cli.connectors.local_file import read_single_file
from pbi_cli.context import ConfigError, PbiCliError, RunContext
from pbi_cli.reporting import format_missing_input_message, print_generated_files
from pbi_cli.transforms.builtin import clean_columns as clean_columns_fn
from pbi_cli.transforms.joining import (
    compute_join_unmatched,
    format_join_diagnostic,
    join_dataframes,
)
from pbi_cli.writers.builtin import write_csv, write_json, write_parquet, write_sqlite, write_xlsx

console = Console()


def _parse_csv_arg(raw: str | None) -> list[str] | None:
    if raw is None:
        return None
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    return parts or None


def _read_join_side(
    path: Path,
    *,
    sheet: str | None,
    table: str | None,
    skip_rows: int,
    separator: str,
    encoding: str,
    as_strings: bool,
) -> pl.DataFrame:
    suffix = path.suffix.lower()
    if suffix in {".sqlite", ".db"}:
        if table:
            return read_sqlite_table(path, table)
        meta = inspect_sqlite_metadata(path)
        if len(meta) == 1:
            return read_sqlite_table(path, meta[0]["name"])
        names = [m["name"] for m in meta]
        raise ConfigError(
            f"SQLite file {path.name} has {len(meta)} tables ({names}). "
            "Specify --left-table / --right-table."
        )

    opts: dict[str, object] = {}
    if suffix in {".xlsx", ".xlsm"}:
        if sheet is not None:
            opts["sheet_name"] = int(sheet) if sheet.isdigit() else sheet
        if table is not None:
            opts["table_name"] = table
        opts["skip_rows"] = skip_rows
        opts["as_strings"] = as_strings
    elif suffix in {".csv", ".tsv"}:
        opts["separator"] = "\t" if suffix == ".tsv" and separator == ";" else separator
        opts["encoding"] = encoding
        opts["skip_rows"] = skip_rows
        opts["as_strings"] = as_strings
    return read_single_file(path, **opts)


def join_files(
    left: Annotated[Path, typer.Argument(help="Left source file (XLSX, CSV, Parquet, SQLite).")],
    right: Annotated[Path, typer.Argument(help="Right source file (XLSX, CSV, Parquet, SQLite).")],
    how: Annotated[
        str,
        typer.Option(
            "--how", help="Join type: left, right, inner, full (outer), semi, anti, cross."
        ),
    ] = "left",
    on: Annotated[
        str | None, typer.Option("--on", help="Comma-separated shared join key column(s).")
    ] = None,
    left_on: Annotated[
        str | None, typer.Option("--left-on", help="Comma-separated key column(s) in left source.")
    ] = None,
    right_on: Annotated[
        str | None,
        typer.Option("--right-on", help="Comma-separated key column(s) in right source."),
    ] = None,
    left_cols: Annotated[
        str | None,
        typer.Option(
            "--left-cols", help="Columns from left (comma-separated, optional `col:alias`)."
        ),
    ] = None,
    right_cols: Annotated[
        str | None,
        typer.Option(
            "--right-cols", help="Columns from right (comma-separated, optional `col:alias`)."
        ),
    ] = None,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Output file (.xlsx, .csv, .parquet, .json, or .sqlite). Omit to preview only.",
        ),
    ] = None,
    output_table: Annotated[
        str | None,
        typer.Option("--output-table", help="Excel table name or SQLite table name for output."),
    ] = None,
    if_exists: Annotated[
        str, typer.Option("--if-exists", help="For SQLite output: replace, append, or fail.")
    ] = "replace",
    left_sheet: Annotated[str | None, typer.Option(help="Excel sheet for left source.")] = None,
    right_sheet: Annotated[str | None, typer.Option(help="Excel sheet for right source.")] = None,
    left_table: Annotated[
        str | None, typer.Option(help="Excel Table or SQLite table for left source.")
    ] = None,
    right_table: Annotated[
        str | None, typer.Option(help="Excel Table or SQLite table for right source.")
    ] = None,
    left_skip_rows: Annotated[int, typer.Option(help="Rows to skip in left source.")] = 0,
    right_skip_rows: Annotated[int, typer.Option(help="Rows to skip in right source.")] = 0,
    left_sep: Annotated[str, typer.Option(help="CSV separator for left source.")] = ";",
    right_sep: Annotated[str, typer.Option(help="CSV separator for right source.")] = ";",
    encoding: Annotated[str, typer.Option(help="CSV text encoding.")] = "utf-8-sig",
    clean_columns: Annotated[
        bool, typer.Option("--clean-columns", help="Normalize column names to snake_case first.")
    ] = False,
    normalize_keys: Annotated[
        bool, typer.Option("--normalize-keys/--no-normalize-keys", help="Trim/lowercase join keys.")
    ] = True,
    strip_accents: Annotated[
        bool, typer.Option("--strip-accents", help="Ignore Polish accents when matching join keys.")
    ] = False,
    as_strings: Annotated[
        bool,
        typer.Option("--as-strings", help="Read Excel/CSV columns as text (preserves leading 0s)."),
    ] = False,
    suffix: Annotated[
        str, typer.Option(help="Suffix for colliding non-key right columns.")
    ] = "_right",
    preview: Annotated[int, typer.Option(help="Number of result rows to preview in terminal.")] = 8,
) -> None:
    """Join two files (e.g. Excel + CSV or SQLite), select chosen columns, and save or preview."""
    p_left = left.expanduser().resolve()
    p_right = right.expanduser().resolve()
    for raw_p, resolved_p, lbl in (
        (left, p_left, "lewego pliku źródłowego"),
        (right, p_right, "prawego pliku źródłowego"),
    ):
        if not resolved_p.is_file():
            console.print(
                f"[red]{escape(format_missing_input_message(raw_p, Path.cwd(), label=lbl))}[/red]",
                soft_wrap=True,
            )
            raise typer.Exit(code=1)

    root = find_project_root()
    ctx = RunContext(
        project_root=root,
        pipeline_dir=root,
        pipeline_name="cli_join",
        run_id="join",
        settings=Settings(),
    )

    try:
        df_l = _read_join_side(
            p_left,
            sheet=left_sheet,
            table=left_table,
            skip_rows=left_skip_rows,
            separator=left_sep,
            encoding=encoding,
            as_strings=as_strings,
        )
        df_r = _read_join_side(
            p_right,
            sheet=right_sheet,
            table=right_table,
            skip_rows=right_skip_rows,
            separator=right_sep,
            encoding=encoding,
            as_strings=as_strings,
        )
        if clean_columns:
            df_l = clean_columns_fn(df_l, ctx)
            df_r = clean_columns_fn(df_r, ctx)

        result = join_dataframes(
            df_l,
            df_r,
            how=how,
            on=_parse_csv_arg(on),
            left_on=_parse_csv_arg(left_on),
            right_on=_parse_csv_arg(right_on),
            left_columns=_parse_csv_arg(left_cols),
            right_columns=_parse_csv_arg(right_cols),
            normalize_keys=normalize_keys,
            strip_accents=strip_accents,
            suffix=suffix,
        )
        unmatched = compute_join_unmatched(
            df_l,
            df_r,
            how=how,
            on=_parse_csv_arg(on),
            left_on=_parse_csv_arg(left_on),
            right_on=_parse_csv_arg(right_on),
            normalize_keys=normalize_keys,
            strip_accents=strip_accents,
        )
    except (PbiCliError, Exception) as exc:
        console.print(f"[red]Join failed:[/red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc

    diag = format_join_diagnostic(
        how=how,
        left_label=p_left.name,
        right_label=p_right.name,
        left_rows=df_l.height,
        right_rows=df_r.height,
        result_rows=result.height,
        unmatched=unmatched,
    )
    console.print(f"[bold]Join:[/bold] {escape(diag)} ({result.width} kolumn)", soft_wrap=True)

    if output is not None:
        target = output.expanduser()
        if not target.is_absolute():
            target = (Path.cwd() / target).resolve()
        ext = target.suffix.lower()
        try:
            if ext == ".csv":
                write_csv(result, target, ctx, separator=";", encoding="utf-8-sig")
            elif ext == ".parquet":
                write_parquet(result, target, ctx)
            elif ext == ".json":
                write_json(result, target, ctx)
            elif ext in {".sqlite", ".db"}:
                write_sqlite(
                    result,
                    target,
                    ctx,
                    table=output_table or "joined_data",
                    if_exists=if_exists,
                )
            else:
                tbl = output_table or target.stem
                write_xlsx(result, target, ctx, sheet_name=tbl, table_name=tbl)
        except (PbiCliError, Exception) as exc:
            console.print(f"[red]Failed to write output:[/red] {escape(str(exc))}")
            raise typer.Exit(code=1) from exc
        print_generated_files(console, [target])

    if preview > 0 and result.height > 0:
        tbl_view = Table(title=f"Preview (first {min(preview, result.height)} rows)")
        for col in result.columns:
            tbl_view.add_column(escape(col), overflow="fold")
        for row in result.head(preview).iter_rows():
            tbl_view.add_row(*["" if v is None else escape(str(v)) for v in row])
        console.print()
        console.print(tbl_view)
