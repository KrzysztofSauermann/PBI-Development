"""`pbi profile` — generate a self-contained offline HTML data profiling report."""

from __future__ import annotations

import html
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import polars as pl
import typer
from rich.console import Console
from rich.markup import escape

from pbi_cli.config import find_project_root
from pbi_cli.connectors.database import inspect_sqlite_metadata, read_sqlite_table
from pbi_cli.connectors.local_file import read_single_file
from pbi_cli.context import PbiCliError
from pbi_cli.io_utils import atomic_write_path, resolve_path
from pbi_cli.reporting import format_missing_input_message, print_generated_files

console = Console()

_HTML_CSS = """
:root {
  --bg: #0f172a; --surface: #1e293b; --surface2: #0b1220;
  --text: #e2e8f0; --muted: #94a3b8; --border: #334155;
  --accent: #38bdf8; --ok: #22c55e; --warn: #f59e0b; --bad: #ef4444;
}
* { box-sizing: border-box; }
body {
  margin: 0; padding: 24px; background: var(--bg); color: var(--text);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  line-height: 1.45;
}
header { margin-bottom: 24px; border-bottom: 1px solid var(--border); padding-bottom: 14px; }
h1 { margin: 0 0 6px; font-size: 1.4rem; }
h2 { margin: 28px 0 12px; font-size: 1.15rem; color: var(--accent); }
.meta { color: var(--muted); font-size: 0.9rem; }
.cards {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 12px; margin: 14px 0 18px;
}
.card {
  background: var(--surface); border: 1px solid var(--border);
  border-radius: 10px; padding: 12px 14px;
}
.card .label {
  color: var(--muted); font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.04em;
}
.card .val { font-size: 1.35rem; font-weight: 700; margin-top: 4px; }
table {
  width: 100%; border-collapse: collapse; background: var(--surface);
  border-radius: 10px; overflow: hidden; margin-bottom: 18px; font-size: 0.88rem;
}
th, td {
  padding: 8px 10px; border-bottom: 1px solid var(--border);
  text-align: left; vertical-align: top;
}
th { background: var(--surface2); color: var(--muted); font-weight: 600; }
tr:last-child td { border-bottom: none; }
.bar-wrap {
  width: 90px; height: 8px; background: var(--surface2); border-radius: 99px;
  overflow: hidden; display: inline-block; vertical-align: middle; margin-right: 6px;
}
.bar { height: 100%; background: var(--ok); }
.bar.warn { background: var(--warn); }
.bar.bad { background: var(--bad); }
.pill {
  display: inline-block; padding: 1px 7px; border-radius: 99px; background: var(--surface2);
  border: 1px solid var(--border); font-size: 0.78rem; margin: 1px 3px 1px 0;
}
.sample-wrap { overflow-x: auto; }
code { color: var(--accent); }
"""


def _render_dataset_section(title: str, df: pl.DataFrame, sample_rows: int) -> str:
    rows_n = df.height
    cols_n = df.width
    total_cells = max(rows_n * cols_n, 1)
    total_nulls = sum(df[c].null_count() for c in df.columns)
    null_pct = (total_nulls / total_cells) * 100 if rows_n and cols_n else 0.0
    dupes = rows_n - df.unique().height if rows_n and cols_n else 0

    col_rows: list[str] = []
    for col in df.columns:
        s = df[col]
        nulls = s.null_count()
        pct = (nulls / rows_n * 100) if rows_n else 0.0
        bar_cls = "bad" if pct >= 50 else ("warn" if pct > 0 else "")
        n_unique = s.n_unique()

        stats_parts: list[str] = []
        non_null = s.drop_nulls()
        if non_null.len() > 0:
            if s.dtype.is_numeric():
                stats_parts.append(f"min={non_null.min()}")
                stats_parts.append(f"max={non_null.max()}")
                mean_v = non_null.mean()
                if isinstance(mean_v, (int, float)):
                    stats_parts.append(f"avg={mean_v:.2f}")
            elif s.dtype in {pl.Date} or isinstance(s.dtype, pl.Datetime):
                stats_parts.append(f"min={non_null.min()}")
                stats_parts.append(f"max={non_null.max()}")

        top_pills = ""
        if non_null.len() > 0:
            vc = (
                non_null.cast(pl.String)
                .value_counts(sort=True)
                .head(4)
                .iter_rows()
            )
            top_pills = "".join(
                f'<span class="pill">{html.escape(str(v)[:28])} ({cnt})</span>' for v, cnt in vc
            )

        col_rows.append(
            "<tr>"
            f"<td><code>{html.escape(col)}</code></td>"
            f"<td>{html.escape(str(s.dtype))}</td>"
            f'<td><span class="bar-wrap"><span class="bar {bar_cls}" '
            f'style="width:{min(pct, 100):.1f}%"></span></span>{nulls} ({pct:.1f}%)</td>'
            f"<td>{n_unique}</td>"
            f"<td>{html.escape(', '.join(stats_parts)) or '-'}</td>"
            f"<td>{top_pills or '-'}</td>"
            "</tr>"
        )

    sample_html = ""
    if sample_rows > 0 and rows_n > 0:
        head_df = df.head(sample_rows)
        ths = "".join(f"<th>{html.escape(c)}</th>" for c in head_df.columns)
        trs = []
        for row in head_df.iter_rows():
            tds = "".join(
                f"<td>{'' if v is None else html.escape(str(v)[:60])}</td>" for v in row
            )
            trs.append(f"<tr>{tds}</tr>")
        sample_html = (
            f'<div class="sample-wrap"><table><thead><tr>{ths}</tr></thead>'
            f"<tbody>{''.join(trs)}</tbody></table></div>"
        )

    return f"""
<section>
  <h2>{html.escape(title)}</h2>
  <div class="cards">
    <div class="card">
      <div class="label">Rows</div><div class="val">{rows_n:,}</div>
    </div>
    <div class="card">
      <div class="label">Columns</div><div class="val">{cols_n}</div>
    </div>
    <div class="card">
      <div class="label">Null cells</div><div class="val">{null_pct:.1f}%</div>
    </div>
    <div class="card">
      <div class="label">Exact dupes</div><div class="val">{dupes:,}</div>
    </div>
  </div>
  <table>
    <thead>
      <tr>
        <th>Column</th><th>Type</th><th>Nulls</th>
        <th>Unique</th><th>Range / Avg</th><th>Top values</th>
      </tr>
    </thead>
    <tbody>{''.join(col_rows)}</tbody>
  </table>
  {sample_html}
</section>
"""


def profile_data(
    path: Annotated[
        Path, typer.Argument(help="CSV, XLSX/XLSM, Parquet, JSON, or SQLite file to profile.")
    ],
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Output HTML path (defaults to data/02_staging/profile_<stem>.html).",
        ),
    ] = None,
    sheet: Annotated[str | None, typer.Option(help="Excel sheet name or index.")] = None,
    table: Annotated[str | None, typer.Option(help="Excel Table or SQLite table name.")] = None,
    skip_rows: Annotated[int, typer.Option(help="Rows to skip before header.")] = 0,
    separator: Annotated[str, typer.Option("--sep", help="CSV delimiter.")] = ";",
    encoding: Annotated[str, typer.Option(help="CSV text encoding.")] = "utf-8-sig",
    sample_rows: Annotated[int, typer.Option(help="Sample preview rows per table.")] = 10,
) -> None:
    """Generate a self-contained offline HTML data quality & profiling report."""
    root = find_project_root()
    target_src = path.expanduser().resolve()
    if not target_src.is_file():
        console.print(
            f"[red]{escape(format_missing_input_message(path, Path.cwd()))}[/red]",
            soft_wrap=True,
        )
        raise typer.Exit(code=1)

    out_path = (
        resolve_path(output, Path.cwd())
        if output is not None
        else root / "data" / "02_staging" / f"profile_{target_src.stem}.html"
    )

    datasets: dict[str, pl.DataFrame] = {}
    suffix = target_src.suffix.lower()
    try:
        if suffix in {".sqlite", ".db"}:
            if table:
                datasets[table] = read_sqlite_table(target_src, table)
            else:
                entries = inspect_sqlite_metadata(target_src)
                for entry in entries:
                    datasets[entry["name"]] = read_sqlite_table(target_src, entry["name"])
        else:
            opts: dict[str, object] = {}
            if suffix in {".xlsx", ".xlsm"}:
                if sheet is not None:
                    opts["sheet_name"] = int(sheet) if sheet.isdigit() else sheet
                if table is not None:
                    opts["table_name"] = table
                opts["skip_rows"] = skip_rows
            elif suffix in {".csv", ".tsv"}:
                opts["separator"] = "\t" if suffix == ".tsv" and separator == ";" else separator
                opts["encoding"] = encoding
                opts["skip_rows"] = skip_rows
            datasets[table or target_src.name] = read_single_file(target_src, **opts)
    except (PbiCliError, Exception) as exc:
        console.print(f"[red]Profile failed:[/red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc

    generated_at = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    sections = "\n".join(
        _render_dataset_section(name, df, sample_rows=sample_rows)
        for name, df in datasets.items()
    )
    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Profile: {html.escape(target_src.name)}</title>
  <style>{_HTML_CSS}</style>
</head>
<body>
  <header>
    <h1>Data Profile: {html.escape(target_src.name)}</h1>
    <div class="meta">
      Source: {html.escape(str(target_src))} · Generated: {generated_at} · Tables: {len(datasets)}
    </div>
  </header>
  {sections}
</body>
</html>
"""
    with atomic_write_path(out_path) as tmp:
        tmp.write_text(doc, encoding="utf-8")

    print_generated_files(console, [out_path])
    console.print("Otwórz plik w przeglądarce (Edge/Chrome/Safari) lub VS Code Simple Browser.")
