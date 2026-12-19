---
name: excel-data-prep
description: >-
  Cleaning, parsing, and exporting messy Excel workbooks (.xlsx, .xlsm) and CSV
  files for Power BI using Python (openpyxl, Polars, xlsxwriter) and the `pbi`
  CLI. Covers named Excel Tables, merged cells, multi-row/crosstab headers,
  Polish locale numbers/dates, leading zeros, combining sheets/files, and
  formatted Excel exports. Use whenever the user asks about Excel, arkusze,
  CSV, scalone komórki, tabela przestawna, unpivot, polskie znaki, przecinek
  dziesiętny, or `pbi inspect`.
---

# Excel & CSV Data Preparation

## 1. Always Inspect Before Transforming

Run `pbi inspect <file>` first to see:
- Exact sheet names and any named Excel Tables (`ListObject`).
- Hidden banner/title rows above the true header (`skip_rows`).
- Column names, inferred types, null counts, and leading-zero risk.

## 2. Prefer Named Tables Over Loose Ranges

- If business users maintain an input workbook, ask them to format the input as an **Excel Table** (`Ctrl+T`) with a clear name (`tbl_budget`).
- In `pbi` pipelines, pass `table_name: tbl_budget` on the `local_file` / `sharepoint` source so extra notes placed below or beside the table are safely ignored.

## 3. Common Messy-Excel Fixes

- **Merged cells**: Set `unmerge_cells: true` on the Excel source. `openpyxl` expands each merged range and forward-fills its top-left value across the merged cells before constructing the DataFrame.
- **Title/banner rows**: Set `skip_rows: N` (0-indexed count of rows above the header row).
- **Leading zeros (NIP, REGON, ZIP, SKU, IDs)**: Set `as_strings: true` when reading so Excel/CSV parsers never strip leading zeros or turn IDs into scientific notation (`1.23E+11`). Cast numeric columns explicitly later via `cast` or `clean_numbers`.
- **Crosstab / monthly columns** (`Jan`, `Feb`, `Mar`, ...): Use the `unpivot` transform right after `clean_columns` to produce a tall, normalized fact table (`month_label`, `amount`).
- **Subtotal / Grand Total rows**: Filter them out explicitly (`filter` with `operator: not_in` or `not_regex`, e.g. `Suma`, `Razem`, `Total`) and verify the sum against the original total row during testing.
- **Combining multiple files or sheets**:
  - Multiple files: use a glob in `path` (e.g. `data/01_raw/sales/*.xlsx`) with `add_source_column: _source_file`.
  - All sheets in a workbook: set `sheet_name: "*"` (and optionally `sheet_regex` / `exclude_sheets`) with `add_sheet_column: _source_sheet`.
- **Temp lock files**: Always ignore `~$*.xlsx` (built into `local_file` glob expansion).

## 4. Polish Locale & Encoding Traps

- **CSV delimiter & encoding**: Polish Excel "CSV (rozdzielany przecinkami)" actually uses `;` and often `cp1250` (Windows-1250) or `utf-8-sig`. Always specify `separator` and `encoding` explicitly in the pipeline YAML.
- **Numbers formatted as text**: Use `clean_numbers` to strip spaces, non-breaking spaces (`\xa0`), and currency strings (`PLN`, `zł`, `EUR`), convert decimal comma `,` to `.`, and drop thousands separators (`.` or space).
- **Mixed dates**: Use `parse_dates` with ordered `formats` (e.g. `["%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y"]`) and `excel_serial: true` when a column mixes Excel serial numbers (e.g. `46023`) with date strings.

## 5. Legacy `.xls` Files

`openpyxl` and `xlsxwriter` support `.xlsx`/`.xlsm` only. For legacy `.xls` or very large (>50 MB) `.xlsx`/`.xlsb` files, install the optional `fastexcel` extra (`pip install -e ".[fastexcel]"`) or convert once in the ingestion step.

## 6. Remapping External IDs & Handling Unmatched Rows

When external Excel files use partner/legacy IDs or lack canonical keys:
1. **Normalize keys first** (`normalize_text` / `replace_text`): strip prefixes (`^FV/\d{4}/`), zero-pad numeric codes (`pad_left: {width: 5, char: "0"}`), normalize whitespace/accents.
2. **Cascade `lookup` steps** (from `mappings/*.xlsx`, another dataset, or PostgreSQL via `from_database`):
   - Pass 1: exact external ID (`normalize_keys: true`, `on_duplicate: error`, `match_column: _id_match`).
   - Pass 2: fallback on composite business columns like `(customer_name, city)` with `only_if_null: true` and `strip_accents: true`.
3. **Multi-criteria conditional rules (`replace_when`)**: use `all` (AND), `any` (OR), `not`, and operators (`eq`, `ieq`, `icontains`, `istarts_with`, `regex`, `gte`, `between`, `in`) with `only_if_null: true` for exceptions/VIP/pool IDs.
4. **Quarantine unmapped rows (`quarantine`)**: export remaining null-ID rows (with `deduplicate: true` for `occurrence_count`) to `data/02_staging/*_unmapped.xlsx` so missing IDs can be added to `mappings/*.xlsx` and re-run cleanly. Set `fail_if_any: true` for strict gates.
5. **Generate stable keys (`surrogate_key`)** when external rows lack a unique key.
6. **Verify changes** using `pbi diff <before> <after> --key <key_col>`.

## 7. Exporting Clean Excel for Business & Power BI

When an output needs `format: xlsx`:
- Enable `as_table: true` with an explicit `table_name` (so Power BI loads `[Kind="Table"]`).
- Keep one clean dataset per sheet, no merged cells, no total rows baked into the table, and `autofit: true`.
- When exporting `csv` for users who double-click in Excel, use `encoding: utf-8-sig` (and `separator: ";"` if Polish Excel is the primary viewer).
