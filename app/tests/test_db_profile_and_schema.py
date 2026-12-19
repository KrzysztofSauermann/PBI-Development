"""Tests for `pbi db` (SQLite import/query/export), `pbi profile`, and `pbi schema`."""

from __future__ import annotations

import json
from pathlib import Path

import openpyxl
import polars as pl
from typer.testing import CliRunner

from pbi_cli.connectors.local_file import inspect_excel_metadata, read_single_file
from pbi_cli.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[2]
runner = CliRunner()


def test_db_import_query_export_and_multisheet_workbook(tmp_path: Path) -> None:
    db_file = tmp_path / "local.sqlite"
    app = create_app()

    # 1. Import a 2-sheet Excel workbook into separate SQLite tables
    wb_src = tmp_path / "dims.xlsx"
    wb = openpyxl.Workbook()
    ws1 = wb.active
    assert ws1 is not None
    ws1.title = "Products"
    ws1.append(["SKU", "Product Name", "Category"])
    ws1.append(["00101", "Monitor 27", "Hardware"])
    ws1.append(["00102", "Keyboard", "Hardware"])
    ws2 = wb.create_sheet("Clients")
    ws2.append(["Client ID", "Name"])
    ws2.append(["C1", "Alfa"])
    wb.save(wb_src)

    res_imp_xl = runner.invoke(
        app,
        [
            "db",
            "import",
            str(wb_src),
            "--db",
            str(db_file),
            "--all-sheets-to-tables",
            "--table",
            "dim",
            "--as-strings",
        ],
    )
    assert res_imp_xl.exit_code == 0, res_imp_xl.stdout
    assert "dim_products" in res_imp_xl.stdout
    assert "dim_clients" in res_imp_xl.stdout

    # 2. Import CSV with index, then append a second batch
    csv1 = tmp_path / "sales_1.csv"
    csv1.write_text("order_id;sku;qty\nO1;00101;2\n", encoding="utf-8-sig")
    csv2 = tmp_path / "sales_2.csv"
    csv2.write_text("order_id;sku;qty\nO2;00102;5\n", encoding="utf-8-sig")

    r1 = runner.invoke(
        app,
        [
            "db", "import", str(csv1), "--db", str(db_file),
            "--table", "raw_sales", "--sep", ";", "--as-strings", "--index", "sku",
        ],
    )
    assert r1.exit_code == 0, r1.stdout

    r2 = runner.invoke(
        app,
        [
            "db", "import", str(csv2), "--db", str(db_file),
            "--table", "raw_sales", "--sep", ";", "--as-strings", "--if-exists", "append",
        ],
    )
    assert r2.exit_code == 0, r2.stdout

    # 3. Inspect tables list
    tbls = runner.invoke(app, ["db", "tables", "--db", str(db_file)])
    assert tbls.exit_code == 0, tbls.stdout
    assert "raw_sales" in tbls.stdout
    assert "idx_raw_sales_sku" in tbls.stdout

    # 4. Run SQL JOIN, create VIEW, and materialize into TABLE
    join_sql = (
        "SELECT s.order_id, s.sku, p.product_name, p.category, CAST(s.qty AS INTEGER) AS qty "
        "FROM raw_sales s LEFT JOIN dim_products p ON s.sku = p.sku ORDER BY s.order_id"
    )
    q_res = runner.invoke(
        app,
        [
            "db", "query", "--db", str(db_file),
            "--sql", join_sql,
            "--create-view", "v_fact_sales",
            "--into-table", "fact_sales",
        ],
    )
    assert q_res.exit_code == 0, q_res.stdout
    assert "Monitor 27" in q_res.stdout

    # 5. Export single table to BOTH xlsx + csv for Power BI
    out_dir = tmp_path / "curated"
    exp_both = runner.invoke(
        app,
        [
            "db", "export", "--db", str(db_file),
            "--table", "fact_sales", "--format", "both", "--output", str(out_dir),
        ],
    )
    assert exp_both.exit_code == 0, exp_both.stdout
    assert (out_dir / "fact_sales.xlsx").is_file()
    assert (out_dir / "fact_sales.csv").is_file()
    csv_df = pl.read_csv(out_dir / "fact_sales.csv", separator=";")
    assert csv_df.height == 2

    # 6. Export selected tables into ONE multi-sheet Excel workbook (one Excel Table per sheet)
    bundle_xlsx = tmp_path / "pbi_model.xlsx"
    exp_multi = runner.invoke(
        app,
        [
            "db", "export", "--db", str(db_file),
            "--table", "dim_products,fact_sales",
            "--single-workbook", str(bundle_xlsx),
        ],
    )
    assert exp_multi.exit_code == 0, exp_multi.stdout
    assert bundle_xlsx.is_file()
    meta = inspect_excel_metadata(bundle_xlsx)
    assert meta["sheets"] == ["dim_products", "fact_sales"]
    assert {t["name"] for t in meta["tables"]} == {"dim_products", "fact_sales"}
    assert read_single_file(bundle_xlsx, table_name="fact_sales").height == 2

    # 7. Export custom parameterized SQL query directly to CSV
    q_out = tmp_path / "filtered.csv"
    exp_q = runner.invoke(
        app,
        [
            "db", "export", "--db", str(db_file),
            "--query", "SELECT * FROM fact_sales WHERE qty >= :min_q",
            "--param", "min_q=3",
            "--output", str(q_out),
        ],
    )
    assert exp_q.exit_code == 0, exp_q.stdout
    assert pl.read_csv(q_out, separator=";")["order_id"].to_list() == ["O2"]

    # 8. Drop view and table
    drop_v = runner.invoke(
        app, ["db", "drop", "--db", str(db_file), "--table", "v_fact_sales", "--view"]
    )
    assert drop_v.exit_code == 0, drop_v.stdout
    drop_t = runner.invoke(app, ["db", "drop", "--db", str(db_file), "--table", "raw_sales"])
    assert drop_t.exit_code == 0, drop_t.stdout


def test_profile_html_for_excel_and_sqlite(tmp_path: Path) -> None:
    app = create_app()
    csv_src = tmp_path / "sample.csv"
    csv_src.write_text("id;city;amount\n1;Łódź;100\n2;;250\n1;Łódź;100\n", encoding="utf-8-sig")
    html_out = tmp_path / "prof.html"

    res = runner.invoke(app, ["profile", str(csv_src), "--output", str(html_out)])
    assert res.exit_code == 0, res.stdout
    assert html_out.is_file()
    body = html_out.read_text(encoding="utf-8")
    assert "Data Profile: sample.csv" in body
    assert "Łódź" in body
    assert "Exact dupes" in body

    # Profile a SQLite file containing multiple tables
    db_file = tmp_path / "prof.sqlite"
    runner.invoke(app, ["db", "import", str(csv_src), "--db", str(db_file), "--table", "t_one"])
    html_db = tmp_path / "prof_db.html"
    res_db = runner.invoke(app, ["profile", str(db_file), "--output", str(html_db)])
    assert res_db.exit_code == 0, res_db.stdout
    assert "t_one" in html_db.read_text(encoding="utf-8")


def test_schema_generation_includes_builtins_and_extensions(tmp_path: Path) -> None:
    app = create_app()
    out_schema = tmp_path / "pipeline.schema.json"
    res = runner.invoke(app, ["schema", "--output", str(out_schema)])
    assert res.exit_code == 0, res.stdout
    schema = json.loads(out_schema.read_text(encoding="utf-8"))
    ops = schema["$defs"]["TransformSpec"]["properties"]["op"]["enum"]
    writers = schema["$defs"]["OutputSpec"]["properties"]["format"]["enum"]
    assert "join" in ops
    assert "lookup" in ops
    assert "replace_when" in ops
    assert "quarantine" in ops
    assert "normalize_nip" in ops  # discovered from extensions/pl_helpers.py
    assert "sqlite" in writers
    assert "xlsx" in writers
