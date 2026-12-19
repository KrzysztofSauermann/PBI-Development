---
name: python-data-engineering
description: >-
  Reproducible Python ETL and data manipulation for Power BI using Polars,
  DuckDB, SQLAlchemy/SQLite, and pytest. Covers strict typing, lazy scanning,
  atomic writes, data quality validation, parameterized SQL, multi-source joins,
  and idempotent pipelines. Use whenever the user asks about Python ETL, Polars,
  Pandas, DuckDB, czyszczenie danych, walidacja danych, SQL z Pythona, Parquet,
  schema drift, or writing custom pipeline transforms.
---

# Python Data Engineering for BI

## 1. Engine Conventions

- **Polars is the default DataFrame engine** inside `pbi_cli` because of strict nullable types, native Parquet, fast execution, and clean expression syntax.
- For custom hooks in `reports/<name>/pipelines/transforms.py`, accept `(df: pl.DataFrame, ctx: RunContext) -> pl.DataFrame` (plus optional explicit kwargs declared in YAML).
- If a library or teammate specifically needs Pandas inside a custom hook, convert locally at the boundary (`pdf = df.to_pandas()` -> `return pl.from_pandas(pdf)`).
- For ad-hoc SQL joins across large Parquet/CSV files or analytical prototyping, use the optional `duckdb` extra.

## 2. Type Safety & Determinism

- Never depend on implicit sample-based inference for IDs, postal codes, phone numbers, or tax numbers (NIP) — ingest as `pl.String` and cast numeric/date columns explicitly.
- Handle nulls intentionally (`fill_null`, `drop_nulls`, `strict=False` with a follow-up `no_nulls` quality check to surface unparseable rows clearly).
- Normalize timezone semantics: store technical audit timestamps (`_loaded_at_utc`) in UTC ISO-8601; store business report dates as naive `pl.Date` (Power BI `Date` type has no timezone and shifting midnight UTC to local time shifts dates by a day!).
- Make every pipeline **idempotent**: running `pbi run <pipeline>` twice on the same raw input must yield the exact same curated dataset (excluding optional `_loaded_at_utc` metadata).

## 3. Multi-Source Joins & Ordering

- Inside a multi-dataset pipeline YAML, put reference/dimension datasets first and list them in `depends_on` on the dependent fact dataset.
- Access previously built DataFrames in a `python` transform via `ctx.datasets["dim_product"]`.
- Always check **row-count fan-out** after a join: a left join against a dimension with duplicate keys silently multiplies fact measures! Guard dimensions with a `unique` validator and verify fact counts before/after.

## 4. Database Extraction & Local File-Based SQLite Warehouse

- Keep non-trivial SQL in dedicated `.sql` files under `reports/<name>/pipelines/sql/` and reference them via `query_file`.
- Pass filter values via `params` (bound SQL parameters) — never format untrusted strings into SQL with f-strings.
- Store connection strings exclusively in `.env` and reference them via `connection_env` or `${DB_..._URL}`.
- Push coarse filtering (date windows, active status, required columns) into SQL `WHERE`/`SELECT` rather than pulling entire 100-column tables into Python.
- **No local DB server required (SQLite):** Use `format: sqlite` (`table`, `if_exists: replace|append|fail`, `indexes: [...]`) to stage multiple Excel/CSV/Postgres extracts into a single portable file `data/02_staging/warehouse.sqlite`, run SQL joins/views against it via `type: database` (`sqlite:///...`), and export clean `xlsx`/`csv` outputs for Power BI (zero admin rights or ODBC drivers needed; direct ODBC to SQLite from Power BI Desktop is optional if IT permits installing the SQLite3 ODBC Driver).

## 5. Atomic Writes & Data Quality Gates

- Run **all** `checks` *before* writing curated outputs. Any `severity: error` check must abort writing so the previous good file remains intact for Power BI.
- Built-in writers write to a `.tmp` sibling file and atomically swap via `os.replace`, preventing Power BI from reading a partially written file.
- Every dataset run appends summary metrics (row count, column names/dtypes, duration, check results, output paths) to `_manifest.json`.

## 6. Performance Tips

- For very large CSV/Parquet files (>500 MB), use `pl.scan_parquet` / `pl.scan_csv` (lazy streaming) inside a custom connector or hook to filter and project early.
- Prefer Parquet with `snappy` compression for Power BI compatibility and fast loads; keep `zstd` for archival storage.

## 7. Testing

- Put unit tests for reusable logic/extensions in `tests/`.
- Test edge cases explicitly: empty rows, Polish diacritics (`ąęćłńóśźż`), `\xa0` spaces, duplicate keys, missing required columns, and bad date strings.
- Run `pytest` and `ruff check .` before finishing any Python change.
