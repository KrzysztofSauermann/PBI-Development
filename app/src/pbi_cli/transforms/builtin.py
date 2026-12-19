"""Declarative built-in transforms and custom Python hook runner."""

from __future__ import annotations

import re
import unicodedata
from datetime import UTC, date, datetime
from typing import Any

import polars as pl

from pbi_cli.context import ConfigError, RunContext
from pbi_cli.io_utils import load_python_callable
from pbi_cli.registry import register_transform

_PL_TRANSLATION = str.maketrans("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ", "acelnoszzACELNOSZZ")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_EXCEL_EPOCH = date(1899, 12, 30)

_DTYPE_MAP: dict[str, pl.DataType | type[pl.DataType]] = {
    "str": pl.String,
    "string": pl.String,
    "utf8": pl.String,
    "int": pl.Int64,
    "int32": pl.Int32,
    "int64": pl.Int64,
    "float": pl.Float64,
    "float32": pl.Float32,
    "float64": pl.Float64,
    "bool": pl.Boolean,
    "boolean": pl.Boolean,
    "date": pl.Date,
    "datetime": pl.Datetime,
}


def _resolve_dtype(name: str) -> pl.DataType | type[pl.DataType]:
    lowered = name.strip().lower()
    if lowered in _DTYPE_MAP:
        return _DTYPE_MAP[lowered]
    dec_match = re.fullmatch(r"decimal(?:\((\d+),\s*(\d+)\))?", lowered)
    if dec_match:
        precision = int(dec_match.group(1) or 18)
        scale = int(dec_match.group(2) or 2)
        return pl.Decimal(precision=precision, scale=scale)
    raise ConfigError(f"Unsupported cast dtype '{name}'.")


def _slugify_column(name: str) -> str:
    text = name.translate(_PL_TRANSLATION).strip()
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    slug = _NON_ALNUM.sub("_", text.lower()).strip("_")
    return slug or "col"


@register_transform("clean_columns")
def clean_columns(df: pl.DataFrame, ctx: RunContext) -> pl.DataFrame:
    """Normalize column names to ASCII snake_case (transliterating Polish letters)."""
    counts: dict[str, int] = {}
    rename_map: dict[str, str] = {}
    for col in df.columns:
        base = _slugify_column(col)
        seen = counts.get(base, 0) + 1
        counts[base] = seen
        rename_map[col] = base if seen == 1 else f"{base}_{seen}"
    return df.rename(rename_map)


@register_transform("rename")
def rename(df: pl.DataFrame, ctx: RunContext, mapping: dict[str, str]) -> pl.DataFrame:
    """Rename columns according to `mapping` ({old: new})."""
    missing = [k for k in mapping if k not in df.columns]
    if missing:
        raise ConfigError(f"rename: column(s) not found: {missing}")
    return df.rename(mapping)


@register_transform("select")
def select(
    df: pl.DataFrame, ctx: RunContext, columns: list[str], strict: bool = True
) -> pl.DataFrame:
    """Keep only the listed `columns` in the given order."""
    if strict:
        missing = [c for c in columns if c not in df.columns]
        if missing:
            raise ConfigError(f"select: column(s) not found: {missing}")
        return df.select(columns)
    present = [c for c in columns if c in df.columns]
    return df.select(present)


@register_transform("drop")
def drop(
    df: pl.DataFrame, ctx: RunContext, columns: list[str], strict: bool = False
) -> pl.DataFrame:
    """Drop the listed `columns`."""
    if strict:
        missing = [c for c in columns if c not in df.columns]
        if missing:
            raise ConfigError(f"drop: column(s) not found: {missing}")
    return df.drop(columns, strict=False)


@register_transform("trim")
def trim(
    df: pl.DataFrame,
    ctx: RunContext,
    columns: list[str] | None = None,
    empty_to_null: bool = True,
) -> pl.DataFrame:
    """Strip whitespace and non-breaking spaces from string columns."""
    targets = columns or [
        name for name, dtype in zip(df.columns, df.dtypes, strict=True) if dtype == pl.String
    ]
    exprs: list[pl.Expr] = []
    for col in targets:
        expr = (
            pl.col(col)
            .cast(pl.String)
            .str.replace_all(r"[\u00a0\u202f]+", " ")
            .str.strip_chars()
        )
        if empty_to_null:
            expr = pl.when(expr == "").then(None).otherwise(expr)
        exprs.append(expr.alias(col))
    return df.with_columns(exprs) if exprs else df


@register_transform("clean_numbers")
def clean_numbers(
    df: pl.DataFrame,
    ctx: RunContext,
    columns: list[str],
    decimal_comma: bool = True,
    target_dtype: str = "float64",
    strict: bool = False,
) -> pl.DataFrame:
    """Strip spaces/currency symbols, normalize Polish decimal commas, and cast to number."""
    dtype = _resolve_dtype(target_dtype)
    exprs: list[pl.Expr] = []
    for col in columns:
        if df.schema[col].is_numeric():
            exprs.append(pl.col(col).cast(dtype, strict=strict).alias(col))
            continue
        cleaned = (
            pl.col(col)
            .cast(pl.String)
            .str.replace_all(r"[\s\u00a0\u202f]+", "")
            .str.replace_all(r"(?i)(pln|zł|zl|eur|usd|gbp|chf|€|\$|£)", "")
        )
        if decimal_comma:
            cleaned = (
                pl.when(cleaned.str.contains(r",") & cleaned.str.contains(r"\."))
                .then(cleaned.str.replace_all(r"\.", "").str.replace_all(",", "."))
                .otherwise(cleaned.str.replace_all(",", "."))
            )
        else:
            cleaned = cleaned.str.replace_all(",", "")
        cleaned = pl.when(cleaned.is_in(["", "-", "—", "n/a", "N/A"])).then(None).otherwise(
            cleaned
        )
        exprs.append(cleaned.cast(dtype, strict=strict).alias(col))
    return df.with_columns(exprs)


@register_transform("cast")
def cast(
    df: pl.DataFrame, ctx: RunContext, dtypes: dict[str, str], strict: bool = True
) -> pl.DataFrame:
    """Cast columns to explicit Polars dtypes (e.g. int64, float64, string, bool, date)."""
    exprs = [pl.col(col).cast(_resolve_dtype(dt), strict=strict) for col, dt in dtypes.items()]
    return df.with_columns(exprs)


@register_transform("parse_dates")
def parse_dates(
    df: pl.DataFrame,
    ctx: RunContext,
    columns: list[str],
    formats: list[str] | None = None,
    excel_serial: bool = False,
) -> pl.DataFrame:
    """Parse date columns using ordered format patterns (and optional Excel serial numbers)."""
    fmts = formats or ["%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%Y/%m/%d", "%d-%m-%Y"]
    exprs: list[pl.Expr] = []
    for col in columns:
        col_dtype = df.schema[col]
        if col_dtype == pl.Date:
            continue
        if isinstance(col_dtype, pl.Datetime):
            exprs.append(pl.col(col).dt.date().alias(col))
            continue
        as_str = pl.col(col).cast(pl.String).str.strip_chars()
        candidates = [as_str.str.to_date(fmt, strict=False) for fmt in fmts]
        if excel_serial:
            num = as_str.cast(pl.Float64, strict=False)
            serial_date = (
                pl.when(num.is_between(20_000, 80_000))
                .then(pl.lit(_EXCEL_EPOCH) + pl.duration(days=num.round(0).cast(pl.Int64)))
                .otherwise(None)
            )
            candidates.append(serial_date)
        exprs.append(pl.coalesce(candidates).alias(col))
    return df.with_columns(exprs) if exprs else df


@register_transform("fill_nulls")
def fill_nulls(
    df: pl.DataFrame,
    ctx: RunContext,
    values: dict[str, Any] | None = None,
    strategy: str | None = None,
    columns: list[str] | None = None,
) -> pl.DataFrame:
    """Fill null values via explicit per-column `values` or `strategy` (forward/backward)."""
    if values:
        df = df.with_columns([pl.col(c).fill_null(v) for c, v in values.items()])
    if strategy:
        targets = columns or df.columns
        if strategy == "forward":
            df = df.with_columns([pl.col(c).forward_fill() for c in targets])
        elif strategy == "backward":
            df = df.with_columns([pl.col(c).backward_fill() for c in targets])
        else:
            df = df.with_columns([pl.col(c).fill_null(strategy=strategy) for c in targets])  # type: ignore[arg-type]
    return df


@register_transform("filter")
def filter_rows(
    df: pl.DataFrame,
    ctx: RunContext,
    column: str,
    operator: str,
    value: Any = None,
) -> pl.DataFrame:
    """Filter rows using safe comparison operators (eq, ne, gt, gte, lt, lte, in, not_in, ...)."""
    col = pl.col(column)
    ops: dict[str, Any] = {
        "eq": lambda: col == value,
        "ne": lambda: col != value,
        "gt": lambda: col > value,
        "gte": lambda: col >= value,
        "lt": lambda: col < value,
        "lte": lambda: col <= value,
        "in": lambda: col.is_in(value),
        "not_in": lambda: ~col.is_in(value) | col.is_null(),
        "is_null": lambda: col.is_null(),
        "is_not_null": lambda: col.is_not_null(),
        "contains": lambda: col.cast(pl.String).str.contains(str(value), literal=True),
        "not_contains": lambda: ~col.cast(pl.String).str.contains(str(value), literal=True)
        | col.is_null(),
        "starts_with": lambda: col.cast(pl.String).str.starts_with(str(value)),
        "ends_with": lambda: col.cast(pl.String).str.ends_with(str(value)),
        "regex": lambda: col.cast(pl.String).str.contains(str(value), literal=False),
        "not_regex": lambda: ~col.cast(pl.String).str.contains(str(value), literal=False)
        | col.is_null(),
    }
    if operator not in ops:
        raise ConfigError(f"filter: unsupported operator '{operator}'. Supported: {sorted(ops)}")
    return df.filter(ops[operator]())


@register_transform("deduplicate")
def deduplicate(
    df: pl.DataFrame,
    ctx: RunContext,
    subset: list[str] | None = None,
    keep: str = "first",
    maintain_order: bool = True,
) -> pl.DataFrame:
    """Remove duplicate rows globally or across `subset` columns."""
    return df.unique(subset=subset, keep=keep, maintain_order=maintain_order)  # type: ignore[arg-type]


@register_transform("sort")
def sort_rows(
    df: pl.DataFrame,
    ctx: RunContext,
    by: str | list[str],
    descending: bool | list[bool] = False,
) -> pl.DataFrame:
    """Sort rows by one or more columns."""
    return df.sort(by=by, descending=descending)


@register_transform("unpivot")
def unpivot(
    df: pl.DataFrame,
    ctx: RunContext,
    index: list[str],
    on: list[str] | None = None,
    variable_name: str = "variable",
    value_name: str = "value",
) -> pl.DataFrame:
    """Convert wide crosstab columns into tall key/value rows."""
    value_cols = on if on is not None else [c for c in df.columns if c not in index]
    return df.unpivot(
        on=value_cols,
        index=index,
        variable_name=variable_name,
        value_name=value_name,
    )


@register_transform("map_values")
def map_values(
    df: pl.DataFrame,
    ctx: RunContext,
    column: str,
    mapping: dict[Any, Any],
    target_column: str | None = None,
    default: Any = None,
    use_default: bool = False,
) -> pl.DataFrame:
    """Map values in `column` using `mapping` (optionally writing to `target_column`)."""
    dest = target_column or column
    if use_default or default is not None:
        expr = pl.col(column).replace_strict(mapping, default=default)
    else:
        expr = pl.col(column).replace(mapping)
    return df.with_columns(expr.alias(dest))


@register_transform("derive")
def derive(
    df: pl.DataFrame,
    ctx: RunContext,
    target: str,
    expr_type: str,
    **kwargs: Any,
) -> pl.DataFrame:
    """Create a column via safe declarative expressions (literal, concat, math, coalesce, ...)."""
    if expr_type == "literal":
        expr = pl.lit(kwargs["value"])
    elif expr_type == "concat":
        cols = [pl.col(c).cast(pl.String).fill_null("") for c in kwargs["columns"]]
        expr = pl.concat_str(cols, separator=kwargs.get("separator", ""))
    elif expr_type == "coalesce":
        expr = pl.coalesce([pl.col(c) for c in kwargs["columns"]])
    elif expr_type == "add":
        expr = pl.col(kwargs["left"]) + pl.col(kwargs["right"])
    elif expr_type == "subtract":
        expr = pl.col(kwargs["left"]) - pl.col(kwargs["right"])
    elif expr_type == "multiply":
        expr = pl.col(kwargs["left"]) * pl.col(kwargs["right"])
    elif expr_type == "divide":
        right = pl.col(kwargs["right"])
        expr = pl.when(right != 0).then(pl.col(kwargs["left"]) / right).otherwise(None)
    elif expr_type == "regex_extract":
        expr = pl.col(kwargs["column"]).cast(pl.String).str.extract(
            kwargs["pattern"], group_index=int(kwargs.get("group", 1))
        )
    elif expr_type in {"year", "month", "day"}:
        expr = getattr(pl.col(kwargs["column"]).dt, expr_type)()
    else:
        raise ConfigError(f"derive: unsupported expr_type '{expr_type}'.")
    return df.with_columns(expr.alias(target))


@register_transform("add_metadata")
def add_metadata(
    df: pl.DataFrame,
    ctx: RunContext,
    run_id: bool = True,
    loaded_at: bool = True,
    constants: dict[str, Any] | None = None,
) -> pl.DataFrame:
    """Append standard ETL audit columns (`_run_id`, `_loaded_at_utc`) and optional constants."""
    exprs: list[pl.Expr] = []
    if run_id:
        exprs.append(pl.lit(ctx.run_id).alias("_run_id"))
    if loaded_at:
        exprs.append(pl.lit(datetime.now(UTC).isoformat(timespec="seconds")).alias("_loaded_at_utc"))
    for key, val in (constants or {}).items():
        exprs.append(pl.lit(val).alias(key))
    return df.with_columns(exprs) if exprs else df


@register_transform("python")
def python_hook(
    df: pl.DataFrame,
    ctx: RunContext,
    module: str,
    function: str,
    kwargs: dict[str, Any] | None = None,
) -> pl.DataFrame:
    """Execute a custom Python function `(df, ctx, **kwargs) -> pl.DataFrame`."""
    fn = load_python_callable(module, function, ctx.pipeline_dir)
    result = fn(df, ctx, **(kwargs or {}))
    if not isinstance(result, pl.DataFrame):
        raise TypeError(
            f"Custom transform {module}:{function} must return a polars.DataFrame, "
            f"got {type(result).__name__}."
        )
    return result
