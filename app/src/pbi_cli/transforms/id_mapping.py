"""Transforms for ID remapping, multi-criteria replacement, text cleanup, and quarantine."""

from __future__ import annotations

import functools
import hashlib
import operator
from pathlib import Path
from typing import Any

import polars as pl

from pbi_cli.connectors.database import database_connector
from pbi_cli.connectors.local_file import expand_local_paths, read_local_files
from pbi_cli.context import ConfigError, RunContext
from pbi_cli.io_utils import resolve_path
from pbi_cli.registry import register_transform
from pbi_cli.reporting import format_key_tuple, format_missing_input_message
from pbi_cli.transforms.builtin import clean_columns as _clean_columns_fn
from pbi_cli.writers.builtin import write_csv, write_parquet, write_xlsx

_ACCENT_FROM = [
    "ą", "ć", "ę", "ł", "ń", "ó", "ś", "ź", "ż",
    "Ą", "Ć", "Ę", "Ł", "Ń", "Ó", "Ś", "Ź", "Ż",
    "á", "à", "â", "ä", "é", "è", "ê", "ë", "í", "ï",
    "ö", "ú", "ü", "ý", "č", "ď", "ě", "ř", "š", "ť", "ů", "ž", "ß",
    "Á", "À", "Â", "Ä", "É", "È", "Ê", "Ë", "Í", "Ï",
    "Ö", "Ú", "Ü", "Ý", "Č", "Ď", "Ě", "Ř", "Š", "Ť", "Ů", "Ž",
]
_ACCENT_TO = [
    "a", "c", "e", "l", "n", "o", "s", "z", "z",
    "A", "C", "E", "L", "N", "O", "S", "Z", "Z",
    "a", "a", "a", "a", "e", "e", "e", "e", "i", "i",
    "o", "u", "u", "y", "c", "d", "e", "r", "s", "t", "u", "z", "ss",
    "A", "A", "A", "A", "E", "E", "E", "E", "I", "I",
    "O", "U", "U", "Y", "C", "D", "E", "R", "S", "T", "U", "Z",
]


def _missing_mask(df: pl.DataFrame, column: str) -> pl.Expr:
    """Return a boolean expression that is True where `column` is null or blank string."""
    if column not in df.columns:
        return pl.lit(True)
    if df.schema[column] == pl.String:
        return pl.col(column).is_null() | (pl.col(column).str.strip_chars() == "")
    return pl.col(column).is_null()


def _normalize_key_expr(
    column: str, *, normalize: bool = True, strip_accents: bool = False
) -> pl.Expr:
    expr = pl.col(column).cast(pl.String)
    if normalize:
        expr = (
            expr.str.replace_all(r"[\s\u00a0\u202f]+", " ")
            .str.strip_chars()
            .str.to_lowercase()
        )
        if strip_accents:
            expr = expr.str.replace_many(_ACCENT_FROM, _ACCENT_TO)
    else:
        expr = expr.str.strip_chars()
    return pl.when(expr == "").then(None).otherwise(expr)


def _write_sidecar(df: pl.DataFrame, target: Path, ctx: RunContext, sheet_name: str) -> None:
    suffix = target.suffix.lower()
    if suffix == ".csv":
        write_csv(df, target, ctx, separator=";", encoding="utf-8-sig")
    elif suffix == ".parquet":
        write_parquet(df, target, ctx)
    else:
        write_xlsx(df, target, ctx, sheet_name=sheet_name, table_name=target.stem)


def build_condition_expr(cond: dict[str, Any]) -> pl.Expr:
    """Compile a declarative condition tree (`all`, `any`, `not`, or leaf rule) to Polars Expr."""
    if not isinstance(cond, dict):
        raise ConfigError(f"Condition must be a mapping, got {type(cond).__name__}.")

    if "all" in cond:
        items = cond["all"]
        if not items:
            return pl.lit(True)
        return functools.reduce(operator.and_, (build_condition_expr(c) for c in items))

    if "any" in cond:
        items = cond["any"]
        if not items:
            return pl.lit(False)
        return functools.reduce(operator.or_, (build_condition_expr(c) for c in items))

    if "not" in cond:
        return ~build_condition_expr(cond["not"]).fill_null(False)

    column = cond.get("column")
    op = cond.get("operator")
    if not column or not op:
        raise ConfigError("Leaf condition requires 'column' and 'operator'.")
    value = cond.get("value")

    col = pl.col(column)
    as_str = col.cast(pl.String)
    lower_str = as_str.str.to_lowercase()

    if op == "is_null":
        return col.is_null() | (as_str.str.strip_chars() == "")
    if op == "is_not_null":
        return col.is_not_null() & (as_str.str.strip_chars() != "")

    ops: dict[str, Any] = {
        "eq": lambda: (col == value).fill_null(False),
        "ne": lambda: (col != value).fill_null(True),
        "ieq": lambda: (lower_str == str(value).lower()).fill_null(False),
        "ine": lambda: (lower_str != str(value).lower()).fill_null(True),
        "gt": lambda: (col > value).fill_null(False),
        "gte": lambda: (col >= value).fill_null(False),
        "lt": lambda: (col < value).fill_null(False),
        "lte": lambda: (col <= value).fill_null(False),
        "in": lambda: col.is_in(value).fill_null(False),
        "not_in": lambda: (~col.is_in(value)).fill_null(True),
        "iin": lambda: lower_str.is_in([str(v).lower() for v in value]).fill_null(False),
        "contains": lambda: as_str.str.contains(str(value), literal=True).fill_null(False),
        "not_contains": lambda: (~as_str.str.contains(str(value), literal=True)).fill_null(True),
        "icontains": lambda: lower_str.str.contains(str(value).lower(), literal=True).fill_null(
            False
        ),
        "not_icontains": lambda: (
            ~lower_str.str.contains(str(value).lower(), literal=True)
        ).fill_null(True),
        "starts_with": lambda: as_str.str.starts_with(str(value)).fill_null(False),
        "istarts_with": lambda: lower_str.str.starts_with(str(value).lower()).fill_null(False),
        "ends_with": lambda: as_str.str.ends_with(str(value)).fill_null(False),
        "iends_with": lambda: lower_str.str.ends_with(str(value).lower()).fill_null(False),
        "regex": lambda: as_str.str.contains(str(value), literal=False).fill_null(False),
        "not_regex": lambda: (~as_str.str.contains(str(value), literal=False)).fill_null(True),
        "between": lambda: col.is_between(value[0], value[1]).fill_null(False),
    }
    if op not in ops:
        raise ConfigError(f"Unsupported condition operator '{op}'. Supported: {sorted(ops)}")
    return ops[op]()


@register_transform("normalize_text")
def normalize_text(
    df: pl.DataFrame,
    ctx: RunContext,
    columns: list[str],
    case: str = "none",
    strip_accents: bool = False,
    collapse_spaces: bool = True,
    remove_pattern: str | None = None,
    pad_left: dict[str, Any] | None = None,
    pad_right: dict[str, Any] | None = None,
    target_suffix: str = "",
) -> pl.DataFrame:
    """Normalize text/ID columns (case, Polish accents, spaces, regex strip, zero-padding)."""
    if case not in {"none", "upper", "lower", "title"}:
        raise ConfigError(f"normalize_text: unsupported case '{case}'.")

    exprs: list[pl.Expr] = []
    for col in columns:
        if col not in df.columns:
            raise ConfigError(f"normalize_text: column '{col}' not found.")
        expr = pl.col(col).cast(pl.String)
        if collapse_spaces:
            expr = expr.str.replace_all(r"[\s\u00a0\u202f]+", " ").str.strip_chars()
        if strip_accents:
            expr = expr.str.replace_many(_ACCENT_FROM, _ACCENT_TO)
        if case == "upper":
            expr = expr.str.to_uppercase()
        elif case == "lower":
            expr = expr.str.to_lowercase()
        elif case == "title":
            expr = expr.str.to_titlecase()
        if remove_pattern:
            expr = expr.str.replace_all(remove_pattern, "")
            if collapse_spaces:
                expr = expr.str.strip_chars()
        if pad_left:
            width = int(pad_left["width"])
            char = str(pad_left.get("char", "0"))
            expr = pl.when(expr.is_not_null() & (expr != "")).then(
                expr.str.pad_start(width, char)
            ).otherwise(expr)
        if pad_right:
            width = int(pad_right["width"])
            char = str(pad_right.get("char", " "))
            expr = pl.when(expr.is_not_null() & (expr != "")).then(
                expr.str.pad_end(width, char)
            ).otherwise(expr)

        expr = pl.when(expr == "").then(None).otherwise(expr)
        dest = f"{col}{target_suffix}" if target_suffix else col
        exprs.append(expr.alias(dest))
    return df.with_columns(exprs)


@register_transform("replace_text")
def replace_text(
    df: pl.DataFrame,
    ctx: RunContext,
    columns: list[str],
    replacements: list[dict[str, Any]] | None = None,
    pattern: str | None = None,
    replacement: str = "",
    regex: bool = False,
    case_insensitive: bool = False,
    target_suffix: str = "",
) -> pl.DataFrame:
    """Apply literal or regex text replacements across one or more columns."""
    rules = list(replacements or [])
    if pattern is not None:
        rules.append(
            {
                "pattern": pattern,
                "replacement": replacement,
                "regex": regex,
                "case_insensitive": case_insensitive,
            }
        )
    if not rules:
        raise ConfigError("replace_text requires 'replacements' or 'pattern'.")

    exprs: list[pl.Expr] = []
    for col in columns:
        if col not in df.columns:
            raise ConfigError(f"replace_text: column '{col}' not found.")
        expr = pl.col(col).cast(pl.String)
        for rule in rules:
            pat = str(rule["pattern"])
            repl = str(rule.get("replacement", ""))
            is_regex = bool(rule.get("regex", False))
            ci = bool(rule.get("case_insensitive", False))
            if ci and not is_regex:
                import re as _re

                pat = f"(?i){_re.escape(pat)}"
                is_regex = True
            elif ci and is_regex and not pat.startswith("(?i)"):
                pat = f"(?i){pat}"
            expr = expr.str.replace_all(pat, repl, literal=not is_regex)
        dest = f"{col}{target_suffix}" if target_suffix else col
        exprs.append(expr.alias(dest))
    return df.with_columns(exprs)


@register_transform("replace_when")
def replace_when(
    df: pl.DataFrame,
    ctx: RunContext,
    target: str,
    rules: list[dict[str, Any]],
    only_if_null: bool = False,
    keep_original: bool = True,
    else_value: Any = None,
    rule_column: str | None = None,
) -> pl.DataFrame:
    """Conditionally replace or assign column/ID values using ordered multi-criteria rules."""
    if not rules:
        raise ConfigError("replace_when requires at least one rule in 'rules'.")

    target_exists = target in df.columns
    eligible_expr = _missing_mask(df, target) if (only_if_null and target_exists) else pl.lit(True)

    # Track per-rule mutually exclusive masks for exact audit counts.
    eval_df = df.with_columns(eligible_expr.alias("__pbi_elig"))
    remaining = pl.col("__pbi_elig")
    rule_exprs: list[tuple[pl.Expr, pl.Expr, str]] = []
    per_rule_counts: dict[str, int] = {}

    tmp_frame = eval_df
    total_matched = 0
    for idx, rule in enumerate(rules, start=1):
        if "when" not in rule:
            raise ConfigError(f"replace_when rule #{idx} missing 'when'.")
        if "then" not in rule and "then_column" not in rule:
            raise ConfigError(f"replace_when rule #{idx} requires 'then' or 'then_column'.")

        label = str(rule.get("label") or f"rule_{idx}")
        cond_expr = build_condition_expr(rule["when"])
        mask_col = f"__pbi_m_{idx}"
        tmp_frame = tmp_frame.with_columns((remaining & cond_expr).fill_null(False).alias(mask_col))
        matched_n = int(tmp_frame[mask_col].sum())
        per_rule_counts[label] = matched_n
        total_matched += matched_n
        remaining = remaining & ~pl.col(mask_col)

        val_expr = (
            pl.col(rule["then_column"])
            if "then_column" in rule
            else pl.lit(rule["then"])
        )
        rule_exprs.append((pl.col(mask_col), val_expr, label))

    # Build fallback expression (preserve original if requested or only_if_null).
    if target_exists and (keep_original or only_if_null):
        fallback_expr: pl.Expr = pl.col(target)
        fallback_col: str | None = target
    else:
        fallback_expr = pl.lit(else_value)
        fallback_col = None

    has_str_then = any(
        isinstance(r.get("then"), str)
        or ("then_column" in r and df.schema.get(r["then_column"]) == pl.String)
        for r in rules
    )

    val_chain = fallback_expr
    if fallback_col and has_str_then and df.schema[fallback_col] != pl.String:
        val_chain = val_chain.cast(pl.String)

    for mask_expr, then_expr, _ in reversed(rule_exprs):
        aligned_then = then_expr.cast(pl.String) if has_str_then else then_expr
        val_chain = pl.when(mask_expr).then(aligned_then).otherwise(val_chain)

    new_cols: list[pl.Expr] = [val_chain.alias(target)]

    if rule_column:
        rule_chain: pl.Expr = (
            pl.col(rule_column).cast(pl.String)
            if rule_column in df.columns
            else pl.lit(None, dtype=pl.String)
        )
        for mask_expr, _, label in reversed(rule_exprs):
            rule_chain = pl.when(mask_expr).then(pl.lit(label)).otherwise(rule_chain)
        new_cols.append(rule_chain.alias(rule_column))

    out_df = tmp_frame.with_columns(new_cols).drop(
        ["__pbi_elig"] + [f"__pbi_m_{i}" for i in range(1, len(rules) + 1)]
    )

    changes_sample: list[dict[str, str]] = []
    rule_summaries: list[str] = []
    for idx, (_mask_expr, _then_expr, label) in enumerate(rule_exprs, start=1):
        cnt = per_rule_counts[label]
        if cnt == 0:
            continue
        mask_series = tmp_frame[f"__pbi_m_{idx}"]
        sample_pairs: list[str] = []
        matched_indices = [i for i, flag in enumerate(mask_series.to_list()) if flag]
        seen_pairs: set[tuple[str, str]] = set()
        for row_i in matched_indices:
            old_v = df[target][row_i] if target_exists else None
            new_v = out_df[target][row_i]
            old_s = "<brak>" if old_v is None or str(old_v).strip() == "" else str(old_v)
            new_s = "<brak>" if new_v is None or str(new_v).strip() == "" else str(new_v)
            pair = (old_s, new_s)
            if pair not in seen_pairs:
                seen_pairs.add(pair)
                sample_pairs.append(f"{old_s} → {new_s}")
                if len(changes_sample) < 10:
                    changes_sample.append({"rule": label, "from": old_s, "to": new_s})
            if len(sample_pairs) >= 3:
                break
        sample_txt = f" ({', '.join(sample_pairs)})" if sample_pairs else ""
        rule_summaries.append(f"[{label}]: {cnt}{sample_txt}")

    detail_txt = f" — {'; '.join(rule_summaries)}" if rule_summaries else ""
    ctx.record_audit(
        "replace_when",
        f"kolumna '{target}': zmieniono {total_matched} wiersz(y){detail_txt}",
        target=target,
        total_matched=total_matched,
        rules=per_rule_counts,
        changes_sample=changes_sample,
    )
    return out_df


def _load_lookup_source(
    ctx: RunContext,
    *,
    from_file: str | None,
    from_dataset: str | None,
    from_database: dict[str, Any] | None,
    reader_options: dict[str, Any],
    clean_lookup_columns: bool,
) -> pl.DataFrame:
    sources_set = sum(x is not None for x in (from_file, from_dataset, from_database))
    if sources_set != 1:
        raise ConfigError(
            "lookup requires exactly one of: 'from_file', 'from_dataset', or 'from_database'."
        )

    if from_dataset is not None:
        if from_dataset not in ctx.datasets:
            raise ConfigError(
                f"lookup: dataset '{from_dataset}' not found in context. "
                "Add it to 'depends_on' so it runs first."
            )
        ref = ctx.datasets[from_dataset]
    elif from_database is not None:
        ref = database_connector(ctx, **from_database)
    else:
        assert from_file is not None
        matches = expand_local_paths(from_file, ctx.project_root)
        if not matches:
            raise FileNotFoundError(
                format_missing_input_message(
                    from_file, ctx.project_root, label="pliku słownika (lookup)"
                )
            )
        opts = {"as_strings": True, **reader_options}
        ref = read_local_files(matches, **opts)

    if clean_lookup_columns:
        ref = _clean_columns_fn(ref, ctx)
    return ref


@register_transform("lookup")
def lookup(
    df: pl.DataFrame,
    ctx: RunContext,
    from_file: str | None = None,
    from_dataset: str | None = None,
    from_database: dict[str, Any] | None = None,
    on: str | list[str] | None = None,
    left_on: str | list[str] | None = None,
    right_on: str | list[str] | None = None,
    value_column: str | None = None,
    target_column: str | None = None,
    columns: dict[str, str] | list[str] | None = None,
    normalize_keys: bool = True,
    strip_accents: bool = False,
    only_if_null: bool = False,
    on_missing: str | None = "keep",
    default_value: Any = None,
    on_duplicate: str = "error",
    match_column: str | None = None,
    match_label: str | None = None,
    unmapped_output: str | None = None,
    unmapped_extra_columns: list[str] | None = None,
    clean_if_empty: bool = True,
    clean_lookup_columns: bool = False,
    **reader_options: Any,
) -> pl.DataFrame:
    """Map or replace IDs/attributes from a reference Excel/CSV file, dataset, or SQL database."""
    missing_mode = "null" if on_missing is None else str(on_missing)
    if missing_mode not in {"keep", "null", "default", "error"}:
        raise ConfigError(f"lookup: unsupported on_missing '{on_missing}'.")
    if on_duplicate not in {"error", "first", "last"}:
        raise ConfigError(f"lookup: unsupported on_duplicate '{on_duplicate}'.")

    if on is not None:
        l_keys = [on] if isinstance(on, str) else list(on)
        r_keys = list(l_keys)
    else:
        if left_on is None or right_on is None:
            raise ConfigError("lookup requires 'on' or both 'left_on' and 'right_on'.")
        l_keys = [left_on] if isinstance(left_on, str) else list(left_on)
        r_keys = [right_on] if isinstance(right_on, str) else list(right_on)
    if len(l_keys) != len(r_keys) or not l_keys:
        raise ConfigError("lookup: 'left_on' and 'right_on' must have the same non-zero length.")

    if columns is not None:
        col_map = {c: c for c in columns} if isinstance(columns, list) else dict(columns)
    elif value_column is not None:
        col_map = {value_column: target_column or l_keys[0]}
    else:
        raise ConfigError("lookup requires 'value_column' or 'columns'.")

    missing_left = [c for c in l_keys if c not in df.columns]
    if missing_left:
        raise ConfigError(f"lookup: key column(s) not found in input data: {missing_left}")

    ref = _load_lookup_source(
        ctx,
        from_file=from_file,
        from_dataset=from_dataset,
        from_database=from_database,
        reader_options=reader_options,
        clean_lookup_columns=clean_lookup_columns,
    )

    missing_right = [c for c in r_keys + list(col_map) if c not in ref.columns]
    if missing_right:
        raise ConfigError(f"lookup: column(s) not found in lookup table: {missing_right}")

    key_names = [f"__pbi_k_{i}" for i in range(len(l_keys))]
    ref_prepped = ref.with_columns(
        [
            _normalize_key_expr(
                rk, normalize=normalize_keys, strip_accents=strip_accents
            ).alias(kn)
            for rk, kn in zip(r_keys, key_names, strict=True)
        ]
    )
    # Ignore empty/blank key rows in mapping spreadsheets.
    any_key_present = functools.reduce(
        operator.or_, (pl.col(kn).is_not_null() for kn in key_names)
    )
    ref_prepped = ref_prepped.filter(any_key_present)

    # Guard against duplicate keys in reference table.
    n_unique = ref_prepped.select(key_names).n_unique()
    if n_unique < ref_prepped.height:
        if on_duplicate == "error":
            dupes = (
                ref_prepped.group_by(key_names)
                .len()
                .filter(pl.col("len") > 1)
                .head(5)
                .to_dicts()
            )
            raise ValueError(
                f"lookup: duplicate key(s) found in reference table (set on_duplicate='first' "
                f"or fix mapping): {dupes}"
            )
        ref_prepped = ref_prepped.unique(
            subset=key_names, keep=on_duplicate, maintain_order=True  # type: ignore[arg-type]
        )

    ref_selected = ref_prepped.select(
        key_names
        + [pl.col(src).alias(f"__pbi_v_{dst}") for src, dst in col_map.items()]
        + [pl.lit(True).alias("__pbi_matched")]
    )

    left_prepped = df.with_columns(
        [
            _normalize_key_expr(
                lk, normalize=normalize_keys, strip_accents=strip_accents
            ).alias(kn)
            for lk, kn in zip(l_keys, key_names, strict=True)
        ]
    )

    primary_target = next(iter(col_map.values()))
    eligible_expr = (
        _missing_mask(df, primary_target)
        if (only_if_null and primary_target in df.columns)
        else pl.lit(True)
    )

    joined = left_prepped.join(
        ref_selected, on=key_names, how="left", validate="m:1"
    ).with_columns(
        eligible_expr.alias("__pbi_elig"),
        pl.col("__pbi_matched").fill_null(False).alias("__pbi_matched"),
    )
    joined = joined.with_columns(
        (pl.col("__pbi_elig") & pl.col("__pbi_matched")).alias("__pbi_new_match"),
        (pl.col("__pbi_elig") & ~pl.col("__pbi_matched")).alias("__pbi_unmatched"),
    )

    eligible_count = int(joined["__pbi_elig"].sum())
    matched_count = int(joined["__pbi_new_match"].sum())
    unmatched_count = int(joined["__pbi_unmatched"].sum())
    already_filled = df.height - eligible_count

    exported_path: str | None = None
    if unmapped_output:
        unmapped_target = resolve_path(unmapped_output, ctx.project_root)
        unmatched_rows = joined.filter(pl.col("__pbi_unmatched"))
        if unmatched_rows.height > 0:
            export_cols = list(dict.fromkeys(l_keys + list(unmapped_extra_columns or [])))
            summary = (
                unmatched_rows.group_by(export_cols, maintain_order=True)
                .len(name="occurrence_count")
                .sort("occurrence_count", descending=True)
                .with_columns(pl.lit(None, dtype=pl.String).alias("mapped_id"))
            )
            _write_sidecar(summary, unmapped_target, ctx, sheet_name="unmapped")
            exported_path = str(unmapped_target)
        elif clean_if_empty and unmapped_target.is_file():
            unmapped_target.unlink()

    if missing_mode == "error" and unmatched_count > 0:
        sample = joined.filter(pl.col("__pbi_unmatched")).select(l_keys).head(5).to_dicts()
        extra = f" Unmapped keys exported to {exported_path}." if exported_path else ""
        raise ValueError(
            f"lookup: {unmatched_count} row(s) had no match on {l_keys}. Sample: {sample}.{extra}"
        )

    update_exprs: list[pl.Expr] = []
    for _src, dst in col_map.items():
        new_col = pl.col(f"__pbi_v_{dst}")
        new_dtype = joined.schema[f"__pbi_v_{dst}"]
        dst_exists = dst in df.columns

        if dst_exists and (only_if_null or missing_mode == "keep"):
            fallback = pl.col(dst)
        elif missing_mode == "default":
            fallback = pl.lit(default_value)
        else:
            fallback = pl.lit(None, dtype=new_dtype)

        if dst_exists and (only_if_null or missing_mode == "keep"):
            old_dtype = df.schema[dst]
            if old_dtype != new_dtype and pl.String in {old_dtype, new_dtype}:
                new_col = new_col.cast(pl.String)
                fallback = fallback.cast(pl.String)

        update_exprs.append(
            pl.when(pl.col("__pbi_new_match")).then(new_col).otherwise(fallback).alias(dst)
        )

    label = match_label or (
        Path(from_file).stem if from_file else (from_dataset or "database")
    )
    source_display = (
        Path(from_file).name if from_file else (from_dataset or "database")
    )
    if match_column:
        prev = (
            pl.col(match_column).cast(pl.String)
            if match_column in df.columns
            else pl.lit(None, dtype=pl.String)
        )
        update_exprs.append(
            pl.when(pl.col("__pbi_new_match")).then(pl.lit(label)).otherwise(prev).alias(
                match_column
            )
        )

    # Collect concrete sample ID changes and unmatched keys for informative CLI/agent logs.
    changes_sample: list[dict[str, str]] = []
    change_snippets: list[str] = []
    if matched_count > 0:
        matched_rows = (
            joined.filter(pl.col("__pbi_new_match"))
            .select(l_keys + [f"__pbi_v_{primary_target}"])
            .unique(maintain_order=True)
            .head(8)
        )
        for row in matched_rows.iter_rows():
            src_key = format_key_tuple(row[: len(l_keys)])
            dst_val = "<brak>" if row[-1] is None else str(row[-1])
            changes_sample.append({"from": src_key, "to": dst_val})
            change_snippets.append(f"{src_key} → {dst_val}")

    unmatched_keys_sample: list[str] = []
    if unmatched_count > 0:
        unmatched_unique = (
            joined.filter(pl.col("__pbi_unmatched"))
            .select(l_keys)
            .unique(maintain_order=True)
            .head(10)
        )
        unmatched_keys_sample = [format_key_tuple(row) for row in unmatched_unique.iter_rows()]

    drop_cols = (
        key_names
        + [f"__pbi_v_{dst}" for dst in col_map.values()]
        + ["__pbi_matched", "__pbi_elig", "__pbi_new_match", "__pbi_unmatched"]
    )
    out_df = joined.with_columns(update_exprs).drop(drop_cols)

    msg_parts = [f"[{label}] dopasowano {matched_count} wiersz(y) w {source_display}"]
    if change_snippets:
        preview_changes = ", ".join(change_snippets[:5])
        if len(change_snippets) > 5:
            preview_changes += ", ..."
        msg_parts.append(f"(zmiany: {preview_changes})")
    if unmatched_count > 0:
        u_txt = ", ".join(unmatched_keys_sample[:6])
        if len(unmatched_keys_sample) > 6:
            u_txt += ", ..."
        msg_parts.append(
            f"; dla {unmatched_count} wiersz(y) nie znaleziono dopasowania "
            f"(klucze: {u_txt})"
        )
    if already_filled:
        msg_parts.append(f"; pominięto już wypełnione: {already_filled}")
    if exported_path:
        msg_parts.append(f"; niezmapowane zapisano w: {exported_path}")
    ctx.record_audit(
        "lookup",
        " ".join(msg_parts).replace(" ;", ";"),
        label=label,
        source=source_display,
        matched=matched_count,
        unmatched=unmatched_count,
        skipped_existing=already_filled,
        changes_sample=changes_sample,
        unmatched_keys_sample=unmatched_keys_sample,
        unmapped_output=exported_path,
    )
    return out_df


@register_transform("quarantine")
def quarantine(
    df: pl.DataFrame,
    ctx: RunContext,
    when: dict[str, Any],
    output: str,
    reason: str = "Quarantined row",
    columns: list[str] | None = None,
    deduplicate: bool = False,
    drop_from_main: bool = False,
    fail_if_any: bool = False,
    clean_if_empty: bool = True,
) -> pl.DataFrame:
    """Export matching problematic/unmapped rows to a sidecar file (optionally drop or fail)."""
    cond_expr = build_condition_expr(when)
    flagged = df.filter(cond_expr)
    target = resolve_path(output, ctx.project_root)

    exported_count = 0
    if flagged.height > 0:
        export_df = flagged.select(columns) if columns else flagged
        if deduplicate:
            group_cols = list(export_df.columns)
            export_df = (
                export_df.group_by(group_cols, maintain_order=True)
                .len(name="occurrence_count")
                .sort("occurrence_count", descending=True)
                .with_columns(pl.lit(reason).alias("_reason"))
            )
        else:
            export_df = export_df.with_columns(pl.lit(reason).alias("_reason"))
        _write_sidecar(export_df, target, ctx, sheet_name="quarantine")
        exported_count = export_df.height
    elif clean_if_empty and target.is_file():
        target.unlink()

    ctx.record_audit(
        "quarantine",
        f"odłożono {flagged.height} wiersz(y) ({exported_count} unikalnych) — "
        f"plik kwarantanny znajdziesz w lokalizacji: {target}"
        if flagged.height > 0
        else "0 wierszy wymagających kwarantanny",
        flagged=flagged.height,
        exported=exported_count,
        output=str(target) if flagged.height > 0 else None,
        dropped_from_main=drop_from_main,
    )

    if fail_if_any and flagged.height > 0:
        raise ValueError(
            f"quarantine: {flagged.height} row(s) matched '{reason}'. Exported to {target}."
        )

    return df.filter(~cond_expr) if drop_from_main else df


@register_transform("surrogate_key")
def surrogate_key(
    df: pl.DataFrame,
    ctx: RunContext,
    target: str,
    columns: list[str],
    prefix: str = "",
    length: int = 12,
    normalize: bool = True,
    uppercase: bool = True,
    only_if_null: bool = False,
) -> pl.DataFrame:
    """Generate a deterministic SHA-256 surrogate key from business key `columns`."""
    missing = [c for c in columns if c not in df.columns]
    if missing:
        raise ConfigError(f"surrogate_key: column(s) not found: {missing}")

    key_len = max(6, min(int(length), 64))
    key_frame = df.select(
        [
            _normalize_key_expr(c, normalize=normalize, strip_accents=normalize)
            .fill_null("")
            .alias(f"__sk_{i}")
            for i, c in enumerate(columns)
        ]
    )
    hashes: list[str] = []
    for row in key_frame.iter_rows():
        raw = "\x1f".join(str(v) for v in row).encode("utf-8")
        digest = hashlib.sha256(raw).hexdigest()[:key_len]
        if uppercase:
            digest = digest.upper()
        hashes.append(f"{prefix}{digest}")

    new_series = pl.Series("__pbi_sk", hashes, dtype=pl.String)
    if only_if_null and target in df.columns:
        mask = _missing_mask(df, target)
        return (
            df.with_columns(new_series)
            .with_columns(
                pl.when(mask)
                .then(pl.col("__pbi_sk"))
                .otherwise(pl.col(target).cast(pl.String))
                .alias(target)
            )
            .drop("__pbi_sk")
        )
    return df.with_columns(new_series.alias(target))


@register_transform("split_column")
def split_column(
    df: pl.DataFrame,
    ctx: RunContext,
    column: str,
    separator: str,
    into: list[str],
    trim_parts: bool = True,
    drop_original: bool = False,
) -> pl.DataFrame:
    """Split a string column by `separator` into named output columns."""
    if column not in df.columns:
        raise ConfigError(f"split_column: column '{column}' not found.")
    if not into:
        raise ConfigError("split_column requires a non-empty 'into' column list.")

    parts_col = "__pbi_split"
    work = df.with_columns(
        pl.col(column)
        .cast(pl.String)
        .str.split_exact(separator, len(into) - 1)
        .alias(parts_col)
    )
    exprs: list[pl.Expr] = []
    for idx, name in enumerate(into):
        field = pl.col(parts_col).struct.field(f"field_{idx}")
        if trim_parts:
            field = field.str.strip_chars()
            field = pl.when(field == "").then(None).otherwise(field)
        exprs.append(field.alias(name))

    out = work.with_columns(exprs).drop(parts_col)
    if drop_original and column not in into:
        out = out.drop(column)
    return out


@register_transform("aggregate")
def aggregate(
    df: pl.DataFrame,
    ctx: RunContext,
    group_by: list[str],
    aggregations: dict[str, str] | list[dict[str, Any]],
    maintain_order: bool = True,
) -> pl.DataFrame:
    """Group rows by `group_by` and apply standard BI aggregations (sum, mean, count, ...)."""
    missing = [c for c in group_by if c not in df.columns]
    if missing:
        raise ConfigError(f"aggregate: group_by column(s) not found: {missing}")

    items: list[dict[str, Any]]
    if isinstance(aggregations, dict):
        items = [{"column": c, "agg": a, "alias": c} for c, a in aggregations.items()]
    else:
        items = list(aggregations)

    agg_exprs: list[pl.Expr] = []
    for item in items:
        col_name = item["column"]
        agg_name = str(item["agg"]).lower()
        alias = str(item.get("alias") or col_name)
        if agg_name == "count" and col_name == "*":
            agg_exprs.append(pl.len().alias(alias))
            continue
        if col_name not in df.columns:
            raise ConfigError(f"aggregate: column '{col_name}' not found.")
        col = pl.col(col_name)
        mapping = {
            "sum": col.sum(),
            "mean": col.mean(),
            "avg": col.mean(),
            "min": col.min(),
            "max": col.max(),
            "count": col.count(),
            "n_unique": col.n_unique(),
            "first": col.first(),
            "last": col.last(),
            "concat": col.cast(pl.String).drop_nulls().unique().sort().str.join(", "),
        }
        if agg_name not in mapping:
            raise ConfigError(
                f"aggregate: unsupported agg '{agg_name}'. Supported: {sorted(mapping)}"
            )
        agg_exprs.append(mapping[agg_name].alias(alias))

    return df.group_by(group_by, maintain_order=maintain_order).agg(agg_exprs)
