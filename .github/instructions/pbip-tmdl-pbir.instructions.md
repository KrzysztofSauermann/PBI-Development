---
name: 'Power BI Project (PBIP / TMDL / PBIR)'
description: 'Technical rules for editing TMDL semantic models and PBIR report files under app/reports/*/pbip/.'
applyTo: 'app/reports/**/pbip/**'
---

# PBIP / TMDL / PBIR Technical Rules

Enforce all **Critical Report Authoring Rules** and **Focus & Conciseness** rules from `AGENTS.md` (reuse provided theme JSON / background image / existing report UI without asking; ask UI/UX only when none is supplied; inspect existing measures first via `pbi pbip inspect <r> --json`; no duplicates; match/confirm naming; lessons-learned prompt only after major changes).

- **TAB indentation ONLY in `.tmdl`** — spaces break Power BI Desktop and fail `pbi pbip validate`.
- **Keep `lineageTag` GUIDs stable** on existing tables, columns, measures, and relationships so report visuals keep bindings.
- **Star schema:** Separate `fact_*` / `dim_*`, explicit DAX measures (`VAR`, `DIVIDE`, `COUNTROWS`, `SELECTEDVALUE`), hide surrogate/FK columns (`isHidden`), prefer single-direction `1:*` relationships, mark `dim_calendar` as Date table.
- **Portable paths:** Bind curated data via `pDataRoot` (`pbi pbip set-param`) instead of hardcoding `C:\Users\...`.
- **PBIR JSON:** Preserve valid JSON, `$schema` URIs, and visual bindings in `definition/pages/**`.
- **Verify after edits:** Run `pbi pbip validate <report>` and `pbi pbip diff <report>` before finishing. Final Refresh/Publish happens in Power BI Desktop (Windows).
