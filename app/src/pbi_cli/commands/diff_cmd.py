"""`pbi diff` — compare two Excel/CSV/Parquet files (schema, rows, and key-based value diffs)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import polars as pl
import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from pbi_cli.connectors.local_file import read_single_file
from pbi_cli.context import PbiCliError
from pbi_cli.reporting import format_missing_input_message

console = Console()


def _read_for_diff(
    path: Path,
    *,
    sheet: str | None,
    skip_rows: int,
    separator: str,
    encoding: str,
) -> pl.DataFrame:
    opts: dict[str, object] = {"as_strings": True}
    suffix = path.suffix.lower()
    if suffix in {".xlsx", ".xlsm"}:
        if sheet is not None:
            opts["sheet_name"] = int(sheet) if sheet.isdigit() else sheet
        opts["skip_rows"] = skip_rows
    elif suffix in {".csv", ".tsv"}:
        opts["separator"] = "\t" if suffix == ".tsv" and separator == "," else separator
        opts["encoding"] = encoding
        opts["skip_rows"] = skip_rows
    else:
        opts = {}
    return read_single_file(path, **opts)


def diff_files(
    before: Annotated[Path, typer.Argument(help="Original / baseline file (CSV, XLSX, Parquet).")],
    after: Annotated[Path, typer.Argument(help="Transformed / new file (CSV, XLSX, Parquet).")],
    key: Annotated[
        str | None,
        typer.Option("--key", "-k", help="Comma-separated key column(s) for row-level value diff."),
    ] = None,
    left_sheet: Annotated[str | None, typer.Option(help="Sheet name/index for `before`.")] = None,
    right_sheet: Annotated[str | None, typer.Option(help="Sheet name/index for `after`.")] = None,
    left_skip_rows: Annotated[int, typer.Option(help="Skip rows for `before`.")] = 0,
    right_skip_rows: Annotated[int, typer.Option(help="Skip rows for `after`.")] = 0,
    separator: Annotated[str, typer.Option(help="CSV delimiter.")] = ";",
    encoding: Annotated[str, typer.Option(help="CSV encoding.")] = "utf-8-sig",
    limit: Annotated[int, typer.Option(help="Max sample changed cells to display.")] = 20,
) -> None:
    """Compare two data files to verify ID replacements, row counts, and schema changes."""
    p_before = before.expanduser().resolve()
    p_after = after.expanduser().resolve()
    for raw_p, resolved_p, lbl in (
        (before, p_before, "pliku źródłowego (before)"),
        (after, p_after, "pliku docelowego (after)"),
    ):
        if not resolved_p.is_file():
            console.print(
                f"[red]{escape(format_missing_input_message(raw_p, Path.cwd(), label=lbl))}[/red]",
                soft_wrap=True,
            )
            raise typer.Exit(code=1)

    try:
        df_l = _read_for_diff(
            p_before,
            sheet=left_sheet,
            skip_rows=left_skip_rows,
            separator=separator,
            encoding=encoding,
        )
        df_r = _read_for_diff(
            p_after,
            sheet=right_sheet,
            skip_rows=right_skip_rows,
            separator=separator,
            encoding=encoding,
        )
    except (PbiCliError, Exception) as exc:
        console.print(f"[red]Failed to read files:[/red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc

    added_cols = [c for c in df_r.columns if c not in df_l.columns]
    removed_cols = [c for c in df_l.columns if c not in df_r.columns]
    common_cols = [c for c in df_r.columns if c in df_l.columns]

    console.print(f"[bold]Before:[/bold] {p_before.name} ({df_l.height} rows × {df_l.width} cols)")
    console.print(f"[bold]After: [/bold] {p_after.name} ({df_r.height} rows × {df_r.width} cols)")
    console.print(
        f"Row delta: [cyan]{df_r.height - df_l.height:+d}[/cyan] | "
        f"Common cols: {len(common_cols)} | "
        f"Added: [green]{added_cols or 'none'}[/green] | "
        f"Removed: [yellow]{removed_cols or 'none'}[/yellow]"
    )

    if not key:
        return

    keys = [k.strip() for k in key.split(",") if k.strip()]
    for side_name, frame in (("before", df_l), ("after", df_r)):
        missing = [k for k in keys if k not in frame.columns]
        if missing:
            console.print(f"[red]Key column(s) {missing} not found in {side_name} file.[/red]")
            raise typer.Exit(code=1)

    norm_l = df_l.with_columns(
        [pl.col(c).cast(pl.String).str.strip_chars().alias(c) for c in common_cols]
    )
    norm_r = df_r.with_columns(
        [pl.col(c).cast(pl.String).str.strip_chars().alias(c) for c in common_cols]
    )

    if norm_l.select(keys).n_unique() < norm_l.height:
        console.print(
            "[yellow]Warning: duplicate keys in `before`; using first occurrence.[/yellow]"
        )
        norm_l = norm_l.unique(subset=keys, keep="first", maintain_order=True)
    if norm_r.select(keys).n_unique() < norm_r.height:
        console.print(
            "[yellow]Warning: duplicate keys in `after`; using first occurrence.[/yellow]"
        )
        norm_r = norm_r.unique(subset=keys, keep="first", maintain_order=True)

    only_left = norm_l.join(norm_r.select(keys), on=keys, how="anti")
    only_right = norm_r.join(norm_l.select(keys), on=keys, how="anti")
    compare_cols = [c for c in common_cols if c not in keys]

    joined = norm_l.select(keys + compare_cols).join(
        norm_r.select(keys + compare_cols),
        on=keys,
        how="inner",
        suffix="__after",
    )

    per_col_changes: dict[str, int] = {}
    samples: list[tuple[str, str, str, str]] = []

    for col in compare_cols:
        left_c = pl.col(col).fill_null("")
        right_c = pl.col(f"{col}__after").fill_null("")
        changed = joined.filter(left_c != right_c)
        if changed.height > 0:
            per_col_changes[col] = changed.height
            if len(samples) < limit:
                need = limit - len(samples)
                for row in changed.select(keys + [col, f"{col}__after"]).head(need).iter_rows():
                    key_str = " | ".join(str(v) for v in row[: len(keys)])
                    before_v = "" if row[-2] is None else str(row[-2])
                    after_v = "" if row[-1] is None else str(row[-1])
                    samples.append((key_str, col, before_v, after_v))

    console.print(
        f"\nKey [cyan]{keys}[/cyan]: "
        f"[green]+{only_right.height} added[/green], "
        f"[red]-{only_left.height} removed[/red], "
        f"{joined.height} matched keys"
    )

    if not per_col_changes:
        console.print("[green]No value changes across common columns on matched keys.[/green]")
        return

    summary = ", ".join(f"{c}: {n}" for c, n in per_col_changes.items())
    console.print(f"Changed cells per column: {summary}\n")

    diff_tbl = Table(title=f"Sample Value Changes (showing {len(samples)})")
    diff_tbl.add_column("Key", style="cyan")
    diff_tbl.add_column("Column")
    diff_tbl.add_column("Before", style="yellow")
    diff_tbl.add_column("After", style="green")
    for k_str, col, old_v, new_v in samples:
        diff_tbl.add_row(escape(k_str), escape(col), escape(old_v), escape(new_v))
    console.print(diff_tbl)
