"""Multi-source join transform (`left`, `right`, `inner`, `full`, `semi`, `anti`, `cross`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import polars as pl

from pbi_cli.connectors.database import database_connector
from pbi_cli.connectors.local_file import expand_local_paths, read_local_files
from pbi_cli.context import ConfigError, RunContext
from pbi_cli.registry import register_transform
from pbi_cli.transforms.builtin import clean_columns as _clean_columns_fn
from pbi_cli.transforms.id_mapping import _normalize_key_expr

_VALID_HOW = {"left", "right", "inner", "full", "outer", "semi", "anti", "cross"}


def _parse_column_selection(spec: list[str] | dict[str, str] | None) -> dict[str, str] | None:
    """Normalize column selection (`['a', 'b:alias']` or `{'a': 'a', 'b': 'alias'}`)."""
    if spec is None:
        return None
    if isinstance(spec, dict):
        return {str(k): str(v) for k, v in spec.items()}
    mapping: dict[str, str] = {}
    for item in spec:
        raw = str(item).strip()
        if not raw:
            continue
        if ":" in raw:
            src, alias = raw.split(":", 1)
            mapping[src.strip()] = alias.strip()
        else:
            mapping[raw] = raw
    return mapping


def _load_right_source(
    ctx: RunContext,
    *,
    from_file: str | None,
    from_dataset: str | None,
    from_database: dict[str, Any] | None,
    reader_options: dict[str, Any],
    clean_right_columns: bool,
) -> tuple[pl.DataFrame, str]:
    sources_set = sum(x is not None for x in (from_file, from_dataset, from_database))
    if sources_set != 1:
        raise ConfigError(
            "join requires exactly one of: 'from_file', 'from_dataset', or 'from_database'."
        )

    if from_dataset is not None:
        if from_dataset not in ctx.datasets:
            raise ConfigError(
                f"join: dataset '{from_dataset}' not found in context. "
                "Add it to 'depends_on' so it runs first."
            )
        right_df = ctx.datasets[from_dataset]
        source_label = f"dataset:{from_dataset}"
    elif from_database is not None:
        right_df = database_connector(ctx, **from_database)
        source_label = "database"
    else:
        assert from_file is not None
        matches = expand_local_paths(from_file, ctx.project_root)
        if not matches:
            raise FileNotFoundError(
                f"join: right source file not found: '{from_file}' (from {ctx.project_root})."
            )
        right_df = read_local_files(matches, **reader_options)
        source_label = Path(from_file).name

    if clean_right_columns:
        right_df = _clean_columns_fn(right_df, ctx)
    return right_df, source_label


def join_dataframes(
    left_df: pl.DataFrame,
    right_df: pl.DataFrame,
    *,
    how: str = "left",
    on: str | list[str] | None = None,
    left_on: str | list[str] | None = None,
    right_on: str | list[str] | None = None,
    left_columns: list[str] | dict[str, str] | None = None,
    right_columns: list[str] | dict[str, str] | None = None,
    normalize_keys: bool = True,
    strip_accents: bool = False,
    suffix: str = "_right",
    coalesce_keys: bool = True,
    validate: str = "m:m",
) -> pl.DataFrame:
    """Join two DataFrames with key normalization and explicit column selection/aliasing."""
    how_norm = how.strip().lower()
    if how_norm not in _VALID_HOW:
        raise ConfigError(f"join: unsupported how='{how}'. Supported: {sorted(_VALID_HOW)}")
    polars_how = "full" if how_norm == "outer" else how_norm

    left_sel = _parse_column_selection(left_columns)
    right_sel = _parse_column_selection(right_columns)

    if left_sel is not None:
        missing_l_sel = [c for c in left_sel if c not in left_df.columns]
        if missing_l_sel:
            raise ConfigError(f"join: left_columns not found: {missing_l_sel}")
    if right_sel is not None:
        missing_r_sel = [c for c in right_sel if c not in right_df.columns]
        if missing_r_sel:
            raise ConfigError(f"join: right_columns not found: {missing_r_sel}")

    if polars_how == "cross":
        l_sub = (
            left_df.select([pl.col(s).alias(a) for s, a in left_sel.items()])
            if left_sel is not None
            else left_df
        )
        r_sub = (
            right_df.select([pl.col(s).alias(a) for s, a in right_sel.items()])
            if right_sel is not None
            else right_df
        )
        return l_sub.join(r_sub, how="cross", suffix=suffix)

    if on is not None:
        l_keys = [on] if isinstance(on, str) else list(on)
        r_keys = list(l_keys)
    else:
        if left_on is None or right_on is None:
            raise ConfigError("join requires 'on' or both 'left_on' and 'right_on'.")
        l_keys = [left_on] if isinstance(left_on, str) else list(left_on)
        r_keys = [right_on] if isinstance(right_on, str) else list(right_on)

    if len(l_keys) != len(r_keys) or not l_keys:
        raise ConfigError("join: 'left_on' and 'right_on' must have the same non-zero length.")

    missing_lk = [c for c in l_keys if c not in left_df.columns]
    if missing_lk:
        raise ConfigError(f"join: left key column(s) not found: {missing_lk}")
    missing_rk = [c for c in r_keys if c not in right_df.columns]
    if missing_rk:
        raise ConfigError(f"join: right key column(s) not found: {missing_rk}")

    # Prefix payload columns temporarily so left/right collisions stay unambiguous.
    l_keep = list(left_sel.keys()) if left_sel is not None else list(left_df.columns)
    r_keep = list(right_sel.keys()) if right_sel is not None else list(right_df.columns)

    key_names = [f"__pbi_jk_{i}" for i in range(len(l_keys))]
    l_work_cols = list(dict.fromkeys(l_keep + l_keys))
    r_work_cols = list(dict.fromkeys(r_keep + r_keys))

    l_prepped = left_df.select(
        [pl.col(c).alias(f"__pbi_l_{c}") for c in l_work_cols]
        + [
            _normalize_key_expr(
                lk, normalize=normalize_keys, strip_accents=strip_accents
            ).alias(kn)
            for lk, kn in zip(l_keys, key_names, strict=True)
        ]
    )

    if polars_how in {"semi", "anti"}:
        r_prepped = right_df.select(
            [
                _normalize_key_expr(
                    rk, normalize=normalize_keys, strip_accents=strip_accents
                ).alias(kn)
                for rk, kn in zip(r_keys, key_names, strict=True)
            ]
        )
        joined = l_prepped.join(r_prepped, on=key_names, how=polars_how)  # type: ignore[arg-type]
        return joined.select(
            [
                pl.col(f"__pbi_l_{c}").alias(left_sel[c] if left_sel else c)
                for c in l_keep
            ]
        )

    r_prepped = right_df.select(
        [pl.col(c).alias(f"__pbi_r_{c}") for c in r_work_cols]
        + [
            _normalize_key_expr(
                rk, normalize=normalize_keys, strip_accents=strip_accents
            ).alias(kn)
            for rk, kn in zip(r_keys, key_names, strict=True)
        ]
    )

    joined = l_prepped.join(
        r_prepped,
        on=key_names,
        how=polars_how,  # type: ignore[arg-type]
        validate=validate,  # type: ignore[arg-type]
        coalesce=True,
    )

    l_key_to_r_key = dict(zip(l_keys, r_keys, strict=True))
    r_keys_coalesced: set[str] = set()
    used_names: set[str] = set()
    out_exprs: list[pl.Expr] = []

    for c in l_keep:
        alias = left_sel[c] if left_sel is not None else c
        left_col = pl.col(f"__pbi_l_{c}")
        if coalesce_keys and c in l_key_to_r_key and polars_how in {"right", "full"}:
            rk = l_key_to_r_key[c]
            right_col = pl.col(f"__pbi_r_{rk}")
            l_dt = joined.schema[f"__pbi_l_{c}"]
            r_dt = joined.schema[f"__pbi_r_{rk}"]
            if l_dt != r_dt and pl.String in {l_dt, r_dt}:
                expr = pl.coalesce([left_col.cast(pl.String), right_col.cast(pl.String)])
            else:
                expr = pl.coalesce([left_col, right_col])
            r_keys_coalesced.add(rk)
        else:
            expr = left_col
            if coalesce_keys and c in l_key_to_r_key and l_key_to_r_key[c] == c:
                r_keys_coalesced.add(c)
        out_exprs.append(expr.alias(alias))
        used_names.add(alias)

    for c in r_keep:
        # Skip duplicate right join key when already coalesced onto the left key.
        if right_sel is None and c in r_keys_coalesced:
            continue
        alias = right_sel[c] if right_sel is not None else c
        if alias in used_names:
            alias = f"{alias}{suffix}"
        out_exprs.append(pl.col(f"__pbi_r_{c}").alias(alias))
        used_names.add(alias)

    return joined.select(out_exprs)


@register_transform("join")
def join_transform(
    df: pl.DataFrame,
    ctx: RunContext,
    how: str = "left",
    from_file: str | None = None,
    from_dataset: str | None = None,
    from_database: dict[str, Any] | None = None,
    on: str | list[str] | None = None,
    left_on: str | list[str] | None = None,
    right_on: str | list[str] | None = None,
    left_columns: list[str] | dict[str, str] | None = None,
    right_columns: list[str] | dict[str, str] | None = None,
    normalize_keys: bool = True,
    strip_accents: bool = False,
    suffix: str = "_right",
    coalesce_keys: bool = True,
    validate: str = "m:m",
    clean_right_columns: bool = False,
    **reader_options: Any,
) -> pl.DataFrame:
    """Join current dataset with an Excel/CSV/Parquet file, dataset, or SQL database."""
    right_df, source_label = _load_right_source(
        ctx,
        from_file=from_file,
        from_dataset=from_dataset,
        from_database=from_database,
        reader_options=reader_options,
        clean_right_columns=clean_right_columns,
    )
    left_rows = df.height
    result = join_dataframes(
        df,
        right_df,
        how=how,
        on=on,
        left_on=left_on,
        right_on=right_on,
        left_columns=left_columns,
        right_columns=right_columns,
        normalize_keys=normalize_keys,
        strip_accents=strip_accents,
        suffix=suffix,
        coalesce_keys=coalesce_keys,
        validate=validate,
    )
    ctx.record_audit(
        "join",
        f"how={how} with {source_label}: {left_rows} × {right_df.height} -> {result.height} row(s)",
        how=how,
        source=source_label,
        left_rows=left_rows,
        right_rows=right_df.height,
        result_rows=result.height,
    )
    return result
