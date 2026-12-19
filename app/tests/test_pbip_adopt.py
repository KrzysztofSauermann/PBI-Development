"""Tests for adopting existing working `.pbip` (TMDL/legacy) and `.pbix` reports."""

from __future__ import annotations

import json
import threading
import urllib.request
import zipfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pbi_cli.main import create_app
from pbi_cli.pbip import scaffold_pbip, validate_pbip
from pbi_cli.pbip_adopt import adopt_existing_report, inspect_pbix_readonly
from pbi_cli.ui.server import create_ui_server


def _make_sample_pbix(path: Path) -> Path:
    layout = {
        "sections": [
            {
                "name": "ReportSection1",
                "displayName": "Executive",
                "visualContainers": [{}, {}, {}],
            },
            {"name": "ReportSection2", "displayName": "Details", "visualContainers": [{}, {}]},
        ]
    }
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Report/Layout", json.dumps(layout).encode("utf-16-le"))
        zf.writestr("Connections", json.dumps({"Version": 3}).encode("utf-8"))
        zf.writestr("DataModel", b"BINARY_MODEL_PLACEHOLDER")
    return path


@pytest.fixture()
def adopt_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "app" / "reports").mkdir(parents=True)
    (tmp_path / "app" / "recipes").mkdir(parents=True)
    (tmp_path / "data" / "01_raw").mkdir(parents=True)
    (tmp_path / "data" / "02_staging").mkdir(parents=True)
    (tmp_path / "data" / "03_curated").mkdir(parents=True)
    monkeypatch.setenv("PBI_PROJECT_ROOT", str(tmp_path))
    return tmp_path


def test_adopt_existing_pbip_preserves_lineage_and_skips_cache(
    adopt_workspace: Path, tmp_path: Path
) -> None:
    ext_pbip = tmp_path / "external_source"
    scaffold_pbip(ext_pbip, "LegacySales", data_root=r"C:\Old\Data")
    # Put volatile cache file that MUST NOT be copied
    cache_dir = ext_pbip / "LegacySales.SemanticModel" / ".pbi"
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "cache.abf").write_bytes(b"BIG_CACHE")

    orig_measures = (
        ext_pbip / "LegacySales.SemanticModel" / "definition" / "tables" / "_Measures.tmdl"
    ).read_text(encoding="utf-8")

    runner = CliRunner()
    res = runner.invoke(create_app(), ["init", "sales-v2", "--from", str(ext_pbip)])
    assert res.exit_code == 0, res.output

    dst_pbip = adopt_workspace / "app" / "reports" / "sales-v2" / "pbip"
    assert (dst_pbip / "LegacySales.pbip").is_file()
    assert not (dst_pbip / "LegacySales.SemanticModel" / ".pbi" / "cache.abf").exists()

    copied_measures = (
        dst_pbip / "LegacySales.SemanticModel" / "definition" / "tables" / "_Measures.tmdl"
    ).read_text(encoding="utf-8")
    assert copied_measures == orig_measures

    errors, _ = validate_pbip(dst_pbip)
    assert errors == []
    readme = (adopt_workspace / "app" / "reports" / "sales-v2" / "README.md").read_text(
        encoding="utf-8"
    )
    assert "Example KPI" in readme


def test_adopt_legacy_bim_pbip_emits_clear_warning(
    adopt_workspace: Path, tmp_path: Path
) -> None:
    legacy_dir = tmp_path / "legacy_bim_proj"
    rep_dir = legacy_dir / "OldRep.Report"
    mod_dir = legacy_dir / "OldRep.SemanticModel"
    rep_dir.mkdir(parents=True)
    mod_dir.mkdir(parents=True)

    (legacy_dir / "OldRep.pbip").write_text(
        json.dumps({"version": "1.0", "artifacts": [{"report": {"path": "OldRep.Report"}}]}),
        encoding="utf-8",
    )
    (rep_dir / "definition.pbir").write_text(
        json.dumps({"datasetReference": {"byPath": {"path": "../OldRep.SemanticModel"}}}),
        encoding="utf-8",
    )
    (rep_dir / "report.json").write_text(json.dumps({"sections": []}), encoding="utf-8")
    (mod_dir / "model.bim").write_text(json.dumps({"compatibilityLevel": 1567}), encoding="utf-8")

    res = adopt_existing_report(
        name="old-bim",
        source_path=legacy_dir / "OldRep.pbip",
        project_root=adopt_workspace,
        pipeline_template="name: {name}\ndatasets: []\n",
        transforms_template="# {name}\n",
    )
    assert res["mode"] == "pbip"
    assert res["tmdl_ready"] is False
    assert res["pbir_ready"] is False
    assert any("model.bim" in w for w in res["validation_warnings"])


def test_adopt_existing_pbix_via_cli_and_readonly_inspect(
    adopt_workspace: Path, tmp_path: Path
) -> None:
    src_pbix = _make_sample_pbix(tmp_path / "HR_B2B_Prod.pbix")
    meta = inspect_pbix_readonly(src_pbix)
    assert meta["has_data_model"] is True
    assert meta["total_visuals"] == 5
    assert [p["name"] for p in meta["pages"]] == ["Executive", "Details"]

    runner = CliRunner()
    res = runner.invoke(create_app(), ["init", "hr-b2b", "--from", str(src_pbix)])
    assert res.exit_code == 0, res.output

    copied = adopt_workspace / "app" / "reports" / "hr-b2b" / "pbix" / "HR_B2B_Prod.pbix"
    assert copied.is_file()
    assert (adopt_workspace / "data" / "01_raw" / "hr-b2b").is_dir()
    readme = (adopt_workspace / "app" / "reports" / "hr-b2b" / "README.md").read_text(
        encoding="utf-8"
    )
    assert "Executive" in readme
    assert "Save As" in readme


def test_adopt_pbip_and_pbix_via_local_ui_api(
    adopt_workspace: Path, tmp_path: Path
) -> None:
    ext_pbip = tmp_path / "ext_ui_pbip"
    scaffold_pbip(ext_pbip, "Finance", data_root=r"C:\Data")
    src_pbix = _make_sample_pbix(tmp_path / "Ops.pbix")

    token = "adopt-ui-csrf-token"
    srv = create_ui_server(adopt_workspace, port=0, csrf_token=token)
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{srv.server_port}"

    try:
        # 1. Adopt existing .pbip via POST /api/init
        req1 = urllib.request.Request(
            f"{base}/api/init",
            data=json.dumps(
                {"name": "finance-existing", "kind": "report", "from_existing": str(ext_pbip)}
            ).encode("utf-8"),
            headers={"X-PBI-Token": token, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req1, timeout=5) as resp:
            assert resp.status == 201
            body1 = json.loads(resp.read().decode("utf-8"))
        assert body1["mode"] == "pbip"
        assert body1["tmdl_ready"] is True

        # 2. Adopt uploaded .pbix via POST /api/adopt-pbix
        req2 = urllib.request.Request(
            f"{base}/api/adopt-pbix?name=ops-existing&filename=Ops.pbix",
            data=src_pbix.read_bytes(),
            headers={"X-PBI-Token": token, "Content-Type": "application/octet-stream"},
            method="POST",
        )
        with urllib.request.urlopen(req2, timeout=5) as resp:
            assert resp.status == 201
            body2 = json.loads(resp.read().decode("utf-8"))
        assert body2["mode"] == "pbix"
        assert body2["pbix_meta"]["total_visuals"] == 5
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=2)
