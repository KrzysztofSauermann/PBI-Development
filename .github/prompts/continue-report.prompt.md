---
name: continue-report
description: 'Resume work on an existing report from its PRD.md and CHANGELOG.md, clarify only missing requirements, apply changes, and update history.'
argument-hint: '<report-name> [optional new change request]'
agent: 'agent'
---

Continue working on `app/reports/<report-name>/` cleanly across sessions without losing decisions or re-asking answered questions.

1. **Load session memory first:** Read `app/reports/<report-name>/PRD.md`, top entries of `app/reports/<report-name>/CHANGELOG.md`, and any new brief files in `app/reports/<report-name>/docs/`.
2. **Inspect current state compactly:** Run `pbi --actor github-copilot pbip inspect <report-name> --json` and `pbi --actor github-copilot pbip diff <report-name>`.
3. **Collect ONLY missing requirements:**
   - If the user provided new requirements in the prompt or `docs/`, merge them into `PRD.md`.
   - If critical details are still missing (e.g., unclear KPI definition, visual UI/UX expectations for new pages, unconfirmed measure naming, missing source columns), ask concise, targeted questions and record the user's answers into `PRD.md` (marking resolved questions `[x]`).
   - Do NOT re-ask visual style or measure naming conventions already documented in `PRD.md`.
4. **Execute strictly to the goal:** Implement only the requested changes (no unrequested extras). Respect existing `lineageTag`s, avoid duplicate measures, and keep measure count minimal.
5. **Verify & record session handoff:**
   - Run `pbi --actor github-copilot pbip diff <report-name> --strict` and `pbi --actor github-copilot flow run local-ci`.
   - Update `PRD.md` (check off completed `[x]` KPIs/pages) and prepend a concise dated entry (3–5 bullets: Zmiany, Decyzje, Następny krok) at the top of `CHANGELOG.md`.
   - Commit locally if appropriate (never `git push` unless asked). Only after a **major** change, ask if lessons learned should be saved as a skill.
