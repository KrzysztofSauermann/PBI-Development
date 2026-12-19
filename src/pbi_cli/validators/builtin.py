"""Built-in data quality check validators run before writing curated outputs."""

from __future__ import annotations

from typing import Any

import polars as pl

from pbi_cli.context import RunContext
from pbi_cli.registry import register_validator


@register_validator("not_empty")
def not_empty(df: pl.DataFrame, ctx: RunContext) -> tuple[bool, str]:
    """Assert the dataset contains at least one row."""
    if df.height == 0:
        return False, "Dataset has 0 rows."
    return True, f"Dataset has {df.height} rows."


@register_validator("min_rows")
def min_rows(df: pl.DataFrame, ctx: RunContext, value: int) -> tuple[bool, str]:
    """Assert the dataset contains at least `value` rows."""
    target = int(value)
    if df.height < target:
        return False, f"Expected at least {target} rows, got {df.height}."
    return True, f"Row count {df.height} >= {target}."


@register_validator("required_columns")
def required_columns(df: pl.DataFrame, ctx: RunContext, columns: list[str]) -> tuple[bool, str]:
    """Assert all listed columns exist in the dataset."""
    missing = [c for c in columns if c not in df.columns]
    if missing:
        return False, f"Missing required column(s): {missing}."
    return True, f"All {len(columns)} required columns present."


@register_validator("no_nulls")
def no_nulls(df: pl.DataFrame, ctx: RunContext, columns: list[str]) -> tuple[bool, str]:
    """Assert none of the listed columns contain null values."""
    bad: dict[str, int] = {}
    for col in columns:
        if col not in df.columns:
            bad[col] = -1
            continue
        null_count = df[col].null_count()
        if null_count > 0:
            bad[col] = null_count
    if bad:
        details = ", ".join(
            f"{k} (missing)" if v == -1 else f"{k}={v}" for k, v in bad.items()
        )
        return False, f"Null values found: {details}."
    return True, f"No nulls in {columns}."


@register_validator("unique")
def unique(df: pl.DataFrame, ctx: RunContext, columns: list[str]) -> tuple[bool, str]:
    """Assert rows are unique across the listed key `columns`."""
    missing = [c for c in columns if c not in df.columns]
    if missing:
        return False, f"Missing column(s) for unique check: {missing}."
    unique_count = df.select(columns).n_unique()
    dupes = df.height - unique_count
    if dupes > 0:
        return False, f"Found {dupes} duplicate row(s) on key {columns}."
    return True, f"All {df.height} rows are unique on {columns}."


@register_validator("accepted_values")
def accepted_values(
    df: pl.DataFrame,
    ctx: RunContext,
    column: str,
    values: list[Any],
    ignore_nulls: bool = True,
) -> tuple[bool, str]:
    """Assert every value in `column` belongs to `values`."""
    if column not in df.columns:
        return False, f"Column '{column}' not found."
    series = df[column].drop_nulls() if ignore_nulls else df[column]
    invalid = series.filter(~series.is_in(values)).unique().to_list()
    if invalid:
        preview = invalid[:5]
        return False, f"Column '{column}' has unexpected value(s): {preview}."
    return True, f"All values in '{column}' are accepted."


@register_validator("value_range")
def value_range(
    df: pl.DataFrame,
    ctx: RunContext,
    column: str,
    min: float | None = None,
    max: float | None = None,
) -> tuple[bool, str]:
    """Assert non-null numeric/date values in `column` lie within `[min, max]`."""
    if column not in df.columns:
        return False, f"Column '{column}' not found."
    series = df[column].drop_nulls()
    if series.len() == 0:
        return True, f"Column '{column}' has no non-null values to check."
    violations: list[str] = []
    if min is not None:
        below = int((series < min).sum())
        if below:
            violations.append(f"{below} below {min}")
    if max is not None:
        above = int((series > max).sum())
        if above:
            violations.append(f"{above} above {max}")
    if violations:
        return False, f"Column '{column}' out of range: {', '.join(violations)}."
    return True, f"Column '{column}' within allowed range [{min}, {max}]."
