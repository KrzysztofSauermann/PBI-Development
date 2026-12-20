"""Tests for non-blocking environment & Windows readiness checks (`doctor`, `log dump`, UI)."""

from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pbi_cli.main import create_app
from pbi_cli.readiness import (
    _check_network_proxy,
    _check_vscode_extensions,
    _list_vscode_extensions_from_disk,
    run_readiness_checks,
)
from pbi_cli.ui.server import create_ui_server


@pytest.fixture()
def mini_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "app" / "reports").mkdir(parents=True)
    (tmp_path / "app" / "recipes").mkdir(parents=True)
    (tmp_path / "app" / "shared" / "pipelines").mkdir(parents=True)
    (tmp_path / "data" / "01_raw").mkdir(parents=True)
    (tmp_path / "data" / "02_staging").mkdir(parents=True)
    (tmp_path / "data" / "03_curated").mkdir(parents=True)
    (tmp_path / ".vscode").mkdir(parents=True)
    (tmp_path / ".vscode" / "extensions.json").write_text(
        json.dumps(
            {
                "recommendations": [
                    "github.copilot",
                    "github.copilot-chat",
                    "ms-python.python",
                    "analysis-services.TMDL",
                    "grapecity.gc-excelviewer",
                ]
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / ".vscode" / "settings.json").write_text(
        json.dumps(
            {
                "chat.useAgentSkills": True,
                "chat.useAgentsMdFile": True,
                "github.copilot.chat.codeGeneration.useInstructionFiles": True,
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / ".github" / "hooks").mkdir(parents=True)
    (tmp_path / ".github" / "hooks" / "pbip-guard.json").write_text("{}", encoding="utf-8")
    (tmp_path / "app" / "shared" / "pipelines" / "cal.yaml").write_text(
        "name: cal\n"
        "datasets:\n"
        "  - name: dim_cal\n"
        "    source:\n"
        "      type: calendar\n"
        "      start_date: '2026-01-01'\n"
        "      end_date: '2026-01-31'\n"
        "    outputs:\n"
        "      - format: csv\n"
        "        path: data/03_curated/cal.csv\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PBI_PROJECT_ROOT", str(tmp_path))
    return tmp_path


def test_vscode_extension_disk_detection_and_missing_warning(
    mini_workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home = tmp_path / "fake_home"
    ext_dir = fake_home / ".vscode" / "extensions"
    ext_dir.mkdir(parents=True)
    (ext_dir / "ms-python.python-2026.1.0-win32-x64").mkdir()

    found = _list_vscode_extensions_from_disk(home_dir=fake_home)
    assert "ms-python.python" in found

    # Partial install -> non-blocking WARN listing missing extensions (never built-in Copilot!)
    monkeypatch.setattr(
        "pbi_cli.readiness.detect_installed_vscode_extensions",
        lambda: (found, "vscode_extensions_dir"),
    )
    res_warn = _check_vscode_extensions(mini_workspace)
    assert res_warn["status"] == "warn"
    assert "analysis-services.TMDL" in res_warn["details"]["missing"]
    assert "analysis-services.TMDL" in res_warn["details"]["missing_critical"]
    assert "github.copilot" not in res_warn["details"]["missing"]
    assert "github.copilot-chat" not in res_warn["details"]["missing"]
    assert "@recommended" in res_warn["action"]

    # Complete install of non-built-in extensions -> OK even without github.copilot*
    all_ids = {
        "ms-python.python",
        "analysis-services.tmdl",
        "grapecity.gc-excelviewer",
    }
    monkeypatch.setattr(
        "pbi_cli.readiness.detect_installed_vscode_extensions",
        lambda: (all_ids, "vscode_cli"),
    )
    res_ok = _check_vscode_extensions(mini_workspace)
    assert res_ok["status"] == "ok"
    assert res_ok["details"]["missing"] == []


def test_proxy_check_warns_without_leaking_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://alice:TopSecretProxyPass@proxy.corp:8080")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)

    res = _check_network_proxy()
    assert res["status"] == "warn"
    assert "NO_PROXY" in res["action"]
    serialized = json.dumps(res, ensure_ascii=False)
    assert "TopSecretProxyPass" not in serialized
    assert "proxy.corp" not in serialized


def test_readiness_steps_doctor_dump_and_ui_are_non_blocking(
    mini_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Missing .env, missing .venv, missing extensions -> warnings ONLY, never exit != 0!
    monkeypatch.setattr(
        "pbi_cli.readiness.detect_installed_vscode_extensions",
        lambda: ({"github.copilot"}, "vscode_cli"),
    )

    seen_steps: list[int] = []
    report = run_readiness_checks(
        mini_workspace, on_step_done=lambda item: seen_steps.append(item["step"])
    )
    assert report["blocking"] is False
    assert report["total"] == 13
    assert seen_steps == list(range(1, 14))
    assert report["warn_count"] >= 2
    val_check = next(c for c in report["checks"] if c["id"] == "workspace_validation")
    assert val_check["status"] == "ok"
    assert val_check["details"]["yaml_checked"] == 1

    runner = CliRunner()
    app = create_app()

    # 1. `pbi doctor` exits 0 even with warnings
    r_doc = runner.invoke(app, ["doctor", "--json"])
    assert r_doc.exit_code == 0, r_doc.output
    doc_payload = json.loads(r_doc.output)
    assert doc_payload["readiness"]["total"] == 13
    assert doc_payload["readiness"]["warn_count"] >= 2

    # 2. `pbi log dump --stdout` embeds readiness table cleanly in Markdown
    r_dump = runner.invoke(app, ["log", "dump", "--no-e2e-probe", "--stdout"])
    assert r_dump.exit_code == 0, r_dump.output
    assert "## 2. Wymagania środowiska i gotowość Windows" in r_dump.output
    assert "Rozszerzenia VS Code" in r_dump.output

    # 3. Local UI `/api/readiness` returns full non-blocking payload
    srv = create_ui_server(mini_workspace, port=0, csrf_token="readiness-csrf")
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{srv.server_port}"
    try:
        with urllib.request.urlopen(f"{base}/api/readiness?silent=1", timeout=5) as resp:
            ui_data = json.loads(resp.read().decode("utf-8"))
        assert ui_data["total"] == 13
        assert ui_data["blocking"] is False
        assert any(w["id"] == "vscode_extensions" for w in ui_data["warnings"])
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2)
