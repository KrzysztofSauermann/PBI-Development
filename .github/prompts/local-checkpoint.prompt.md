---
name: local-checkpoint
description: 'Run local CI gate (validate + ruff + pytest), verify git status for secrets/data leaks, and create a clean local Git checkpoint commit.'
argument-hint: '[optional commit message hint]'
agent: 'agent'
---

Verify the workspace and create a safe local Git checkpoint commit (NO `git push`).

1. Run `pbi flow run local-ci` (executes `pbi validate --all`, `ruff check .`, and `pytest -q`). Stop and fix any failure before committing.
2. Run `git status` and `git diff --stat`. Verify that NO forbidden files are staged or modified:
   - No `.env`, `*.dpapi`, `*token_cache*`, `*.pem`, `*.key`,
   - No raw/staging/curated files under `data/01_raw/`, `data/02_staging/`, `data/03_curated/` (other than `.gitkeep`),
   - No `logs/` files or temporary `~$*.xlsx` locks.
3. Stage the intended changes and create a clear Conventional Commit (`feat:`, `fix:`, `refactor:`, `docs:`, `chore:`) locally via `git commit -m "..."`.
4. Confirm the new commit hash with `git log -1 --oneline` and remind the user that nothing was pushed to a remote.
