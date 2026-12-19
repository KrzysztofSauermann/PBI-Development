"""Tests for multi-source `join` transform, `pbi join` CLI, and portable SQLite writer/inspect."""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

import openpyxl
import polars as pl
import pytest
from typer.testing import CliRunner

from pbi_cli.config import Settings
from pbi_cli.connectors.database import database_connector, inspect_sqlite_metadata
from pbi_cli.connectors.local_file import read_single_file
from pbi_cli.context import RunContext
from pbi_cli.main import create_app
from pbi_cli.transforms.joining import join_dataframes
from pbi_cli.writers.builtin import write_sqlite

REPO_ROOT = Path(__file__).resolve().parents[2]
runner = CliRunner()


def _ctx(tmp_path: Path) -> RunContext:
    return RunContext(
        project_root=tmp_path,
        pipeline_dir=tmp_path,
        pipeline_name="unit_join",
        run_id="join_test",
        settings=Settings(),
    )


def test_join_modes_selection_and_coalesce() -> None:
    left = pl.DataFrame(
        {"sku": ["001", "002", "003"], "qty": [10, 20, 30], "note": ["a", "b", "c"]}
    )
    right = pl.DataFrame(
        {"sku": ["001", " 002 ", "004"], "cat": ["HW", "SW", "SRV"], "note": ["x", "y", "z"]}
    )

    # LEFT join selecting chosen columns with aliases
    res_left = join_dataframes(
        left,
        right,
        how="left",
        on="sku",
        left_columns=["sku", "qty:quantity"],
        right_columns=["cat:category"],
    )
    assert res_left.columns == ["sku", "quantity", "category"]
    assert res_left.to_dicts() == [
        {"sku": "001", "quantity": 10, "category": "HW"},
        {"sku": "002", "quantity": 20, "category": "SW"},
        {"sku": "003", "quantity": 30, "category": None},
    ]

    # RIGHT join coalesces shared key from right side when left is missing
    res_right = join_dataframes(left, right, how="right", on="sku", suffix="_r")
    assert sorted(res_right["sku"].str.strip_chars().to_list()) == ["001", "002", "004"]
    assert "note_r" in res_right.columns
    row_004 = res_right.filter(pl.col("sku") == "004").to_dicts()[0]
    assert row_004["qty"] is None
    assert row_004["cat"] == "SRV"

    # INNER join
    res_inner = join_dataframes(left, right, how="inner", on="sku")
    assert res_inner.height == 2

    # FULL / OUTER alias
    res_full = join_dataframes(left, right, how="outer", on="sku")
    assert res_full.height == 4
    assert sorted(res_full["sku"].str.strip_chars().to_list()) == ["001", "002", "003", "004"]

    # SEMI and ANTI
    res_semi = join_dataframes(left, right, how="semi", on="sku", left_columns=["sku"])
    assert res_semi["sku"].to_list() == ["001", "002"]
    res_anti = join_dataframes(left, right, how="anti", on="sku", left_columns=["sku"])
    assert res_anti["sku"].to_list() == ["003"]

    # CROSS
    res_cross = join_dataframes(
        pl.DataFrame({"a": [1, 2]}),
        pl.DataFrame({"b": ["x", "y", "z"]}),
        how="cross",
    )
    assert res_cross.height == 6


def test_cli_join_excel_and_csv_to_xlsx_and_sqlite(tmp_path: Path) -> None:
    # Create an Excel file (left) and a CSV file (right) with different key names & accents
    xlsx_left = tmp_path / "orders.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["Order ID", "Miasto", "Kwota"])
    ws.append(["O-1", "Łódź", 100])
    ws.append(["O-2", "Gdańsk", 250])
    ws.append(["O-3", "Poznań", 50])
    wb.save(xlsx_left)

    csv_right = tmp_path / "regions.csv"
    csv_right.write_text(
        "city;region;manager\nLodz;Central;Anna\nGdansk;North;Piotr\nKrakow;South;Ewa\n",
        encoding="utf-8-sig",
    )

    out_xlsx = tmp_path / "merged.xlsx"
    out_db = tmp_path / "local.sqlite"
    app = create_app()

    # RIGHT join Excel + CSV, selecting chosen columns with aliases, cleaning names, strip accents
    res = runner.invoke(
        app,
        [
            "join",
            str(xlsx_left),
            str(csv_right),
            "--how",
            "right",
            "--clean-columns",
            "--left-on",
            "miasto",
            "--right-on",
            "city",
            "--strip-accents",
            "--left-cols",
            "order_id,miasto:city_name,kwota:amount",
            "--right-cols",
            "region,manager:owner",
            "--output",
            str(out_xlsx),
        ],
    )
    assert res.exit_code == 0, res.stdout
    assert out_xlsx.is_file()
    merged = read_single_file(out_xlsx, table_name="merged")
    assert merged.columns == ["order_id", "city_name", "amount", "region", "owner"]
    assert merged.height == 3
    by_region = {r["region"]: r for r in merged.to_dicts()}
    assert by_region["Central"]["order_id"] == "O-1"
    assert by_region["North"]["owner"] == "Piotr"
    assert by_region["South"]["order_id"] is None
    assert by_region["South"]["city_name"] == "Krakow"

    # Write LEFT join directly into portable SQLite file, then join against that SQLite table
    res_db = runner.invoke(
        app,
        [
            "join",
            str(xlsx_left),
            str(csv_right),
            "--how",
            "left",
            "--clean-columns",
            "--left-on",
            "miasto",
            "--right-on",
            "city",
            "--strip-accents",
            "--output",
            str(out_db),
            "--output-table",
            "orders_enriched",
        ],
    )
    assert res_db.exit_code == 0, res_db.stdout
    assert out_db.is_file()

    # Inspect SQLite file without --table (lists objects) and with --table
    insp_res = runner.invoke(app, ["inspect", str(out_db)])
    assert insp_res.exit_code == 0, insp_res.stdout
    assert "orders_enriched" in insp_res.stdout


def test_sqlite_writer_modes_indexes_and_sql_query(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    db_path = tmp_path / "warehouse.sqlite"

    df1 = pl.DataFrame(
        {"id": [1, 2], "dt": [date(2026, 1, 1), date(2026, 1, 2)], "active": [True, False]}
    )
    write_sqlite(df1, db_path, ctx, table="events", if_exists="replace", indexes=["id", ["dt"]])

    # Append 1 more row
    df2 = pl.DataFrame({"id": [3], "dt": [date(2026, 1, 3)], "active": [True]})
    write_sqlite(df2, db_path, ctx, table="events", if_exists="append")

    # Add second table into the same SQLite file (must not wipe `events`)
    dims = pl.DataFrame({"id": [1, 2, 3], "label": ["Alpha", "Beta", "Gamma"]})
    write_sqlite(dims, db_path, ctx, table="dim_label", if_exists="replace", indexes=["id"])

    # if_exists="fail" raises
    with pytest.raises(FileExistsError):
        write_sqlite(dims, db_path, ctx, table="dim_label", if_exists="fail")

    meta = {m["name"]: m["rows"] for m in inspect_sqlite_metadata(db_path)}
    assert meta == {"dim_label": 3, "events": 3}

    # Verify index exists and SQL JOIN via database_connector works
    with sqlite3.connect(db_path) as conn:
        indexes = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='events'"
            ).fetchall()
        ]
    assert len(indexes) == 2

    joined = database_connector(
        ctx,
        connection=f"sqlite:///{db_path}",
        query=(
            "SELECT e.id, e.dt, d.label FROM events e "
            "INNER JOIN dim_label d ON e.id = d.id WHERE e.active = :active ORDER BY e.id"
        ),
        params={"active": 1},
    )
    assert joined.to_dicts() == [
        {"id": 1, "dt": "2026-01-01", "label": "Alpha"},
        {"id": 3, "dt": "2026-01-03", "label": "Gamma"},
    ]


def test_join_csv_excel_recipe_e2e(tmp_path: Path) -> None:
    app = create_app()
    out_xlsx = tmp_path / "merged.xlsx"
    out_db = tmp_path / "wh.sqlite"

    res = runner.invoke(
        app,
        [
            "transform",
            str(REPO_ROOT / "data" / "samples" / "sales-demo" / "sales_*.csv"),
            "--recipe",
            "join-csv-excel",
            "--output",
            str(out_xlsx),
            "--param",
            f"sqlite_file={out_db}",
        ],
    )
    assert res.exit_code == 0, res.stdout
    assert "join:" in res.stdout
    assert out_xlsx.is_file()
    assert out_db.is_file()

    df = read_single_file(out_xlsx, table_name="sales_with_products")
    assert df.height == 5
    assert df.columns == [
        "order_id",
        "order_date",
        "vendor_sku",
        "quantity",
        "net_amount_pln",
        "canonical_sku",
        "category",
    ]
    assert df.filter(pl.col("vendor_sku") == "00101")["canonical_sku"][0] == "SKU-MON-27"
