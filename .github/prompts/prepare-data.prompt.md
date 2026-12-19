---
name: prepare-data
description: 'Inspect raw Excel/CSV files, build or run a repeatable pbi transform/join/SQLite workflow, and report ID changes & quarantine.'
argument-hint: '<path-to-raw-file-or-folder> [recipe/report name]'
agent: 'agent'
---

Prepare external raw Excel/CSV files into clean, repeatable Power BI inputs using `pbi` CLI.

1. Inspect input file(s) with `pbi inspect <path>` (check sheets, Excel Tables, `;` separators, Polish decimals, encoding, and leading-zero codes like NIP/SKU/ID).
2. Keep raw files untouched in `data/01_raw/`. Never hand-edit outputs in `data/03_curated/`.
3. Choose the right `pbi` mechanism:
   - Single-file remapping/cleaning → YAML recipe in `app/recipes/<name>.yaml` (`pbi transform <file> --recipe <name> --json`).
   - Multi-source merge (e.g. Excel + CSV) → `pbi join` or YAML `op: join` / `op: lookup` with `on_duplicate: error` and `unmapped_output` quarantine in `data/02_staging/`.
   - Multi-table SQL preparation without DB server → local SQLite `pbi db import` / `pbi db query` / `pbi db export --all --format both`.
4. Run the pipeline/recipe and report clearly to the user:
   - Exact ID remappings (`X -> Y`),
   - Unmatched keys (and path to quarantine `.xlsx` if any),
   - Exact full paths of generated Power BI files in `data/03_curated/`.
5. Remind the user to close open `.xlsx` files in Excel on Windows before re-running.
6. Run `pbi validate --all` (and `pbi flow run local-ci` if code/YAML changed).
