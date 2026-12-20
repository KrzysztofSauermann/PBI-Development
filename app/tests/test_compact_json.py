"""Tests for token-saving compact JSON auto-minification and `inspect`/`pbip inspect --json`."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from pbi_cli.main import create_app


def test_compact_json_auto_minifies_for_agents_and_respects_pretty_flag() -> None:
    runner = CliRunner()
    app = create_app()
    sample = Path("data/samples/external-orders/raw_orders_2026_03.xlsx")

    # Agent actor auto-minifies JSON (single line, no indent whitespace)
    r_agent = runner.invoke(
        app, ["--actor", "github-copilot", "inspect", str(sample), "--rows", "2", "--json"]
    )
    assert r_agent.exit_code == 0, r_agent.output
    out_agent = r_agent.output.strip()
    assert "\n" not in out_agent
    data_agent = json.loads(out_agent)
    assert data_agent["file"] == sample.name
    assert data_agent["rows"] > 0
    assert len(data_agent["preview"]) <= 2

    # `--pretty` restores indented JSON with identical parsed payload
    r_pretty = runner.invoke(
        app, ["--actor", "human", "--pretty", "inspect", str(sample), "--rows", "2", "--json"]
    )
    assert r_pretty.exit_code == 0, r_pretty.output
    assert "\n  " in r_pretty.output
    assert json.loads(r_pretty.output) == data_agent
    assert len(out_agent) < len(r_pretty.output)


def test_pbip_inspect_json_is_compact_for_agents() -> None:
    runner = CliRunner()
    app = create_app()

    r_pbip = runner.invoke(
        app, ["--actor", "github-copilot", "pbip", "inspect", "sales-demo", "--json"]
    )
    assert r_pbip.exit_code == 0, r_pbip.output
    out = r_pbip.output.strip()
    assert "\n" not in out
    payload = json.loads(out)
    assert "tables" in payload
    assert "pages" in payload
    assert "parameters" in payload
