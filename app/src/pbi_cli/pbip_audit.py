"""Semantic `.pbip` (TMDL + PBIR) diff, regression auditor, and 0-token Copilot hook handler.

Compares the current working tree of a `.pbip` report against Git (`HEAD` or any ref)
to answer in plain BI terms:
- What tables, columns, DAX measures, relationships, pages, and visuals were added/changed/removed?
- Did an agent introduce regressions (broken TAB/JSON, changed `lineageTag`, broken visual
  bindings to renamed/deleted measures or columns, or duplicate DAX measures)?
"""

from __future__ import annotations

import json
import re
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Any

from pbi_cli.action_log import append_action_event
from pbi_cli.config import resolve_app_subdir
from pbi_cli.pbip import _unquote_tmdl, resolve_pbip_dir, validate_pbip

_TABLE_RE = re.compile(r"^table\s+(.+?)\s*$")
_COLUMN_RE = re.compile(r"^\tcolumn\s+(.+?)\s*$")
_MEASURE_RE = re.compile(r"^\tmeasure\s+('(?:''|[^'])+'|[^\s=]+)\s*=\s*(.*)$")
_REL_RE = re.compile(r"^relationship\s+(.+?)\s*$")
_EXPR_RE = re.compile(r"^expression\s+('(?:''|[^'])+'|[^\s=]+)\s*=\s*(.*)$")
_DAX_LINE_COMMENT_RE = re.compile(r"//[^\n]*|--[^\n]*")
_DAX_BLOCK_COMMENT_RE = re.compile(r"/\*[\s\S]*?\*/")
_WS_RE = re.compile(r"\s+")
_DAX_PUNCT_SPACE_RE = re.compile(r"\s*([(),+\-*/=<>])\s*")
_TRIVIAL_DAX = frozenset({"0", "1", "BLANK()", '""'})

_PBIP_REPORT_PATH_RE = re.compile(r"(?:^|/|\\)(?:app[/\\])?reports[/\\]([^/\\]+)[/\\]pbip[/\\]")


def _normalize_dax(expr: str) -> str:
    cleaned = _DAX_BLOCK_COMMENT_RE.sub(" ", expr)
    cleaned = _DAX_LINE_COMMENT_RE.sub(" ", cleaned)
    cleaned = _WS_RE.sub(" ", cleaned).strip()
    cleaned = _DAX_PUNCT_SPACE_RE.sub(r"\1", cleaned)
    return cleaned.upper()


def _parse_table_tmdl(text: str, fallback_name: str) -> dict[str, Any]:
    lines = text.splitlines()
    table_name = fallback_name
    table_lineage = ""
    columns: dict[str, dict[str, Any]] = {}
    measures: dict[str, dict[str, Any]] = {}

    current_kind: str | None = None  # "table" | "column" | "measure" | "other"
    current_name: str = ""
    in_fenced_dax = False
    in_measure_expr = False
    measure_expr_lines: list[str] = []

    def _flush_measure() -> None:
        nonlocal in_measure_expr, measure_expr_lines
        if current_kind == "measure" and current_name in measures and measure_expr_lines:
            raw_expr = "\n".join(measure_expr_lines).strip()
            measures[current_name]["expression"] = raw_expr
            measures[current_name]["normalized_expression"] = _normalize_dax(raw_expr)
        in_measure_expr = False
        measure_expr_lines = []

    for line in lines:
        stripped = line.strip()

        if in_fenced_dax:
            if stripped == "```":
                in_fenced_dax = False
                _flush_measure()
            else:
                measure_expr_lines.append(line)
            continue

        # Top-level table declaration
        m_tbl = _TABLE_RE.match(line)
        if m_tbl:
            _flush_measure()
            table_name = _unquote_tmdl(m_tbl.group(1))
            current_kind = "table"
            current_name = table_name
            continue

        # Level-1 declarations under table (single leading TAB)
        if line.startswith("\t") and not line.startswith("\t\t"):
            m_col = _COLUMN_RE.match(line)
            if m_col:
                _flush_measure()
                col_name = _unquote_tmdl(m_col.group(1))
                current_kind = "column"
                current_name = col_name
                columns[col_name] = {
                    "dataType": "",
                    "formatString": "",
                    "isHidden": False,
                    "lineageTag": "",
                }
                continue

            m_meas = _MEASURE_RE.match(line)
            if m_meas:
                _flush_measure()
                meas_name = _unquote_tmdl(m_meas.group(1))
                rhs = m_meas.group(2).strip()
                current_kind = "measure"
                current_name = meas_name
                measures[meas_name] = {
                    "expression": "",
                    "normalized_expression": "",
                    "formatString": "",
                    "displayFolder": "",
                    "lineageTag": "",
                }
                if rhs == "```":
                    in_fenced_dax = True
                    in_measure_expr = True
                    measure_expr_lines = []
                elif rhs:
                    measures[meas_name]["expression"] = rhs
                    measures[meas_name]["normalized_expression"] = _normalize_dax(rhs)
                    in_measure_expr = False
                else:
                    in_measure_expr = True
                    measure_expr_lines = []
                continue

            if stripped.startswith("lineageTag:") and current_kind == "table":
                table_lineage = stripped.split(":", 1)[1].strip()
                continue

            if stripped.startswith(("partition ", "hierarchy ", "annotation ", "calculationGroup")):
                _flush_measure()
                current_kind = "other"
                current_name = ""
                continue

        # Level-2 properties / multiline measure body
        if line.startswith("\t\t"):
            if current_kind == "column" and current_name in columns:
                if stripped.startswith("dataType:"):
                    columns[current_name]["dataType"] = stripped.split(":", 1)[1].strip()
                elif stripped.startswith("formatString:"):
                    columns[current_name]["formatString"] = stripped.split(":", 1)[1].strip()
                elif stripped.startswith("lineageTag:"):
                    columns[current_name]["lineageTag"] = stripped.split(":", 1)[1].strip()
                elif stripped == "isHidden":
                    columns[current_name]["isHidden"] = True
            elif current_kind == "measure" and current_name in measures:
                if stripped.startswith("formatString:"):
                    _flush_measure()
                    measures[current_name]["formatString"] = stripped.split(":", 1)[1].strip()
                elif stripped.startswith("displayFolder:"):
                    _flush_measure()
                    measures[current_name]["displayFolder"] = stripped.split(":", 1)[1].strip()
                elif stripped.startswith("lineageTag:"):
                    _flush_measure()
                    measures[current_name]["lineageTag"] = stripped.split(":", 1)[1].strip()
                elif stripped.startswith(("annotation ", "description:", "isHidden")):
                    _flush_measure()
                elif in_measure_expr:
                    measure_expr_lines.append(line)

    _flush_measure()
    return {
        "name": table_name,
        "lineageTag": table_lineage,
        "columns": columns,
        "measures": measures,
    }


def _parse_relationships_tmdl(text: str) -> dict[str, dict[str, Any]]:
    rels: dict[str, dict[str, Any]] = {}
    cur_id: str | None = None
    for line in text.splitlines():
        m = _REL_RE.match(line)
        if m:
            cur_id = _unquote_tmdl(m.group(1))
            rels[cur_id] = {
                "fromColumn": "",
                "toColumn": "",
                "crossFilteringBehavior": "oneDirection",
                "isActive": True,
            }
            continue
        if cur_id and line.startswith("\t"):
            s = line.strip()
            if s.startswith("fromColumn:"):
                rels[cur_id]["fromColumn"] = s.split(":", 1)[1].strip()
            elif s.startswith("toColumn:"):
                rels[cur_id]["toColumn"] = s.split(":", 1)[1].strip()
            elif s.startswith("crossFilteringBehavior:"):
                rels[cur_id]["crossFilteringBehavior"] = s.split(":", 1)[1].strip()
            elif s.startswith("isActive:"):
                rels[cur_id]["isActive"] = s.split(":", 1)[1].strip().lower() != "false"
    return rels


def _parse_expressions_tmdl(text: str) -> dict[str, str]:
    params: dict[str, str] = {}
    for line in text.splitlines():
        m = _EXPR_RE.match(line)
        if m:
            name = _unquote_tmdl(m.group(1))
            val = m.group(2).split("meta", 1)[0].strip()
            params[name] = val
    return params


def _extract_pbir_bindings(node: Any) -> list[dict[str, str]]:
    """Recursively extract PBIR `Column` / `Measure` field references (`Entity.Property`)."""
    bindings: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()

    def _walk(obj: Any) -> None:
        if isinstance(obj, dict):
            for ref_kind in ("Column", "Measure"):
                inner = obj.get(ref_kind)
                if isinstance(inner, dict):
                    prop = inner.get("Property")
                    expr = inner.get("Expression")
                    src_ref = expr.get("SourceRef") if isinstance(expr, dict) else None
                    entity = src_ref.get("Entity") if isinstance(src_ref, dict) else None
                    if isinstance(entity, str) and isinstance(prop, str) and entity and prop:
                        key = (ref_kind.lower(), entity, prop)
                        if key not in seen:
                            seen.add(key)
                            bindings.append(
                                {"kind": ref_kind.lower(), "entity": entity, "property": prop}
                            )
            for v in obj.values():
                _walk(v)
        elif isinstance(obj, list):
            for item in obj:
                _walk(item)

    _walk(node)
    return bindings


def parse_pbip_snapshot(files: dict[str, str]) -> dict[str, Any]:
    """Parse a relative-path -> text map of a `.pbip` directory into semantic structures."""
    tables: dict[str, dict[str, Any]] = {}
    columns: dict[str, dict[str, Any]] = {}
    measures: dict[str, dict[str, Any]] = {}
    relationships: dict[str, dict[str, Any]] = {}
    parameters: dict[str, str] = {}
    pages: dict[str, dict[str, Any]] = {}
    visuals: dict[str, dict[str, Any]] = {}

    for rel_path, content in sorted(files.items()):
        norm = rel_path.replace("\\", "/")
        parts = norm.split("/")

        if norm.endswith(".tmdl") and "/definition/tables/" in norm:
            fallback = Path(norm).stem
            parsed_tbl = _parse_table_tmdl(content, fallback)
            t_name = parsed_tbl["name"]
            tables[t_name] = {"lineageTag": parsed_tbl["lineageTag"], "file": norm}
            for c_name, c_meta in parsed_tbl["columns"].items():
                columns[f"{t_name}.{c_name}"] = {**c_meta, "table": t_name, "name": c_name}
            for m_name, m_meta in parsed_tbl["measures"].items():
                measures[f"{t_name}.{m_name}"] = {**m_meta, "table": t_name, "name": m_name}
        elif norm.endswith("/definition/relationships.tmdl"):
            relationships.update(_parse_relationships_tmdl(content))
        elif norm.endswith("/definition/expressions.tmdl"):
            parameters.update(_parse_expressions_tmdl(content))
        elif norm.endswith("/page.json") and "/definition/pages/" in norm:
            page_id = parts[-2] if len(parts) >= 2 else norm
            try:
                data = json.loads(content)
                pages[page_id] = {
                    "displayName": str(data.get("displayName") or page_id),
                    "valid_json": True,
                    "file": norm,
                }
            except json.JSONDecodeError:
                pages[page_id] = {"displayName": page_id, "valid_json": False, "file": norm}
        elif norm.endswith("/visual.json") and "/visuals/" in norm:
            vis_id = parts[-2] if len(parts) >= 2 else norm
            page_id = parts[-4] if len(parts) >= 4 else "unknown"
            key = f"{page_id}/{vis_id}"
            try:
                data = json.loads(content)
                vis_obj = data.get("visual") if isinstance(data.get("visual"), dict) else {}
                v_type = str(vis_obj.get("visualType") or data.get("visualType") or "unknown")
                bindings = _extract_pbir_bindings(data)
                visuals[key] = {
                    "page": page_id,
                    "visualType": v_type,
                    "bindings": bindings,
                    "valid_json": True,
                    "file": norm,
                }
            except json.JSONDecodeError:
                visuals[key] = {
                    "page": page_id,
                    "visualType": "invalid_json",
                    "bindings": [],
                    "valid_json": False,
                    "file": norm,
                }

    return {
        "tables": tables,
        "columns": columns,
        "measures": measures,
        "relationships": relationships,
        "parameters": parameters,
        "pages": pages,
        "visuals": visuals,
    }


def _read_pbip_files_from_disk(pbip_dir: Path) -> dict[str, str]:
    files: dict[str, str] = {}
    if not pbip_dir.is_dir():
        return files
    for p in sorted(pbip_dir.rglob("*")):
        if not p.is_file():
            continue
        if p.suffix.lower() not in {".tmdl", ".json", ".pbip", ".pbir", ".pbism"}:
            continue
        if "/.pbi/" in p.as_posix():
            continue
        rel = p.relative_to(pbip_dir).as_posix()
        files[rel] = p.read_text(encoding="utf-8", errors="replace")
    return files


def _read_pbip_files_from_git(
    pbip_dir: Path, project_root: Path, ref: str = "HEAD"
) -> dict[str, str]:
    try:
        rel_pbip = pbip_dir.resolve().relative_to(project_root.resolve()).as_posix()
    except ValueError:
        return {}

    ls_proc = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", ref, "--", rel_pbip],
        cwd=str(project_root),
        capture_output=True,
        text=True,
    )
    if ls_proc.returncode != 0:
        return {}

    files: dict[str, str] = {}
    prefix = rel_pbip.rstrip("/") + "/"
    for git_path in ls_proc.stdout.splitlines():
        gp = git_path.strip()
        if not gp or not gp.startswith(prefix):
            continue
        if Path(gp).suffix.lower() not in {".tmdl", ".json", ".pbip", ".pbir", ".pbism"}:
            continue
        show = subprocess.run(
            ["git", "show", f"{ref}:{gp}"],
            cwd=str(project_root),
            capture_output=True,
            text=True,
        )
        if show.returncode == 0:
            files[gp[len(prefix) :]] = show.stdout
    return files


def _diff_mapping(
    before: dict[str, Any], after: dict[str, Any], *, ignore_keys: tuple[str, ...] = ()
) -> dict[str, list[str]]:
    def _clean(item: Any) -> Any:
        if isinstance(item, dict) and ignore_keys:
            return {k: v for k, v in item.items() if k not in ignore_keys}
        return item

    added = sorted(k for k in after if k not in before)
    removed = sorted(k for k in before if k not in after)
    modified = sorted(
        k for k in after if k in before and _clean(before[k]) != _clean(after[k])
    )
    return {"added": added, "removed": removed, "modified": modified}


def diff_pbip_snapshots(
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    report_name: str,
    ref: str = "HEAD",
    validation_errors: list[str] | None = None,
    validation_warnings: list[str] | None = None,
) -> dict[str, Any]:
    """Compare two parsed `.pbip` snapshots and detect semantic regressions."""
    changes = {
        "tables": _diff_mapping(before["tables"], after["tables"], ignore_keys=("file",)),
        "columns": _diff_mapping(before["columns"], after["columns"]),
        "measures": _diff_mapping(before["measures"], after["measures"]),
        "relationships": _diff_mapping(before["relationships"], after["relationships"]),
        "parameters": _diff_mapping(before["parameters"], after["parameters"]),
        "pages": _diff_mapping(before["pages"], after["pages"], ignore_keys=("file",)),
        "visuals": _diff_mapping(before["visuals"], after["visuals"], ignore_keys=("file",)),
    }

    regressions: list[dict[str, str]] = []

    # 1. Validation errors (TAB indentation, invalid PBIR JSON, missing ref table)
    for err in validation_errors or []:
        regressions.append(
            {
                "code": "pbip_validation_error",
                "severity": "error",
                "target": report_name,
                "message": err,
            }
        )

    # 2. LineageTag drift on existing tables, columns, or measures
    for kind_label, bucket_key in (
        ("table", "tables"),
        ("column", "columns"),
        ("measure", "measures"),
    ):
        for key, after_meta in after[bucket_key].items():
            if key not in before[bucket_key]:
                continue
            old_tag = str(before[bucket_key][key].get("lineageTag") or "")
            new_tag = str(after_meta.get("lineageTag") or "")
            if old_tag and new_tag and old_tag != new_tag:
                regressions.append(
                    {
                        "code": "lineage_tag_changed",
                        "severity": "error",
                        "target": key,
                        "message": (
                            f"Zmieniono lineageTag dla {kind_label} `{key}` "
                            f"({old_tag[:8]}… → {new_tag[:8]}…) — "
                            "może to zerwać wizualizacje w PBI."
                        ),
                    }
                )

    # 3. Broken PBIR visual bindings (visual references missing table, column, or measure)
    valid_tables = set(after["tables"].keys())
    valid_columns = set(after["columns"].keys())
    valid_measures = set(after["measures"].keys())
    valid_any_fields = valid_columns | valid_measures
    for vis_key, vis_meta in after["visuals"].items():
        for b in vis_meta.get("bindings") or []:
            entity = b["entity"]
            prop = b["property"]
            full_ref = f"{entity}.{prop}"
            if entity not in valid_tables:
                regressions.append(
                    {
                        "code": "broken_visual_binding",
                        "severity": "error",
                        "target": vis_key,
                        "message": (
                            f"Wizualizacja `{vis_key}` odwołuje się do nieistniejącej tabeli "
                            f"`{entity}` (pole `{full_ref}`)."
                        ),
                    }
                )
            elif (
                b["kind"] == "measure"
                and full_ref not in valid_measures
                and full_ref not in valid_any_fields
            ):
                regressions.append(
                    {
                        "code": "broken_visual_binding",
                        "severity": "error",
                        "target": vis_key,
                        "message": (
                            f"Wizualizacja `{vis_key}` odwołuje się do nieistniejącej miary "
                            f"`{full_ref}` (usunięta lub zmieniona nazwa?)."
                        ),
                    }
                )
            elif b["kind"] == "column" and full_ref not in valid_any_fields:
                regressions.append(
                    {
                        "code": "broken_visual_binding",
                        "severity": "error",
                        "target": vis_key,
                        "message": (
                            f"Wizualizacja `{vis_key}` odwołuje się do nieistniejącej kolumny "
                            f"`{full_ref}`."
                        ),
                    }
                )

    # 4. Duplicate DAX measure expressions (enforces Critical Report Rule #2)
    expr_groups: dict[str, list[str]] = defaultdict(list)
    for m_key, m_meta in after["measures"].items():
        norm_expr = str(m_meta.get("normalized_expression") or "")
        if norm_expr and norm_expr not in _TRIVIAL_DAX:
            expr_groups[norm_expr].append(m_key)
    for names in expr_groups.values():
        if len(names) > 1:
            joined = ", ".join(sorted(names))
            regressions.append(
                {
                    "code": "duplicate_dax_measure",
                    "severity": "warn",
                    "target": joined,
                    "message": (
                        f"Wykryto potencjalny duplikat miarek DAX o identycznej formule: {joined}."
                    ),
                }
            )

    # 5. Explicit warnings for deleted tables / measures / pages / visuals
    for kind_label, bucket_key in (
        ("tabelę", "tables"),
        ("miarę", "measures"),
        ("stronę", "pages"),
        ("wizualizację", "visuals"),
    ):
        for removed_name in changes[bucket_key]["removed"]:
            regressions.append(
                {
                    "code": f"{bucket_key[:-1]}_removed",
                    "severity": "warn",
                    "target": removed_name,
                    "message": f"Usunięto istniejącą {kind_label}: `{removed_name}`.",
                }
            )

    err_count = sum(1 for r in regressions if r["severity"] == "error")
    warn_count = sum(1 for r in regressions if r["severity"] == "warn")
    has_changes = any(
        bool(v["added"] or v["removed"] or v["modified"]) for v in changes.values()
    )

    parts: list[str] = []
    for label, key in (
        ("tables", "tables"),
        ("cols", "columns"),
        ("measures", "measures"),
        ("rels", "relationships"),
        ("pages", "pages"),
        ("visuals", "visuals"),
    ):
        c = changes[key]
        seg: list[str] = []
        if c["added"]:
            seg.append(f"+{len(c['added'])}")
        if c["modified"]:
            seg.append(f"~{len(c['modified'])}")
        if c["removed"]:
            seg.append(f"-{len(c['removed'])}")
        if seg:
            parts.append(f"{label}({','.join(seg)})")

    change_txt = ", ".join(parts) if parts else "brak zmian semantycznych"
    if err_count:
        status = "error"
        summary = (
            f"{report_name} vs {ref}: {change_txt} | "
            f"BŁĘDY REGRESJI: {err_count}, ostrzeżenia: {warn_count}"
        )
    elif warn_count:
        status = "warn"
        summary = f"{report_name} vs {ref}: {change_txt} | 0 błędów, {warn_count} ostrzeżeń"
    else:
        status = "ok"
        summary = f"{report_name} vs {ref}: {change_txt} | 0 regresji"

    return {
        "report": report_name,
        "ref": ref,
        "status": status,
        "has_changes": has_changes,
        "summary": summary,
        "changes": changes,
        "regressions": regressions,
        "errors_count": err_count,
        "warnings_count": warn_count,
        "validation_errors": list(validation_errors or []),
        "validation_warnings": list(validation_warnings or []),
        "metrics": {
            "tables_total": len(after["tables"]),
            "measures_total": len(after["measures"]),
            "pages_total": len(after["pages"]),
            "visuals_total": len(after["visuals"]),
            "measures_added": len(changes["measures"]["added"]),
            "measures_modified": len(changes["measures"]["modified"]),
            "measures_removed": len(changes["measures"]["removed"]),
            "visuals_changed": (
                len(changes["visuals"]["added"])
                + len(changes["visuals"]["modified"])
                + len(changes["visuals"]["removed"])
            ),
            "regressions_error": err_count,
            "regressions_warn": warn_count,
        },
    }


def audit_pbip_against_git(
    target: str | Path,
    project_root: Path,
    *,
    ref: str = "HEAD",
) -> dict[str, Any]:
    """Audit current `.pbip` directory against Git `ref` (default `HEAD`)."""
    pbip_dir = resolve_pbip_dir(target, project_root)
    report_name = pbip_dir.parent.name if pbip_dir.name == "pbip" else pbip_dir.name

    before_files = _read_pbip_files_from_git(pbip_dir, project_root, ref=ref)
    after_files = _read_pbip_files_from_disk(pbip_dir)

    before_snap = parse_pbip_snapshot(before_files)
    after_snap = parse_pbip_snapshot(after_files)
    val_errors, val_warnings = validate_pbip(pbip_dir)

    changed_files = sorted(
        k
        for k in (set(before_files) | set(after_files))
        if before_files.get(k) != after_files.get(k)
    )

    result = diff_pbip_snapshots(
        before_snap,
        after_snap,
        report_name=report_name,
        ref=ref,
        validation_errors=val_errors,
        validation_warnings=val_warnings,
    )
    result["pbip_dir"] = str(pbip_dir)
    result["changed_files"] = changed_files
    if changed_files and not result["has_changes"]:
        result["has_changes"] = True
    return result


def discover_pbip_reports(project_root: Path) -> list[str]:
    """Return sorted report slugs under `app/reports/` that contain a `.pbip` project."""
    reports_root = resolve_app_subdir(project_root, "reports")
    if not reports_root.is_dir():
        return []
    found: list[str] = []
    for entry in sorted(p for p in reports_root.iterdir() if p.is_dir()):
        pbip_dir = entry / "pbip"
        if pbip_dir.is_dir() and list(pbip_dir.glob("*.pbip")):
            found.append(entry.name)
    return found


def find_modified_pbip_reports(project_root: Path) -> list[str]:
    """Return sorted report slugs whose `pbip/` folder has uncommitted Git changes."""
    proc = subprocess.run(
        ["git", "status", "--porcelain", "--", "app/reports", "reports"],
        cwd=str(project_root),
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return []

    reports: set[str] = set()
    for line in proc.stdout.splitlines():
        if len(line) < 4:
            continue
        raw_path = line[3:].strip().strip('"')
        if " -> " in raw_path:
            raw_path = raw_path.split(" -> ", 1)[1].strip().strip('"')
        m = _PBIP_REPORT_PATH_RE.search(raw_path)
        if m:
            slug = m.group(1)
            pbip_dir = resolve_app_subdir(project_root, "reports") / slug / "pbip"
            if pbip_dir.is_dir() and list(pbip_dir.glob("*.pbip")):
                reports.add(slug)
    return sorted(reports)


def _extract_strings(obj: Any) -> list[str]:
    found: list[str] = []
    if isinstance(obj, str):
        found.append(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            found.extend(_extract_strings(v))
    elif isinstance(obj, list):
        for item in obj:
            found.extend(_extract_strings(item))
    return found


def extract_pbip_edits_from_hook_payload(
    raw_stdin: str,
) -> tuple[str, list[tuple[str, str]]]:
    """Parse Copilot `PostToolUse` stdin JSON and extract touched `(report, rel_path)` pairs."""
    if not raw_stdin.strip():
        return "", []
    try:
        payload = json.loads(raw_stdin)
    except json.JSONDecodeError:
        return "", []
    if not isinstance(payload, dict):
        return "", []

    tool_name = str(payload.get("tool_name") or payload.get("toolName") or "")
    tool_input = payload.get("tool_input") or payload.get("toolInput") or payload
    matches: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for text in _extract_strings(tool_input):
        m = _PBIP_REPORT_PATH_RE.search(text)
        if m:
            report = m.group(1)
            rel = text[m.start() :].lstrip("/\\").replace("\\", "/")
            pair = (report, rel)
            if pair not in seen:
                seen.add(pair)
                matches.append(pair)
    return tool_name, matches


def handle_copilot_hook(
    event: str,
    project_root: Path,
    *,
    stdin_text: str = "",
) -> tuple[int, str]:
    """Zero-token-when-OK handler for GitHub Copilot `PostToolUse` and `Stop` hooks.

    Returns `(exit_code, stdout_message)`. When everything is healthy, `stdout_message`
    is empty (`""`) so 0 extra tokens are injected into the Copilot conversation.
    """
    ev_norm = event.strip().lower()

    if ev_norm in {"post-tool-use", "posttooluse"}:
        copilot_tool, touched = extract_pbip_edits_from_hook_payload(stdin_text)
        if not touched:
            return 0, ""

        reports_touched = sorted({r for r, _ in touched})
        all_errors: list[str] = []
        for report in reports_touched:
            files_for_report = [f for r, f in touched if r == report]
            try:
                pbip_dir = resolve_pbip_dir(report, project_root)
                errs, _ = validate_pbip(pbip_dir)
            except Exception as exc:
                errs = [str(exc)]

            append_action_event(
                project_root,
                tool="pbi.pbip.agent_edit",
                surface="hook",
                status="failed" if errs else "ok",
                exit_code=1 if errs else 0,
                args={
                    "report": report,
                    "copilot_tool": copilot_tool or "edit",
                    "files": files_for_report,
                },
                summary=(
                    f"Agent edited {len(files_for_report)} .pbip file(s) in '{report}': "
                    f"{'OK' if not errs else f'{len(errs)} validation error(s)'}"
                ),
                metrics={"files_count": len(files_for_report), "validation_errors": len(errs)},
                error="; ".join(errs[:3]) if errs else None,
                error_type="PbipValidationError" if errs else None,
            )
            all_errors.extend(f"[{report}] {e}" for e in errs)

        if not all_errors:
            # Silent success = 0 tokens consumed in Copilot!
            return 0, ""

        short_msg = (
            f"PBIP Guard wykrył {len(all_errors)} błąd(y) po edycji: "
            + " | ".join(all_errors[:3])
            + " — napraw przed kontynuacją (`pbi pbip validate`)."
        )
        return 0, short_msg

    if ev_norm == "stop":
        modified_reports = find_modified_pbip_reports(project_root)
        if not modified_reports:
            return 0, ""

        critical_alerts: list[str] = []
        for report in modified_reports:
            audit = audit_pbip_against_git(report, project_root, ref="HEAD")
            err_regs = [r for r in audit["regressions"] if r["severity"] == "error"]
            append_action_event(
                project_root,
                tool="pbi.pbip.agent_turn_audit",
                surface="hook",
                status="failed" if err_regs else "ok",
                exit_code=1 if err_regs else 0,
                args={"report": report, "ref": "HEAD", "changed_files": audit["changed_files"]},
                summary=audit["summary"],
                metrics=audit["metrics"],
                error="; ".join(r["message"] for r in err_regs[:3]) if err_regs else None,
                error_type="PbipRegressionError" if err_regs else None,
            )
            for reg in err_regs:
                critical_alerts.append(f"[{report}:{reg['code']}] {reg['message']}")

        if not critical_alerts:
            # Silent audit recorded to logs/actions/actions.jsonl -> 0 tokens!
            return 0, ""

        msg = (
            f"PBIP Audit wykrył {len(critical_alerts)} regresję/błąd(y): "
            + " | ".join(critical_alerts[:3])
            + " — uruchom `pbi pbip diff`."
        )
        return 0, msg

    return 0, ""
