---
name: review-pbip
description: 'Audit a .pbip Power BI project (TMDL star schema, DAX measures, PBIR report layout, and validation checks).'
argument-hint: '<report-name>'
agent: 'agent'
---

Perform a thorough Power BI design, DAX, and PBIP quality review for `app/reports/<report-name>/pbip/`.

1. Run `pbi pbip inspect <report-name>` and `pbi pbip validate <report-name>` first to gather exact current tables, columns, measures, relationships, pages, and any syntax/TAB/JSON issues.
2. Review the semantic model (`*.SemanticModel/definition/**/*.tmdl`) applying the installed `power-bi-model-design-review`, `powerbi-modeling`, and `power-bi-dax-optimization` skills:
   - Star schema compliance (`fact_*` vs `dim_*`, grain consistency, dedicated marked date table),
   - Relationships (`1:*`, single direction, hidden FK columns, integer/surrogate keys),
   - DAX quality (`VAR` reuse, `DIVIDE` instead of `/`, `COUNTROWS` instead of `COUNT`, explicit measures, proper formatting & descriptions),
   - TMDL hygiene (strict TAB indentation, stable `lineageTag` values, portable `pDataRoot` parameter).
3. Review report pages (`*.Report/definition/pages/**`) applying `power-bi-report-design-consultation` (KPI hierarchy, chart selection, slicer clutter, contrast/accessibility).
4. Present prioritized findings (**High / Medium / Low**), and ask before applying structural renames that could affect existing visuals.
5. After any applied edits, re-run `pbi pbip validate <report-name>` and `pbi flow run local-ci` and confirm fresh passing output.
