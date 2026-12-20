---
name: power-bi-development
description: >-
  Repo-specific Power BI `.pbip` (TMDL + PBIR) workflow, Power Query M
  partitions, `pDataRoot`, swapping sources/filters, and `.pbix` delivery. Use
  for local `.pbip`/M edits (use specialized PBI skills for DAX tuning/audits).
---

# Power BI Development

## 0. Critical Report Authoring Rules (MUST FOLLOW)

1. **Visual Style, UI & UX — Reuse Provided Assets First:**
   - UI and UX are **very important** in the company.
   - **Check first** if the report already provides a **theme JSON** and/or **background image** (in `*.Report/StaticResources/`, `docs/`, or `app/templates/`) or is an **existing report** with established styling — if so, reuse them directly **without asking UI questions**.
   - **Only when no theme/style is provided** (new report without visual assets, or explicit redesign), ask the user about visual style (colors/brand theme, audience, layout density, KPI & filter placement, label language) or offer reusing an existing report's style from `app/reports/`.
2. **Zero Duplicate Measures & Minimize Measure Count:**
   - Always inspect all existing measures first (`pbi pbip inspect <report>` and `*.tmdl`) before writing any DAX.
   - **Never write a new measure if an existing measure already performs the same calculation.**
   - Actively **limit the total number of measures** in the semantic model — reuse base measures, `VAR`, Field Parameters, or Calculation Groups instead of multiplying near-duplicate measures.
3. **Measure Naming Conventions:**
   - **Existing report:** Strictly match the naming standard already used in that report (language, prefixes/suffixes, casing, `displayFolder`, `formatString`).
   - **New report:** Inspect other reports under `app/reports/` and **ask the user which naming style (and visual style) to adopt**, proposing concrete styles observed in existing reports (e.g. *"Czy przyjąć styl pisania miarek z raportu `<nazwa>`?"*) so the user can confirm or propose another convention.
4. **Capture Lessons Learned as a Skill (Major Changes Only):**
   - After finishing work on a report or completing a **major change**, ask the user whether to save the lessons learned from the session into a new or existing skill under `.agents/skills/` for future reports.
   - **Do NOT ask after every small operation or minor tweak** — only after completing a report or a major milestone.

## 1. Semantic Model (Star Schema)

- **Separate facts and dimensions**: Prefix tables `fact_` (events/transactions, numeric measures, foreign keys) and `dim_` (attributes, slicers, descriptive labels). Avoid direct fact-to-fact relationships.
- **Explicit grain**: Document what one row of every `fact_` table represents in `reports/<name>/README.md`.
- **Relationships**:
  - Prefer **one-to-many (`1:*`)** with **single-direction** cross-filtering (`dim` -> `fact`).
  - Avoid bi-directional relationships by default; enable per-measure via `CROSSFILTER` only when mathematically required.
  - Hide foreign key columns (`*_id`, `*_key`) on `fact_` tables from Report View.
- **Date table**: Always disable *Auto Date/Time* in Power BI Desktop. Connect to the shared `dim_calendar`, mark it as the official Date Table (`date` column, contiguous, no blanks), and use `USERELATIONSHIP` for inactive role-playing dates (e.g. `ship_date`, `due_date`).

## 2. DAX Standards

- **Explicit measures only**: Never rely on implicit numeric aggregations dragged into visuals. Place measures in a dedicated `_Measures` display table organized into **Display Folders** (e.g. `Sales`, `Sales\YoY`, `Budget`).
- **Safe division & blanks**: Always use `DIVIDE(numerator, denominator, BLANK())` instead of `/`. Use `COALESCE` only when displaying `0` is semantically intended (avoid returning `0` on empty future dates inside matrix visuals unless desired).
- **Readability & caching**: Use `VAR ... RETURN` to store intermediate results and avoid repeated sub-expressions. Note that `VAR` is evaluated in the *outer* filter context where it is defined, not inside a later `CALCULATE`.
- **Filter hygiene**:
  - Filter **columns**, not entire tables (`CALCULATE([Sales], dim_product[category] = "A")`, not `FILTER(dim_product, ...)`).
  - Use `KEEPFILTERS` when adding a filter that should intersect existing slicer selections instead of overwriting them.
  - Use `REMOVEFILTERS` instead of `ALL` when clearing filters inside `CALCULATE`.
- **Formatting**: Format every measure explicitly (`#,##0.00`, `0.0%`, `#,##0`) and follow `snake_case` or clear business labels consistently per model.

## 3. Power Query (M) & Curated Inputs

- **Parameterize paths & environments**: Create Power Query parameters `pDataRoot` (local folder, SharePoint URL, or ADLS URL) and `pEnvironment` (`dev`/`prod`). Never hardcode `C:\Users\...\Desktop\...`.
- **Consume `data/03_curated/` (defaults: `xlsx` and `csv`)**:
  - For Excel outputs (default for `dim_*` and small/medium `fact_*`), always bind to named `Table` objects (`[Item="tbl_...", Kind="Table"]`), not sheet coordinates (`Sheet1`).
  - For CSV outputs (`;`, `utf-8-sig`, default for larger `fact_*`), pass `Encoding = 65001`, `PromoteAllScalars = false` (preserves leading zeros like SKU/NIP), and `Table.TransformColumnTypes(..., "en-US")` because Polars writes `.` as the decimal point.
  - `Parquet.Document(File.Contents(...))` remains available optionally for very large tables (>200k rows).
  - When connecting directly to SharePoint in Power BI Service (without `local_sync`), use `SharePoint.Contents` (not `SharePoint.Files`) so Power Query navigates directly to the target folder instead of listing the entire site.
- **Query folding (PostgreSQL)**: When reading PostgreSQL views directly (`PostgreSQL.Database(pPgServer, pPgDatabase)`), keep folding-compatible steps (filter, select, rename, group, join) *before* any non-folding step (custom M function, `Table.Buffer`, index column).
- **Push brittle prep to `pbi` CLI**: Unmerging Excel cells, normalizing messy Polish numbers, and stitching heterogeneous exports belong in `pbi` pipelines rather than fragile M steps.

## 4. Agent-Driven `.pbip` (TMDL + PBIR) Workflow & Final Publish

This monorepo uses **Power BI Project (`.pbip` — TMDL + PBIR)** for active development so agents can safely build and modify semantic models and reports, while Power BI Desktop handles final refresh & publishing:
1. **Scaffold a new report**: `pbi init <name>` creates `app/reports/<name>/pbip/` (TMDL + PBIR), `pbix/` (for exported `.pbix`), `pipelines/`, and `data/01_raw/<name>/`.
   - If the team saves one blank corporate baseline `.pbip` from their exact Power BI Desktop version into `app/templates/pbip-base/`, `pbi init` clones it automatically.
2. **Prepare data & wire tables into TMDL**:
   - Run `pbi run <name>` to produce `data/03_curated/<name>/*.xlsx|*.csv`.
   - Run `pbi pbip add-table <name> data/03_curated/<name>/<table>.xlsx` to generate a valid `definition/tables/<table>.tmdl` (columns, data types, `pDataRoot` M partition, `ref table` in `model.tmdl`).
   - Adjust `pDataRoot` for any workstation via `pbi pbip set-param <name> pDataRoot "<path>"`.
3. **Edit TMDL & PBIR safely**:
   - **TMDL requires TAB (`\t`) indentation** — never use leading spaces. Keep existing `lineageTag` GUIDs stable so visuals stay bound.
   - Edit DAX measures in `definition/tables/_Measures.tmdl`, relationships in `definition/relationships.tmdl`, and PBIR pages/visuals/filters in `<name>.Report/definition/pages/`.
   - Inspect structure anytime via `pbi pbip inspect <name>` and always validate via `pbi pbip validate <name>` (also run automatically by `pbi validate --all` and `pbi flow run local-ci`).
4. **Final publish / `.pbix` export (Power BI Desktop on Windows)**:
   - Open `app/reports/<name>/pbip/<name>.pbip` → click **Refresh** → click **Publish** (to Power BI Service) or **File → Save As → `.pbix`** into `app/reports/<name>/pbix/`.
   - Keep `**/.pbi/localSettings.json` and `**/.pbi/cache.abf` gitignored (already configured).

## 5. Swapping Data Sources & Filters Without Rebuilding Reports

When business requirements frequently swap input files, companies, date windows, or inclusion/exclusion filters:
1. **Parameterize data sources & scope in Power Query**:
   - Define Power Query Parameters: `pDataRoot` (folder path), `pEnvironment` (`dev`/`prod`), `pStartDate` (date), `pCompany` (text).
   - Swap source environments cleanly via *Transform data → Data source settings → Change Source* or by changing `pDataRoot` / `pStartDate` once — never hardcode local user paths in 15 separate queries.
2. **Table-driven filters (zero `.pbix` edits!)**:
   - Store active filter lists (e.g. allowed cost centers, excluded test accounts, selected SKUs) in `mappings/filters.xlsx`.
   - **Preferred (in `pbi` CLI before Power BI loads):** use `op: join` with `how: semi` (keep only rows listed in `filters.xlsx`) or `how: anti` (exclude rows listed in `filters.xlsx`), OR pass `--param min_date=2026-01-01` to `pbi run`/`pbi transform`. Re-running `pbi` updates the curated Excel/CSV inputs and Power BI refreshes cleanly with zero manual edits to `.pbix`.
   - **Alternative (inside Power Query):** load `cfg_filters` as a staging query (uncheck *Enable load*) and filter fact tables via `Table.SelectRows(..., each List.Contains(AllowedIds, [id]))` (see [m-and-dax-patterns.md](./references/m-and-dax-patterns.md)).
3. **Interactive / report-level filter switching**:
   - Use **Field Parameters** (swap displayed metrics/dimensions dynamically without duplicating visuals) and **Disconnected Slicer / Parameter tables** + `SWITCH(SELECTEDVALUE(...), ...)` for scenario/currency/filter-mode toggles.
   - In Power BI Service, pass dynamic report filters via URL query strings (`?filter=dim_client/region eq 'PL' and dim_calendar/year eq 2026`).
4. **`.pbix` vs `.pbip` boundary for automated filter edits**:
   - Do **not** try to patch visual/page/report-level filters inside a binary `.pbix` by editing its internal ZIP archive — that risks corrupting the file or breaking Power BI Desktop's checksums.
   - Use table-driven filters + Power Query parameters for `.pbix`. Only migrate a report to `.pbip` (PBIR JSON + TMDL) if you specifically need CLI/Git automation to edit visual-level filter JSON directly.

## 6. Performance Checklist (VertiPaq)

- Remove unused columns and high-cardinality text columns (GUIDs, URLs, timestamps with milliseconds) before loading.
- Split `DateTime` columns into separate `Date` and `Time` columns whenever time-of-day is needed.
- Use `Currency` (Fixed Decimal) for monetary columns rather than floating point where precision and compression matter.
- Check refresh impact before turning on `Include in report refresh` for static lookup tables.

## 7. Reference Snippets

Read [m-and-dax-patterns.md](./references/m-and-dax-patterns.md) when you need ready-to-paste parameterized Power Query M loaders or standard DAX measure templates (YoY, MoM, YTD, Budget Variance).
