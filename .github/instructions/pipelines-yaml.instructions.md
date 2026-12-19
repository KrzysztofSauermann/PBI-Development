---
name: 'pbi YAML Pipelines, Recipes & Flows'
description: 'Conventions and pitfalls for editing YAML pipelines, recipes, and local CI/CD flows.'
applyTo: 'app/{recipes,reports,shared,flows}/**/*.{yaml,yml}'
---

# YAML Pipelines, Recipes & Flows Rules

- **Schema compliance:** Conform to `app/schemas/pipeline.schema.json` (run `pbi schema` after adding custom transforms/connectors in `app/extensions/`).
- **Never duplicate YAML keys:**
  - `filter` transform uses `op: filter` and `operator: eq|ne|gt|gte|lt|lte|in|not_in|is_null|not_null|contains` — **never** write a second `op:` key inside the same mapping (rejected by `_UniqueKeySafeLoader`).
- **Safe `lookup` & `join` defaults:**
  - Keep `on_duplicate: error` on reference lookup maps so duplicate keys never silently multiply fact rows.
  - Quote `"null"` only for literal strings; for `on_missing`, valid options are `keep`, `null`, `default`, `error`.
  - Route unmatched business keys to `unmapped_output: data/02_staging/<name>_unmapped.xlsx` (quarantine) so humans/agents see exact missing keys.
  - Read leading-zero identifiers (NIP, SKU, ZIP, employee IDs) as strings (`as_strings: true` / explicit string schema).
- **Outputs & Polish locale:**
  - Output curated Power BI tables strictly under `data/03_curated/<report>/` (never inside `app/`).
  - Default formats: `xlsx` (named Excel Table) for dimensions/small-medium facts; `csv` (`separator: ";"`, `encoding: utf-8-sig`) for larger facts.
- **Credentials & paths:** Reference secrets/paths via `${ENV_VAR}` (e.g. `${SHAREPOINT_SYNC_DIR}`, `connection_env: DB_POSTGRES_URL`) — never hardcode secrets or personal absolute paths.
- **Always verify:** Run `pbi validate --all` and `pbi run <pipeline> --dry-run` after editing YAML definitions.
