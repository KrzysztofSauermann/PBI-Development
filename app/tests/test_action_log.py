"""Tests for MCP-style action logging, strict zero-secrets sanitization, CLI hooks, and stats."""

from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pbi_cli.action_log import (
    action_log_path,
    append_action_event,
    compute_action_stats,
    read_action_events,
    scrub_text,
)
from pbi_cli.main import collect_registered_tool_names, create_app
from pbi_cli.ui.server import create_ui_server


@pytest.fixture()
def isolated_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a minimal workspace and point `PBI_PROJECT_ROOT` at it."""
    (tmp_path / "app" / "reports").mkdir(parents=True)
    (tmp_path / "app" / "recipes").mkdir(parents=True)
    (tmp_path / "app" / "flows").mkdir(parents=True)
    (tmp_path / "app" / "shared" / "pipelines").mkdir(parents=True)
    (tmp_path / "data" / "01_raw").mkdir(parents=True)
    (tmp_path / "data" / "02_staging").mkdir(parents=True)
    (tmp_path / "data" / "03_curated").mkdir(parents=True)
    (tmp_path / "data" / "mappings").mkdir(parents=True)
    (tmp_path / ".env.example").write_text(
        "PBI_ENV=dev\nSHAREPOINT_SYNC_DIR=\nDB_POSTGRES_URL=\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PBI_PROJECT_ROOT", str(tmp_path))
    monkeypatch.delenv("PBI_ACTION_LOG_PATH", raising=False)
    monkeypatch.delenv("PBI_ACTOR", raising=False)
    return tmp_path


def test_sanitizer_strips_all_security_secrets_and_minimizes_auth_events(
    isolated_root: Path,
) -> None:
    fake_jwt = (
        "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9."
        "eyJzdWIiOiJ1c2VyMTIzIn0."
        "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV"
    )
    scrubbed = scrub_text(
        f"Failed connecting postgresql+psycopg://alice:SuperSecret99@db.corp:5432/bi "
        f"with Bearer {fake_jwt} and ?sig=abc123secret&x=1"
    )
    assert "SuperSecret99" not in scrubbed
    assert fake_jwt not in scrubbed
    assert "abc123secret" not in scrubbed
    assert "db.corp" in scrubbed

    # Auth login event must ONLY log safe operational fact, zero PII/secrets/details
    ev_ok = append_action_event(
        isolated_root,
        tool="pbi.auth.login",
        surface="cli",
        status="ok",
        args={
            "method": "interactive",
            "login_hint": "jan.kowalski@firma.pl",
            "tenant_id": "11111111-2222-3333-4444-555555555555",
            "client_secret": "ultra-secret",
        },
        summary="should be replaced by safe generic summary",
    )
    assert ev_ok["args"] == {"method": "interactive"}
    assert ev_ok["summary"] == "Microsoft 365 login completed"

    ev_fail = append_action_event(
        isolated_root,
        tool="pbi.auth.login",
        surface="cli",
        status="failed",
        exit_code=1,
        error_type="ConfigError",
        error=f"AADSTS token {fake_jwt} failed for jan@firma.pl",
    )
    assert fake_jwt not in (ev_fail["error"] or "")
    assert "jan@firma.pl" not in (ev_fail["error"] or "")

    # Settings update event must log ONLY key names, NEVER secret values
    ev_set = append_action_event(
        isolated_root,
        tool="pbi.settings.update",
        surface="ui",
        args={"DB_POSTGRES_URL": "postgresql+psycopg://u:MyPass123@host/db", "PBI_ENV": "prod"},
    )
    assert ev_set["args"] == {"updated_keys": ["DB_POSTGRES_URL", "PBI_ENV"]}

    raw_disk = action_log_path(isolated_root).read_text(encoding="utf-8")
    for forbidden in ("SuperSecret99", "ultra-secret", "MyPass123", fake_jwt, "jan.kowalski"):
        assert forbidden not in raw_disk


def test_cli_commands_log_automatically_with_actor_and_stats(isolated_root: Path) -> None:
    runner = CliRunner()
    app = create_app()

    r1 = runner.invoke(app, ["--actor", "github-copilot", "doctor"])
    assert r1.exit_code == 0

    r2 = runner.invoke(app, ["--actor", "antigravity", "list", "connectors"])
    assert r2.exit_code == 0

    # Failed CLI call must also be recorded
    r3 = runner.invoke(app, ["--actor", "github-copilot", "validate", "missing-pipeline"])
    assert r3.exit_code != 0

    # Reading logs via `pbi log tail` & `pbi log stats` must NOT self-pollute the action log
    r_tail = runner.invoke(app, ["log", "tail", "--json"])
    assert r_tail.exit_code == 0
    tail_events = json.loads(r_tail.output)
    assert len(tail_events) == 3
    tools_seen = [e["tool"] for e in tail_events]
    assert tools_seen == ["pbi.validate", "pbi.list", "pbi.doctor"]
    assert tail_events[0]["status"] == "failed"
    assert tail_events[0]["actor"] == "agent"
    assert tail_events[0]["actor_detail"] == "github-copilot"

    r_stats = runner.invoke(app, ["log", "stats", "--json"])
    assert r_stats.exit_code == 0
    stats = json.loads(r_stats.output)
    assert stats["total_calls"] == 3
    assert stats["ok_calls"] == 2
    assert stats["failed_calls"] == 1
    assert stats["agent_calls"] == 3
    assert stats["unique_tools_used"] == 3
    assert "pbi.join" in stats["unused_tools"]
    assert "pbi.doctor" not in stats["unused_tools"]

    # Confirm catalog includes registered CLI tools
    registered = collect_registered_tool_names(app)
    assert "pbi.run" in registered
    assert "pbi.pbip.validate" in registered
    assert "pbi.db.export" in registered


def test_ui_actions_log_and_expose_log_stats_endpoints(isolated_root: Path) -> None:
    token = "log-ui-csrf-token"
    srv = create_ui_server(isolated_root, port=0, csrf_token=token)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{srv.server_port}"

    try:
        # 1. Upload via UI
        req_up = urllib.request.Request(
            f"{base}/api/upload?target=raw&subdir=inbox&filename=test.csv",
            data=b"id;val\n1;10\n",
            headers={"X-PBI-Token": token, "Content-Type": "application/octet-stream"},
            method="POST",
        )
        with urllib.request.urlopen(req_up, timeout=5) as resp:
            assert resp.status == 201

        # 2. Update settings with a password (must NOT leak into actions.jsonl)
        req_set = urllib.request.Request(
            f"{base}/api/settings",
            data=json.dumps(
                {"DB_POSTGRES_URL": "postgresql+psycopg://bob:TopSecretPwd@db:5432/bi"}
            ).encode("utf-8"),
            headers={"X-PBI-Token": token, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_set, timeout=5) as resp:
            assert resp.status == 200

        # 3. Read logs & stats via UI API
        with urllib.request.urlopen(f"{base}/api/logs/actions?surface=ui", timeout=5) as resp:
            logs = json.loads(resp.read().decode("utf-8"))["events"]
        assert [e["tool"] for e in logs] == ["pbi.settings.update", "pbi.upload"]
        assert all(e["surface"] == "ui" for e in logs)

        with urllib.request.urlopen(f"{base}/api/logs/stats", timeout=5) as resp:
            stats = json.loads(resp.read().decode("utf-8"))
        assert stats["total_calls"] == 2
        assert stats["by_surface"]["ui"] == 2
        assert "pbi.transform" in stats["unused_tools"]

        # Verify password never hit actions.jsonl
        raw_log = action_log_path(isolated_root).read_text(encoding="utf-8")
        assert "TopSecretPwd" not in raw_log

        # 4. Clear log via UI API
        req_clr = urllib.request.Request(
            f"{base}/api/logs/clear",
            data=b"{}",
            headers={"X-PBI-Token": token, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_clr, timeout=5) as resp:
            assert json.loads(resp.read().decode("utf-8"))["cleared"] is True
        assert read_action_events(isolated_root) == []
        empty_stats = compute_action_stats(isolated_root)
        assert empty_stats["total_calls"] == 0
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2)
