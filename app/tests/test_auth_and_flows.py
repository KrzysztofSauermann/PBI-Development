"""Tests for Windows DPAPI token store, `pbi auth`, and local CI/CD `pbi flow` / `watch`."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import pbi_cli.auth as auth_mod
from pbi_cli.auth import DpapiTokenStore
from pbi_cli.commands import auth_cmd
from pbi_cli.flows import run_flow
from pbi_cli.main import create_app

runner = CliRunner()


def test_dpapi_token_store_roundtrip_and_windows_simulation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_path = tmp_path / "cache.dpapi"
    store = DpapiTokenStore(cache_path)

    # Simulate Windows DPAPI protect/unprotect with deterministic reversible transform
    monkeypatch.setattr(auth_mod, "dpapi_available", lambda: True)
    monkeypatch.setattr(auth_mod, "_win32_crypt_protect", lambda b: b[::-1])
    monkeypatch.setattr(auth_mod, "_win32_crypt_unprotect", lambda b: b[::-1])

    secret_json = '{"AccessToken": {"k": "super-secret-value"}}'
    store.save_text(secret_json)
    raw_on_disk = cache_path.read_bytes()
    assert raw_on_disk.startswith(b"PBIDPAPI1\n")
    assert b"super-secret-value" not in raw_on_disk
    assert store.load_text() == secret_json

    # Attempting to decrypt DPAPI blob on non-Windows raises a clear error
    monkeypatch.setattr(auth_mod, "dpapi_available", lambda: False)
    with pytest.raises(RuntimeError, match="Windows DPAPI"):
        store.load_text()

    assert store.clear() is True
    assert not cache_path.exists()


def test_auth_login_status_logout_with_mocked_msal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_path = tmp_path / "msal.bin"
    monkeypatch.setenv("PBI_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("SHAREPOINT_TENANT_ID", "tenant-123")
    monkeypatch.setenv("SHAREPOINT_CLIENT_ID", "client-456")
    monkeypatch.setenv("SHAREPOINT_TOKEN_CACHE", str(cache_path))
    (tmp_path / ".pbi-root").touch()

    interactive_calls = {"count": 0}

    class FakeCache:
        def __init__(self) -> None:
            self.data: dict[str, Any] = {"Account": {}, "RefreshToken": {}}
            self.has_state_changed = False

        def deserialize(self, text: str) -> None:
            self.data = json.loads(text)

        def serialize(self) -> str:
            return json.dumps(self.data)

    class FakePCA:
        def __init__(self, client_id: str, authority: str, token_cache: FakeCache) -> None:
            self.cache = token_cache

        def get_accounts(self, username: str | None = None) -> list[dict[str, Any]]:
            return list(self.cache.data.get("Account", {}).values())

        def acquire_token_silent(
            self, scopes: list[str], account: dict[str, Any]
        ) -> dict[str, Any] | None:
            if self.cache.data.get("RefreshToken"):
                return {
                    "access_token": "SECRET_SILENT_TOKEN_XYZ",
                    "scope": "Files.Read Sites.Read.All",
                    "id_token_claims": {"preferred_username": account["username"]},
                }
            return None

        def acquire_token_interactive(
            self, scopes: list[str], login_hint: str | None = None, prompt: str | None = None
        ) -> dict[str, Any]:
            interactive_calls["count"] += 1
            self.cache.data["Account"]["acc1"] = {
                "username": "jan.kowalski@firma.pl",
                "realm": "tenant-123",
                "environment": "login.microsoftonline.com",
            }
            self.cache.data["RefreshToken"]["rt1"] = {"secret": "hidden-rt"}
            self.cache.has_state_changed = True
            return {
                "access_token": "SECRET_INTERACTIVE_TOKEN_XYZ",
                "scope": "User.Read Files.Read Sites.Read.All",
                "id_token_claims": {"preferred_username": "jan.kowalski@firma.pl"},
            }

    fake_msal = types.SimpleNamespace(
        SerializableTokenCache=FakeCache,
        PublicClientApplication=FakePCA,
    )
    monkeypatch.setattr(auth_cmd, "_import_msal", lambda: fake_msal)

    app = create_app()
    # 1. Interactive login opens browser mock and saves token cache; never prints raw token
    res_login = runner.invoke(app, ["auth", "login"])
    assert res_login.exit_code == 0, res_login.stdout
    assert "jan.kowalski@firma.pl" in res_login.stdout
    assert "SECRET_INTERACTIVE_TOKEN_XYZ" not in res_login.stdout
    assert interactive_calls["count"] == 1
    assert cache_path.is_file()

    # 2. Second login reuses silent cache without opening browser again
    res_silent = runner.invoke(app, ["auth", "login"])
    assert res_silent.exit_code == 0, res_silent.stdout
    assert interactive_calls["count"] == 1
    assert "SECRET_SILENT_TOKEN_XYZ" not in res_silent.stdout

    # 3. Status shows cached account without leaking token
    res_status = runner.invoke(app, ["auth", "status"])
    assert res_status.exit_code == 0, res_status.stdout
    assert "jan.kowalski@firma.pl" in res_status.stdout
    assert "hidden-rt" not in res_status.stdout

    # 4. Logout deletes cache
    res_logout = runner.invoke(app, ["auth", "logout"])
    assert res_logout.exit_code == 0, res_logout.stdout
    assert not cache_path.exists()


def test_local_flow_when_conditions_resume_and_logging(tmp_path: Path) -> None:
    (tmp_path / ".pbi-root").touch()
    flow_file = tmp_path / "flows" / "ci_test.yaml"
    flow_file.parent.mkdir(parents=True)
    marker = tmp_path / "always_ran.txt"
    fail_marker = tmp_path / "failure_hook.txt"

    py = sys.executable
    flow_file.write_text(
        f"""
name: ci-test
steps:
  - id: step_ok
    type: shell
    command: [{py!r}, "-c", "print('ok1')"]

  - id: step_fail
    type: shell
    command: [{py!r}, "-c", "import sys; sys.exit(2)"]

  - id: step_skipped
    type: shell
    when: on_success
    command: [{py!r}, "-c", "print('should-not-run')"]

  - id: step_on_fail
    type: shell
    when: on_failure
    command:
      - {py!r}
      - "-c"
      - "from pathlib import Path; Path({str(fail_marker)!r}).write_text('x')"

  - id: step_always
    type: shell
    when: always
    command:
      - {py!r}
      - "-c"
      - "from pathlib import Path; Path({str(marker)!r}).write_text('y')"
""",
        encoding="utf-8",
    )

    res = run_flow(flow_file, tmp_path)
    assert res.status == "failed"
    by_id = {s.id: s.status for s in res.steps}
    assert by_id == {
        "step_ok": "ok",
        "step_fail": "failed",
        "step_skipped": "skipped",
        "step_on_fail": "ok",
        "step_always": "ok",
    }
    assert marker.is_file()
    assert fail_marker.is_file()
    assert res.log_path is not None and Path(res.log_path).is_file()

    # Dry-run & --only
    dry = run_flow(flow_file, tmp_path, only=["step_ok"], dry_run=True)
    assert dry.status == "dry_run"
    assert [s.status for s in dry.steps if s.id == "step_ok"] == ["dry_run"]
    assert [s.status for s in dry.steps if s.id == "step_fail"] == ["skipped"]


def test_cli_flow_init_list_and_watch_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PBI_PROJECT_ROOT", str(tmp_path))
    (tmp_path / ".pbi-root").touch()
    app = create_app()

    # Flow init + list
    init_res = runner.invoke(app, ["flow", "init", "monthly-close"])
    assert init_res.exit_code == 0, init_res.stdout
    assert (tmp_path / "flows" / "monthly-close.yaml").is_file()

    list_res = runner.invoke(app, ["flow", "list"])
    assert list_res.exit_code == 0, list_res.stdout
    assert "monthly-close" in list_res.stdout

    # Watch --once processes an existing CSV via a simple recipe
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "drop.csv").write_text("a;b\n1;2\n", encoding="utf-8-sig")
    out_dir = tmp_path / "out"
    (tmp_path / "recipes").mkdir()
    (tmp_path / "recipes" / "echo.yaml").write_text(
        f"""
name: echo
params:
  input_file: ""
  output_file: "{out_dir}/result.csv"
source:
  type: local_file
  path: "{{{{input_file}}}}"
  separator: ";"
outputs:
  - format: csv
    path: "{out_dir}/{{{{input_stem}}}}_done.csv"
""",
        encoding="utf-8",
    )

    watch_res = runner.invoke(
        app,
        [
            "flow",
            "watch",
            str(inbox),
            "--recipe",
            "echo",
            "--pattern",
            "*.csv",
            "--process-existing",
            "--once",
        ],
    )
    assert watch_res.exit_code == 0, watch_res.stdout
    assert (out_dir / "drop_done.csv").is_file()
