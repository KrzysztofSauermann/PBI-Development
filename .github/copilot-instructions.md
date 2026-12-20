# GitHub Copilot Delta — `pbi-development`

Follow all rules in `AGENTS.md` (single source of truth; loaded via `chat.useAgentsMdFile`).

## Copilot / VS Code Specifics

- **Slash prompts (`.github/prompts/`):** `/new-report`, `/adopt-report`, `/continue-report`, `/prepare-data`, `/review-pbip`, `/local-checkpoint`.
- **Zero-token `.pbip` guard (`.github/hooks/pbip-guard.json`):** `PostToolUse` & `Stop` validate `app/reports/*/pbip/` silently (`0` tokens when clean) and log to `logs/actions/actions.jsonl`; fix immediately if a hook emits an alert.
- **Action telemetry:** Pass `--actor github-copilot` (or `PBI_ACTOR=github-copilot`) on `pbi` CLI calls.
- **No unrequested extras:** Stick strictly to the user's request; answer concisely in Polish without filler.
