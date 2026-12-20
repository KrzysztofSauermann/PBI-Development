---
name: continue-report
description: 'Resume work on an existing report from its PRD.md and CHANGELOG.md, clarify only missing requirements, apply changes, and update history.'
argument-hint: '<report-name> [optional new change request]'
agent: 'agent'
---

Continue working on `app/reports/<report-name>/` cleanly across sessions without losing decisions or re-asking answered questions.

1. **Load existing context (optional):** If `PRD.md`, `CHANGELOG.md`, or files in `docs/` exist under `app/reports/<report-name>/`, read them first (don't re-ask already answered items). Never block work if `PRD.md` is missing or partial.
2. **Inspect current state compactly:** Run `pbi --actor github-copilot pbip inspect <report-name> --json` and `pbi --actor github-copilot pbip diff <report-name>`.
3. **Adapt to changing requirements on the fly:**
   - Work directly from the user's prompt (requirements change mid-development — update/create `PRD.md` asynchronously as decisions emerge rather than demanding a complete spec upfront).
   - Ask concise clarifying questions ONLY when genuinely blocked (e.g. ambiguous KPI formula or missing source data). If the report already has a theme JSON, background image, or existing visual style, reuse it without asking UI questions.
4. **Execute strictly to the goal:** Implement only the requested changes (no unrequested extras). Respect existing `lineageTag`s, avoid duplicate measures, and keep measure count minimal.
5. **Verify & record session handoff:**
   - Run `pbi --actor github-copilot pbip diff <report-name> --strict` and `pbi --actor github-copilot flow run local-ci`.
   - Update `PRD.md` (check off completed `[x]` KPIs/pages) and prepend a concise dated entry (3–5 bullets: Zmiany, Decyzje, Następny krok) at the top of `CHANGELOG.md`.
   - Commit locally if appropriate (never `git push` unless asked). Only after a **major** change, ask if lessons learned should be saved as a skill.
