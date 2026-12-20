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
3. Run `pbi --actor github-copilot init <report-name>` (pass `--prd <file>` or `--requirements "..."` if the user gave a brief/file).
4. **Living `PRD.md` (optional, non-blocking):** Record whatever requirements exist so far into `app/reports/<report-name>/PRD.md` and ask concisely only what is needed to start. Never demand a full upfront PRD — update `PRD.md` as requirements evolve during development.
5. Check if raw files exist in `data/01_raw/<report-name>/` (`pbi inspect <file> --json`), or tell the user the exact drop folder path.
6. Build minimal star schema + pipeline (`pipelines/main.yaml`), register tables via `pbi pbip add-table`, run `pbi flow run local-ci`, update `PRD.md` (`[x]`) and prepend a concise session entry to `CHANGELOG.md`.
7. Offer a local Git checkpoint commit (never `git push`), and once the report is complete ask whether to save lessons learned into `.agents/skills/`.
