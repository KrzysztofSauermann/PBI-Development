"""End-to-end tests for CLI commands, sample pipelines, SharePoint local sync, and safety."""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

import polars as pl
import pytest
from typer.testing import CliRunner

from pbi_cli.main import create_app
from pbi_cli.runner import run_pipeline, validate_pipeline_file

REPO_ROOT = Path(__file__).resolve().parents[2]
runner = CliRunner()


def _ensure_demo_fixtures() -> None:
    fixtures_dir = REPO_ROOT / "data" / "samples" / "sales-demo"
    if (
        (fixtures_dir / "budget_2026.xlsx").is_file()
        and (fixtures_dir / "catalog.sqlite").is_file()
    ):
        return
    sys.path.insert(0, str(fixtures_dir))
    try:
        from generate_fixtures import build_fixtures

        build_fixtures(fixtures_dir)
    finally:
        sys.path.pop(0)


def test_dim_calendar_pipeline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PBI_PROJECT_ROOT", str(tmp_path))
    shared_dir = tmp_path / "shared" / "pipelines"
    shared_dir.mkdir(parents=True)
    yaml_path = shared_dir / "dim_calendar.yaml"
    yaml_path.write_text(
        (REPO_ROOT / "app" / "shared" / "pipelines" / "dim_calendar.yaml").read_text(
            encoding="utf-8"
        ),
        encoding="utf-8",
    )

    res = run_pipeline(
        yaml_path,
        tmp_path,
        param_overrides={"start_date": "2024-12-20", "end_date": "2026-04-10"},
    )
    assert res.status == "ok"

    out_xlsx = tmp_path / "data" / "03_curated" / "shared" / "dim_calendar.xlsx"
    out_csv = tmp_path / "data" / "03_curated" / "shared" / "dim_calendar.csv"
    assert out_xlsx.is_file()
    assert out_csv.is_file()
    df = pl.read_csv(out_csv, separator=";", try_parse_dates=True)

    # Wigilia became a statutory public holiday in Poland starting 2025.
    wigilia_2024 = df.filter(pl.col("date") == date(2024, 12, 24)).to_dicts()[0]
    wigilia_2025 = df.filter(pl.col("date") == date(2025, 12, 24)).to_dicts()[0]
    easter_mon_2026 = df.filter(pl.col("date") == date(2026, 4, 6)).to_dicts()[0]

    assert wigilia_2024["is_holiday"] is False
    assert wigilia_2025["is_holiday"] is True
    assert wigilia_2025["is_working_day"] is False
    assert easter_mon_2026["holiday_name"] == "Poniedziałek Wielkanocny"


def test_sales_demo_e2e() -> None:
    _ensure_demo_fixtures()
    pipeline_path = REPO_ROOT / "app" / "reports" / "sales-demo" / "pipelines" / "main.yaml"

    _, errors, _ = validate_pipeline_file(pipeline_path, REPO_ROOT)
    assert errors == []

    res = run_pipeline(pipeline_path, REPO_ROOT)
    assert res.status == "ok", [d.error for d in res.datasets if d.error]

    curated = REPO_ROOT / "data" / "03_curated" / "sales-demo"
    products = pl.read_csv(
        curated / "dim_product.csv", separator=";", schema_overrides={"sku": pl.String}
    )
    sales = pl.read_csv(
        curated / "fact_sales.csv",
        separator=";",
        schema_overrides={"sku": pl.String, "customer_nip": pl.String},
        try_parse_dates=True,
    )
    budget = pl.read_csv(curated / "fact_budget.csv", separator=";", try_parse_dates=True)

    assert (curated / "dim_product.xlsx").is_file()
    assert (curated / "fact_sales.xlsx").is_file()
    assert products.height == 4  # excludes inactive SKU 00999
    assert sales.height == 5  # 7 raw rows - 1 duplicate - 1 Razem subtotal across 2 CSV files
    assert "00101" in sales["sku"].to_list()
    assert sales.filter(pl.col("order_id") == "ORD-1001")["customer_nip"][0] == "1234563218"
    assert sales.filter(pl.col("order_id") == "ORD-1001")["gross_margin_pln"][0] == pytest.approx(
        360.50
    )

    assert budget.height == 9  # 3 categories x 3 months (excludes Suma)
    assert budget["budget_pln"].sum() == pytest.approx(33800.0)
    assert (curated / "fact_budget.xlsx").is_file()

    manifest = json.loads((curated / "_manifest.json").read_text(encoding="utf-8"))
    assert manifest["pipelines"]["sales-demo"]["status"] == "ok"


def test_failed_check_preserves_existing_output(tmp_path: Path) -> None:
    src = tmp_path / "input.csv"
    src.write_text("id,amount\n1,100\n1,200\n", encoding="utf-8")

    out = tmp_path / "out.parquet"
    pl.DataFrame({"id": [99], "amount": [999]}).write_parquet(out)

    pipe = tmp_path / "pipe.yaml"
    pipe.write_text(
        f"""
name: quality-gate
source:
  type: local_file
  path: {src}
checks:
  - rule: unique
    columns: [id]
outputs:
  - format: parquet
    path: {out}
""",
        encoding="utf-8",
    )

    res = run_pipeline(pipe, tmp_path)
    assert res.status == "failed"
    assert res.datasets[0].checks[0].passed is False
    # Existing good output must remain untouched.
    assert pl.read_parquet(out)["id"].to_list() == [99]


def test_sharepoint_local_sync_and_traversal_guard(tmp_path: Path) -> None:
    sync_dir = tmp_path / "sp_sync"
    inbox = sync_dir / "00_inbox" / "demo"
    inbox.mkdir(parents=True)
    (inbox / "a.csv").write_text("k;v\nx;10\n", encoding="utf-8")
    (inbox / "~$locked.csv").write_text("k;v\nbad;99\n", encoding="utf-8")

    good_pipe = tmp_path / "good.yaml"
    good_pipe.write_text(
        f"""
name: sp-sync-demo
source:
  type: sharepoint
  sync_root: {sync_dir}
  remote_path: 00_inbox/demo
  pattern: "*.csv"
  separator: ";"
  save_raw: true
outputs:
  - path: out.xlsx
""",
        encoding="utf-8",
    )
    res = run_pipeline(good_pipe, tmp_path)
    assert res.status == "ok"
    assert (tmp_path / "out.xlsx").is_file()
    assert (tmp_path / "data" / "01_raw" / "sp-sync-demo" / "a.csv").is_file()

    bad_pipe = tmp_path / "bad.yaml"
    bad_pipe.write_text(
        f"""
name: sp-traversal
source:
  type: sharepoint
  auth: local_sync
  sync_root: {sync_dir}
  remote_path: ../../etc
""",
        encoding="utf-8",
    )
    bad_res = run_pipeline(bad_pipe, tmp_path)
    assert bad_res.status == "failed"
    assert "escapes sync root" in (bad_res.datasets[0].error or "")


def test_cli_init_validate_and_dry_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PBI_PROJECT_ROOT", str(tmp_path))
    (tmp_path / ".pbi-root").touch()
    app = create_app()

    init_res = runner.invoke(app, ["init", "finance-pnl", "--source", "database"])
    assert init_res.exit_code == 0, init_res.stdout
    assert (tmp_path / "reports" / "finance-pnl" / "pbix").is_dir()
    assert (tmp_path / "reports" / "finance-pnl" / "pipelines" / "sql" / "main.sql").is_file()

    val_res = runner.invoke(app, ["validate", "--all"])
    assert val_res.exit_code == 0, val_res.stdout

    dry_res = runner.invoke(app, ["run", "finance-pnl", "--dry-run"])
    assert dry_res.exit_code == 0, dry_res.stdout
    assert "dry_run" in dry_res.stdout

    doc_res = runner.invoke(app, ["doctor"])
    assert doc_res.exit_code == 0, doc_res.stdout

    list_res = runner.invoke(app, ["list", "transforms"])
    assert list_res.exit_code == 0, list_res.stdout


def test_duplicate_yaml_key_is_rejected(tmp_path: Path) -> None:
    bad = tmp_path / "dup.yaml"
    bad.write_text(
        "name: dup\nsource:\n  type: local_file\n  path: a.csv\n"
        "transforms:\n  - op: filter\n    op: eq\n",
        encoding="utf-8",
    )
    _, errors, _ = validate_pipeline_file(bad, tmp_path)
    assert errors and "duplicate key" in errors[0]
