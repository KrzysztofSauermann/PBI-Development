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
   - **Measure bloat & duplication check:** flag duplicate or near-duplicate measures doing the same job, opportunities to reduce total measure count (reusing base measures, Field Parameters, Calculation Groups), and any measures that violate the report's established naming convention,
   - DAX quality (`VAR` reuse, `DIVIDE` instead of `/`, `COUNTROWS` instead of `COUNT`, explicit measures, proper formatting & descriptions),
   - TMDL hygiene (strict TAB indentation, stable `lineageTag` values, portable `pDataRoot` parameter).
3. Review report pages (`*.Report/definition/pages/**`) applying `power-bi-report-design-consultation` — treat **UI & UX polish** as high priority (visual hierarchy, brand consistency, chart selection, slicer clutter, whitespace, contrast/accessibility). Before proposing a major visual redesign, confirm the desired visual style with the user.
4. Present prioritized findings (**High / Medium / Low**), and ask before applying structural renames that could affect existing visuals.
5. After any applied edits, re-run `pbi pbip validate <report-name>` and `pbi flow run local-ci` and confirm fresh passing output. If this review completed a major overhaul of the report, ask the user whether to capture key lessons learned into a project skill in `.agents/skills/`.
