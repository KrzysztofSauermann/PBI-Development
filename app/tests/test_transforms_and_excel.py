"""Unit tests for Excel/CSV reading, Polish locale transforms, and plugin commands."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import openpyxl
import polars as pl
import pytest
from openpyxl.worksheet.table import Table
from typer.testing import CliRunner

from pbi_cli.config import Settings
from pbi_cli.connectors.local_file import read_single_file
from pbi_cli.context import RunContext
from pbi_cli.main import create_app
from pbi_cli.transforms.builtin import (
    clean_columns,
    clean_numbers,
    derive,
    filter_rows,
    parse_dates,
    trim,
    unpivot,
)

runner = CliRunner()


def _ctx(tmp_path: Path) -> RunContext:
    return RunContext(
        project_root=tmp_path,
        pipeline_dir=tmp_path,
        pipeline_name="unit",
        run_id="test_run",
        settings=Settings(),
    )


def test_clean_columns_polish_and_collisions(tmp_path: Path) -> None:
    df = pl.DataFrame({"Łączna kwota (zł)": [1], "Ilość": [2], "Ilosc!": [3], "  ": [4]})
    out = clean_columns(df, _ctx(tmp_path))
    assert out.columns == ["laczna_kwota_zl", "ilosc", "ilosc_2", "col"]


def test_clean_numbers_and_trim(tmp_path: Path) -> None:
    df = pl.DataFrame(
        {
            "amt": ["1\u00a0234,56 PLN", " 99,5 zł ", "1.000,25 EUR", "-", ""],
            "note": ["  Cześć\u00a0 ", "   ", "ok", None, "x"],
        }
    )
    ctx = _ctx(tmp_path)
    out = clean_numbers(trim(df, ctx, columns=["note"]), ctx, columns=["amt"])
    assert out["amt"].to_list() == [1234.56, 99.5, 1000.25, None, None]
    assert out["note"].to_list() == ["Cześć", None, "ok", None, "x"]


def test_parse_dates_mixed_and_excel_serial(tmp_path: Path) -> None:
    # 46023 == 2026-01-01 in Excel 1900 date system (epoch 1899-12-30).
    df = pl.DataFrame({"d": ["2026-01-05", "12.02.2026", "46023", "not-a-date"]})
    out = parse_dates(df, _ctx(tmp_path), columns=["d"], excel_serial=True)
    assert out["d"].to_list() == [date(2026, 1, 5), date(2026, 2, 12), date(2026, 1, 1), None]


def test_excel_table_and_multisheet_and_unmerge(tmp_path: Path) -> None:
    wb = openpyxl.Workbook()
    ws1 = wb.active
    assert ws1 is not None
    ws1.title = "Jan"
    ws1.append(["Group", "Val"])
    ws1.append(["A", 10])
    ws1.append([None, 20])
    ws1.merge_cells("A2:A3")

    ws2 = wb.create_sheet("Feb")
    ws2.append(["Group", "Val"])
    ws2.append(["B", 30])

    ws3 = wb.create_sheet("Ref")
    ws3["A1"] = "Ignored note"
    ws3["B2"] = "Code"
    ws3["C2"] = "Label"
    ws3["B3"] = "007"
    ws3["C3"] = "Alpha"
    ws3.add_table(Table(displayName="tbl_ref", ref="B2:C3"))

    xlsx = tmp_path / "book.xlsx"
    wb.save(xlsx)

    combined = read_single_file(
        xlsx,
        sheet_name="*",
        exclude_sheets=["Ref"],
        unmerge_cells=True,
        add_sheet_column="_sheet",
    )
    assert combined.height == 3
    assert combined["Group"].to_list() == ["A", "A", "B"]
    assert combined["_sheet"].to_list() == ["Jan", "Jan", "Feb"]

    ref_df = read_single_file(xlsx, table_name="tbl_ref", as_strings=True)
    assert ref_df.to_dicts() == [{"Code": "007", "Label": "Alpha"}]


def test_cp1250_csv_reading(tmp_path: Path) -> None:
    csv_path = tmp_path / "pl.csv"
    csv_path.write_bytes("Miasto;Wartość\r\nŁódź;12,5\r\n".encode("cp1250"))
    df = read_single_file(csv_path, separator=";", encoding="cp1250", decimal_comma=True)
    assert df.to_dicts() == [{"Miasto": "Łódź", "Wartość": 12.5}]


def test_unpivot_filter_and_derive(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    df = pl.DataFrame({"cat": ["A", "B"], "m1": [10, 0], "m2": [20, 5]})
    tall = unpivot(df, ctx, index=["cat"], variable_name="m", value_name="v")
    filtered = filter_rows(tall, ctx, column="v", operator="gt", value=0)
    derived = derive(
        filtered, ctx, target="key", expr_type="concat", columns=["cat", "m"], separator="-"
    )
    assert sorted(derived["key"].to_list()) == ["A-m1", "A-m2", "B-m2"]


def test_extension_registers_cli_subcommand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".pbi-root").touch()
    ext_dir = tmp_path / "extensions"
    ext_dir.mkdir()
    (ext_dir / "custom_cmd.py").write_text(
        """
import typer

def register(app: typer.Typer) -> None:
    sub = typer.Typer(help="Custom hello group.")

    @sub.command("ping")
    def ping() -> None:
        typer.echo("hello-from-plugin")

    app.add_typer(sub, name="custom")
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("PBI_PROJECT_ROOT", str(tmp_path))
    app = create_app()
    res = runner.invoke(app, ["custom", "ping"])
    assert res.exit_code == 0, res.stdout
    assert "hello-from-plugin" in res.stdout
