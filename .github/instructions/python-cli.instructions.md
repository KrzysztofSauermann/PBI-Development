---
name: 'Python CLI, Extensions & Tests'
description: 'Engineering standards for Python modules under app/ (Polars, Typer, Rich, Pydantic, pytest, Ruff).'
applyTo: 'app/**/*.py'
---

# Python (`app/`) Coding Standards

- **Where to put new code:**
  - Report-specific Python transforms → `app/reports/<name>/pipelines/transforms.py` (`op: python`).
  - Reusable transforms/connectors/validators/CLI subcommands → drop-in modules in `app/extensions/` (auto-loaded by `pbi`).
  - Core CLI changes → `app/src/pbi_cli/` only for general-purpose capabilities.
- **Data engine:** Use vectorized **Polars** expressions (`pl.col(...)`, `LazyFrame` where appropriate). Avoid Python row loops on DataFrames.
- **Rich console safety:** Always escape dynamic strings (file paths, column names, `[extra]` brackets) with `rich.markup.escape(...)` and pass `soft_wrap=True` when printing file paths or diagnostic lists so paths never break across lines.
- **Informative diagnostics:** Emit explicit, actionable output for both users and AI agents (exact ID remappings `old -> new`, unmatched keys sample, expected drop folder path on missing input, and full output paths). Preserve clean `--json` output on commands that support it.
- **Windows compatibility:** Use `pathlib.Path`, explicit `encoding="utf-8"` / `"utf-8-sig"`, atomic temp-file writes, and never assume POSIX-only symlinks or `sh` tools.
- **Security:** Parameterized SQL only (`:param`), never `eval()`/`exec()`, never log secrets/tokens/DPAPI payloads.
- **Quality gate:** Add/update `pytest` tests in `app/tests/` for every behavioral change and run `pbi flow run local-ci` (`pbi validate --all` + `ruff check .` + `pytest -q`) before finishing.
