"""Tests for ID remapping, conditional rules, quarantine, `pbi transform`, and `pbi diff`."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import polars as pl
import pytest
from typer.testing import CliRunner

from pbi_cli.config import Settings
from pbi_cli.connectors.local_file import read_single_file
from pbi_cli.context import RunContext
from pbi_cli.main import create_app
from pbi_cli.transforms.id_mapping import (
    aggregate,
    lookup,
    normalize_text,
    quarantine,
    replace_text,
    replace_when,
    split_column,
    surrogate_key,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
runner = CliRunner()


def _ctx(tmp_path: Path, datasets: dict[str, pl.DataFrame] | None = None) -> RunContext:
    return RunContext(
        project_root=tmp_path,
        pipeline_dir=tmp_path,
        pipeline_name="unit",
        run_id="run_test",
        settings=Settings(),
        datasets=datasets or {},
    )


def _ensure_external_fixtures() -> None:
    sample_dir = REPO_ROOT / "data" / "samples" / "external-orders"
    if (
        (sample_dir / "raw_orders_2026_03.xlsx").is_file()
        and (REPO_ROOT / "data" / "mappings" / "clients_map.xlsx").is_file()
    ):
        return
    sys.path.insert(0, str(sample_dir))
    try:
        from generate_fixtures import build_external_fixtures

        build_external_fixtures(REPO_ROOT)
    finally:
        sys.path.pop(0)


def test_external_orders_recipe_e2e(tmp_path: Path) -> None:
    _ensure_external_fixtures()
    app = create_app()
    out_xlsx = tmp_path / "orders_marzec.xlsx"
    quarantine_xlsx = tmp_path / "unmapped_clients.xlsx"

    res = runner.invoke(
        app,
        [
            "transform",
            str(REPO_ROOT / "data" / "samples" / "external-orders" / "raw_orders_2026_03.xlsx"),
            "--recipe",
            "external-orders",
            "--output",
            str(out_xlsx),
            "--param",
            f"quarantine_file={quarantine_xlsx}",
        ],
    )
    assert res.exit_code == 0, res.stdout
    assert "by_ext_id" in res.stdout
    assert "by_name_city" in res.stdout
    assert "replace_when" in res.stdout
    assert "quarantine" in res.stdout
    assert out_xlsx.is_file()
    assert (tmp_path / "orders_marzec.csv").is_file()
    assert quarantine_xlsx.is_file()

    df = pl.read_csv(
        tmp_path / "orders_marzec.csv",
        separator=";",
        schema_overrides={"product_code": pl.String},
    )
    by_order = {row["order_no"]: row for row in df.to_dicts()}

    assert len(by_order) == 6  # Suma row excluded
    assert by_order["ZAM-01"]["client_id"] == "CLI-001"
    assert by_order["ZAM-01"]["_client_match"] == "by_ext_id"
    assert by_order["ZAM-01"]["product_code"] == "SKU-MON-27"

    assert by_order["ZAM-02"]["client_id"] == "CLI-002"
    assert by_order["ZAM-02"]["_client_match"] == "by_ext_id"

    # Fallback matched by (customer_name, city) despite Polish diacritics & double space
    assert by_order["ZAM-03"]["client_id"] == "CLI-004"
    assert by_order["ZAM-03"]["_client_match"] == "by_name_city"
    assert by_order["ZAM-03"]["product_code"] == "SKU-BI-PRO"

    # Multi-criteria replace_when rules
    assert by_order["ZAM-04"]["client_id"] == "CLI-VIP-001"
    assert by_order["ZAM-04"]["_client_match"] == "rule_vip_acme"
    assert by_order["ZAM-04"]["client_group"] == "VIP"

    assert by_order["ZAM-05"]["client_id"] == "CLI-INTL-POOL"
    assert by_order["ZAM-05"]["_client_match"] == "rule_intl_temp"

    # Unmapped client stays null in main table and is exported to quarantine workbook
    assert by_order["ZAM-06"]["client_id"] is None
    assert by_order["ZAM-06"]["product_code"] == "99999"  # on_missing: keep
    assert by_order["ZAM-01"]["line_id"].startswith("ORD_")

    q_df = read_single_file(quarantine_xlsx)
    assert q_df.height == 1
    assert q_df["ext_client_id"][0] == "NEW-999"
    assert q_df["occurrence_count"][0] == 1


def test_lookup_from_dataset_database_and_guards(tmp_path: Path) -> None:
    # Int -> String ID replacement using a dataset lookup
    ref_df = pl.DataFrame({"old_id": [10, 20], "new_id": ["CLI-10", "CLI-20"]})
    ctx = _ctx(tmp_path, datasets={"ref_clients": ref_df})
    df = pl.DataFrame({"old_id": [10, 30], "amt": [100, 200]})

    out = lookup(
        df,
        ctx,
        from_dataset="ref_clients",
        on="old_id",
        value_column="new_id",
        target_column="old_id",
        on_missing="keep",
    )
    assert out["old_id"].to_list() == ["CLI-10", "30"]

    # Duplicate key guard raises by default, passes with on_duplicate="first"
    dup_ref = pl.DataFrame({"k": ["A", "a"], "v": ["1", "2"]})
    ctx_dup = _ctx(tmp_path, datasets={"dup": dup_ref})
    with pytest.raises(ValueError, match="duplicate key"):
        lookup(
            pl.DataFrame({"k": ["A"]}),
            ctx_dup,
            from_dataset="dup",
            on="k",
            value_column="v",
        )
    resolved = lookup(
        pl.DataFrame({"k": ["A"]}),
        ctx_dup,
        from_dataset="dup",
        on="k",
        value_column="v",
        on_duplicate="first",
    )
    assert resolved["k"].to_list() == ["1"]

    # Database lookup + on_missing="error" still exports unmapped_output before raising
    db = tmp_path / "map.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE m (ext TEXT, canon TEXT)")
        conn.execute("INSERT INTO m VALUES ('X1', 'CAN-1')")
        conn.commit()
    unmapped = tmp_path / "missing.csv"
    with pytest.raises(ValueError, match="no match"):
        lookup(
            pl.DataFrame({"ext": ["X1", "X2"]}),
            _ctx(tmp_path),
            from_database={"connection": f"sqlite:///{db}", "query": "SELECT ext, canon FROM m"},
            on="ext",
            value_column="canon",
            target_column="canon_id",
            on_missing="error",
            unmapped_output=str(unmapped),
        )
    assert unmapped.is_file()
    assert pl.read_csv(unmapped, separator=";")["ext"].to_list() == ["X2"]


def test_replace_when_nested_conditions_and_quarantine(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    df = pl.DataFrame(
        {
            "id": ["A1", "B2", "C3", None],
            "fallback": ["FB1", "FB2", "FB3", "FB4"],
            "country": ["PL", "DE", "PL", "PL"],
            "amt": [500, 1500, 50, 200],
        }
    )
    out = replace_when(
        df,
        ctx,
        target="id",
        keep_original=False,
        else_value="OTHER",
        rule_column="_rule",
        rules=[
            {
                "label": "high_or_de",
                "when": {
                    "any": [
                        {"column": "amt", "operator": "between", "value": [1000, 2000]},
                        {
                            "all": [
                                {"column": "country", "operator": "eq", "value": "PL"},
                                {"not": {"column": "amt", "operator": "lt", "value": 400}},
                            ]
                        },
                    ]
                },
                "then": "PRIORITY",
            },
            {
                "label": "missing_id",
                "when": {"column": "id", "operator": "is_null"},
                "then_column": "fallback",
            },
        ],
    )
    assert out["id"].to_list() == ["PRIORITY", "PRIORITY", "OTHER", "FB4"]
    assert out["_rule"].to_list() == ["high_or_de", "high_or_de", None, "missing_id"]

    # Quarantine with drop_from_main + clean_if_empty on second run
    q_file = tmp_path / "bad.csv"
    cleaned = quarantine(
        out,
        ctx,
        when={"column": "id", "operator": "eq", "value": "OTHER"},
        output=str(q_file),
        reason="Unclassified",
        drop_from_main=True,
    )
    assert cleaned.height == 3
    assert q_file.is_file()

    # Running quarantine on clean data removes stale file
    quarantine(
        cleaned,
        ctx,
        when={"column": "id", "operator": "eq", "value": "OTHER"},
        output=str(q_file),
    )
    assert not q_file.exists()


def test_text_split_surrogate_and_aggregate(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    df = pl.DataFrame(
        {
            "raw_code": ["FV/2026/42", "fv/2026/7"],
            "city": ["  Łódź\u00a0 ", "Gdańsk"],
            "combo": ["PL-A", "DE-B"],
            "grp": ["G1", "G1"],
            "qty": [2, 3],
        }
    )
    df = replace_text(
        df, ctx, columns=["raw_code"], pattern=r"^FV/\d{4}/", replacement="", regex=True,
        case_insensitive=True,
    )
    df = normalize_text(
        df, ctx, columns=["raw_code"], pad_left={"width": 4, "char": "0"}
    )
    df = normalize_text(
        df, ctx, columns=["city"], case="upper", strip_accents=True, target_suffix="_norm"
    )
    df = split_column(df, ctx, column="combo", separator="-", into=["cc", "tier"])
    df = surrogate_key(df, ctx, target="sk", columns=["raw_code", "city_norm"], prefix="K_")

    assert df["raw_code"].to_list() == ["0042", "0007"]
    assert df["city_norm"].to_list() == ["LODZ", "GDANSK"]
    assert df["cc"].to_list() == ["PL", "DE"]
    assert len(df["sk"][0]) == 14 and df["sk"][0].startswith("K_")

    agg = aggregate(
        df,
        ctx,
        group_by=["grp"],
        aggregations=[
            {"column": "qty", "agg": "sum", "alias": "total_qty"},
            {"column": "cc", "agg": "concat", "alias": "countries"},
            {"column": "*", "agg": "count", "alias": "rows"},
        ],
    )
    assert agg.to_dicts() == [{"grp": "G1", "total_qty": 5, "countries": "DE, PL", "rows": 2}]


def test_cli_diff_and_init_recipe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PBI_PROJECT_ROOT", str(tmp_path))
    (tmp_path / ".pbi-root").touch()
    app = create_app()

    # Init recipe + list recipes + validate
    init_res = runner.invoke(app, ["init", "vendor-x", "--type", "recipe"])
    assert init_res.exit_code == 0, init_res.stdout
    assert (tmp_path / "recipes" / "vendor-x.yaml").is_file()

    list_res = runner.invoke(app, ["list", "recipes"])
    assert list_res.exit_code == 0, list_res.stdout
    assert "vendor-x" in list_res.stdout

    val_res = runner.invoke(app, ["validate", "--all"])
    assert val_res.exit_code == 0, val_res.stdout

    # Diff two files by key
    before = tmp_path / "before.csv"
    after = tmp_path / "after.csv"
    before.write_text("order_no;client_id;amt\n1;OLD-1;100\n2;OLD-2;200\n", encoding="utf-8-sig")
    after.write_text(
        "order_no;client_id;amt;tag\n1;CLI-001;100;ok\n3;CLI-003;300;new\n", encoding="utf-8-sig"
    )
    diff_res = runner.invoke(app, ["diff", str(before), str(after), "--key", "order_no"])
    assert diff_res.exit_code == 0, diff_res.stdout
    assert "OLD-1" in diff_res.stdout
    assert "CLI-001" in diff_res.stdout
    assert "+1 added" in diff_res.stdout
    assert "-1 removed" in diff_res.stdout
