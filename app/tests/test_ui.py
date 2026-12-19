"""Tests for the 100% local `pbi ui` server, REST API, `.env` masking, and security guards."""

from __future__ import annotations

import http.client
import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import polars as pl
import pytest
from typer.testing import CliRunner

from pbi_cli.main import create_app
from pbi_cli.ui.env_store import mask_connection_url, read_env_config, save_env_config
from pbi_cli.ui.server import PbiUiHTTPServer, create_ui_server


@pytest.fixture()
def ui_workspace(tmp_path: Path) -> Path:
    """Create a minimal isolated `app/` + `data/` workspace for UI tests."""
    (tmp_path / "app" / "reports").mkdir(parents=True)
    (tmp_path / "app" / "recipes").mkdir(parents=True)
    (tmp_path / "app" / "flows").mkdir(parents=True)
    (tmp_path / "app" / "shared" / "pipelines").mkdir(parents=True)
    (tmp_path / "data" / "01_raw").mkdir(parents=True)
    (tmp_path / "data" / "02_staging").mkdir(parents=True)
    (tmp_path / "data" / "03_curated").mkdir(parents=True)
    (tmp_path / "data" / "mappings").mkdir(parents=True)
    (tmp_path / "data" / "samples").mkdir(parents=True)
    (tmp_path / ".env.example").write_text(
        "PBI_ENV=dev\n"
        "PBI_SQLITE_PATH=data/02_staging/warehouse.sqlite\n"
        "SHAREPOINT_SYNC_DIR=\n"
        "DB_POSTGRES_URL=postgresql+psycopg://user:supersecret@db.local:5432/bi\n",
        encoding="utf-8",
    )
    return tmp_path


@pytest.fixture()
def live_ui(ui_workspace: Path) -> tuple[str, str, PbiUiHTTPServer]:
    token = "test-csrf-token-123456"
    server = create_ui_server(ui_workspace, port=0, csrf_token=token)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    yield base_url, token, server
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def _req(
    base_url: str,
    path: str,
    *,
    method: str = "GET",
    token: str | None = None,
    json_body: dict[str, Any] | None = None,
    raw_body: bytes | None = None,
) -> tuple[int, Any]:
    headers: dict[str, str] = {}
    if token:
        headers["X-PBI-Token"] = token
    data: bytes | None = raw_body
    if json_body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(json_body).encode("utf-8")
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            ctype = resp.headers.get("Content-Type", "")
            raw = resp.read()
            if "application/json" in ctype:
                return resp.status, json.loads(raw.decode("utf-8"))
            return resp.status, raw
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            return exc.code, raw


def test_mask_and_preserve_postgres_password(ui_workspace: Path) -> None:
    assert "supersecret" not in mask_connection_url(
        "postgresql+psycopg://user:supersecret@db.local:5432/bi"
    )
    save_env_config(
        ui_workspace,
        {
            "DB_POSTGRES_URL": "postgresql+psycopg://alice:topsecret99@pg.corp:5432/dwh",
            "SHAREPOINT_SYNC_DIR": r"C:\Users\jan\Firma\BI\\",
        },
    )
    cfg = read_env_config(ui_workspace)
    assert "topsecret99" not in cfg["values"]["DB_POSTGRES_URL"]
    assert cfg["values"]["SHAREPOINT_SYNC_DIR"] == "C:/Users/jan/Firma/BI"

    # Re-saving with the masked URL must NOT overwrite the real password on disk
    save_env_config(
        ui_workspace,
        {
            "DB_POSTGRES_URL": cfg["values"]["DB_POSTGRES_URL"],
            "PBI_ENV": "prod",
        },
    )
    env_text = (ui_workspace / ".env").read_text(encoding="utf-8")
    assert "topsecret99" in env_text
    assert "PBI_ENV=prod" in env_text


def test_ui_serves_html_assets_and_enforces_csrf_and_host(
    live_ui: tuple[str, str, PbiUiHTTPServer],
) -> None:
    base_url, token, server = live_ui

    status, html_bytes = _req(base_url, "/")
    assert status == 200
    assert token.encode("utf-8") in html_bytes

    status, _ = _req(base_url, "/static/app.js")
    assert status == 200
    status, _ = _req(base_url, "/static/styles.css")
    assert status == 200

    # POST without CSRF token must be rejected
    status, payload = _req(base_url, "/api/init", method="POST", json_body={"name": "hack"})
    assert status == 403
    assert "X-PBI-Token" in payload["error"]

    # Bad Host header (DNS rebinding guard) must be rejected
    conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    conn.request("GET", "/api/overview", headers={"Host": "evil.example.com"})
    resp = conn.getresponse()
    assert resp.status == 403
    conn.close()


def test_upload_inspect_delete_and_path_traversal_guards(
    live_ui: tuple[str, str, PbiUiHTTPServer], ui_workspace: Path
) -> None:
    base_url, token, _ = live_ui
    csv_bytes = "id;name;amount\n001;Alpha;120.5\n002;Beta;80.0\n".encode("utf-8-sig")

    # Path traversal / bad extension / bad target must fail
    status, _ = _req(
        base_url,
        "/api/upload?target=raw&subdir=../app&filename=test.csv",
        method="POST",
        token=token,
        raw_body=csv_bytes,
    )
    assert status == 400

    status, _ = _req(
        base_url,
        "/api/upload?target=raw&subdir=inbox&filename=bad.exe",
        method="POST",
        token=token,
        raw_body=b"MZ",
    )
    assert status == 400

    # Valid upload into data/01_raw/b2b/
    status, uploaded = _req(
        base_url,
        "/api/upload?target=raw&subdir=b2b&filename=rates.csv",
        method="POST",
        token=token,
        raw_body=csv_bytes,
    )
    assert status == 201
    assert uploaded["saved_path"] == "data/01_raw/b2b/rates.csv"
    assert uploaded["inspection"]["preview"]["rows_total"] == 2
    assert (ui_workspace / "data" / "01_raw" / "b2b" / "rates.csv").is_file()

    # Downloading .env must be blocked
    status, _ = _req(base_url, "/api/download?path=.env")
    assert status == 403

    # Delete raw file
    status, deleted = _req(
        base_url,
        "/api/files/raw?path=data/01_raw/b2b/rates.csv",
        method="DELETE",
        token=token,
    )
    assert status == 200
    assert deleted["deleted"] == "data/01_raw/b2b/rates.csv"


def test_init_pbip_join_sqlite_and_sharepoint_sync_via_api(
    live_ui: tuple[str, str, PbiUiHTTPServer], ui_workspace: Path
) -> None:
    base_url, token, _ = live_ui

    # 1. Scaffold a new report via UI API
    status, created = _req(
        base_url,
        "/api/init",
        method="POST",
        token=token,
        json_body={
            "name": "b2b-people",
            "kind": "report",
            "source_type": "local_file",
            "with_pbip": True,
        },
    )
    assert status == 201
    assert created["pbip_file"] == "app/reports/b2b-people/pbip/b2b-people.pbip"

    # Update pDataRoot parameter
    status, pbip_res = _req(
        base_url,
        "/api/pbip/param",
        method="POST",
        token=token,
        json_body={"report": "b2b-people", "param_name": "pDataRoot", "value": r"C:\BI\curated"},
    )
    assert status == 200
    assert pbip_res["valid"] is True

    # 2. Join CSV + Excel via UI API
    left_csv = ui_workspace / "data" / "01_raw" / "b2b-people" / "hours.csv"
    left_csv.write_text("emp_id;hours\nE01;160\nE02;120\nE99;40\n", encoding="utf-8-sig")
    right_xlsx = ui_workspace / "data" / "mappings" / "contractors.xlsx"
    pl.DataFrame({"emp_id": ["E01", "E02"], "role": ["Senior BI", "Data Eng"]}).write_excel(
        right_xlsx
    )

    status, joined = _req(
        base_url,
        "/api/join",
        method="POST",
        token=token,
        json_body={
            "left": "data/01_raw/b2b-people/hours.csv",
            "right": "data/mappings/contractors.xlsx",
            "how": "left",
            "left_on": "emp_id",
            "right_on": "emp_id",
            "output": "data/03_curated/b2b-people/joined.xlsx",
        },
    )
    assert status == 200
    assert joined["rows_out"] == 3
    assert joined["saved_output"] == "data/03_curated/b2b-people/joined.xlsx"
    assert joined["unmatched"]["unmatched_left_rows"] == 1

    # 3. SQLite import, read-only query guard, and single-workbook export
    status, imp = _req(
        base_url,
        "/api/sqlite/import",
        method="POST",
        token=token,
        json_body={"source_path": "data/01_raw/b2b-people/hours.csv", "table_name": "b2b_hours"},
    )
    assert status == 200
    assert imp["rows"] == 3

    status, bad_sql = _req(
        base_url,
        "/api/sqlite/query",
        method="POST",
        token=token,
        json_body={"sql": "DROP TABLE b2b_hours;"},
    )
    assert status == 400
    assert "SELECT" in bad_sql["error"]

    status, q_res = _req(
        base_url,
        "/api/sqlite/query",
        method="POST",
        token=token,
        json_body={"sql": "SELECT emp_id, hours FROM b2b_hours ORDER BY emp_id;"},
    )
    assert status == 200
    assert q_res["rows_total"] == 3

    status, exp = _req(
        base_url,
        "/api/sqlite/export",
        method="POST",
        token=token,
        json_body={"mode": "single_workbook"},
    )
    assert status == 200
    assert "data/03_curated/sqlite/pbi_model.xlsx" in exp["files"]

    # 4. SharePoint local_sync browsing & copy to 01_raw
    sp_dir = ui_workspace / "fake_onedrive_sharepoint"
    sp_dir.mkdir()
    (sp_dir / "monthly_export.csv").write_text("k;v\n1;100\n", encoding="utf-8-sig")

    status, _ = _req(
        base_url,
        "/api/settings",
        method="POST",
        token=token,
        json_body={"SHAREPOINT_SYNC_DIR": str(sp_dir)},
    )
    assert status == 200

    status, sp_list = _req(base_url, "/api/sharepoint/local")
    assert status == 200
    assert sp_list["exists"] is True
    assert any(e["name"] == "monthly_export.csv" for e in sp_list["entries"])

    status, copied = _req(
        base_url,
        "/api/sharepoint/copy",
        method="POST",
        token=token,
        json_body={"sp_path": "monthly_export.csv", "dest_subdir": "b2b-people"},
    )
    assert status == 200
    assert copied["copied_to"] == "data/01_raw/b2b-people/monthly_export.csv"


def test_pbi_ui_cli_command_registered() -> None:
    runner = CliRunner()
    res = runner.invoke(create_app(), ["ui", "--help"])
    assert res.exit_code == 0
    assert "--port" in res.output
    assert "--no-browser" in res.output
