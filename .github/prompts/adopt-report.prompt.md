---
name: adopt-report
description: 'Adopt an existing working Power BI report (.pbip or .pbix) into this monorepo, commit a clean baseline, and safely plan new changes.'
argument-hint: '<report-name> <path-to-existing.pbip-or-.pbix>'
agent: 'agent'
---

Adopt an existing, working Power BI report into `app/reports/<report-name>/` so we can safely introduce new changes without breaking existing visuals, measures, or `lineageTag` GUIDs.

1. Run `pbi --actor github-copilot init <report-name> --from "<source-path>"` (accepts a `.pbip` file, a folder containing `.pbip`, or a `.pbix` file).
2. Inspect the adoption result:
   - **If `.pbix` was imported:** explain the exact 1-time step in Power BI Desktop on Windows (*Preview features: TMDL + PBIR* → *File → Save As → `.pbip`* into `app/reports/<report-name>/pbip/`). Do NOT attempt to edit the binary `.pbix` directly.
   - **If `.pbip` is legacy (`model.bim` / legacy `report.json`):** instruct the user to save once from Power BI Desktop with TMDL + PBIR enabled.
   - **If `.pbip` is TMDL + PBIR ready:** run `pbi pbip inspect <report-name>` and `pbi pbip validate <report-name>`.
3. **CRITICAL BASELINE STEP:** Before making ANY requested report changes, create a clean local Git baseline commit of the untouched imported report (`git add app/reports/<report-name> && git commit -m "chore: adopt <report-name> baseline"` — never `git push`). This guarantees `pbi pbip diff <report-name>` and `.github/hooks/pbip-guard.json` detect every regression against the original working version.
4. Study the existing report's **current measure naming convention** and **current UI/UX visual style** before planning changes:
   - Strictly match the existing measure naming standard in this report.
   - Never create duplicate measures if an existing one already performs the same calculation; minimize total measure count.
   - Preserve all existing `lineageTag` values on untouched/edited tables, columns, and measures.
   - Ask the user about visual UI/UX preferences if adding new pages or making major layout changes.
5. After applying changes, run `pbi pbip diff <report-name> --strict` and `pbi flow run local-ci`. After completing a major change, ask whether to save lessons learned into a skill under `.agents/skills/`.
