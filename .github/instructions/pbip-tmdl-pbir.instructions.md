---
name: 'Power BI Project (PBIP / TMDL / PBIR)'
description: 'Rules for editing Power BI semantic models (TMDL) and report definitions (PBIR) under app/reports/*/pbip/.'
applyTo: 'app/reports/**/pbip/**'
---

# PBIP / TMDL / PBIR Editing Rules

## Critical Report Authoring Rules (UI/UX, Measures, Lessons Learned)

- **UI & UX first — always ask about visual style:** Corporate UI/UX quality is critical. Before designing pages/visuals for a new report or doing a major visual overhaul, ask the user about the desired visual style (brand colors/theme, layout, audience, typography, label language) or offer to mirror an existing report in `app/reports/`.
- **Never duplicate measures & minimize measure count:** Before adding ANY measure to `*.tmdl`, inspect all existing measures (`pbi pbip inspect <report>` and `definition/tables/*.tmdl`). If an existing measure already computes the same logic, reuse it — do NOT create a duplicate. Actively limit the total number of measures (compose over base measures, use `VAR`, Field Parameters, or Calculation Groups).
- **Measure naming consistency:**
  - **Existing report:** Strictly match the naming style already used in that report (prefixes/suffixes, language, casing, `displayFolder`, `formatString`).
  - **New report:** Inspect existing reports in `app/reports/` and **ask the user** which naming style to adopt, citing concrete styles found in the repo (e.g. *"Czy przyjąć styl pisania miarek z raportu `<nazwa>`?"*) so the user can confirm or specify their own.
- **Lessons learned → skill capture (major changes only):** After completing a report or a **major** model/report change, ask the user if they want to save the session's lessons learned into a project skill in `.agents/skills/`. Never ask after small, routine edits.

## Technical TMDL & PBIR Rules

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
