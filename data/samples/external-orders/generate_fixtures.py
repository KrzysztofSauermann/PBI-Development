"""Generate synthetic external Excel & mapping workbooks for the `external-orders` recipe."""

from __future__ import annotations

from pathlib import Path

import openpyxl


def build_external_fixtures(repo_root: Path) -> None:
    sample_dir = repo_root / "data" / "samples" / "external-orders"
    mappings_dir = repo_root / "data" / "mappings"
    sample_dir.mkdir(parents=True, exist_ok=True)
    mappings_dir.mkdir(parents=True, exist_ok=True)

    # 1. Client ID mapping workbook (two sheets: by external ID + fallback by name & city)
    wb_clients = openpyxl.Workbook()
    ws_id = wb_clients.active
    assert ws_id is not None
    ws_id.title = "ByExternalId"
    ws_id.append(["ext_client_id", "canonical_client_id", "client_group"])
    ws_id.append(["EXT-01", "CLI-001", "Enterprise"])
    ws_id.append(["EXT-02", "CLI-002", "SMB"])
    ws_id.append(["EXT-03", "CLI-003", "Enterprise"])

    ws_name = wb_clients.create_sheet("ByNameCity")
    ws_name.append(["customer_name", "city", "canonical_client_id", "client_group"])
    ws_name.append(["Beta Logistics", "Lodz", "CLI-004", "Logistics"])
    ws_name.append(["Gamma Retail", "Krakow", "CLI-005", "Retail"])
    wb_clients.save(mappings_dir / "clients_map.xlsx")

    # 2. Product code remapping workbook
    wb_prod = openpyxl.Workbook()
    ws_prod = wb_prod.active
    assert ws_prod is not None
    ws_prod.title = "Products"
    ws_prod.append(["vendor_code", "canonical_sku", "product_category"])
    ws_prod.append(["00101", "SKU-MON-27", "Hardware"])
    ws_prod.append(["00102", "SKU-KBD-M", "Hardware"])
    ws_prod.append(["00201", "SKU-BI-PRO", "Software"])
    wb_prod.save(mappings_dir / "products_map.xlsx")

    # 3. Messy external Excel from a partner/vendor
    wb_raw = openpyxl.Workbook()
    ws = wb_raw.active
    assert ws is not None
    ws.title = "Zamowienia"
    ws.merge_cells("A1:I1")
    ws["A1"] = "Eksport zamówień zewnętrznych — marzec 2026 (dane syntetyczne)"
    ws.append([])
    ws.append(
        [
            "Nr zam",
            "Data",
            "ID klienta zewn",
            "Nazwa klienta",
            "Miasto",
            "Kraj",
            "Kod produktu",
            "Ilość",
            "Wartość netto",
        ]
    )
    ws.append(
        [
            "ZAM-01", "2026-03-02", "EXT-01", "Alfa Sp. z o.o.",
            "Poznań", "PL", "101", "2", "1 200,00 PLN",
        ]
    )
    ws.append(
        [
            "ZAM-02", "05.03.2026", "  ext-02 ", "Delta Studio",
            "Wrocław", "PL", "00102", "5", "450,50 zł",
        ]
    )
    ws.append(
        ["ZAM-03", "2026-03-08", None, "Beta  Logistics", "Łódź", "PL", "201", "1", "2 900,00 PLN"]
    )
    ws.append(
        [
            "ZAM-04",
            "10.03.2026",
            "VIP-OLD-99",
            "ACME Polska Sp. z o.o.",
            "Warszawa",
            "PL",
            "101",
            "10",
            "15 000,00 PLN",
        ]
    )
    ws.append(
        [
            "ZAM-05",
            "2026-03-12",
            "TEMP-777",
            "Nordic Trade GmbH",
            "Berlin",
            "DE",
            "102",
            "4",
            "3 200,00 EUR",
        ]
    )
    ws.append(
        [
            "ZAM-06",
            "2026-03-15",
            "NEW-999",
            "Nowa Firma XYZ",
            "Gdańsk",
            "PL",
            "99999",
            "3",
            "890,00 PLN",
        ]
    )
    ws.append(["Suma", None, None, None, None, None, None, "25", "23 640,50 PLN"])
    wb_raw.save(sample_dir / "raw_orders_2026_03.xlsx")


if __name__ == "__main__":
    build_external_fixtures(Path(__file__).resolve().parents[3])
