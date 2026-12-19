"""Example auto-loaded project extension providing Polish NIP helpers.

Any `.py` file (not starting with `_`) inside `extensions/` is loaded automatically
when `pbi` starts. You can also expose a `register(app: typer.Typer)` function to
attach custom CLI subcommand groups (see the commented example at the bottom).
"""

from __future__ import annotations

import polars as pl

from pbi_cli.context import RunContext
from pbi_cli.registry import register_transform, register_validator

_NIP_WEIGHTS = (6, 5, 7, 2, 3, 4, 5, 6, 7)


def _is_valid_nip(value: str | None) -> bool:
    if value is None:
        return True
    digits = value.strip()
    if len(digits) != 10 or not digits.isdigit():
        return False
    checksum = sum(int(d) * w for d, w in zip(digits[:9], _NIP_WEIGHTS, strict=True)) % 11
    return checksum == int(digits[9])


@register_transform("normalize_nip")
def normalize_nip(df: pl.DataFrame, ctx: RunContext, column: str = "nip") -> pl.DataFrame:
    """Strip spaces, dashes, and an optional leading `PL` prefix from a Polish NIP column."""
    cleaned = (
        pl.col(column)
        .cast(pl.String)
        .str.strip_chars()
        .str.to_uppercase()
        .str.strip_prefix("PL")
        .str.replace_all(r"[\s\-]+", "")
    )
    cleaned = pl.when(cleaned == "").then(None).otherwise(cleaned)
    return df.with_columns(cleaned.alias(column))


@register_validator("valid_nip")
def valid_nip(
    df: pl.DataFrame, ctx: RunContext, column: str = "nip", ignore_nulls: bool = True
) -> tuple[bool, str]:
    """Validate 10-digit Polish NIP checksums in `column`."""
    if column not in df.columns:
        return False, f"Column '{column}' not found."
    values = df[column].drop_nulls().to_list() if ignore_nulls else df[column].to_list()
    invalid = [v for v in values if not _is_valid_nip(None if v is None else str(v))]
    if invalid:
        return False, f"Found {len(invalid)} invalid NIP value(s), e.g. {invalid[:3]}."
    return True, f"All {len(values)} NIP value(s) passed checksum validation."


# Example: attach a custom subcommand group (`pbi nbp ...`):
#
# import typer
#
# def register(app: typer.Typer) -> None:
#     nbp_app = typer.Typer(help="Fetch FX rates from api.nbp.pl.")
#
#     @nbp_app.command("ping")
#     def ping() -> None:
#         typer.echo("NBP extension ready.")
#
#     app.add_typer(nbp_app, name="nbp")
