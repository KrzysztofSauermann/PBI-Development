"""Atomic output writers for Power BI-ready formats."""

from __future__ import annotations

import datetime as dt
import re
import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Any

import polars as pl

from pbi_cli.context import ConfigError, RunContext
from pbi_cli.io_utils import atomic_write_path
from pbi_cli.registry import register_writer

_BAD_TABLE_CHARS = re.compile(r"[^A-Za-z0-9_]")


def _sanitize_excel_table_name(raw: str) -> str:
    cleaned = _BAD_TABLE_CHARS.sub("_", raw).strip("_") or "data"
    if cleaned[0].isdigit():
        cleaned = f"t_{cleaned}"
    return cleaned[:255]


@register_writer("parquet")
def write_parquet(
    df: pl.DataFrame,
    target: Path,
    ctx: RunContext,
    compression: str = "snappy",
) -> None:
    """Write a Parquet file (default Power BI format; uses Snappy compression)."""
    with atomic_write_path(target) as tmp:
        df.write_parquet(tmp, compression=compression)  # type: ignore[arg-type]


@register_writer("csv")
def write_csv(
    df: pl.DataFrame,
    target: Path,
    ctx: RunContext,
    separator: str = ",",
    encoding: str = "utf-8-sig",
) -> None:
    """Write a CSV file (defaults to UTF-8 with BOM for clean Excel opening)."""
    norm = encoding.lower().replace("-", "").replace("_", "")
    with atomic_write_path(target) as tmp:
        if norm == "utf8sig":
            df.write_csv(tmp, separator=separator, include_bom=True)
        elif norm == "utf8":
            df.write_csv(tmp, separator=separator, include_bom=False)
        else:
            csv_text = df.write_csv(separator=separator)
            tmp.write_text(csv_text, encoding=encoding)


@register_writer("xlsx")
def write_xlsx(
    df: pl.DataFrame,
    target: Path,
    ctx: RunContext,
    sheet_name: str = "data",
    as_table: bool = True,
    table_name: str | None = None,
    table_style: str = "Table Style Medium 2",
    autofit: bool = True,
) -> None:
    """Write a formatted Excel workbook (optionally wrapped in a named Excel Table)."""
    safe_sheet = sheet_name[:31] or "data"
    tbl_name = _sanitize_excel_table_name(table_name or target.stem) if as_table else None
    with atomic_write_path(target) as tmp:
        df.write_excel(
            tmp,
            worksheet=safe_sheet,
            table_name=tbl_name,
            table_style=table_style if as_table else None,
            autofit=autofit,
        )


def write_xlsx_multisheet(
    tables: dict[str, pl.DataFrame],
    target: Path,
    *,
    as_table: bool = True,
    table_style: str = "Table Style Medium 2",
    autofit: bool = True,
) -> None:
    """Write multiple DataFrames into one Excel workbook (one named Excel Table per sheet)."""
    import xlsxwriter

    if not tables:
        raise ConfigError("write_xlsx_multisheet requires at least one table.")

    used_sheets: set[str] = set()
    used_tables: set[str] = set()
    with atomic_write_path(target) as tmp, xlsxwriter.Workbook(tmp) as wb:
        for raw_name, df in tables.items():
            base_sheet = re.sub(r"[:\\/?*\[\]]", "_", raw_name).strip()[:31] or "data"
            sheet = base_sheet
            idx = 2
            while sheet.lower() in used_sheets:
                suffix = f"_{idx}"
                sheet = f"{base_sheet[: 31 - len(suffix)]}{suffix}"
                idx += 1
            used_sheets.add(sheet.lower())

            tbl_name: str | None = None
            if as_table:
                base_tbl = _sanitize_excel_table_name(raw_name)
                tbl_name = base_tbl
                t_idx = 2
                while tbl_name.lower() in used_tables:
                    tbl_name = f"{base_tbl}_{t_idx}"
                    t_idx += 1
                used_tables.add(tbl_name.lower())

            df.write_excel(
                workbook=wb,
                worksheet=sheet,
                table_name=tbl_name,
                table_style=table_style if as_table else None,
                autofit=autofit,
            )


@register_writer("json")
def write_json(
    df: pl.DataFrame,
    target: Path,
    ctx: RunContext,
    lines: bool = False,
) -> None:
    """Write JSON array (or newline-delimited JSON when `lines: true`)."""
    with atomic_write_path(target) as tmp:
        if lines:
            df.write_ndjson(tmp)
        else:
            df.write_json(tmp)


def _quote_sql_ident(name: str) -> str:
    if not name or "\x00" in name:
        raise ConfigError(f"Invalid SQL identifier: {name!r}")
    return '"' + name.replace('"', '""') + '"'


def _sqlite_type(dtype: pl.DataType) -> str:
    if dtype.is_integer() or dtype == pl.Boolean:
        return "INTEGER"
    if dtype.is_float() or isinstance(dtype, pl.Decimal):
        return "REAL"
    return "TEXT"


def _to_sqlite_val(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (list, dict, tuple)):
        return str(value)
    return value


@register_writer("sqlite")
def write_sqlite(
    df: pl.DataFrame,
    target: Path,
    ctx: RunContext,
    table: str | None = None,
    if_exists: str = "replace",
    indexes: list[str | list[str]] | None = None,
) -> None:
    """Write a table into a portable single-file SQLite database (no DB server required)."""
    if if_exists not in {"replace", "append", "fail"}:
        raise ConfigError(f"sqlite writer: unsupported if_exists='{if_exists}'.")
    if not df.columns:
        raise ConfigError("sqlite writer: cannot write a DataFrame with 0 columns.")

    tbl_name = table or _sanitize_excel_table_name(target.stem)
    q_tbl = _quote_sql_ident(tbl_name)
    target.parent.mkdir(parents=True, exist_ok=True)

    col_defs = ", ".join(
        f"{_quote_sql_ident(name)} {_sqlite_type(dtype)}"
        for name, dtype in zip(df.columns, df.dtypes, strict=True)
    )
    q_cols = ", ".join(_quote_sql_ident(c) for c in df.columns)
    placeholders = ", ".join("?" for _ in df.columns)

    rows = [tuple(_to_sqlite_val(v) for v in row) for row in df.iter_rows()]

    with sqlite3.connect(target) as conn:
        exists = (
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl_name,)
            ).fetchone()
            is not None
        )
        if exists and if_exists == "fail":
            raise FileExistsError(f"SQLite table '{tbl_name}' already exists in {target}.")
        if exists and if_exists == "replace":
            conn.execute(f"DROP TABLE {q_tbl}")
            exists = False
        if not exists:
            conn.execute(f"CREATE TABLE {q_tbl} ({col_defs})")
        if rows:
            conn.executemany(f"INSERT INTO {q_tbl} ({q_cols}) VALUES ({placeholders})", rows)

        for idx_spec in indexes or []:
            idx_cols = [idx_spec] if isinstance(idx_spec, str) else list(idx_spec)
            missing = [c for c in idx_cols if c not in df.columns]
            if missing:
                raise ConfigError(f"sqlite writer: index column(s) not found: {missing}")
            idx_slug = _sanitize_excel_table_name(f"idx_{tbl_name}_{'_'.join(idx_cols)}")
            cols_sql = ", ".join(_quote_sql_ident(c) for c in idx_cols)
            conn.execute(
                f"CREATE INDEX IF NOT EXISTS {_quote_sql_ident(idx_slug)} ON {q_tbl} ({cols_sql})"
            )
        conn.commit()
