"""Business-logic service layer powering the local `pbi ui` web server."""

from __future__ import annotations

import json
import platform
import re
import shutil
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import polars as pl

from pbi_cli import __version__
from pbi_cli.commands.auth_cmd import acquire_delegated_token, resolve_token_store
from pbi_cli.commands.init_report import (
    _NAME_RE,
    _PIPELINE_TEMPLATES,
    _README_TEMPLATE,
    _RECIPE_TEMPLATE,
    _TRANSFORMS_TEMPLATE,
)
from pbi_cli.commands.profile_cmd import _HTML_CSS, _render_dataset_section
from pbi_cli.config import (
    discover_pipeline_paths,
    discover_recipe_paths,
    load_pipeline,
    load_settings,
    resolve_app_subdir,
    resolve_pipeline_path,
    resolve_recipe_path,
)
from pbi_cli.connectors.database import (
    _cursor_to_dataframe,
    inspect_sqlite_metadata,
    read_sqlite_table,
)
from pbi_cli.connectors.local_file import inspect_excel_metadata, read_single_file
from pbi_cli.context import ConfigError, PbiCliError, RunContext
from pbi_cli.flows import discover_flow_paths, resolve_flow_path, run_flow
from pbi_cli.io_utils import atomic_write_path, resolve_path
from pbi_cli.pbip import (
    add_table_from_file,
    inspect_pbip,
    resolve_pbip_dir,
    scaffold_pbip,
    set_pbip_parameter,
    validate_pbip,
)
from pbi_cli.pbip_adopt import adopt_existing_report
from pbi_cli.registry import discover_plugins
from pbi_cli.report_docs import attach_requirement_doc, scaffold_report_docs
from pbi_cli.runner import run_pipeline
from pbi_cli.transforms.builtin import _slugify_column
from pbi_cli.transforms.builtin import clean_columns as clean_columns_fn
from pbi_cli.transforms.joining import (
    compute_join_unmatched,
    format_join_diagnostic,
    join_dataframes,
)
from pbi_cli.ui.env_store import read_env_config, save_env_config
from pbi_cli.writers.builtin import (
    _quote_sql_ident,
    write_csv,
    write_json,
    write_parquet,
    write_sqlite,
    write_xlsx,
    write_xlsx_multisheet,
)

MAX_UPLOAD_BYTES = 100 * 1024 * 1024  # 100 MB safety ceiling
ALLOWED_UPLOAD_EXTENSIONS = {
    ".xlsx",
    ".xlsm",
    ".xls",
    ".csv",
    ".tsv",
    ".parquet",
    ".json",
    ".jsonl",
    ".ndjson",
    ".txt",
}
_SAFE_SUBDIR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._\-ąćęłńóśźżĄĆĘŁŃÓŚŹŻ ]+")
_READONLY_SQL_RE = re.compile(r"^\s*(SELECT|WITH|PRAGMA|EXPLAIN)\b", re.IGNORECASE)


def _iso_mtime(path: Path) -> str:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).isoformat(timespec="seconds")
    except OSError:
        return ""


def _rel_str(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path)


def _ensure_within(candidate: Path, allowed_root: Path) -> Path:
    resolved = candidate.resolve()
    root_resolved = allowed_root.resolve()
    try:
        resolved.relative_to(root_resolved)
    except ValueError as exc:
        raise ConfigError(
            f"Odmowa dostępu: ścieżka wykracza poza dozwolony katalog ({root_resolved.name})."
        ) from exc
    return resolved


def _sanitize_filename(raw_name: str) -> str:
    base = Path(raw_name).name.strip()
    if not base or base in {".", ".."}:
        raise ConfigError("Nieprawidłowa nazwa pliku.")
    cleaned = _SAFE_FILENAME_RE.sub("_", base).strip(". ")
    if not cleaned:
        raise ConfigError("Nieprawidłowa nazwa pliku po oczyszczeniu.")
    ext = Path(cleaned).suffix.lower()
    if ext not in ALLOWED_UPLOAD_EXTENSIONS:
        raise ConfigError(
            f"Nieobsługiwane rozszerzenie pliku '{ext}'. "
            f"Dozwolone: {', '.join(sorted(ALLOWED_UPLOAD_EXTENSIONS))}."
        )
    return cleaned


def _df_preview(df: pl.DataFrame, limit: int = 12) -> dict[str, Any]:
    sample = df.head(limit)
    rows: list[dict[str, Any]] = []
    for row in sample.iter_rows(named=True):
        rows.append({k: ("" if v is None else str(v)) for k, v in row.items()})
    columns = [
        {
            "name": col,
            "dtype": str(df[col].dtype),
            "nulls": int(df[col].null_count()),
            "unique": int(df[col].n_unique()),
        }
        for col in df.columns
    ]
    return {
        "rows_total": int(df.height),
        "cols_total": int(df.width),
        "columns": columns,
        "sample_rows": rows,
    }


def _resolve_workspace_data_file(project_root: Path, rel_or_path: str) -> Path:
    if not rel_or_path or not rel_or_path.strip():
        raise ConfigError("Nie podano ścieżki do pliku.")
    candidate = (project_root / rel_or_path).resolve()
    data_root = (project_root / "data").resolve()
    resolved = _ensure_within(candidate, data_root)
    if not resolved.is_file():
        raise ConfigError(f"Nie znaleziono pliku: {rel_or_path}")
    return resolved


class PbiUiService:
    """Facade wrapping `pbi_cli` operations for the local web UI."""

    def __init__(self, project_root: Path) -> None:
        self.project_root = project_root.resolve()
        discover_plugins(self.project_root)

    # ------------------------------------------------------------------
    # Overview & Diagnostics
    # ------------------------------------------------------------------
    def get_overview(self) -> dict[str, Any]:
        settings, env = load_settings(self.project_root)
        reports_root = resolve_app_subdir(self.project_root, "reports")

        reports: list[dict[str, Any]] = []
        if reports_root.is_dir():
            for entry in sorted(p for p in reports_root.iterdir() if p.is_dir()):
                slug = entry.name
                pipeline_yaml = entry / "pipelines" / "main.yaml"
                raw_dir = self.project_root / "data" / "01_raw" / slug
                curated_dir = self.project_root / "data" / "03_curated" / slug
                pbip_dir = entry / "pbip"

                raw_files = (
                    sorted(
                        p.name
                        for p in raw_dir.iterdir()
                        if p.is_file() and not p.name.startswith(".")
                    )
                    if raw_dir.is_dir()
                    else []
                )
                curated_files = (
                    sorted(
                        p.name
                        for p in curated_dir.iterdir()
                        if p.is_file() and not p.name.startswith(".") and p.name != "_manifest.json"
                    )
                    if curated_dir.is_dir()
                    else []
                )

                pbip_info: dict[str, Any] | None = None
                if pbip_dir.is_dir() and list(pbip_dir.glob("*.pbip")):
                    errors, warnings = validate_pbip(pbip_dir)
                    meta = inspect_pbip(pbip_dir)
                    pbip_info = {
                        "path": _rel_str(pbip_dir, self.project_root),
                        "pbip_file": str(meta.get("pbip_file", "")),
                        "valid": len(errors) == 0,
                        "errors": errors,
                        "warnings": warnings,
                        "tables_count": len(meta.get("tables", [])),
                        "measures_count": sum(
                            len(t.get("measures", [])) for t in meta.get("tables", [])
                        ),
                        "pages_count": len(meta.get("pages", [])),
                        "parameters": meta.get("parameters", {}),
                    }

                desc = ""
                if pipeline_yaml.is_file():
                    try:
                        spec, _ = load_pipeline(pipeline_yaml, env=env, resolve_env=False)
                        desc = spec.description
                    except PbiCliError:
                        desc = ""

                reports.append(
                    {
                        "name": slug,
                        "description": desc,
                        "has_pipeline": pipeline_yaml.is_file(),
                        "pipeline_path": _rel_str(pipeline_yaml, self.project_root)
                        if pipeline_yaml.is_file()
                        else "",
                        "raw_dir": f"data/01_raw/{slug}",
                        "raw_files": raw_files,
                        "curated_dir": f"data/03_curated/{slug}",
                        "curated_files": curated_files,
                        "pbip": pbip_info,
                    }
                )

        pipelines: list[dict[str, str]] = []
        for p in discover_pipeline_paths(self.project_root):
            try:
                spec, _ = load_pipeline(p, env=env, resolve_env=False)
                pipelines.append(
                    {
                        "name": spec.name,
                        "description": spec.description,
                        "path": _rel_str(p, self.project_root),
                        "datasets": str(len(spec.datasets)),
                    }
                )
            except PbiCliError:
                pipelines.append(
                    {
                        "name": p.stem,
                        "description": "",
                        "path": _rel_str(p, self.project_root),
                        "datasets": "?",
                    }
                )

        recipes: list[dict[str, str]] = []
        for p in discover_recipe_paths(self.project_root):
            try:
                spec, _ = load_pipeline(p, env=env, resolve_env=False)
                recipes.append(
                    {
                        "name": p.stem,
                        "title": spec.name,
                        "description": spec.description,
                        "path": _rel_str(p, self.project_root),
                    }
                )
            except PbiCliError:
                recipes.append(
                    {
                        "name": p.stem,
                        "title": p.stem,
                        "description": "",
                        "path": _rel_str(p, self.project_root),
                    }
                )

        flows = [
            {"name": p.stem, "path": _rel_str(p, self.project_root)}
            for p in discover_flow_paths(self.project_root)
        ]

        # Recent flow logs
        logs_dir = self.project_root / "logs" / "flows"
        recent_logs: list[dict[str, Any]] = []
        if logs_dir.is_dir():
            for lf in sorted(logs_dir.glob("*.json"), reverse=True)[:8]:
                try:
                    data = json.loads(lf.read_text(encoding="utf-8"))
                    recent_logs.append(
                        {
                            "file": lf.name,
                            "flow": data.get("flow", ""),
                            "status": data.get("status", ""),
                            "started_at_utc": data.get("started_at_utc", ""),
                            "steps_count": len(data.get("steps", [])),
                        }
                    )
                except (OSError, json.JSONDecodeError):
                    pass

        # HTML profile reports in data/02_staging
        staging_dir = self.project_root / "data" / "02_staging"
        profiles: list[dict[str, Any]] = []
        if staging_dir.is_dir():
            for pf in sorted(staging_dir.glob("profile_*.html"), reverse=True):
                profiles.append(
                    {
                        "name": pf.name,
                        "url": f"/files/profile/{pf.name}",
                        "size_kb": round(pf.stat().st_size / 1024, 1),
                        "modified": _iso_mtime(pf),
                    }
                )

        # SQLite summary
        db_path = resolve_path(settings.pbi_sqlite_path, self.project_root)
        sqlite_tables = inspect_sqlite_metadata(db_path) if db_path.is_file() else []

        return {
            "version": __version__,
            "project_root": str(self.project_root),
            "platform": platform.system(),
            "python": sys.version.split()[0],
            "reports": reports,
            "pipelines": pipelines,
            "recipes": recipes,
            "flows": flows,
            "sqlite": {
                "path": _rel_str(db_path, self.project_root),
                "exists": db_path.is_file(),
                "size_kb": round(db_path.stat().st_size / 1024, 1) if db_path.is_file() else 0,
                "tables_count": len(sqlite_tables),
            },
            "profiles": profiles,
            "recent_logs": recent_logs,
            "env": read_env_config(self.project_root),
            "auth": self.get_auth_status(),
        }

    # ------------------------------------------------------------------
    # Files, Uploads & Inspection
    # ------------------------------------------------------------------
    def list_workspace_files(self) -> dict[str, Any]:
        layers = {
            "raw": self.project_root / "data" / "01_raw",
            "mappings": self.project_root / "data" / "mappings",
            "staging": self.project_root / "data" / "02_staging",
            "curated": self.project_root / "data" / "03_curated",
            "samples": self.project_root / "data" / "samples",
        }
        result: dict[str, list[dict[str, Any]]] = {}
        for key, base in layers.items():
            entries: list[dict[str, Any]] = []
            if base.is_dir():
                for path in sorted(base.rglob("*")):
                    if not path.is_file() or path.name.startswith("."):
                        continue
                    rel = _rel_str(path, self.project_root)
                    entries.append(
                        {
                            "name": path.name,
                            "rel_path": rel,
                            "folder": _rel_str(path.parent, base),
                            "ext": path.suffix.lower(),
                            "size_kb": round(path.stat().st_size / 1024, 1),
                            "modified": _iso_mtime(path),
                            "downloadable": key in {"staging", "curated", "mappings"},
                        }
                    )
            result[key] = entries

        raw_subdirs: list[str] = ["inbox"]
        reports_root = resolve_app_subdir(self.project_root, "reports")
        if reports_root.is_dir():
            for d in sorted(p.name for p in reports_root.iterdir() if p.is_dir()):
                if d not in raw_subdirs:
                    raw_subdirs.append(d)
        raw_root = layers["raw"]
        if raw_root.is_dir():
            for d in sorted(p.name for p in raw_root.iterdir() if p.is_dir()):
                if d not in raw_subdirs:
                    raw_subdirs.append(d)

        return {"layers": result, "raw_subdirs": raw_subdirs}

    def save_upload(
        self,
        *,
        target: str,
        subdir: str,
        filename: str,
        payload: bytes,
    ) -> dict[str, Any]:
        if len(payload) == 0:
            raise ConfigError("Przesłany plik jest pusty.")
        if len(payload) > MAX_UPLOAD_BYTES:
            raise ConfigError(
                f"Plik przekracza limit {MAX_UPLOAD_BYTES // (1024 * 1024)} MB."
            )

        safe_name = _sanitize_filename(filename)

        if target == "raw":
            allowed_root = self.project_root / "data" / "01_raw"
            clean_sub = subdir.strip()
            if clean_sub:
                if not _SAFE_SUBDIR_RE.fullmatch(clean_sub):
                    raise ConfigError(
                        "Nieprawidłowa nazwa podfolderu docelowego "
                        "(dozwolone: litery, cyfry, - _ .)."
                    )
                dest_dir = _ensure_within(allowed_root / clean_sub, allowed_root)
            else:
                dest_dir = allowed_root
        elif target == "mappings":
            allowed_root = self.project_root / "data" / "mappings"
            dest_dir = allowed_root
        else:
            raise ConfigError(
                "Dozwolone miejsca docelowe uploadu to wyłącznie 'raw' lub 'mappings'."
            )

        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_file = _ensure_within(dest_dir / safe_name, allowed_root)
        with atomic_write_path(dest_file) as tmp:
            tmp.write_bytes(payload)

        rel = _rel_str(dest_file, self.project_root)
        inspection: dict[str, Any] | None = None
        try:
            inspection = self.inspect_file(rel)
        except PbiCliError:
            inspection = None

        return {
            "saved_path": rel,
            "full_path": str(dest_file),
            "size_kb": round(len(payload) / 1024, 1),
            "inspection": inspection,
        }

    def delete_raw_file(self, rel_path: str) -> dict[str, str]:
        raw_root = (self.project_root / "data" / "01_raw").resolve()
        target = _ensure_within((self.project_root / rel_path).resolve(), raw_root)
        if not target.is_file() or target.name.startswith("."):
            raise ConfigError(f"Nie znaleziono pliku do usunięcia w data/01_raw/: {rel_path}")
        target.unlink()
        return {"deleted": _rel_str(target, self.project_root)}

    def inspect_file(
        self,
        rel_path: str,
        *,
        sheet: str | None = None,
        table: str | None = None,
        skip_rows: int = 0,
        separator: str = ";",
        encoding: str = "utf-8-sig",
    ) -> dict[str, Any]:
        path = _resolve_workspace_data_file(self.project_root, rel_path)
        suffix = path.suffix.lower()

        if suffix in {".sqlite", ".db"}:
            meta = inspect_sqlite_metadata(path)
            preview = None
            chosen_table = table or (meta[0]["name"] if meta else None)
            if chosen_table:
                df = read_sqlite_table(path, chosen_table)
                preview = _df_preview(df)
            return {
                "path": _rel_str(path, self.project_root),
                "kind": "sqlite",
                "tables": meta,
                "active_table": chosen_table,
                "preview": preview,
            }

        excel_meta: dict[str, Any] | None = None
        opts: dict[str, Any] = {"as_strings": True}
        if suffix in {".xlsx", ".xlsm"}:
            excel_meta = inspect_excel_metadata(path)
            if table:
                opts["table_name"] = table
            elif sheet is not None and sheet != "":
                opts["sheet_name"] = int(sheet) if sheet.isdigit() else sheet
            if skip_rows:
                opts["skip_rows"] = int(skip_rows)
        elif suffix in {".csv", ".tsv"}:
            opts["separator"] = "\t" if suffix == ".tsv" and separator == ";" else separator
            opts["encoding"] = encoding
            if skip_rows:
                opts["skip_rows"] = int(skip_rows)
        else:
            opts.pop("as_strings", None)

        df = read_single_file(path, **opts)
        return {
            "path": _rel_str(path, self.project_root),
            "kind": suffix.lstrip("."),
            "excel": excel_meta,
            "preview": _df_preview(df),
        }

    # ------------------------------------------------------------------
    # Pipelines, Transforms, Joins, Flows & Profiles
    # ------------------------------------------------------------------
    def run_pipelines(
        self,
        *,
        target: str = "all",
        skip_missing: bool = True,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        if target == "all":
            paths = discover_pipeline_paths(self.project_root)
        else:
            paths = [resolve_pipeline_path(target, self.project_root)]

        results = []
        any_failed = False
        for p in paths:
            res = run_pipeline(
                p,
                self.project_root,
                dry_run=dry_run,
                skip_missing=skip_missing,
            )
            results.append(res.model_dump())
            if res.status == "failed":
                any_failed = True

        return {
            "status": "failed" if any_failed else ("dry_run" if dry_run else "ok"),
            "results": results,
        }

    def run_transform(
        self,
        *,
        input_path: str,
        recipe: str,
        output_path: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        resolved_input = _resolve_workspace_data_file(self.project_root, input_path)
        recipe_path = resolve_recipe_path(recipe, self.project_root)
        rel_in = _rel_str(resolved_input, self.project_root)

        stem = resolved_input.stem or "output"
        recipe_slug = recipe_path.stem
        default_dir = Path("data") / "03_curated" / recipe_slug

        if output_path and output_path.strip():
            out_p = Path(output_path.strip())
            if out_p.suffix:
                _ensure_within(self.project_root / out_p, self.project_root / "data")
                out_dir = str(out_p.parent) if str(out_p.parent) else str(default_dir)
                out_file = str(out_p)
                out_stem = out_p.stem
            else:
                _ensure_within(self.project_root / out_p, self.project_root / "data")
                out_dir = str(out_p)
                out_file = str(out_p / f"{stem}_clean.xlsx")
                out_stem = f"{stem}_clean"
        else:
            out_dir = str(default_dir)
            out_file = str(default_dir / f"{stem}_clean.xlsx")
            out_stem = f"{stem}_clean"

        params = {
            "input_file": rel_in,
            "input_stem": stem,
            "output_dir": out_dir,
            "output_file": out_file,
            "output_stem": out_stem,
        }
        res = run_pipeline(
            recipe_path,
            self.project_root,
            param_overrides=params,
            dry_run=dry_run,
            fail_fast=True,
        )
        return res.model_dump()

    def run_join(self, payload: dict[str, Any]) -> dict[str, Any]:
        left_path = _resolve_workspace_data_file(self.project_root, str(payload.get("left", "")))
        right_path = _resolve_workspace_data_file(self.project_root, str(payload.get("right", "")))
        how = str(payload.get("how") or "left").lower()
        as_strings = bool(payload.get("as_strings", True))
        normalize_keys = bool(payload.get("normalize_keys", True))
        strip_accents = bool(payload.get("strip_accents", False))
        clean_cols = bool(payload.get("clean_columns", False))

        def _load_side(p: Path, sep: str, sheet: str | None, table: str | None) -> pl.DataFrame:
            suf = p.suffix.lower()
            if suf in {".sqlite", ".db"}:
                tbl = table
                if not tbl:
                    meta = inspect_sqlite_metadata(p)
                    if not meta:
                        raise ConfigError(f"Plik SQLite {p.name} nie zawiera tabel.")
                    tbl = meta[0]["name"]
                return read_sqlite_table(p, tbl)
            opts: dict[str, Any] = {"as_strings": as_strings}
            if suf in {".xlsx", ".xlsm"}:
                if table:
                    opts["table_name"] = table
                elif sheet:
                    opts["sheet_name"] = int(sheet) if sheet.isdigit() else sheet
            elif suf in {".csv", ".tsv"}:
                opts["separator"] = "\t" if suf == ".tsv" and sep == ";" else sep
                opts["encoding"] = "utf-8-sig"
            else:
                opts.pop("as_strings", None)
            return read_single_file(p, **opts)

        left_df = _load_side(
            left_path,
            str(payload.get("left_sep") or ";"),
            payload.get("left_sheet"),
            payload.get("left_table"),
        )
        right_df = _load_side(
            right_path,
            str(payload.get("right_sep") or ";"),
            payload.get("right_sheet"),
            payload.get("right_table"),
        )

        settings, env = load_settings(self.project_root)
        ctx = RunContext(
            project_root=self.project_root,
            pipeline_dir=self.project_root,
            pipeline_name="ui_join",
            run_id="ui_join",
            settings=settings,
            env=env,
        )

        if clean_cols:
            left_df = clean_columns_fn(left_df, ctx)
            right_df = clean_columns_fn(right_df, ctx)

        def _csv_list(raw: Any) -> list[str] | None:
            if not raw:
                return None
            if isinstance(raw, list):
                items = [str(x).strip() for x in raw if str(x).strip()]
                return items or None
            items = [x.strip() for x in str(raw).split(",") if x.strip()]
            return items or None

        on = _csv_list(payload.get("on"))
        left_on = _csv_list(payload.get("left_on"))
        right_on = _csv_list(payload.get("right_on"))
        left_cols = _csv_list(payload.get("left_cols"))
        right_cols = _csv_list(payload.get("right_cols"))

        unmatched = compute_join_unmatched(
            left_df,
            right_df,
            how=how,
            on=on,
            left_on=left_on,
            right_on=right_on,
            normalize_keys=normalize_keys,
            strip_accents=strip_accents,
        )
        result_df = join_dataframes(
            left_df,
            right_df,
            how=how,
            on=on,
            left_on=left_on,
            right_on=right_on,
            left_columns=left_cols,
            right_columns=right_cols,
            normalize_keys=normalize_keys,
            strip_accents=strip_accents,
        )
        diagnostic = format_join_diagnostic(
            left_label=left_path.name,
            right_label=right_path.name,
            how=how,
            left_rows=left_df.height,
            right_rows=right_df.height,
            result_rows=result_df.height,
            unmatched=unmatched,
        )

        saved_output: str | None = None
        raw_out = str(payload.get("output") or "").strip()
        if raw_out:
            out_path = _ensure_within(
                (self.project_root / raw_out).resolve(), self.project_root / "data"
            )
            out_path.parent.mkdir(parents=True, exist_ok=True)
            ext = out_path.suffix.lower()
            out_tbl = str(payload.get("output_table") or out_path.stem)
            if ext == ".csv":
                write_csv(result_df, out_path, ctx, separator=";", encoding="utf-8-sig")
            elif ext == ".parquet":
                write_parquet(result_df, out_path, ctx)
            elif ext == ".json":
                write_json(result_df, out_path, ctx)
            elif ext in {".sqlite", ".db"}:
                write_sqlite(result_df, out_path, ctx, table=out_tbl, if_exists="replace")
            else:
                if ext != ".xlsx":
                    out_path = out_path.with_suffix(".xlsx")
                write_xlsx(result_df, out_path, ctx, sheet_name=out_tbl, table_name=out_tbl)
            saved_output = _rel_str(out_path, self.project_root)

        return {
            "rows_left": int(left_df.height),
            "rows_right": int(right_df.height),
            "rows_out": int(result_df.height),
            "diagnostic": diagnostic,
            "unmatched": unmatched,
            "saved_output": saved_output,
            "preview": _df_preview(result_df, limit=15),
        }

    def run_flow_by_name(self, name: str) -> dict[str, Any]:
        flow_path = resolve_flow_path(name, self.project_root)
        res = run_flow(flow_path, self.project_root)
        return res.model_dump()

    def generate_profile_report(self, rel_path: str) -> dict[str, Any]:
        target = _resolve_workspace_data_file(self.project_root, rel_path)
        sections: list[str] = []
        if target.suffix.lower() in {".sqlite", ".db"}:
            meta = inspect_sqlite_metadata(target)
            if not meta:
                raise ConfigError(f"Baza SQLite {target.name} nie ma jeszcze tabel.")
            for item in meta:
                df = read_sqlite_table(target, item["name"])
                sections.append(_render_dataset_section(item["name"], df, sample_rows=10))
        else:
            df = read_single_file(target)
            sections.append(_render_dataset_section(target.name, df, sample_rows=10))

        out_dir = self.project_root / "data" / "02_staging"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / f"profile_{target.stem}.html"
        now = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
        html_doc = (
            "<!DOCTYPE html><html lang='pl'><head><meta charset='utf-8'>"
            f"<title>Profile: {target.name}</title><style>{_HTML_CSS}</style></head><body>"
            f"<header><h1>Profil danych: <code>{target.name}</code></h1>"
            f"<div class='meta'>Wygenerowano {now} · źródło: <code>{rel_path}</code></div></header>"
            + "".join(sections)
            + "</body></html>"
        )
        with atomic_write_path(out_file) as tmp:
            tmp.write_text(html_doc, encoding="utf-8")

        return {
            "path": _rel_str(out_file, self.project_root),
            "url": f"/files/profile/{out_file.name}",
            "name": out_file.name,
        }

    # ------------------------------------------------------------------
    # SQLite Warehouse
    # ------------------------------------------------------------------
    def _sqlite_path_and_ctx(self) -> tuple[Path, RunContext]:
        settings, env = load_settings(self.project_root)
        db_path = resolve_path(settings.pbi_sqlite_path, self.project_root)
        ctx = RunContext(
            project_root=self.project_root,
            pipeline_dir=self.project_root,
            pipeline_name="ui_db",
            run_id="ui_db",
            settings=settings,
            env=env,
        )
        return db_path, ctx

    def get_sqlite_overview(self) -> dict[str, Any]:
        db_path, _ = self._sqlite_path_and_ctx()
        if not db_path.is_file():
            return {"path": _rel_str(db_path, self.project_root), "exists": False, "tables": []}
        entries = inspect_sqlite_metadata(db_path)
        tables: list[dict[str, Any]] = []
        with sqlite3.connect(db_path) as conn:
            for item in entries:
                name = item["name"]
                q_name = _quote_sql_ident(name)
                cols = [r[1] for r in conn.execute(f"PRAGMA table_info({q_name})").fetchall()]
                tables.append(
                    {
                        "name": name,
                        "type": item["type"],
                        "rows": item["rows"],
                        "columns": cols,
                    }
                )
        return {
            "path": _rel_str(db_path, self.project_root),
            "exists": True,
            "size_kb": round(db_path.stat().st_size / 1024, 1),
            "tables": tables,
        }

    def import_to_sqlite(
        self,
        *,
        source_path: str,
        table_name: str | None = None,
        if_exists: str = "replace",
        separator: str = ";",
        as_strings: bool = True,
        clean_cols: bool = True,
    ) -> dict[str, Any]:
        src = _resolve_workspace_data_file(self.project_root, source_path)
        db_path, ctx = self._sqlite_path_and_ctx()
        opts: dict[str, Any] = {"as_strings": as_strings}
        if src.suffix.lower() in {".csv", ".tsv"}:
            eff_sep = "\t" if src.suffix.lower() == ".tsv" and separator == ";" else separator
            opts["separator"] = eff_sep
            opts["encoding"] = "utf-8-sig"
        elif src.suffix.lower() not in {".xlsx", ".xlsm"}:
            opts.pop("as_strings", None)

        df = read_single_file(src, **opts)
        if clean_cols:
            df = clean_columns_fn(df, ctx)
        raw_tbl = table_name.strip() if table_name and table_name.strip() else src.stem
        tbl = _slugify_column(raw_tbl)
        write_sqlite(df, db_path, ctx, table=tbl, if_exists=if_exists)
        return {
            "table": tbl,
            "rows": int(df.height),
            "cols": int(df.width),
            "db_path": _rel_str(db_path, self.project_root),
        }

    def query_sqlite(self, sql: str) -> dict[str, Any]:
        if not sql or not sql.strip():
            raise ConfigError("Podaj zapytanie SQL (np. SELECT * FROM ... LIMIT 50).")
        if not _READONLY_SQL_RE.match(sql):
            raise ConfigError(
                "Z poziomu podglądu SQL w UI dozwolone są wyłącznie zapytania odczytujące "
                "(SELECT / WITH / PRAGMA / EXPLAIN)."
            )
        db_path, _ = self._sqlite_path_and_ctx()
        if not db_path.is_file():
            rel_db = _rel_str(db_path, self.project_root)
            raise ConfigError(f"Baza SQLite jeszcze nie istnieje: {rel_db}")
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
            cursor = conn.execute(sql)
            cols = [d[0] for d in (cursor.description or [])]
            rows = cursor.fetchall()
            df = _cursor_to_dataframe(cols, rows)
        return _df_preview(df, limit=50)

    def export_sqlite(
        self,
        *,
        mode: str = "single_workbook",
        fmt: str = "both",
    ) -> dict[str, Any]:
        db_path, ctx = self._sqlite_path_and_ctx()
        if not db_path.is_file():
            rel_db = _rel_str(db_path, self.project_root)
            raise ConfigError(f"Baza SQLite jeszcze nie istnieje: {rel_db}")
        entries = inspect_sqlite_metadata(db_path)
        if not entries:
            raise ConfigError("Baza SQLite jest pusta — najpierw zaimportuj tabele.")

        out_dir = self.project_root / "data" / "03_curated" / "sqlite"
        out_dir.mkdir(parents=True, exist_ok=True)
        written: list[str] = []

        if mode == "single_workbook":
            frames = {item["name"]: read_sqlite_table(db_path, item["name"]) for item in entries}
            dest = out_dir / "pbi_model.xlsx"
            write_xlsx_multisheet(frames, dest)
            written.append(_rel_str(dest, self.project_root))
        else:
            for item in entries:
                name = item["name"]
                df = read_sqlite_table(db_path, name)
                if fmt in {"xlsx", "both"}:
                    p = out_dir / f"{name}.xlsx"
                    write_xlsx(df, p, ctx, sheet_name=name, table_name=name)
                    written.append(_rel_str(p, self.project_root))
                if fmt in {"csv", "both"}:
                    p = out_dir / f"{name}.csv"
                    write_csv(df, p, ctx, separator=";", encoding="utf-8-sig")
                    written.append(_rel_str(p, self.project_root))

        return {"files": written, "tables_count": len(entries)}

    # ------------------------------------------------------------------
    # PBIP & Report Scaffolding
    # ------------------------------------------------------------------
    def create_report_or_recipe(
        self,
        *,
        name: str,
        kind: str = "report",
        source_type: str = "local_file",
        with_pbip: bool = True,
        from_existing: str | None = None,
        requirements_text: str | None = None,
    ) -> dict[str, Any]:
        clean_name = name.strip().lower()
        if not _NAME_RE.fullmatch(clean_name):
            raise ConfigError(
                "Nieprawidłowa nazwa. Użyj małych liter, cyfr, '-' lub '_' (np. `b2b-people`)."
            )

        if from_existing and from_existing.strip():
            if source_type not in _PIPELINE_TEMPLATES:
                raise ConfigError("Obsługiwane typy źródeł: local_file, sharepoint, database.")
            src_raw = Path(from_existing.strip()).expanduser()
            src_path = (
                src_raw.resolve()
                if src_raw.is_absolute()
                else (self.project_root / src_raw).resolve()
            )
            adopted = adopt_existing_report(
                name=clean_name,
                source_path=src_path,
                project_root=self.project_root,
                pipeline_template=_PIPELINE_TEMPLATES[source_type],
                transforms_template=_TRANSFORMS_TEMPLATE,
                source_type=source_type,
                requirements_text=requirements_text,
            )
            return {
                "kind": "adopted",
                "mode": adopted["mode"],
                "name": clean_name,
                "report_dir": _rel_str(Path(adopted["report_dir"]), self.project_root),
                "raw_dir": _rel_str(Path(adopted["raw_dir"]), self.project_root),
                "pbip_file": _rel_str(Path(adopted["pbip_file"]), self.project_root)
                if adopted["pbip_file"]
                else "",
                "pbix_file": _rel_str(Path(adopted["pbix_file"]), self.project_root)
                if adopted["pbix_file"]
                else "",
                "prd_file": _rel_str(Path(adopted["prd_file"]), self.project_root),
                "changelog_file": _rel_str(Path(adopted["changelog_file"]), self.project_root),
                "tmdl_ready": adopted["tmdl_ready"],
                "pbir_ready": adopted["pbir_ready"],
                "pbip_meta": adopted.get("pbip_meta"),
                "pbix_meta": adopted.get("pbix_meta"),
                "validation_errors": adopted.get("validation_errors") or [],
                "validation_warnings": adopted.get("validation_warnings") or [],
            }

        if kind == "recipe":
            recipes_dir = resolve_app_subdir(self.project_root, "recipes")
            recipes_dir.mkdir(parents=True, exist_ok=True)
            recipe_file = recipes_dir / f"{clean_name}.yaml"
            if recipe_file.exists():
                rel_rec = _rel_str(recipe_file, self.project_root)
                raise ConfigError(f"Przepis już istnieje: {rel_rec}")
            recipe_file.write_text(_RECIPE_TEMPLATE.format(name=clean_name), encoding="utf-8")
            return {
                "kind": "recipe",
                "name": clean_name,
                "created_path": _rel_str(recipe_file, self.project_root),
            }

        if source_type not in _PIPELINE_TEMPLATES:
            raise ConfigError("Obsługiwane typy źródeł: local_file, sharepoint, database.")

        report_dir = resolve_app_subdir(self.project_root, "reports") / clean_name
        if report_dir.exists():
            raise ConfigError(f"Raport '{clean_name}' już istnieje w app/reports/.")

        (report_dir / "pbix").mkdir(parents=True, exist_ok=True)
        (report_dir / "pipelines" / "sql").mkdir(parents=True, exist_ok=True)
        (report_dir / "pbix" / ".gitkeep").touch()
        (report_dir / "pipelines" / "sql" / ".gitkeep").touch()

        raw_drop_dir = self.project_root / "data" / "01_raw" / clean_name
        raw_drop_dir.mkdir(parents=True, exist_ok=True)

        pbip_rel = ""
        if with_pbip:
            template_dir = resolve_app_subdir(self.project_root, "templates") / "pbip-base"
            pbip_file = scaffold_pbip(
                report_dir / "pbip",
                clean_name,
                data_root=str((self.project_root / "data" / "03_curated").resolve()),
                template_dir=template_dir if template_dir.is_dir() else None,
            )
            pbip_rel = _rel_str(pbip_file, self.project_root)

        (report_dir / "pipelines" / "main.yaml").write_text(
            _PIPELINE_TEMPLATES[source_type].format(name=clean_name), encoding="utf-8"
        )
        (report_dir / "pipelines" / "transforms.py").write_text(
            _TRANSFORMS_TEMPLATE.format(name=clean_name), encoding="utf-8"
        )
        (report_dir / "README.md").write_text(
            _README_TEMPLATE.format(name=clean_name), encoding="utf-8"
        )
        docs_info = scaffold_report_docs(
            report_dir,
            name=clean_name,
            mode="new",
            requirements_text=requirements_text,
        )
        if source_type == "database":
            (report_dir / "pipelines" / "sql" / "main.sql").write_text(
                "-- Parameterized PostgreSQL SELECT query (use :param_name syntax)\n"
                "SELECT 1 AS example_id;\n",
                encoding="utf-8",
            )

        return {
            "kind": "report",
            "name": clean_name,
            "report_dir": _rel_str(report_dir, self.project_root),
            "raw_dir": _rel_str(raw_drop_dir, self.project_root),
            "pbip_file": pbip_rel,
            "prd_file": _rel_str(Path(docs_info["prd_file"]), self.project_root),
            "changelog_file": _rel_str(Path(docs_info["changelog_file"]), self.project_root),
        }

    def attach_report_requirement(
        self,
        *,
        name: str,
        filename: str,
        payload: bytes,
        requirements_text: str | None = None,
    ) -> dict[str, Any]:
        clean_name = name.strip().lower()
        if not _NAME_RE.fullmatch(clean_name):
            raise ConfigError("Nieprawidłowa nazwa raportu.")
        report_dir = resolve_app_subdir(self.project_root, "reports") / clean_name
        if not report_dir.is_dir():
            raise ConfigError(f"Nie znaleziono raportu '{clean_name}' w app/reports/.")
        saved, extracted = attach_requirement_doc(report_dir, filename=filename, payload=payload)
        prd_path = report_dir / "PRD.md"
        if not prd_path.exists():
            scaffold_report_docs(
                report_dir,
                name=clean_name,
                requirements_text=requirements_text,
                prd_file=saved,
            )
        else:
            existing = prd_path.read_text(encoding="utf-8", errors="replace")
            additions: list[str] = []
            link_line = f"- **Załączony plik:** [`docs/{saved.name}`](docs/{saved.name})"
            if link_line not in existing:
                additions.append(link_line)
            if requirements_text and requirements_text.strip():
                additions.append(requirements_text.strip())
            if extracted and extracted.strip():
                additions.append(f"### Treść `{saved.name}`\n\n{extracted.strip()[:8000]}")
            if additions:
                header = (
                    "\n\n## Załączone wymagania\n\n"
                    if "## 6. Wymagania wejściowe" not in existing
                    else "\n\n"
                )
                prd_path.write_text(
                    existing.rstrip() + header + "\n\n".join(additions) + "\n",
                    encoding="utf-8",
                )
        return {
            "report": clean_name,
            "saved_path": _rel_str(saved, self.project_root),
            "prd_file": _rel_str(prd_path, self.project_root),
        }

    def adopt_uploaded_pbix(
        self,
        *,
        name: str,
        filename: str,
        payload: bytes,
        source_type: str = "local_file",
        requirements_text: str | None = None,
    ) -> dict[str, Any]:
        clean_name = name.strip().lower()
        if not _NAME_RE.fullmatch(clean_name):
            raise ConfigError(
                "Nieprawidłowa nazwa. Użyj małych liter, cyfr, '-' lub '_' (np. `b2b-people`)."
            )
        if not payload:
            raise ConfigError("Przesłany plik `.pbix` jest pusty.")
        if len(payload) > MAX_UPLOAD_BYTES:
            raise ConfigError(
                f"Plik `.pbix` przekracza limit {MAX_UPLOAD_BYTES // (1024 * 1024)} MB."
            )
        base = Path(filename).name.strip()
        if Path(base).suffix.lower() != ".pbix":
            raise ConfigError(
                "W tym miejscu można przesłać wyłącznie plik z rozszerzeniem `.pbix`."
            )
        safe_base = _SAFE_FILENAME_RE.sub("_", base).strip(". ") or f"{clean_name}.pbix"
        tmp_dir = self.project_root / "data" / "02_staging" / "_pbix_upload_tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        tmp_pbix = tmp_dir / safe_base
        try:
            tmp_pbix.write_bytes(payload)
            return self.create_report_or_recipe(
                name=clean_name,
                kind="report",
                source_type=source_type,
                from_existing=str(tmp_pbix),
                requirements_text=requirements_text,
            )
        finally:
            tmp_pbix.unlink(missing_ok=True)

    def update_pbip_param(self, report: str, param_name: str, new_value: str) -> dict[str, Any]:
        pbip_dir = resolve_pbip_dir(report, self.project_root)
        updated_file = set_pbip_parameter(pbip_dir, param_name, new_value)
        errors, warnings = validate_pbip(pbip_dir)
        return {
            "updated": _rel_str(updated_file, self.project_root),
            "valid": len(errors) == 0,
            "errors": errors,
            "warnings": warnings,
        }

    def pbip_add_table(
        self, report: str, source_rel_path: str, table_name: str | None = None
    ) -> dict[str, Any]:
        pbip_dir = resolve_pbip_dir(report, self.project_root)
        src = _resolve_workspace_data_file(self.project_root, source_rel_path)
        tmdl_path, col_count = add_table_from_file(
            pbip_dir,
            src,
            self.project_root,
            table_name=table_name or None,
            force=True,
        )
        errors, warnings = validate_pbip(pbip_dir)
        return {
            "tmdl": _rel_str(tmdl_path, self.project_root),
            "columns": col_count,
            "valid": len(errors) == 0,
            "errors": errors,
            "warnings": warnings,
        }

    # ------------------------------------------------------------------
    # Settings, SharePoint local sync & Microsoft 365 DPAPI auth
    # ------------------------------------------------------------------
    def get_settings(self) -> dict[str, Any]:
        return read_env_config(self.project_root)

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        return save_env_config(self.project_root, updates)

    def get_auth_status(self) -> dict[str, Any]:
        settings, _ = load_settings(self.project_root)
        store = resolve_token_store(self.project_root, settings.sharepoint_token_cache)
        accounts: list[str] = []
        msal_installed = False
        try:
            import msal

            msal_installed = True
            if store.exists():
                raw = store.load_text()
                if raw:
                    cache = msal.SerializableTokenCache()
                    cache.deserialize(raw)
                    data = json.loads(raw)
                    accounts = [
                        str(acc.get("username", ""))
                        for acc in (data.get("Account") or {}).values()
                        if acc.get("username")
                    ]
        except Exception:
            pass

        return {
            "msal_installed": msal_installed,
            "backend": store.backend_name,
            "cache_path": str(store.path),
            "cached": store.exists(),
            "accounts": accounts,
            "tenant_configured": bool(settings.sharepoint_tenant_id),
            "client_configured": bool(settings.sharepoint_client_id),
        }

    def auth_login(self, method: str = "interactive") -> dict[str, Any]:
        settings, _ = load_settings(self.project_root)
        store = resolve_token_store(self.project_root, settings.sharepoint_token_cache)
        acquire_delegated_token(
            tenant_id=settings.sharepoint_tenant_id,
            client_id=settings.sharepoint_client_id,
            store=store,
            method=method,
            allow_prompt=True,
        )
        return self.get_auth_status()

    def auth_logout(self) -> dict[str, Any]:
        settings, _ = load_settings(self.project_root)
        store = resolve_token_store(self.project_root, settings.sharepoint_token_cache)
        if store.exists():
            store.path.unlink()
        return self.get_auth_status()

    def list_sharepoint_sync_files(self, subpath: str = "") -> dict[str, Any]:
        settings, _ = load_settings(self.project_root)
        raw_dir = settings.sharepoint_sync_dir.strip()
        if not raw_dir:
            return {"configured": False, "exists": False, "path": "", "entries": []}
        root = Path(raw_dir).expanduser().resolve()
        if not root.is_dir():
            return {"configured": True, "exists": False, "path": str(root), "entries": []}

        target_dir = _ensure_within((root / subpath).resolve(), root) if subpath else root
        if not target_dir.is_dir():
            raise ConfigError(f"Podfolder SharePoint nie istnieje: {subpath}")

        entries: list[dict[str, Any]] = []
        for item in sorted(
            target_dir.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())
        )[:200]:
            if item.name.startswith(".") or item.name.startswith("~$"):
                continue
            entries.append(
                {
                    "name": item.name,
                    "is_dir": item.is_dir(),
                    "rel_path": item.relative_to(root).as_posix(),
                    "size_kb": round(item.stat().st_size / 1024, 1) if item.is_file() else 0,
                    "modified": _iso_mtime(item),
                }
            )

        return {
            "configured": True,
            "exists": True,
            "path": str(target_dir),
            "subpath": target_dir.relative_to(root).as_posix() if target_dir != root else "",
            "entries": entries,
        }

    def copy_from_sharepoint_sync(self, sp_rel_path: str, dest_subdir: str) -> dict[str, Any]:
        settings, _ = load_settings(self.project_root)
        raw_dir = settings.sharepoint_sync_dir.strip()
        if not raw_dir:
            raise ConfigError("Najpierw ustaw SHAREPOINT_SYNC_DIR w zakładce Ustawienia.")
        sp_root = Path(raw_dir).expanduser().resolve()
        src = _ensure_within((sp_root / sp_rel_path).resolve(), sp_root)
        if not src.is_file():
            raise ConfigError(f"Nie znaleziono pliku w folderze SharePoint: {sp_rel_path}")
        safe_name = _sanitize_filename(src.name)

        raw_root = self.project_root / "data" / "01_raw"
        clean_sub = dest_subdir.strip()
        if clean_sub and not _SAFE_SUBDIR_RE.fullmatch(clean_sub):
            raise ConfigError("Nieprawidłowa nazwa docelowego folderu raportu.")
        dest_dir = _ensure_within(raw_root / clean_sub, raw_root) if clean_sub else raw_root
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_file = _ensure_within(dest_dir / safe_name, raw_root)
        shutil.copy2(src, dest_file)
        return {
            "copied_to": _rel_str(dest_file, self.project_root),
            "size_kb": round(dest_file.stat().st_size / 1024, 1),
        }
