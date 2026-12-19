"""Tests for semantic `.pbip` diff, regression detection, and 0-token Copilot hooks."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pbi_cli.action_log import compute_action_stats, read_action_events
from pbi_cli.main import create_app
from pbi_cli.pbip import scaffold_pbip
from pbi_cli.pbip_audit import (
    audit_pbip_against_git,
    handle_copilot_hook,
)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        text=True,
    )


@pytest.fixture()
def pbip_git_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a real git repo with a committed `.pbip` report + a PBIR visual binding."""
    (tmp_path / "app" / "reports" / "b2b" / "pbip").mkdir(parents=True)
    (tmp_path / "data" / "03_curated").mkdir(parents=True)
    pbip_dir = tmp_path / "app" / "reports" / "b2b" / "pbip"
    scaffold_pbip(pbip_dir, "b2b", data_root=str(tmp_path / "data" / "03_curated"))

    # Add a visual bound to `_Measures.Example KPI`
    vis_dir = pbip_dir / "b2b.Report" / "definition" / "pages" / "Overview" / "visuals" / "kpi1"
    vis_dir.mkdir(parents=True)
    field_ref = {
        "Measure": {
            "Expression": {"SourceRef": {"Entity": "_Measures"}},
            "Property": "Example KPI",
        }
    }
    (vis_dir / "visual.json").write_text(
        json.dumps(
            {
                "name": "kpi1",
                "visual": {
                    "visualType": "card",
                    "query": {"queryState": {"Values": {"projections": [{"field": field_ref}]}}},
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    _git(tmp_path, "init", "-b", "main")
    _git(tmp_path, "config", "user.email", "test@local")
    _git(tmp_path, "config", "user.name", "Test")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "init pbip")

    monkeypatch.setenv("PBI_PROJECT_ROOT", str(tmp_path))
    monkeypatch.delenv("PBI_ACTION_LOG_PATH", raising=False)
    monkeypatch.setenv("PBI_ACTOR", "github-copilot")
    return tmp_path


def test_clean_measure_addition_passes_and_hooks_stay_silent(pbip_git_repo: Path) -> None:
    measures_file = (
        pbip_git_repo
        / "app"
        / "reports"
        / "b2b"
        / "pbip"
        / "b2b.SemanticModel"
        / "definition"
        / "tables"
        / "_Measures.tmdl"
    )
    orig = measures_file.read_text(encoding="utf-8")
    added_block = (
        "\n\tmeasure 'Total Revenue' = SUM(fact_sales[amount])\n"
        "\t\tformatString: #,0.00\n"
        "\t\tlineageTag: 11111111-1111-1111-1111-111111111111\n"
    )
    measures_file.write_text(
        orig.replace("\tpartition _Measures", added_block + "\n\tpartition _Measures"),
        encoding="utf-8",
    )

    audit = audit_pbip_against_git("b2b", pbip_git_repo, ref="HEAD")
    assert audit["status"] == "ok"
    assert audit["errors_count"] == 0
    assert audit["changes"]["measures"]["added"] == ["_Measures.Total Revenue"]

    # PostToolUse on unrelated file must be silent AND write 0 log events
    code, msg = handle_copilot_hook(
        "post-tool-use",
        pbip_git_repo,
        stdin_text=json.dumps({"tool_name": "edit_file", "tool_input": {"filePath": "README.md"}}),
    )
    assert code == 0 and msg == ""
    assert read_action_events(pbip_git_repo) == []

    # PostToolUse on valid .pbip file -> 0 tokens (empty msg), 1 logged `agent_edit`
    code, msg = handle_copilot_hook(
        "post-tool-use",
        pbip_git_repo,
        stdin_text=json.dumps(
            {
                "tool_name": "replace_string_in_file",
                "tool_input": {"filePath": str(measures_file)},
            }
        ),
    )
    assert code == 0 and msg == ""

    # Stop hook -> 0 tokens (empty msg), logs full semantic turn audit
    code, msg = handle_copilot_hook("stop", pbip_git_repo)
    assert code == 0 and msg == ""

    events = read_action_events(pbip_git_repo)
    assert [e["tool"] for e in events] == ["pbi.pbip.agent_turn_audit", "pbi.pbip.agent_edit"]
    assert events[0]["surface"] == "hook"
    assert events[0]["metrics"]["measures_added"] == 1

    # Permanent tool_stats.json tracks hook events automatically
    stats = compute_action_stats(pbip_git_repo)
    assert stats["total_calls"] == 2
    assert stats["by_surface"]["hook"] == 2


def test_detects_lineage_tag_drift_broken_binding_and_duplicate_dax(
    pbip_git_repo: Path,
) -> None:
    measures_file = (
        pbip_git_repo
        / "app"
        / "reports"
        / "b2b"
        / "pbip"
        / "b2b.SemanticModel"
        / "definition"
        / "tables"
        / "_Measures.tmdl"
    )
    orig = measures_file.read_text(encoding="utf-8")

    # Change table lineageTag, rename 'Example KPI' (breaking kpi1), and add duplicate DAX
    lines = orig.splitlines()
    for i, ln in enumerate(lines):
        if ln.startswith("\tlineageTag:") and i < 4:
            lines[i] = "\tlineageTag: 99999999-9999-9999-9999-999999999999"
            break
    broken = "\n".join(lines)
    broken = broken.replace("measure 'Example KPI' = 0", "measure 'Renamed KPI' = SUM(t[x])")
    dup_block = (
        "\n\tmeasure 'Duplicate KPI' = SUM( t[x] ) // same formula\n"
        "\t\tlineageTag: 22222222-2222-2222-2222-222222222222\n"
    )
    broken = broken.replace("\tpartition _Measures", dup_block + "\n\tpartition _Measures")
    measures_file.write_text(broken + "\n", encoding="utf-8")

    audit = audit_pbip_against_git("b2b", pbip_git_repo, ref="HEAD")
    codes = {r["code"] for r in audit["regressions"]}
    assert audit["status"] == "error"
    assert "lineage_tag_changed" in codes
    assert "broken_visual_binding" in codes
    assert "duplicate_dax_measure" in codes
    assert "measure_removed" in codes

    # Stop hook MUST surface a concise alert to the agent when error regressions occur
    code, msg = handle_copilot_hook("stop", pbip_git_repo)
    assert code == 0
    assert "PBIP Audit" in msg
    assert "broken_visual_binding" in msg or "lineage_tag_changed" in msg

    # CLI `pbi pbip diff b2b --strict` exits 1 on error regressions
    runner = CliRunner()
    res = runner.invoke(create_app(), ["pbip", "diff", "b2b", "--strict", "--json"])
    assert res.exit_code == 1
    payload = json.loads(res.output)
    assert payload["errors_count"] >= 2


def test_github_hooks_config_file_is_valid_json() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    hooks_file = repo_root / ".github" / "hooks" / "pbip-guard.json"
    data = json.loads(hooks_file.read_text(encoding="utf-8"))
    assert data["version"] == 1
    for event_name in ("PostToolUse", "Stop"):
        entries = data["hooks"][event_name]
        assert len(entries) >= 1
        assert entries[0]["type"] == "command"
        assert "pbip hook" in entries[0]["command"]
        assert "pbip hook" in entries[0]["windows"]
