"""Local filesystem connector supporting CSV, Excel, Parquet, JSON, and globs."""

from __future__ import annotations

import glob
import io
import re
from pathlib import Path
from typing import Any

import openpyxl
import polars as pl
from openpyxl.utils import range_boundaries

from pbi_cli.context import ConfigError, RunContext
from pbi_cli.registry import register_connector
from pbi_cli.reporting import format_missing_input_message

_GLOB_CHARS = set("*?[")


def _has_glob(pattern: str) -> bool:
    return any(ch in pattern for ch in _GLOB_CHARS)


def _dedupe_headers(raw_headers: list[Any]) -> list[str]:
    counts: dict[str, int] = {}
    headers: list[str] = []
    for idx, cell in enumerate(raw_headers, start=1):
        base = str(cell).strip() if cell is not None and str(cell).strip() != "" else f"col_{idx}"
        seen = counts.get(base, 0) + 1
        counts[base] = seen
        headers.append(base if seen == 1 else f"{base}_{seen}")
    return headers


def _rows_to_dataframe(
    rows: list[list[Any]],
    *,
    has_header: bool = True,
    as_strings: bool = False,
    drop_empty_rows: bool = True,
    drop_empty_cols: bool = True,
) -> pl.DataFrame:
    if drop_empty_rows:
        rows = [r for r in rows if any(v is not None and str(v).strip() != "" for v in r)]
    if not rows:
        return pl.DataFrame()

    width = max(len(r) for r in rows)
    padded = [list(r) + [None] * (width - len(r)) for r in rows]

    if drop_empty_cols:
        keep_idx = [
            i
            for i in range(width)
            if any(row[i] is not None and str(row[i]).strip() != "" for row in padded)
        ]
        padded = [[row[i] for i in keep_idx] for row in padded]
        if not keep_idx:
            return pl.DataFrame()

    if has_header:
        headers = _dedupe_headers(padded[0])
        data_rows = padded[1:]
    else:
        headers = [f"col_{i}" for i in range(1, len(padded[0]) + 1)]
        data_rows = padded

    if not data_rows:
        schema = {h: pl.String for h in headers}
        return pl.DataFrame(schema=schema)

    series_list: list[pl.Series] = []
    for col_idx, name in enumerate(headers):
        values = [row[col_idx] for row in data_rows]
        if as_strings:
            str_vals = [None if v is None else str(v) for v in values]
            series_list.append(pl.Series(name, str_vals, dtype=pl.String))
            continue
        try:
            series_list.append(pl.Series(name, values))
        except TypeError:
            str_vals = [None if v is None else str(v) for v in values]
            series_list.append(pl.Series(name, str_vals, dtype=pl.String))

    return pl.DataFrame(series_list)


def _unmerge_sheet(ws: Any) -> None:
    for merged_range in list(ws.merged_cells.ranges):
        min_col, min_row, max_col, max_row = merged_range.bounds
        top_left = ws.cell(row=min_row, column=min_col).value
        ws.unmerge_cells(str(merged_range))
        for r in range(min_row, max_row + 1):
            for c in range(min_col, max_col + 1):
                ws.cell(row=r, column=c, value=top_left)


def inspect_excel_metadata(path: Path) -> dict[str, Any]:
    """Return sheet names and named Excel tables for an `.xlsx`/`.xlsm` workbook."""
    wb = openpyxl.load_workbook(path, data_only=True, read_only=False)
    try:
        tables: list[dict[str, str]] = []
        for ws in wb.worksheets:
            for tbl in ws.tables.values():
                tables.append({"sheet": ws.title, "name": tbl.name, "ref": tbl.ref})
        return {"sheets": list(wb.sheetnames), "tables": tables}
    finally:
        wb.close()


def _read_excel_file(
    path: Path,
    *,
    sheet_name: str | int | list[str] = 0,
    table_name: str | None = None,
    skip_rows: int = 0,
    has_header: bool = True,
    unmerge_cells: bool = False,
    as_strings: bool = False,
    exclude_sheets: list[str] | None = None,
    sheet_regex: str | None = None,
    add_sheet_column: str | None = None,
    drop_empty_rows: bool = True,
    drop_empty_cols: bool = True,
) -> pl.DataFrame:
    need_full_mode = bool(unmerge_cells or table_name)
    wb = openpyxl.load_workbook(path, data_only=True, read_only=not need_full_mode)
    try:
        if table_name:
            for ws in wb.worksheets:
                if table_name in ws.tables:
                    if unmerge_cells:
                        _unmerge_sheet(ws)
                    min_c, min_r, max_c, max_r = range_boundaries(ws.tables[table_name].ref)
                    rows = [
                        list(r)
                        for r in ws.iter_rows(
                            min_row=min_r,
                            max_row=max_r,
                            min_col=min_c,
                            max_col=max_c,
                            values_only=True,
                        )
                    ]
                    df = _rows_to_dataframe(
                        rows,
                        has_header=has_header,
                        as_strings=as_strings,
                        drop_empty_rows=drop_empty_rows,
                        drop_empty_cols=drop_empty_cols,
                    )
                    if add_sheet_column:
                        df = df.with_columns(pl.lit(ws.title).alias(add_sheet_column))
                    return df
            raise ConfigError(f"Excel table '{table_name}' not found in {path}.")

        excluded = set(exclude_sheets or [])
        if sheet_name == "*":
            target_sheets = [s for s in wb.sheetnames if s not in excluded]
        elif isinstance(sheet_name, int):
            target_sheets = [wb.sheetnames[sheet_name]]
        elif isinstance(sheet_name, list):
            target_sheets = [s for s in sheet_name if s not in excluded]
        else:
            if sheet_name not in wb.sheetnames:
                raise ConfigError(
                    f"Sheet '{sheet_name}' not found in {path}. Available: {wb.sheetnames}"
                )
            target_sheets = [sheet_name]

        if sheet_regex:
            rx = re.compile(sheet_regex)
            target_sheets = [s for s in target_sheets if rx.search(s)]

        frames: list[pl.DataFrame] = []
        for sname in target_sheets:
            ws = wb[sname]
            if unmerge_cells:
                _unmerge_sheet(ws)
            rows = [
                list(r)
                for r in ws.iter_rows(min_row=int(skip_rows) + 1, values_only=True)
            ]
            df = _rows_to_dataframe(
                rows,
                has_header=has_header,
                as_strings=as_strings,
                drop_empty_rows=drop_empty_rows,
                drop_empty_cols=drop_empty_cols,
            )
            if add_sheet_column:
                df = df.with_columns(pl.lit(sname).alias(add_sheet_column))
            frames.append(df)

        if not frames:
            return pl.DataFrame()
        return frames[0] if len(frames) == 1 else pl.concat(frames, how="diagonal_relaxed")
    finally:
        wb.close()


def _read_csv_file(
    path: Path,
    *,
    separator: str = ",",
    encoding: str = "utf-8-sig",
    skip_rows: int = 0,
    has_header: bool = True,
    as_strings: bool = False,
    decimal_comma: bool = False,
    quote_char: str | None = '"',
    ignore_errors: bool = False,
    truncate_ragged_lines: bool = False,
) -> pl.DataFrame:
    norm_enc = encoding.lower().replace("-", "").replace("_", "")
    kwargs: dict[str, Any] = {
        "separator": separator,
        "skip_rows": int(skip_rows),
        "has_header": has_header,
        "decimal_comma": decimal_comma,
        "quote_char": quote_char,
        "ignore_errors": ignore_errors,
        "truncate_ragged_lines": truncate_ragged_lines,
        "infer_schema": not as_strings,
        "infer_schema_length": 0 if as_strings else 10_000,
    }
    if norm_enc in {"utf8", "utf8lossy"}:
        polars_enc = "utf8-lossy" if norm_enc == "utf8lossy" else "utf8"
        return pl.read_csv(path, encoding=polars_enc, **kwargs)

    decoded = path.read_text(encoding=encoding)
    return pl.read_csv(io.BytesIO(decoded.encode("utf-8")), encoding="utf8", **kwargs)


def read_single_file(path: Path, file_format: str | None = None, **options: Any) -> pl.DataFrame:
    """Read one local CSV, TSV, Excel, Parquet, JSON, or NDJSON file into Polars."""
    fmt = (file_format or path.suffix.lstrip(".")).lower()
    if fmt == "csv":
        return _read_csv_file(path, **options)
    if fmt == "tsv":
        opts = {"separator": "\t", **options}
        return _read_csv_file(path, **opts)
    if fmt in {"xlsx", "xlsm"}:
        return _read_excel_file(path, **options)
    if fmt == "parquet":
        return pl.read_parquet(path)
    if fmt == "json":
        return pl.read_json(path)
    if fmt in {"ndjson", "jsonl"}:
        return pl.read_ndjson(path)
    raise ConfigError(f"Unsupported file format '{fmt}' for {path}.")


def expand_local_paths(pattern: str, base_dir: Path) -> list[Path]:
    """Expand a single path or glob pattern, excluding temporary Office lock files (`~$`)."""
    expanded = str(Path(pattern).expanduser())
    if not Path(expanded).is_absolute():
        expanded = str(base_dir / expanded)

    if _has_glob(expanded):
        matches = [Path(p).resolve() for p in sorted(glob.glob(expanded, recursive=True))]
        return [p for p in matches if p.is_file() and not p.name.startswith("~$")]

    single = Path(expanded).resolve()
    return [single] if single.is_file() else []


def read_local_files(
    paths: list[Path],
    *,
    file_format: str | None = None,
    add_source_column: str | None = None,
    **options: Any,
) -> pl.DataFrame:
    """Read and vertically concatenate one or more local files."""
    if not paths:
        raise FileNotFoundError("No input files matched the requested path.")

    frames: list[pl.DataFrame] = []
    for path in paths:
        df = read_single_file(path, file_format=file_format, **options)
        if add_source_column:
            df = df.with_columns(pl.lit(path.name).alias(add_source_column))
        frames.append(df)

    return frames[0] if len(frames) == 1 else pl.concat(frames, how="diagonal_relaxed")


@register_connector("local_file")
def local_file_connector(
    ctx: RunContext,
    path: str,
    file_format: str | None = None,
    add_source_column: str | None = None,
    **options: Any,
) -> pl.DataFrame:
    """Read CSV, Excel (.xlsx/.xlsm), Parquet, or JSON from a path or glob pattern."""
    matches = expand_local_paths(path, ctx.project_root)
    if not matches:
        raise FileNotFoundError(
            format_missing_input_message(path, ctx.project_root, label="pliku wejściowego")
        )
    return read_local_files(
        matches,
        file_format=file_format,
        add_source_column=add_source_column,
        **options,
    )
