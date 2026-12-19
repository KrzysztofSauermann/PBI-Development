---
name: git-and-workspace-ops
description: >-
  Operational guide for navigating this BI workspace infrastructure (locked-down
  Windows workstation, VS Code, local SQLite, PostgreSQL, SharePoint/Teams via
  OneDrive sync or DPAPI auth, local CI/CD `pbi flow`) and managing Git both
  locally and with cloud remotes (GitHub, Azure DevOps, GitLab), including safe
  handling of binary `.pbix`/`.xlsx` files, pre-commit hooks, branches, and tags.
  Use whenever the user asks about Git, commit, branch, push, pull, merge,
  conflict, remote repo, GitHub, Azure DevOps, infrastructure layout, local
  CI/CD (`pbi flow`), pre-commit hooks, or workspace setup.
---

# Infrastructure Navigation, Local CI/CD & Git Operations

## 1. Workspace Infrastructure Map

Understand the exact runtime boundaries of this environment before proposing commands:
- **Workstation**: Corporate Windows (strict admin limits — **never** assume ODBC drivers, Docker, or admin `.msi` installers can be installed). Python `.venv`, VS Code + extensions, `npm`/`npx`, PowerShell, and Git are available.
- **Data storage**:
  - `data/01_raw/` — immutable source drops (gitignored).
  - `data/02_staging/warehouse.sqlite` — single-file local SQLite warehouse (`pbi db`, zero server/ODBC install; inspected in VS Code via SQLite Viewer / SQLTools).
  - `data/03_curated/` — Power BI-ready `xlsx` (named Excel Tables) and `csv` (`;`, UTF-8 BOM) outputs + `_manifest.json` (gitignored).
- **Cloud touchpoints**:
  - **PostgreSQL** — remote DB via `DB_POSTGRES_URL` (`psycopg[binary]`, no ODBC driver needed).
  - **SharePoint & Microsoft Teams files** — either OneDrive `local_sync` (`SHAREPOINT_SYNC_DIR`, zero IT setup) OR delegated browser login (`pbi auth login`, token encrypted in Windows **DPAPI** outside the repo at `%LOCALAPPDATA%\pbi-development\msal_token_cache.dpapi`).
  - **Git remote** — optional cloud origin (GitHub / Azure DevOps / GitLab) using Windows Git Credential Manager (supports corporate Microsoft Entra SSO/MFA).
- **Versioned project layout (strict `app/` vs `data/` separation)**:
  - `app/` (application layer): `app/src/pbi_cli/`, `app/extensions/`, `app/recipes/`, `app/reports/<name>/{pbix,pipelines}`, `app/shared/`, `app/flows/`, `app/automations/`, `app/scripts/`, `app/schemas/`, `app/tests/`.
  - `data/` (data layer): `data/01_raw/`, `data/02_staging/`, `data/03_curated/` (gitignored) + `data/mappings/`, `data/samples/` (versioned).
  - Root tooling: `.vscode/` (`extensions.json`, `settings.json`, `tasks.json`, `launch.json`), `.githooks/`, `.agents/`, `docs/`.

## 2. Local CI/CD (`pbi flow` & `pbi flow watch`)

Because cloud CI/CD is unavailable, automate repeatable multi-step jobs locally via `app/flows/*.yaml`:
- List flows: `pbi flow list`
- Run local CI quality gate (validate + ruff + pytest): `pbi flow run local-ci`
- Run full daily BI automation: `pbi flow run daily-bi` (or Windows wrapper `.\app\scripts\run-flow.ps1 -Flow daily-bi` for Task Scheduler)
- Preview plan without executing: `pbi flow run <name> --dry-run`
- Resume after fixing a failure: `pbi flow run <name> --from-step <step_id>` or `--only <id1,id2>`
- Watch a local/OneDrive folder for new Excels: `pbi flow watch <folder> --recipe <name> --pattern "*.xlsx"`
- Inspect execution logs under `logs/flows/<run_id>_<flow>.json` (gitignored).

## 3. Git Workflow (Local Checkpoint Commits & Cloud Remote)

### Frequent Local Checkpoint Commits (Mandatory Agent Rule)
- **Commit locally early and often** so working versions are never lost!
- Create a focused local checkpoint commit after **every verified working milestone** (e.g. after adding a new recipe, adding a CLI command, refactoring a module, or updating a mapping table) — do not accumulate large uncommitted changes across multiple unrelated tasks.
- Before starting a risky refactor or multi-file change, check `git status` and commit any already-working state first so you can always revert cleanly (`git checkout` / `git revert`).
- **Local commits only by default:** create local commits freely once verified, but **never `git push`** to a cloud remote unless the user explicitly asks.
- Never rewrite pushed history (`--amend`, `rebase`, `--force` on shared branches).

### First-Time Local Hook Setup
Enable the repository's local pre-commit CI hook once per clone:
```bash
git config core.hooksPath .githooks
```
The hook blocks staging `.env`, `*.dpapi`, `*token_cache*`, or `data/` files and runs `pbi validate --all` + `ruff check .` automatically before every commit.

### Pre-Commit Checklist (Mandatory)
1. Run `pbi flow run local-ci` (or at minimum `pbi validate --all` and `pytest` if Python changed).
2. Run `git status` and `git diff --cached --stat`.
3. Verify **zero** secrets or real company data are staged (`.env`, `*.dpapi`, `data/01_raw|02_staging|03_curated`, `logs/`). Only synthetic data in `data/samples/` and intentional lookup tables in `data/mappings/` belong in Git.
4. Write clear imperative commit messages (`feat(sales): add client ID lookup recipe`, `fix(pbix): update YoY margin measure`).

### Binary `.pbix` and `.xlsx` Discipline
- `.gitattributes` marks `*.pbix`, `*.pbit`, `*.xlsx`, `*.sqlite` as `binary`. Git will not corrupt them with text merges, **but they cannot be auto-merged**.
- **Single-editor rule**: coordinate so only one developer modifies a given `.pbix` or `data/mappings/*.xlsx` at a time. Always run `git pull` before opening a `.pbix`.
- If a binary conflict ever happens, never manually edit conflict markers — explicitly pick one version:
  - Keep yours: `git checkout --ours app/reports/<name>/pbix/<file>.pbix && git add ...`
  - Keep remote: `git checkout --theirs app/reports/<name>/pbix/<file>.pbix && git add ...`
  and re-apply missing report edits cleanly in Power BI Desktop.
- Watch `.pbix` file size: if a `.pbix` grows large (>20–50 MB) because of embedded data, consider clearing/filtering dev parameters before committing or enabling Git LFS on the cloud remote.

### Cloud Remote Operations (GitHub / Azure DevOps / GitLab)
- Configure Windows Git Credential Manager for corporate SSO/MFA:
  ```bash
  git config --global credential.helper manager
  ```
- Connect a cloud remote:
  ```bash
  git remote add origin <https-repo-url>
  git push -u origin main
  ```
- Use short-lived feature branches for larger changes (`git checkout -b feat/new-report`), run `pbi flow run local-ci`, push, and open a PR. Never force-push `main`.
- Tag monthly/quarterly report deliveries so you can always reproduce exact inputs & `.pbix` state:
  ```bash
  git tag -a report-2026-03 -m "March 2026 closing snapshot"
  git push origin report-2026-03
  ```
