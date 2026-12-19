"""Tests for optional, non-blocking Power BI Desktop E2E commands (`pbi e2e`)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pbi_cli.e2e import (
    _read_msmdsrv_port_file,
    build_dax_test_cases,
    compare_screenshots,
    discover_msmdsrv_instances,
    evaluate_dax_assertion,
    probe_e2e_environment,
)
from pbi_cli.main import create_app


@pytest.fixture()
def report_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a minimal workspace with one initialized `.pbip` report."""
    (tmp_path / "app" / "reports").mkdir(parents=True)
    (tmp_path / "app" / "recipes").mkdir(parents=True)
    (tmp_path / "app" / "flows").mkdir(parents=True)
    (tmp_path / "app" / "shared" / "pipelines").mkdir(parents=True)
    (tmp_path / "data" / "01_raw").mkdir(parents=True)
    (tmp_path / "data" / "02_staging").mkdir(parents=True)
    (tmp_path / "data" / "03_curated").mkdir(parents=True)
    (tmp_path / "data" / "mappings").mkdir(parents=True)
    monkeypatch.setenv("PBI_PROJECT_ROOT", str(tmp_path))

    runner = CliRunner()
    app = create_app()
    res = runner.invoke(app, ["init", "b2b-demo"])
    assert res.exit_code == 0, res.output
    return tmp_path


def test_msmdsrv_port_parsing_and_store_discovery(tmp_path: Path) -> None:
    # Power BI Desktop writes msmdsrv.port.txt as UTF-16LE (often with BOM)
    msi_ws = (
        tmp_path
        / "Microsoft"
        / "Power BI Desktop"
        / "AnalysisServicesWorkspaces"
        / "AnalysisServicesWorkspace_111"
        / "Data"
    )
    msi_ws.mkdir(parents=True)
    msi_port = msi_ws / "msmdsrv.port.txt"
    msi_port.write_bytes("54321".encode("utf-16"))
    assert _read_msmdsrv_port_file(msi_port) == 54321

    # Store / MSIX package path
    store_ws = (
        tmp_path
        / "Packages"
        / "Microsoft.MicrosoftPowerBIDesktop_8wekyb3d8bbwe"
        / "LocalCache"
        / "Local"
        / "Microsoft"
        / "Power BI Desktop"
        / "AnalysisServicesWorkspaces"
        / "AnalysisServicesWorkspace_222"
        / "Data"
    )
    store_ws.mkdir(parents=True)
    store_port = store_ws / "msmdsrv.port.txt"
    store_port.write_bytes("59876\r\n".encode("utf-16-le"))
    assert _read_msmdsrv_port_file(store_port) == 59876

    found = discover_msmdsrv_instances(local_appdata=tmp_path, verify_live_port=False)
    ports = {item["port"] for item in found}
    assert ports == {54321, 59876}


def test_probe_init_and_manual_checklist_are_non_blocking(report_workspace: Path) -> None:
    runner = CliRunner()
    app = create_app()

    # 1. Probe never fails and always marks manual_checklist ready
    r_probe = runner.invoke(app, ["e2e", "probe", "--json"])
    assert r_probe.exit_code == 0, r_probe.output
    probe = json.loads(r_probe.output)
    assert probe["capabilities"]["manual_checklist"]["status"] == "ready"
    assert "dax_live" in probe["capabilities"]
    assert "ui_playwright_cdp" in probe["capabilities"]

    # 2. Scaffold optional E2E configs seeded from `.pbip`
    r_init = runner.invoke(app, ["e2e", "init", "b2b-demo"])
    assert r_init.exit_code == 0, r_init.output
    tests_dir = report_workspace / "app" / "reports" / "b2b-demo" / "tests"
    assert (tests_dir / "dax_assertions.yaml").is_file()
    assert (tests_dir / "ui_checks.yaml").is_file()
    assert (tests_dir / "manual_checklist.md").is_file()

    # 3. Offline manual checklist always works
    r_chk = runner.invoke(app, ["e2e", "checklist", "b2b-demo", "--json"])
    assert r_chk.exit_code == 0, r_chk.output
    chk = json.loads(r_chk.output)
    assert chk["report"] == "b2b-demo"
    assert chk["has_pbip"] is True
    assert len(chk["steps"]) >= 3


def test_dax_case_builder_and_assertion_evaluator() -> None:
    pbip_info = {
        "tables": [
            {"name": "fact_sales", "measures": ["Total Revenue", "Gross Margin %"]},
            {"name": "LocalDateTable_abc", "measures": []},
        ]
    }
    cfg = {
        "smoke_all_measures": True,
        "check_non_empty_tables": True,
        "assertions": [
            {
                "name": "Revenue between 100 and 500",
                "dax": 'EVALUATE ROW("val", [Total Revenue])',
                "op": "between",
                "min": 100,
                "max": 500,
            }
        ],
    }
    cases = build_dax_test_cases(pbip_info, cfg)
    # 1 table check (LocalDateTable skipped) + 2 measure smoke checks + 1 custom assertion
    assert len(cases) == 4

    assert evaluate_dax_assertion(cases[0], query_ok=True, value=42)["passed"] is True
    assert evaluate_dax_assertion(cases[0], query_ok=True, value=0)["passed"] is False
    assert evaluate_dax_assertion(cases[1], query_ok=True, value=None)["passed"] is True
    assert (
        evaluate_dax_assertion(cases[1], query_ok=False, value=None, query_error="Syntax error")[
            "passed"
        ]
        is False
    )
    assert evaluate_dax_assertion(cases[3], query_ok=True, value=250.5)["passed"] is True
    assert evaluate_dax_assertion(cases[3], query_ok=True, value=999)["passed"] is False


def test_e2e_dax_and_ui_graceful_skip_and_mocked_execution(
    report_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    app = create_app()
    assert runner.invoke(app, ["e2e", "init", "b2b-demo"]).exit_code == 0

    # Non-blocking skip when environment cannot run live PBI Desktop checks
    monkeypatch.setattr("pbi_cli.e2e.sys.platform", "darwin")
    r_skip_dax = runner.invoke(app, ["e2e", "dax", "b2b-demo", "--json"])
    assert r_skip_dax.exit_code == 0
    assert json.loads(r_skip_dax.output)["status"] == "skipped"

    # `--require` turns a skip into exit code 2
    r_req_dax = runner.invoke(app, ["e2e", "dax", "b2b-demo", "--require"])
    assert r_req_dax.exit_code == 2

    r_skip_ui = runner.invoke(app, ["e2e", "ui", "b2b-demo", "--json"])
    assert r_skip_ui.exit_code == 0
    ui_data = json.loads(r_skip_ui.output)
    assert ui_data["status"] == "skipped"
    assert ui_data["mode"] == "manual_fallback"
    assert ui_data["manual_checklist"]["report"] == "b2b-demo"

    r_req_ui = runner.invoke(app, ["e2e", "ui", "b2b-demo", "--require"])
    assert r_req_ui.exit_code == 2

    # Simulate Windows + live msmdsrv + mocked PowerShell ADOMD responses
    monkeypatch.setattr("pbi_cli.e2e.sys.platform", "win32")
    monkeypatch.setattr("pbi_cli.e2e.find_powershell_exe", lambda: "powershell.exe")
    monkeypatch.setattr("pbi_cli.e2e.find_pbi_desktop_exe", lambda: Path("PBIDesktop.exe"))
    monkeypatch.setattr("pbi_cli.e2e.find_adomd_dll", lambda _exe=None: Path("AdomdClient.dll"))
    monkeypatch.setattr(
        "pbi_cli.e2e.discover_msmdsrv_instances",
        lambda **_kw: [{"port": 55123, "live": True, "workspace": "WS1"}],
    )

    def _mock_exec_pass(*, cases, **_kw):
        rows = [
            {"id": c["id"], "ok": True, "value": 123, "error": None, "duration_ms": 11}
            for c in cases
        ]
        return rows, None

    monkeypatch.setattr("pbi_cli.e2e._execute_dax_batch_powershell", _mock_exec_pass)
    r_pass = runner.invoke(app, ["e2e", "dax", "b2b-demo", "--json"])
    assert r_pass.exit_code == 0, r_pass.output
    pass_payload = json.loads(r_pass.output)
    assert pass_payload["status"] == "passed"
    assert pass_payload["passed"] >= 1
    assert pass_payload["failed"] == 0

    def _mock_exec_fail(*, cases, **_kw):
        return (
            [
                {
                    "id": c["id"],
                    "ok": False,
                    "value": None,
                    "error": "MdxScript(Model) error: division by zero",
                    "duration_ms": 9,
                }
                for c in cases
            ],
            None,
        )

    monkeypatch.setattr("pbi_cli.e2e._execute_dax_batch_powershell", _mock_exec_fail)
    r_fail = runner.invoke(app, ["e2e", "dax", "b2b-demo", "--json"])
    assert r_fail.exit_code == 1
    fail_payload = json.loads(r_fail.output)
    assert fail_payload["status"] == "failed"
    assert fail_payload["failed"] >= 1


def test_screenshot_comparison_baseline_and_diff(tmp_path: Path) -> None:
    base = tmp_path / "baseline" / "overview.png"
    cur = tmp_path / "latest" / "overview.png"
    cur.parent.mkdir(parents=True)
    cur.write_bytes(b"\x89PNG\r\n\x1a\nFAKE_IMAGE_A")

    # First run creates baseline automatically
    res1 = compare_screenshots(base, cur)
    assert res1["passed"] is True
    assert res1["status"] == "baseline_created"
    assert base.is_file()

    # Identical content passes
    res2 = compare_screenshots(base, cur)
    assert res2["passed"] is True
    assert res2["diff_pct"] == 0.0

    # Modified content fails comparison unless baseline is updated
    cur.write_bytes(b"\x89PNG\r\n\x1a\nFAKE_IMAGE_B_DIFF")
    res3 = compare_screenshots(base, cur)
    assert res3["passed"] is False

    res4 = compare_screenshots(base, cur, update_baseline=True)
    assert res4["passed"] is True
    assert res4["status"] == "baseline_updated"
    assert base.read_bytes() == cur.read_bytes()


def test_probe_unit_check_cdp_off(report_workspace: Path) -> None:
    info = probe_e2e_environment(report_workspace, check_cdp=False)
    assert info["webview2_cdp"].get("skipped") is True
    assert isinstance(info["recommendations"], list)
