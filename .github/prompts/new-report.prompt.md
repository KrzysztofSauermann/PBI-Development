---
name: new-report
description: 'Initialize a new Power BI report in this monorepo (pbi init + data pipeline + .pbip model scaffold).'
argument-hint: '<report-name> [brief description of data sources & KPIs]'
agent: 'agent'
---

Create and scaffold a new Power BI report in this monorepo using the `pbi` CLI and our `app/` vs `data/` architecture.

1. **Inspect existing reports for style references FIRST:** Check `app/reports/` to see what existing reports already exist (their measure naming conventions in `pbip/*/definition/tables/*.tmdl` and visual styles/themes in `pbip/*.Report/`).
2. **Ask the user before designing visuals or writing measures (UI/UX & naming are critical):**
   - Ask about the **visual style & UI/UX** (brand colors/theme, audience, layout density, KPI & filter placement, label language).
   - Ask about the **measure naming convention**, proposing concrete styles observed in existing reports under `app/reports/` (e.g., *"Czy przyjąć styl pisania miarek i styl wizualny z raportu `<nazwa>`?"*), so the user can confirm or specify a different convention.
3. Run `pbi init <report-name>` (default `--type report --source local_file --pbip`) unless the user explicitly asked for SharePoint/database sources.
4. Check if the user already dropped raw source files into `data/01_raw/<report-name>/`.
   - If files exist, run `pbi inspect <file>` on each one to inspect columns, types, delimiters, sheet names, and leading-zero IDs.
   - If files are missing, clearly tell the user the exact folder path `data/01_raw/<report-name>/` where they should drop their source files.
5. Propose a clean **star schema** (`fact_*` / `dim_*`) following `powerbi-modeling` and `power-bi-model-design-review`. Keep the **number of DAX measures minimal**, avoid duplicates, and strictly follow the confirmed naming convention.
6. Configure `app/reports/<report-name>/pipelines/main.yaml` (curated outputs in `data/03_curated/<report-name>/`), run `pbi run <report-name> --dry-run` (or full run if inputs exist), and register curated tables into `app/reports/<report-name>/pbip/` with `pbi pbip add-table`.
7. Run `pbi flow run local-ci` and verify everything passes (`validate`, `ruff`, `pytest`) before reporting completion.
8. Offer to create a clean local Git checkpoint commit (never `git push`), and **once the report work is complete**, ask the user whether they want to save the lessons learned from this session into a project skill in `.agents/skills/` for future reports.
