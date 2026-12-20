---
name: new-report
description: 'Initialize a new Power BI report in this monorepo (pbi init + data pipeline + .pbip model scaffold).'
argument-hint: '<report-name> [brief description of data sources & KPIs]'
agent: 'agent'
---

Create and scaffold a new Power BI report in this monorepo using the `pbi` CLI and our `app/` vs `data/` architecture.

1. **Check supplied UI assets & existing reports FIRST:** Check whether the user supplied a Power BI **theme JSON** and/or **background image** (in `pbip/*.Report/StaticResources/`, `docs/`, or `app/templates/`) and inspect existing reports under `app/reports/` for measure naming references.
2. **Ask only what is missing before designing visuals or writing measures:**
   - **UI/UX:** If a theme JSON and/or background image is already provided, **use it directly without asking UI questions**. Otherwise ask about visual style (theme, audience, density, KPI/filter placement, label language) or offer reusing an existing report's style.
   - **Measure naming:** Propose concrete styles observed in existing reports under `app/reports/` (e.g., *"Czy przyjąć styl pisania miarek z raportu `<nazwa>`?"*), so the user can confirm or specify another convention.
3. Run `pbi --actor github-copilot init <report-name>` (pass `--prd <file>` or `--requirements "..."` if the user gave a brief/file).
4. **Living `PRD.md` (optional, non-blocking):** Record whatever requirements exist so far into `app/reports/<report-name>/PRD.md` and ask concisely only what is needed to start. Never demand a full upfront PRD — update `PRD.md` as requirements evolve during development.
5. Check if raw files exist in `data/01_raw/<report-name>/` (`pbi inspect <file> --json`), or tell the user the exact drop folder path.
6. Build minimal star schema + pipeline (`pipelines/main.yaml`), register tables via `pbi pbip add-table`, run `pbi flow run local-ci`, update `PRD.md` (`[x]`) and prepend a concise session entry to `CHANGELOG.md`.
7. Offer a local Git checkpoint commit (never `git push`), and once the report is complete ask whether to save lessons learned into `.agents/skills/`.
