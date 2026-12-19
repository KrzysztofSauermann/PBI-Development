---
name: 'Power BI Project (PBIP / TMDL / PBIR)'
description: 'Rules for editing Power BI semantic models (TMDL) and report definitions (PBIR) under app/reports/*/pbip/.'
applyTo: 'app/reports/**/pbip/**'
---

# PBIP / TMDL / PBIR Editing Rules

- **TMDL indentation MUST use TAB characters (`\t`), NEVER spaces.** Space indentation breaks Power BI Desktop loading and fails `pbi pbip validate`.
- **Keep `lineageTag` GUIDs stable** on existing tables, columns, measures, and relationships — never regenerate them unnecessarily, or existing report visuals will lose bindings.
- **Star schema discipline:**
  - Separate fact tables (`fact_*`) and dimension tables (`dim_*`).
  - Use explicit DAX measures (`VAR`, `DIVIDE`, `COUNTROWS`, `SELECTEDVALUE`); avoid implicit column aggregations and unnecessary calculated columns in large facts.
  - Hide technical surrogate/foreign key columns (`isHidden`) from Report View.
  - Prefer single-direction `1:*` relationships from dimension to fact; justify any bidirectional filter.
  - Maintain a dedicated marked Date table (`dim_calendar`).
- **Parameters & portable paths:** Bind local curated data paths through the `pDataRoot` expression/parameter (`pbi pbip set-param <report> <path>`) instead of hardcoding user-specific `C:\Users\...` paths across every partition.
- **PBIR JSON hygiene:** Keep valid JSON in `definition/pages/**/visual.json`, `page.json`, and `report.json`, preserving `$schema` URIs and consistent visual names/coordinates.
- **Always validate after edits:** Run `pbi pbip validate <report>` (or `pbi validate --all`) and verify exit code `0` before reporting completion.
- **Final delivery:** Agents edit `.pbip` here; the user opens the `.pbip` in Power BI Desktop on Windows → **Refresh** → **Publish** (or *Save As → `.pbix`* into `app/reports/<name>/pbix/`).
