"""Database connector supporting SQLite natively and SQLAlchemy engines optionally."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import polars as pl

from pbi_cli.context import ConfigError, MissingDependencyError, RunContext
from pbi_cli.io_utils import resolve_path
from pbi_cli.registry import register_connector


def _resolve_sqlite_path(url: str, project_root: Path) -> str:
    raw = url[len("sqlite:///") :]
    if raw == ":memory:":
        return ":memory:"
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = (project_root / candidate).resolve()
    if not candidate.is_file():
        raise FileNotFoundError(f"SQLite database file not found: {candidate}")
    return str(candidate)


def _cursor_to_dataframe(columns: list[str], rows: list[tuple[Any, ...]]) -> pl.DataFrame:
    if not rows:
        return pl.DataFrame(schema={c: pl.String for c in columns})
    series: list[pl.Series] = []
    for idx, col in enumerate(columns):
        values = [row[idx] for row in rows]
        try:
            series.append(pl.Series(col, values))
        except TypeError:
            series.append(pl.Series(col, [None if v is None else str(v) for v in values]))
    return pl.DataFrame(series)


def inspect_sqlite_metadata(path: Path) -> list[dict[str, Any]]:
    """Return user tables/views and row counts inside a SQLite file."""
    with sqlite3.connect(path) as conn:
        entries = conn.execute(
            "SELECT name, type FROM sqlite_master "
            "WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' "
            "ORDER BY type, name"
        ).fetchall()
        results: list[dict[str, Any]] = []
        for name, kind in entries:
            quoted = '"' + str(name).replace('"', '""') + '"'
            count = conn.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0]
            results.append({"name": str(name), "type": str(kind), "rows": int(count)})
        return results


def read_sqlite_table(path: Path, table: str) -> pl.DataFrame:
    """Read an entire table or view from a local SQLite file."""
    if not table or "\x00" in table:
        raise ConfigError(f"Invalid SQLite table name: {table!r}")
    with sqlite3.connect(path) as conn:
        exists = (
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name=?",
                (table,),
            ).fetchone()
            is not None
        )
        if not exists:
            available = [e["name"] for e in inspect_sqlite_metadata(path)]
            raise ConfigError(
                f"SQLite table '{table}' not found in {path}. Available: {available}"
            )
        quoted = '"' + table.replace('"', '""') + '"'
        cur = conn.execute(f"SELECT * FROM {quoted}")
        columns = [desc[0] for desc in (cur.description or [])]
        rows = cur.fetchall()
    return _cursor_to_dataframe(columns, rows)


@register_connector("database")
def database_connector(
    ctx: RunContext,
    connection: str | None = None,
    connection_env: str | None = None,
    query: str | None = None,
    query_file: str | None = None,
    params: dict[str, Any] | None = None,
) -> pl.DataFrame:
    """Execute a SQL query against SQLite (built-in) or any SQLAlchemy database."""
    url = connection
    if not url and connection_env:
        url = ctx.env.get(connection_env)
        if not url:
            raise ConfigError(
                f"Database connection_env '{connection_env}' is not set. "
                "Define it in `.env` or your shell environment."
            )
    if not url:
        raise ConfigError("Database connector requires 'connection' or 'connection_env'.")

    if query_file:
        sql_path = resolve_path(query_file, ctx.pipeline_dir)
        if not sql_path.is_file():
            raise FileNotFoundError(f"SQL query_file not found: {sql_path}")
        sql = sql_path.read_text(encoding="utf-8")
    elif query:
        sql = query
    else:
        raise ConfigError("Database connector requires 'query' or 'query_file'.")

    bind_params = dict(params or {})

    if url.startswith("sqlite:///"):
        db_path = _resolve_sqlite_path(url, ctx.project_root)
        with sqlite3.connect(db_path) as conn:
            cur = conn.execute(sql, bind_params)
            columns = [desc[0] for desc in (cur.description or [])]
            rows = cur.fetchall()
        return _cursor_to_dataframe(columns, rows)

    try:
        import sqlalchemy
    except ImportError as exc:
        raise MissingDependencyError(
            "SQLAlchemy / DB driver is required for non-SQLite databases. "
            'For PostgreSQL install with: pip install -e ".[postgres]" '
            '(or ".[db]" / ".[mssql]").'
        ) from exc

    engine = sqlalchemy.create_engine(url)
    try:
        with engine.connect() as conn:
            result = conn.execute(sqlalchemy.text(sql), bind_params)
            columns = list(result.keys())
            rows = [tuple(r) for r in result.fetchall()]
        return _cursor_to_dataframe(columns, rows)
    finally:
        engine.dispose()
