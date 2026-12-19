"""`pbi db` — local file-based SQLite warehouse (import, SQL query/views, export for Power BI)."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Annotated

import polars as pl
import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from pbi_cli.config import find_project_root, load_settings, parse_param_overrides
from pbi_cli.connectors.database import (
    _cursor_to_dataframe,
    inspect_sqlite_metadata,
    read_sqlite_table,
)
from pbi_cli.connectors.local_file import (
    expand_local_paths,
    inspect_excel_metadata,
    read_local_files,
    read_single_file,
)
from pbi_cli.context import ConfigError, PbiCliError, RunContext
from pbi_cli.io_utils import resolve_path
from pbi_cli.reporting import format_missing_input_message, print_generated_files
from pbi_cli.transforms.builtin import _slugify_column
from pbi_cli.transforms.builtin import clean_columns as clean_columns_fn
from pbi_cli.writers.builtin import (
    _quote_sql_ident,
    write_csv,
    write_parquet,
    write_sqlite,
    write_xlsx,
    write_xlsx_multisheet,
)

console = Console()
db_app = typer.Typer(
    help="Manage a local SQLite database (import Excel/CSV, query SQL, export for Power BI).",
    no_args_is_help=True,
)


def _resolve_db_path(db: Path | None) -> tuple[Path, Path, RunContext]:
    root = find_project_root()
    settings, env = load_settings(root)
    db_path = (
        resolve_path(db, Path.cwd())
        if db is not None
        else resolve_path(settings.pbi_sqlite_path, root)
    )
    ctx = RunContext(
        project_root=root,
        pipeline_dir=root,
        pipeline_name="db_cli",
        run_id="db",
        settings=settings,
        env=env,
    )
    return root, db_path, ctx


def _export_dataframe(
    df: pl.DataFrame,
    base_name: str,
    dest: Path,
    fmt: str,
    ctx: RunContext,
    *,
    separator: str,
    encoding: str,
) -> list[Path]:
    fmt_norm = fmt.lower()
    if fmt_norm not in {"xlsx", "csv", "both", "parquet"}:
        raise ConfigError(f"Unsupported export format '{fmt}'. Use: xlsx, csv, both, parquet.")

    written: list[Path] = []
    if dest.suffix and fmt_norm != "both":
        ext = dest.suffix.lower().lstrip(".")
        if ext == "csv":
            write_csv(df, dest, ctx, separator=separator, encoding=encoding)
        elif ext == "parquet":
            write_parquet(df, dest, ctx)
        else:
            write_xlsx(df, dest, ctx, sheet_name=base_name, table_name=base_name)
        written.append(dest)
        return written

    out_dir = dest.parent if dest.suffix else dest
    stem = dest.stem if dest.suffix else base_name
    out_dir.mkdir(parents=True, exist_ok=True)

    if fmt_norm in {"xlsx", "both"}:
        xlsx_path = out_dir / f"{stem}.xlsx"
        write_xlsx(df, xlsx_path, ctx, sheet_name=base_name, table_name=base_name)
        written.append(xlsx_path)
    if fmt_norm in {"csv", "both"}:
        csv_path = out_dir / f"{stem}.csv"
        write_csv(df, csv_path, ctx, separator=separator, encoding=encoding)
        written.append(csv_path)
    if fmt_norm == "parquet":
        pq_path = out_dir / f"{stem}.parquet"
        write_parquet(df, pq_path, ctx)
        written.append(pq_path)
    return written


@db_app.command("tables")
def db_tables(
    db: Annotated[
        Path | None, typer.Option("--db", help="Path to SQLite file (defaults to PBI_SQLITE_PATH).")
    ] = None,
) -> None:
    """List all tables, views, row counts, columns, and indexes in a SQLite file."""
    _, db_path, _ = _resolve_db_path(db)
    if not db_path.is_file():
        console.print(f"[yellow]SQLite database not found yet:[/yellow] {db_path}")
        return

    entries = inspect_sqlite_metadata(db_path)
    if not entries:
        console.print(f"[yellow]Database is empty:[/yellow] {db_path}")
        return

    tbl = Table(title=f"SQLite: {db_path.name} ({db_path.stat().st_size / 1024:.1f} KB)")
    tbl.add_column("Name", style="cyan")
    tbl.add_column("Type")
    tbl.add_column("Rows", justify="right")
    tbl.add_column("Cols", justify="right")
    tbl.add_column("Indexes", style="dim")

    with sqlite3.connect(db_path) as conn:
        for entry in entries:
            name = entry["name"]
            q_name = _quote_sql_ident(name)
            cols = conn.execute(f"PRAGMA table_info({q_name})").fetchall()
            idxs = [
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name=? "
                    "AND name NOT LIKE 'sqlite_%'",
                    (name,),
                ).fetchall()
            ]
            tbl.add_row(
                name,
                entry["type"],
                str(entry["rows"]),
                str(len(cols)),
                ", ".join(idxs) if idxs else "-",
            )

    console.print(tbl)


@db_app.command("import")
def db_import(
    source: Annotated[
        str, typer.Argument(help="Excel (.xlsx/.xlsm), CSV/TSV, Parquet, JSON path or glob.")
    ],
    table: Annotated[
        str | None,
        typer.Option(
            "--table",
            "-t",
            help="Target SQLite table name (defaults to cleaned filename stem).",
        ),
    ] = None,
    db: Annotated[
        Path | None, typer.Option("--db", help="Path to SQLite file (defaults to PBI_SQLITE_PATH).")
    ] = None,
    if_exists: Annotated[
        str, typer.Option("--if-exists", help="replace (default), append, or fail.")
    ] = "replace",
    sheet: Annotated[
        str | None,
        typer.Option("--sheet", help="Excel sheet name, 0-based index, or '*' to union all."),
    ] = None,
    all_sheets_to_tables: Annotated[
        bool,
        typer.Option(
            "--all-sheets-to-tables",
            help="Import every sheet of an Excel workbook into its own SQLite table.",
        ),
    ] = False,
    excel_table: Annotated[
        str | None, typer.Option("--excel-table", help="Named Excel Table (ListObject) to read.")
    ] = None,
    skip_rows: Annotated[int, typer.Option("--skip-rows", help="Header skip rows.")] = 0,
    unmerge_cells: Annotated[
        bool, typer.Option("--unmerge-cells", help="Expand merged Excel cells.")
    ] = False,
    separator: Annotated[str, typer.Option("--sep", help="CSV delimiter.")] = ";",
    encoding: Annotated[str, typer.Option("--encoding", help="CSV text encoding.")] = "utf-8-sig",
    clean_columns: Annotated[
        bool,
        typer.Option("--clean-columns/--no-clean-columns", help="Normalize headers to snake_case."),
    ] = True,
    as_strings: Annotated[
        bool,
        typer.Option("--as-strings", help="Read columns as text (preserves leading zeros)."),
    ] = False,
    add_source_column: Annotated[
        str | None, typer.Option("--add-source-column", help="Add source filename column.")
    ] = None,
    index: Annotated[
        str | None,
        typer.Option("--index", help="Comma-separated column(s) to index in SQLite."),
    ] = None,
) -> None:
    """Import one or more Excel/CSV/Parquet files into table(s) inside a local SQLite database."""
    _, db_path, ctx = _resolve_db_path(db)
    matches = expand_local_paths(source, Path.cwd())
    if not matches:
        matches = expand_local_paths(source, ctx.project_root)
    if not matches:
        console.print(
            f"[red]{escape(format_missing_input_message(source, ctx.project_root))}[/red]",
            soft_wrap=True,
        )
        raise typer.Exit(code=1)

    idx_list = [c.strip() for c in index.split(",") if c.strip()] if index else None

    try:
        if all_sheets_to_tables:
            if len(matches) != 1 or matches[0].suffix.lower() not in {".xlsx", ".xlsm"}:
                raise ConfigError("--all-sheets-to-tables requires a single .xlsx/.xlsm workbook.")
            meta = inspect_excel_metadata(matches[0])
            prefix = f"{table}_" if table else ""
            summary = Table(title=f"Imported Sheets → {db_path.name}")
            summary.add_column("Sheet", style="dim")
            summary.add_column("SQLite Table", style="cyan")
            summary.add_column("Rows", justify="right")
            summary.add_column("Cols", justify="right")

            for sname in meta["sheets"]:
                df = read_single_file(
                    matches[0],
                    sheet_name=sname,
                    skip_rows=skip_rows,
                    unmerge_cells=unmerge_cells,
                    as_strings=as_strings,
                )
                if df.width == 0:
                    continue
                if clean_columns:
                    df = clean_columns_fn(df, ctx)
                target_tbl = f"{prefix}{_slugify_column(sname)}"
                write_sqlite(df, db_path, ctx, table=target_tbl, if_exists=if_exists)
                summary.add_row(sname, target_tbl, str(df.height), str(df.width))
            console.print(summary)
            return

        first_ext = matches[0].suffix.lower()
        read_opts: dict[str, object] = {}
        if first_ext in {".xlsx", ".xlsm"}:
            if sheet is not None:
                read_opts["sheet_name"] = int(sheet) if sheet.isdigit() else sheet
            if excel_table is not None:
                read_opts["table_name"] = excel_table
            read_opts["skip_rows"] = skip_rows
            read_opts["unmerge_cells"] = unmerge_cells
            read_opts["as_strings"] = as_strings
        elif first_ext in {".csv", ".tsv"}:
            read_opts["separator"] = "\t" if first_ext == ".tsv" and separator == ";" else separator
            read_opts["encoding"] = encoding
            read_opts["skip_rows"] = skip_rows
            read_opts["as_strings"] = as_strings

        df = read_local_files(
            matches, add_source_column=add_source_column, **read_opts
        )
        if clean_columns:
            df = clean_columns_fn(df, ctx)

        target_tbl = table or _slugify_column(matches[0].stem)
        write_sqlite(
            df,
            db_path,
            ctx,
            table=target_tbl,
            if_exists=if_exists,
            indexes=idx_list,
        )
    except (PbiCliError, Exception) as exc:
        console.print(f"[red]SQLite import failed:[/red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[green]Imported[/green] {len(matches)} file(s) → "
        f"[cyan]{db_path.name}::{target_tbl}[/cyan] ({df.height} rows × {df.width} cols)"
    )


@db_app.command("export")
def db_export(
    table: Annotated[
        str | None, typer.Option("--table", "-t", help="SQLite table or view name to export.")
    ] = None,
    query: Annotated[
        str | None, typer.Option("--query", "-q", help="Custom SQL SELECT query to export.")
    ] = None,
    query_file: Annotated[
        Path | None, typer.Option("--query-file", help="Path to a .sql file to execute and export.")
    ] = None,
    export_all: Annotated[
        bool, typer.Option("--all", help="Export all tables/views from the SQLite database.")
    ] = False,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Destination file or directory (defaults to data/03_curated/sqlite/).",
        ),
    ] = None,
    fmt: Annotated[
        str,
        typer.Option(
            "--format",
            "-f",
            help="Power BI output format: xlsx (default), csv, both (xlsx+csv), or parquet.",
        ),
    ] = "xlsx",
    single_workbook: Annotated[
        Path | None,
        typer.Option(
            "--single-workbook",
            help="With --all (or comma-separated --table), write all tables into ONE .xlsx file.",
        ),
    ] = None,
    db: Annotated[
        Path | None, typer.Option("--db", help="Path to SQLite file (defaults to PBI_SQLITE_PATH).")
    ] = None,
    param: Annotated[
        list[str] | None, typer.Option("--param", "-p", help="Bound SQL parameter as key=value.")
    ] = None,
    separator: Annotated[str, typer.Option("--sep", help="CSV delimiter.")] = ";",
    encoding: Annotated[str, typer.Option("--encoding", help="CSV encoding.")] = "utf-8-sig",
) -> None:
    """Export SQLite table(s), views, or SQL query results to Excel/CSV ready for Power BI."""
    root, db_path, ctx = _resolve_db_path(db)
    if not db_path.is_file():
        console.print(f"[red]SQLite database not found:[/red] {db_path}")
        raise typer.Exit(code=1)

    modes = sum(bool(x) for x in (table, query, query_file, export_all))
    if modes != 1:
        console.print(
            "[red]Specify exactly one of:[/red] --table, --query, --query-file, or --all."
        )
        raise typer.Exit(code=1)

    dest = (
        resolve_path(output, Path.cwd())
        if output is not None
        else resolve_path(ctx.settings.pbi_default_output_dir, root) / "sqlite"
    )

    try:
        bind_params = parse_param_overrides(param or [])

        if export_all or (table and "," in table):
            if export_all:
                entries = inspect_sqlite_metadata(db_path)
                table_names = [e["name"] for e in entries]
            else:
                assert table is not None
                table_names = [t.strip() for t in table.split(",") if t.strip()]

            if not table_names:
                console.print(f"[yellow]No tables found in {db_path}.[/yellow]")
                return

            frames = {name: read_sqlite_table(db_path, name) for name in table_names}

            if single_workbook is not None:
                wb_path = resolve_path(single_workbook, Path.cwd())
                write_xlsx_multisheet(frames, wb_path)
                console.print(
                    f"[green]Wyeksportowano {len(frames)} tabel(e) do jednego skoroszytu "
                    "Excel:[/green]"
                )
                for name, df in frames.items():
                    console.print(f"  • {name}: {df.height} wiersz(y) × {df.width} kolumn")
                print_generated_files(console, [wb_path])
                return

            summary = Table(title=f"Exported from {db_path.name} ({fmt})")
            summary.add_column("Table", style="cyan")
            summary.add_column("Rows", justify="right")
            summary.add_column("Files", overflow="fold")
            exported_all: list[Path] = []
            for name, df in frames.items():
                files = _export_dataframe(
                    df, name, dest, fmt, ctx, separator=separator, encoding=encoding
                )
                exported_all.extend(files)
                summary.add_row(name, str(df.height), "\n".join(str(f) for f in files))
            console.print(summary)
            print_generated_files(console, exported_all)
            return

        if table is not None:
            df = read_sqlite_table(db_path, table)
            base_name = table
        else:
            sql_text = (
                resolve_path(query_file, Path.cwd()).read_text(encoding="utf-8")
                if query_file is not None
                else str(query)
            )
            base_name = query_file.stem if query_file is not None else "query_result"
            with sqlite3.connect(db_path) as conn:
                cur = conn.execute(sql_text, bind_params)
                cols = [d[0] for d in (cur.description or [])]
                rows = cur.fetchall()
            df = _cursor_to_dataframe(cols, rows)

        files = _export_dataframe(
            df, base_name, dest, fmt, ctx, separator=separator, encoding=encoding
        )
    except (PbiCliError, Exception) as exc:
        console.print(f"[red]SQLite export failed:[/red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[green]Wyeksportowano[/green] {df.height} wiersz(y) × {df.width} kolumn z {db_path.name}."
    )
    print_generated_files(console, files)


@db_app.command("query")
def db_query(
    sql: Annotated[str | None, typer.Option("--sql", "-q", help="SQL query to run.")] = None,
    sql_file: Annotated[
        Path | None, typer.Option("--sql-file", help="Path to a .sql file.")
    ] = None,
    db: Annotated[
        Path | None, typer.Option("--db", help="Path to SQLite file (defaults to PBI_SQLITE_PATH).")
    ] = None,
    param: Annotated[
        list[str] | None, typer.Option("--param", "-p", help="Bound SQL parameter as key=value.")
    ] = None,
    create_view: Annotated[
        str | None,
        typer.Option("--create-view", help="Save this SELECT query as a reusable SQLite VIEW."),
    ] = None,
    into_table: Annotated[
        str | None,
        typer.Option("--into-table", help="Materialize query results into a SQLite table."),
    ] = None,
    if_exists: Annotated[
        str, typer.Option("--if-exists", help="For --into-table: replace, append, or fail.")
    ] = "replace",
    export: Annotated[
        Path | None,
        typer.Option("--export", "-o", help="Export result directly to .xlsx, .csv, or .parquet."),
    ] = None,
    limit: Annotated[int, typer.Option("--limit", help="Preview rows to show in terminal.")] = 20,
) -> None:
    """Run SQL against local SQLite: preview, save as a VIEW/TABLE, or export for Power BI."""
    _, db_path, ctx = _resolve_db_path(db)
    if not db_path.is_file():
        console.print(f"[red]SQLite database not found:[/red] {db_path}")
        raise typer.Exit(code=1)

    if bool(sql) == bool(sql_file):
        console.print("[red]Provide exactly one of --sql or --sql-file.[/red]")
        raise typer.Exit(code=1)

    try:
        bind_params = parse_param_overrides(param or [])
        query_text = (
            resolve_path(sql_file, Path.cwd()).read_text(encoding="utf-8")
            if sql_file is not None
            else str(sql)
        ).strip().rstrip(";")

        with sqlite3.connect(db_path) as conn:
            if create_view:
                q_view = _quote_sql_ident(create_view)
                conn.execute(f"DROP VIEW IF EXISTS {q_view}")
                conn.execute(f"CREATE VIEW {q_view} AS {query_text}")
                conn.commit()
                console.print(f"[green]Created view:[/green] {db_path.name}::{create_view}")
                cur = conn.execute(f"SELECT * FROM {q_view}")
            else:
                cur = conn.execute(query_text, bind_params)
            cols = [d[0] for d in (cur.description or [])]
            rows = cur.fetchall()
            df = _cursor_to_dataframe(cols, rows)

        if into_table:
            write_sqlite(df, db_path, ctx, table=into_table, if_exists=if_exists)
            console.print(
                f"[green]Materialized table:[/green] {db_path.name}::{into_table} "
                f"({df.height} rows)"
            )

        if export is not None:
            target = resolve_path(export, Path.cwd())
            files = _export_dataframe(
                df,
                into_table or create_view or target.stem,
                target,
                target.suffix.lstrip(".") or "xlsx",
                ctx,
                separator=";",
                encoding="utf-8-sig",
            )
            for f in files:
                console.print(f"[green]Exported:[/green] {f}")
    except (PbiCliError, Exception) as exc:
        console.print(f"[red]SQLite query failed:[/red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc

    console.print(f"Result: [cyan]{df.height}[/cyan] rows × [cyan]{df.width}[/cyan] columns")
    if limit > 0 and df.height > 0:
        preview = Table(title=f"Preview (first {min(limit, df.height)} rows)")
        for col in df.columns:
            preview.add_column(escape(col), overflow="fold")
        for row in df.head(limit).iter_rows():
            preview.add_row(*["" if v is None else escape(str(v)) for v in row])
        console.print(preview)


@db_app.command("drop")
def db_drop(
    table: Annotated[str, typer.Option("--table", "-t", help="Table or view name to drop.")],
    db: Annotated[
        Path | None, typer.Option("--db", help="Path to SQLite file (defaults to PBI_SQLITE_PATH).")
    ] = None,
    view: Annotated[bool, typer.Option("--view", help="Drop a VIEW instead of a TABLE.")] = False,
) -> None:
    """Drop a table or view from a local SQLite database."""
    _, db_path, _ = _resolve_db_path(db)
    if not db_path.is_file():
        console.print(f"[red]SQLite database not found:[/red] {db_path}")
        raise typer.Exit(code=1)

    kind = "VIEW" if view else "TABLE"
    try:
        q_name = _quote_sql_ident(table)
        with sqlite3.connect(db_path) as conn:
            conn.execute(f"DROP {kind} IF EXISTS {q_name}")
            conn.commit()
    except (PbiCliError, Exception) as exc:
        console.print(f"[red]Failed to drop {kind.lower()}:[/red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc

    console.print(f"[green]Dropped {kind.lower()}:[/green] {db_path.name}::{table}")
