"""Tests for actionable CLI diagnostics, ID-change reporting, `--json`, and missing-file hints."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from pbi_cli.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[2]
runner = CliRunner()


def test_missing_input_shows_exact_drop_folder(tmp_path: Path) -> None:
    app = create_app()
    missing_file = tmp_path / "inbox" / "sales_2026.xlsx"
    res = runner.invoke(app, ["inspect", str(missing_file)])
    assert res.exit_code == 1
    assert "Nie znaleziono pliku wejściowego" in res.stdout
    assert "Wrzuć plik do lokalizacji:" in res.stdout
    assert str((tmp_path / "inbox").resolve()) in res.stdout


def test_transform_reports_concrete_id_changes_unmatched_and_outputs(tmp_path: Path) -> None:
    app = create_app()
    out_xlsx = tmp_path / "out.xlsx"
    q_xlsx = tmp_path / "unmapped.xlsx"

    res = runner.invoke(
        app,
        [
            "transform",
            str(REPO_ROOT / "data" / "samples" / "external-orders" / "raw_orders_2026_03.xlsx"),
            "--recipe",
            "external-orders",
            "--output",
            str(out_xlsx),
            "--param",
            f"quarantine_file={q_xlsx}",
        ],
    )
    assert res.exit_code == 0, res.stdout
    # Concrete ID replacement details
    assert "EXT-01 → CLI-001" in res.stdout
    assert "nie znaleziono dopasowania" in res.stdout
    assert "NEW-999" in res.stdout
    assert "Wygenerowano pliki — znajdziesz je w lokalizacji:" in res.stdout
    assert str(out_xlsx.resolve()) in res.stdout

    # Same run in machine-readable `--json` mode for agents
    res_json = runner.invoke(
        app,
        [
            "transform",
            str(REPO_ROOT / "data" / "samples" / "external-orders" / "raw_orders_2026_03.xlsx"),
            "--recipe",
            "external-orders",
            "--output",
            str(out_xlsx),
            "--param",
            f"quarantine_file={q_xlsx}",
            "--json",
        ],
    )
    assert res_json.exit_code == 0, res_json.stdout
    payload = json.loads(res_json.stdout)
    assert payload["status"] == "ok"
    lookup_events = [a for a in payload["datasets"][0]["audit"] if a["step"] == "lookup"]
    assert lookup_events[0]["metrics"]["changes_sample"][0] == {
        "from": "EXT-01",
        "to": "CLI-001",
    }
    assert "NEW-999" in lookup_events[0]["metrics"]["unmatched_keys_sample"]


def test_join_reports_unmatched_ids_and_output_location(tmp_path: Path) -> None:
    app = create_app()
    left_csv = tmp_path / "orders.csv"
    right_csv = tmp_path / "sales_ref.csv"
    out_xlsx = tmp_path / "joined.xlsx"

    left_csv.write_text("id;val\n1;10\n2;20\n4;40\n7;70\n", encoding="utf-8-sig")
    right_csv.write_text("id;label\n1;OK\n", encoding="utf-8-sig")

    res = runner.invoke(
        app,
        [
            "join",
            str(left_csv),
            str(right_csv),
            "--on",
            "id",
            "--how",
            "left",
            "--output",
            str(out_xlsx),
        ],
    )
    assert res.exit_code == 0, res.stdout
    assert "nie znaleziono dopasowania w sales_ref.csv" in res.stdout
    assert "2, 4, 7" in res.stdout
    assert "Wygenerowano pliki — znajdziesz je w lokalizacji:" in res.stdout
    assert str(out_xlsx.resolve()) in res.stdout
