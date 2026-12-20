"""Tests for report PRD (`PRD.md`), session `CHANGELOG.md`, `--prd`, and UI doc upload."""

from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pbi_cli.main import create_app
from pbi_cli.ui.server import create_ui_server


@pytest.fixture()
def isolated_ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "app" / "reports").mkdir(parents=True)
    (tmp_path / "app" / "recipes").mkdir(parents=True)
    (tmp_path / "app" / "shared" / "pipelines").mkdir(parents=True)
    (tmp_path / "data" / "01_raw").mkdir(parents=True)
    (tmp_path / "data" / "02_staging").mkdir(parents=True)
    (tmp_path / "data" / "03_curated").mkdir(parents=True)
    (tmp_path / "data" / "mappings").mkdir(parents=True)
    monkeypatch.setenv("PBI_PROJECT_ROOT", str(tmp_path))
    return tmp_path


def test_init_with_prd_file_and_requirements_text(isolated_ws: Path, tmp_path: Path) -> None:
    brief = tmp_path / "brief_b2b.md"
    brief.write_text(
        "# Wymagania B2B\n- KPI: Liczba konsultantów\n- Filtr: Dział\n",
        encoding="utf-8",
    )

    runner = CliRunner()
    app = create_app()
    res = runner.invoke(
        app,
        [
            "init",
            "b2b-hr",
            "--prd",
            str(brief),
            "--requirements",
            "Priorytet: prosty widok executive dla zarządu.",
        ],
    )
    assert res.exit_code == 0, res.output

    rep_dir = isolated_ws / "app" / "reports" / "b2b-hr"
    prd = (rep_dir / "PRD.md").read_text(encoding="utf-8")
    changelog = (rep_dir / "CHANGELOG.md").read_text(encoding="utf-8")

    assert (rep_dir / "docs" / "brief_b2b.md").is_file()
    assert "# PRD — b2b-hr" in prd
    assert "Priorytet: prosty widok executive dla zarządu." in prd
    assert "Liczba konsultantów" in prd
    assert "[`docs/brief_b2b.md`](docs/brief_b2b.md)" in prd
    assert "# Historia zmian — b2b-hr" in changelog
    assert "brief_b2b.md" in changelog


def test_adopt_report_seeds_prd_with_existing_model_and_ui_uploads_doc(
    isolated_ws: Path, tmp_path: Path
) -> None:
    runner = CliRunner()
    app = create_app()
    assert runner.invoke(app, ["init", "orig-sales"]).exit_code == 0

    src_pbip = isolated_ws / "app" / "reports" / "orig-sales" / "pbip"
    ext_pdf = tmp_path / "makieta_zmian.pdf"
    ext_pdf.write_bytes(b"%PDF-1.4 mock layout brief")

    res = runner.invoke(
        app,
        [
            "init",
            "sales-v2",
            "--from",
            str(src_pbip),
            "--prd",
            str(ext_pdf),
            "--requirements",
            "Dodać stronę marży per klient.",
        ],
    )
    assert res.exit_code == 0, res.output

    rep_dir = isolated_ws / "app" / "reports" / "sales-v2"
    prd = (rep_dir / "PRD.md").read_text(encoding="utf-8")
    assert (rep_dir / "docs" / "makieta_zmian.pdf").is_file()
    assert "Dodać stronę marży per klient." in prd
    assert "[`docs/makieta_zmian.pdf`](docs/makieta_zmian.pdf)" in prd
    assert "Istniejące strony" in prd
    assert (rep_dir / "CHANGELOG.md").is_file()

    # Verify UI `/api/init` with requirements_text + `/api/report-doc` upload
    token = "prd-ui-token"
    srv = create_ui_server(isolated_ws, port=0, csrf_token=token)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{srv.server_port}"
    try:
        req_init = urllib.request.Request(
            f"{base}/api/init",
            data=json.dumps(
                {
                    "name": "ui-finance",
                    "kind": "report",
                    "source_type": "local_file",
                    "requirements_text": "KPI: EBITDA i przychody miesięczne.",
                }
            ).encode("utf-8"),
            headers={"X-PBI-Token": token, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_init, timeout=5) as resp:
            assert resp.status == 201
            init_data = json.loads(resp.read().decode("utf-8"))
        assert init_data["prd_file"].endswith("PRD.md")

        req_doc = urllib.request.Request(
            f"{base}/api/report-doc?name=ui-finance&filename=notes.txt",
            data=b"Dodatkowe wymaganie z maila: filtr waluty PLN/EUR.",
            headers={"X-PBI-Token": token, "Content-Type": "application/octet-stream"},
            method="POST",
        )
        with urllib.request.urlopen(req_doc, timeout=5) as resp:
            assert resp.status == 201
            doc_data = json.loads(resp.read().decode("utf-8"))
        assert doc_data["saved_path"].endswith("docs/notes.txt")

        ui_prd = (isolated_ws / "app" / "reports" / "ui-finance" / "PRD.md").read_text(
            encoding="utf-8"
        )
        assert "KPI: EBITDA i przychody miesięczne." in ui_prd
        assert "Dodatkowe wymaganie z maila: filtr waluty PLN/EUR." in ui_prd
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2)
