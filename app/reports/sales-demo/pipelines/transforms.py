"""Custom Polars transforms for the `sales-demo` report pipeline."""

from __future__ import annotations

import polars as pl

from pbi_cli.runner import RunContext


def enrich_sales(df: pl.DataFrame, ctx: RunContext) -> pl.DataFrame:
    """Join sales lines with `dim_product` and compute COGS / gross margin safely."""
    products = ctx.datasets["dim_product"].select(["sku", "category", "unit_cost_pln"])
    before = df.height
    joined = df.join(products, on="sku", how="left", validate="m:1")
    if joined.height != before:
        raise ValueError(f"Unexpected join fan-out: {before} -> {joined.height} rows.")

    return joined.with_columns(
        (pl.col("quantity") * pl.col("unit_cost_pln")).round(2).alias("cogs_pln"),
        (pl.col("net_amount_pln") - (pl.col("quantity") * pl.col("unit_cost_pln")))
        .round(2)
        .alias("gross_margin_pln"),
    )


def month_label_to_date(df: pl.DataFrame, ctx: RunContext) -> pl.DataFrame:
    """Convert unpivoted `YYYY_MM` header labels into `month_start` `Date` values."""
    return df.with_columns(
        pl.concat_str([pl.col("month_label").str.replace("_", "-"), pl.lit("-01")])
        .str.to_date("%Y-%m-%d")
        .alias("month_start")
    ).drop("month_label")
