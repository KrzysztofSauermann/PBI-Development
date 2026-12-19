---
name: new-report
description: 'Initialize a new Power BI report in this monorepo (pbi init + data pipeline + .pbip model scaffold).'
argument-hint: '<report-name> [brief description of data sources & KPIs]'
agent: 'agent'
---

Create and scaffold a new Power BI report in this monorepo using the `pbi` CLI and our `app/` vs `data/` architecture.

1. Run `pbi init <report-name>` (default `--type report --source local_file --pbip`) unless the user explicitly asked for SharePoint/database sources.
2. Check if the user already dropped raw source files into `data/01_raw/<report-name>/`.
   - If files exist, run `pbi inspect <file>` on each one to inspect columns, types, delimiters, sheet names, and leading-zero IDs.
   - If files are missing, clearly tell the user the exact folder path `data/01_raw/<report-name>/` where they should drop their source files.
3. Propose a clean **star schema** (`fact_*` / `dim_*`) following `powerbi-modeling` and `power-bi-model-design-review`.
4. Configure `app/reports/<report-name>/pipelines/main.yaml` (curated outputs in `data/03_curated/<report-name>/`), run `pbi run <report-name> --dry-run` (or full run if inputs exist), and register curated tables into `app/reports/<report-name>/pbip/` with `pbi pbip add-table`.
5. Run `pbi flow run local-ci` and verify everything passes (`validate`, `ruff`, `pytest`) before reporting completion.
6. Offer to create a clean local Git checkpoint commit (never `git push`).
