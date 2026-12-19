"""Generate synthetic binary sample fixtures (`budget_2026.xlsx`, `catalog.sqlite`)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import openpyxl
from openpyxl.worksheet.table import Table, TableStyleInfo


def build_fixtures(target_dir: Path) -> None:
    target_dir.mkdir(parents=True, exist_ok=True)

    # 1. Messy Excel workbook: merged title banner, crosstab columns, subtotal row, and a Table.
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Budget"
    ws.merge_cells("A1:D1")
    ws["A1"] = "Plan sprzedaży 2026 (dane syntetyczne — nie edytować ręcznie)"
    ws.append([])
    ws.append(["Kategoria", "2026-01", "2026-02", "2026-03"])
    ws.append(["Hardware", "5 000,00 PLN", "6 000,00 PLN", "6 500,00 PLN"])
    ws.append(["Software", "3 500,00 PLN", "3 800,00 PLN", "4 000,00 PLN"])
    ws.append(["Services", "1 500,00 PLN", "1 500,00 PLN", "2 000,00 PLN"])
    ws.append(["Suma", "10 000,00 PLN", "11 300,00 PLN", "12 500,00 PLN"])

    ws_targets = wb.create_sheet("Targets")
    ws_targets["A1"] = "Notatka robocza"
    ws_targets["B3"] = "Region"
    ws_targets["C3"] = "Target_PLN"
    ws_targets["B4"] = "Mazowieckie"
    ws_targets["C4"] = 12000
    ws_targets["B5"] = "Małopolskie"
    ws_targets["C5"] = 8500
    tbl = Table(displayName="tbl_region_targets", ref="B3:C5")
    tbl.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
    ws_targets.add_table(tbl)

    wb.save(target_dir / "budget_2026.xlsx")

    # 2. Synthetic SQLite product catalog database.
    db_path = target_dir / "catalog.sqlite"
    if db_path.exists():
        db_path.unlink()
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE products (
                sku TEXT PRIMARY KEY,
                product_name TEXT NOT NULL,
                category TEXT NOT NULL,
                unit_cost_pln REAL NOT NULL,
                is_active INTEGER NOT NULL
            )
            """
        )
        conn.executemany(
            "INSERT INTO products VALUES (?, ?, ?, ?, ?)",
            [
                ("00101", "Monitor 27\"", "Hardware", 420.00, 1),
                ("00102", "Klawiatura mechaniczna", "Hardware", 65.00, 1),
                ("00201", "Licencja BI Pro Pack", "Software", 1200.00, 1),
                ("00301", "Wsparcie wdrożeniowe (h)", "Services", 95.00, 1),
                ("00999", "Wycofany adapter", "Hardware", 10.00, 0),
            ],
        )
        conn.commit()


if __name__ == "__main__":
    build_fixtures(Path(__file__).resolve().parent)
