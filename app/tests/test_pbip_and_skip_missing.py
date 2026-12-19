"""Tests for `.pbip` (TMDL+PBIR) tooling, upgraded `pbi init`, and `pbi run --skip-missing`."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl
import pytest
from typer.testing import CliRunner

from pbi_cli.main import create_app
from pbi_cli.pbip import inspect_pbip, validate_pbip

runner = CliRunner()


def test_init_report_with_pbip_skip_missing_and_add_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PBI_PROJECT_ROOT", str(tmp_path))
    (tmp_path / "app").mkdir()
    (tmp_path / "data").mkdir()
    app = create_app()

    # 1. Scaffold a brand-new B2B report in the monorepo
    init_res = runner.invoke(app, ["init", "b2b-people"])
    assert init_res.exit_code == 0, init_res.stdout
    pbip_dir = tmp_path / "app" / "reports" / "b2b-people" / "pbip"
    assert (pbip_dir / "b2b-people.pbip").is_file()
    assert (tmp_path / "app" / "reports" / "b2b-people" / "pbix" / ".gitkeep").is_file()
    assert (tmp_path / "data" / "01_raw" / "b2b-people").is_dir()

    # 2. `pbi validate --all` validates BOTH pipelines and `.pbip`
    val_res = runner.invoke(app, ["validate", "--all"])
    assert val_res.exit_code == 0, val_res.stdout
    assert "pbip/b2b-people" in val_res.stdout

    # 3. `pbi run --all --skip-missing` exits 0 even though no raw files were dropped yet
    skip_res = runner.invoke(app, ["run", "--all", "--skip-missing"])
    assert skip_res.exit_code == 0, skip_res.stdout
    assert "skipped" in skip_res.stdout

    # Without `--skip-missing`, missing raw file fails clearly
    strict_res = runner.invoke(app, ["run", "b2b-people"])
    assert strict_res.exit_code == 1

    # 4. Generate a curated Excel table and wire it into TMDL via `pbi pbip add-table`
    curated = tmp_path / "data" / "03_curated" / "b2b-people" / "fact_b2b.xlsx"
    curated.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        {
            "contractor_id": ["B2B-01", "B2B-02"],
            "start_date": [date(2026, 1, 1), date(2026, 2, 1)],
            "hours": [160, 140],
            "rate_pln": [150.5, 180.0],
        }
    ).write_excel(curated, worksheet="fact_b2b", table_name="fact_b2b")

    add_res = runner.invoke(app, ["pbip", "add-table", "b2b-people", str(curated)])
    assert add_res.exit_code == 0, add_res.stdout

    # 5. Update pDataRoot parameter safely
    param_res = runner.invoke(
        app, ["pbip", "set-param", "b2b-people", "pDataRoot", r"D:\BI\curated"]
    )
    assert param_res.exit_code == 0, param_res.stdout

    # 6. Validate & inspect `.pbip`
    pbip_val = runner.invoke(app, ["pbip", "validate", "b2b-people"])
    assert pbip_val.exit_code == 0, pbip_val.stdout

    info = inspect_pbip(pbip_dir)
    tbl_names = {t["name"] for t in info["tables"]}
    assert tbl_names == {"_Measures", "fact_b2b"}
    fact_tbl = next(t for t in info["tables"] if t["name"] == "fact_b2b")
    assert fact_tbl["columns"] == ["contractor_id", "start_date", "hours", "rate_pln"]
    assert any(
        p["name"] == "pDataRoot" and r"D:\BI\curated" in p["value"]
        for p in info["parameters"]
    )

    insp_cli = runner.invoke(app, ["pbip", "inspect", "b2b-people"])
    assert insp_cli.exit_code == 0, insp_cli.stdout
    assert "fact_b2b" in insp_cli.stdout


def test_pbip_validator_catches_space_indentation_and_template_clone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PBI_PROJECT_ROOT", str(tmp_path))
    (tmp_path / "app").mkdir()
    (tmp_path / "data").mkdir()
    app = create_app()

    # Create a baseline template inside `app/templates/pbip-base/`
    tpl_res = runner.invoke(app, ["pbip", "init", "base-src"])
    assert tpl_res.exit_code == 0, tpl_res.stdout
    base_dir = tmp_path / "app" / "templates" / "pbip-base"
    base_dir.parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / "app" / "reports" / "base-src" / "pbip").rename(base_dir)
    # Mark template with a custom page so we verify cloning actually used it
    (base_dir / "base-src.Report" / "definition" / "pages" / "Overview" / "page.json").write_text(
        '{"name": "Overview", "displayName": "Corporate Template", "width": 1280, "height": 720}\n',
        encoding="utf-8",
    )

    clone_res = runner.invoke(app, ["init", "hr-b2b"])
    assert clone_res.exit_code == 0, clone_res.stdout
    cloned_pbip = tmp_path / "app" / "reports" / "hr-b2b" / "pbip"
    info = inspect_pbip(cloned_pbip)
    assert info["pages"][0]["displayName"] == "Corporate Template"

    # Introduce invalid space indentation into a `.tmdl` file and verify validator flags it
    bad_tmdl = (
        cloned_pbip / "hr-b2b.SemanticModel" / "definition" / "tables" / "_Measures.tmdl"
    )
    bad_tmdl.write_text("table _Measures\n  measure Bad = 1\n", encoding="utf-8")
    errors, _ = validate_pbip(cloned_pbip)
    assert any("spacji zamiast TAB" in e for e in errors)
