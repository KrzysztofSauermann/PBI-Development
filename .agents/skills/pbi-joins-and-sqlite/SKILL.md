---
name: pbi-joins-and-sqlite
description: >-
  Complete operational runbook for agents using `pbi join`, declarative YAML
  `join`/`lookup`/`replace_when`/`quarantine`, and the local file-based SQLite
  warehouse (`pbi db import|query|export|tables|drop`). Use whenever the user
  asks to join two files (Excel + CSV, Excel + SQLite, CSV + PostgreSQL), do
  left/right/inner/full/semi/anti/cross joins, pick/rename columns from two
  sources, remap IDs, import files into SQLite, run SQL over local files, or
  export SQLite tables to Excel/CSV (or a single multi-sheet workbook) for
  Power BI without installing a local database server.
---

# Joining Multi-Source Files & Local SQLite Warehouse (`pbi join`, `pbi db`)

## 1. Choose the Right Tool First

| Task | Preferred `pbi` Mechanism |
| :--- | :--- |
| Quick ad-hoc join of 2 files (e.g. Excel + CSV) picking columns | `pbi join <left> <right> --how ... --left-cols ... --right-cols ... -o out.xlsx` |
| Repeatable cleaning + join of 2 sources (skip rows, clean Polish numbers, join, validate) | Recipe in `app/recipes/*.yaml` using `op: join` + `pbi transform` |
| Cascading ID remapping with fallback rules & unmapped export | `op: lookup` (`only_if_null: true`) + `op: replace_when` + `op: quarantine` |
| Staging 3+ Excel/CSV/Postgres tables locally, writing SQL `JOIN`/`VIEW`s, or incremental `append` without a DB server | Local SQLite via `pbi db import` → `pbi db query` → `pbi db export` (to `xlsx`/`csv` or `--single-workbook` for Power BI) |

## 2. Using `pbi join` (CLI)

Always inspect both input files first (`pbi inspect <left>` and `pbi inspect <right>`) so you know exact sheet names, skip rows, CSV delimiter, and key column names.

### Core Syntax

```bash
pbi join <LEFT_FILE> <RIGHT_FILE> \
  --how left|right|inner|full|outer|semi|anti|cross \
  --on key1,key2                       # OR --left-on colA --right-on colB
  --left-cols "col1,col2:alias2"       # optional column selection + rename (`src:alias`)
  --right-cols "col3:alias3,col4"      # optional column selection + rename
  --clean-columns                      # optional: normalize both headers to snake_case first
  --normalize-keys                     # ON by default (trims & lowercases join keys)
  --strip-accents                      # optional: ignore Polish diacritics (Łódź == Lodz)
  --as-strings                         # IMPORTANT when keys have leading zeros (SKU/NIP)
  --output data/03_curated/merged.xlsx # supports .xlsx, .csv, .parquet, .json, .sqlite
```

### Join Types Cheat Sheet

- **`left`** (default): keep all rows from `LEFT`, attach matching columns from `RIGHT` (nulls where unmatched). Best for enriching transactions with lookup attributes.
- **`right`**: keep all rows from `RIGHT`, attach matching `LEFT` rows; shared join keys are automatically coalesced from `RIGHT` when missing on `LEFT`.
- **`inner`**: keep only rows present in both sources.
- **`full`** (alias **`outer`**): keep all rows from both sources; shared join keys are coalesced.
- **`semi`**: filter `LEFT` to rows that have a match in `RIGHT` (no columns added from `RIGHT`).
- **`anti`**: filter `LEFT` to rows that have **NO** match in `RIGHT` (ideal for finding orphan/unmapped keys!).
- **`cross`**: Cartesian product (omit `--on` / `--left-on`).

### Critical Join Guardrails

1. **Preserve leading zeros**: Pass `--as-strings` (CLI) or `as_strings: true` (YAML) whenever join keys look like `00101`, postal codes, or NIPs.
2. **Prevent accidental row multiplication (fan-out)**:
   - In YAML `op: join`, set `validate: "m:1"` (for dim lookup) or `"1:1"` so duplicate keys on the right fail loudly instead of silently doubling sales numbers!
   - Always check the printed `left_rows × right_rows -> result_rows` line after running.
3. **Preview before writing**: Omit `--output` on `pbi join` to inspect row counts and the first 8 rows directly in the terminal.
4. **Different CSV separators / Excel sheets**: Use `--left-sep`, `--right-sep`, `--left-sheet`, `--right-sheet`, `--left-table`, `--right-table`, `--left-skip-rows`, `--right-skip-rows`.

## 3. Local File-Based SQLite Warehouse (`pbi db`)

Default DB path comes from `PBI_SQLITE_PATH` in `.env` (`data/02_staging/warehouse.sqlite`), so `--db` can be omitted unless targeting a separate `.sqlite` file. Zero local DB server or ODBC drivers are required.

### Standard 4-Step Workflow for Power BI

1. **Import raw Excel/CSV/Parquet files into SQLite tables:**
   ```bash
   # Single file or glob into one table (with SQLite indexes for fast joins)
   pbi db import "data/samples/sales-demo/sales_*.csv" --table raw_sales --sep ";" --as-strings --index sku,nr_zamowienia

   # Import every sheet of a multi-tab Excel workbook as separate SQLite tables
   pbi db import workbook.xlsx --all-sheets-to-tables --as-strings

   # Incremental append (e.g. monthly drop)
   pbi db import sales_2026_04.csv --table raw_sales --if-exists append
   ```
2. **Inspect tables, views, row counts, and indexes:**
   ```bash
   pbi db tables
   pbi inspect data/02_staging/warehouse.sqlite --table raw_sales
   pbi profile data/02_staging/warehouse.sqlite   # generates offline HTML QA report
   ```
3. **Join / transform with SQL (preview, create reusable VIEW, or materialize TABLE):**
   ```bash
   pbi db query --sql-file app/reports/my-report/pipelines/sql/fact_sales.sql --create-view v_fact_sales
   pbi db query --sql "SELECT * FROM v_fact_sales WHERE qty > :min_qty" --param min_qty=1 --into-table fact_sales
   ```
4. **Export clean tables/queries to Excel & CSV for Power BI (no ODBC driver needed!):**
   ```bash
   # Export one table to both XLSX (named Excel Table) and CSV (';', UTF-8 BOM)
   pbi db export --table fact_sales --format both --output data/03_curated/my-report

   # Export ALL tables/views into separate files in a folder
   pbi db export --all --format both --output data/03_curated/my-report

   # Export ALL (or selected comma-separated) tables into ONE multi-sheet Excel workbook
   # (each sheet has a clean named Excel Table ready for Power BI `Excel.Workbook`)
   pbi db export --table "dim_product,fact_sales" --single-workbook data/03_curated/my-report/pbi_model.xlsx

   # Export a custom SQL query directly to Excel/CSV
   pbi db export --query-file sql/export_summary.sql --output data/03_curated/summary.xlsx
   ```

## 4. Combining Everything (Verification Steps)

After executing joins or SQLite exports:
- Verify output row counts and columns with `pbi inspect <output>` or `pbi db tables`.
- When updating mapping rules or recipes, compare before/after with `pbi diff <old> <new> --key <key_col>`.
- Validate every modified YAML with `pbi validate --all`.

## 5. Full Examples & YAML Templates

Read [join-and-sqlite-cheatsheet.md](./references/join-and-sqlite-cheatsheet.md) for copy-pasteable YAML recipes (`op: join`, `op: lookup`, `op: replace_when`, `op: quarantine`, `format: sqlite`) and multi-step CLI workflows.
