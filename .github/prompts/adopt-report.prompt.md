---
name: adopt-report
description: 'Adopt an existing working Power BI report (.pbip or .pbix) into this monorepo, commit a clean baseline, and safely plan new changes.'
argument-hint: '<report-name> <path-to-existing.pbip-or-.pbix>'
agent: 'agent'
---

Adopt an existing, working Power BI report into `app/reports/<report-name>/` so we can safely introduce new changes without breaking existing visuals, measures, or `lineageTag` GUIDs.

1. Run `pbi --actor github-copilot init <report-name> --from "<source-path>"` (pass `--prd <file>` or `--requirements "..."` if the user provided change requirements).
2. Inspect the adoption result (`PRD.md` and `CHANGELOG.md` are auto-seeded with existing tables/measures/pages):
   - **If `.pbix` was imported:** explain the 1-time Power BI Desktop export (*TMDL + PBIR* → *Save As → `.pbip`* into `pbip/`). Do NOT edit binary `.pbix`.
   - **If `.pbip` is TMDL + PBIR ready:** run `pbi pbip inspect <report-name> --json` and `pbi pbip validate <report-name>`.
3. **CRITICAL BASELINE STEP:** Commit the untouched adopted report locally (`git add app/reports/<report-name> && git commit -m "chore: adopt <report-name> baseline"`) BEFORE any edits so `pbi pbip diff` catches every regression.
4. **Keep `PRD.md` lightweight & living:** Note the requested changes as you go (don't block demanding a formal PRD upfront — update `PRD.md` if scope changes mid-work). Reuse the existing report's theme JSON, background image, and UI/UX layout directly (do NOT ask UI questions unless no theme/style exists or a redesign was requested); match existing measure naming, preserve all `lineageTag`s, avoid duplicate measures.
5. After changes, run `pbi pbip diff <report-name> --strict` + `pbi flow run local-ci`, check off completed items in `PRD.md`, and prepend a concise entry to `CHANGELOG.md`. After a major change, ask whether to save lessons learned as a skill.
