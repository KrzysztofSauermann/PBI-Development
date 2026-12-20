"""Hardened localhost-only HTTP server for `pbi ui` (127.0.0.1, CSRF token, Host check)."""

from __future__ import annotations

import hmac
import json
import mimetypes
import secrets
import threading
import webbrowser
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from pbi_cli.action_log import (
    clear_action_log,
    compute_action_stats,
    read_action_events,
    record_action_detail,
    track_action,
)
from pbi_cli.context import PbiCliError
from pbi_cli.diagnostics import (
    build_diagnostic_dump,
    format_diagnostic_dump_markdown,
    write_diagnostic_dump,
)
from pbi_cli.e2e import build_manual_checklist, probe_e2e_environment
from pbi_cli.pbip_audit import audit_pbip_against_git
from pbi_cli.readiness import run_readiness_checks
from pbi_cli.ui.service import MAX_UPLOAD_BYTES, PbiUiService, _ensure_within

_STATIC_DIR = Path(__file__).resolve().parent / "static"


class PbiUiHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying workspace service and per-session CSRF token."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        project_root: Path,
        *,
        csrf_token: str | None = None,
    ) -> None:
        self.project_root = project_root.resolve()
        self.service = PbiUiService(self.project_root)
        self.csrf_token = csrf_token or secrets.token_urlsafe(32)
        super().__init__(server_address, _PbiUiRequestHandler)


class _PbiUiRequestHandler(BaseHTTPRequestHandler):
    server: PbiUiHTTPServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Keep terminal quiet and clean; errors are returned in structured JSON.
        return

    # ------------------------------------------------------------------
    # Security & response helpers
    # ------------------------------------------------------------------
    def _is_valid_host(self) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        port = self.server.server_port
        allowed = {
            f"127.0.0.1:{port}",
            f"localhost:{port}",
            "127.0.0.1",
            "localhost",
        }
        return host in allowed

    def _is_valid_csrf(self) -> bool:
        supplied = (self.headers.get("X-PBI-Token") or "").strip()
        return bool(supplied) and hmac.compare_digest(supplied, self.server.csrf_token)

    def _send_security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")

    def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._send_security_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(
        self,
        data: bytes,
        content_type: str,
        *,
        status: int = HTTPStatus.OK,
        download_name: str | None = None,
    ) -> None:
        self.send_response(status)
        self._send_security_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if download_name:
            safe = download_name.replace('"', "")
            self.send_header("Content-Disposition", f'attachment; filename="{safe}"')
        self.end_headers()
        self.wfile.write(data)

    def _read_body(self, *, max_bytes: int = 5 * 1024 * 1024) -> bytes:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            return b""
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise ValueError("Invalid Content-Length header.") from exc
        if length < 0:
            raise ValueError("Negative Content-Length header.")
        if length > max_bytes:
            raise ValueError(f"Rozmiar żądania przekracza limit {max_bytes // (1024 * 1024)} MB.")
        return self.rfile.read(length) if length else b""

    def _read_json(self) -> dict[str, Any]:
        raw = self._read_body()
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"Nieprawidłowy JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError("Oczekiwano obiektu JSON.")
        return data

    # ------------------------------------------------------------------
    # HTTP verbs
    # ------------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        if not self._is_valid_host():
            self._send_json({"error": "Forbidden Host header."}, HTTPStatus.FORBIDDEN)
            return

        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        def q(name: str, default: str = "") -> str:
            vals = qs.get(name)
            return vals[0] if vals else default

        try:
            # Static frontend
            if path in {"/", "/index.html"}:
                html_raw = (_STATIC_DIR / "index.html").read_text(encoding="utf-8")
                rendered = html_raw.replace("__PBI_CSRF_TOKEN__", self.server.csrf_token)
                self._send_bytes(rendered.encode("utf-8"), "text/html; charset=utf-8")
                return
            if path.startswith("/static/"):
                rel_asset = unquote(path[len("/static/") :])
                asset = _ensure_within(_STATIC_DIR / rel_asset, _STATIC_DIR)
                if not asset.is_file():
                    self._send_json({"error": "Asset not found."}, HTTPStatus.NOT_FOUND)
                    return
                ctype, _ = mimetypes.guess_type(str(asset))
                self._send_bytes(
                    asset.read_bytes(),
                    f"{ctype or 'application/octet-stream'}; charset=utf-8"
                    if (ctype or "").startswith("text/") or ctype == "application/javascript"
                    else (ctype or "application/octet-stream"),
                )
                return

            # Offline profiling HTML reports in data/02_staging/profile_*.html
            if path.startswith("/files/profile/"):
                name = Path(unquote(path[len("/files/profile/") :])).name
                if not (name.startswith("profile_") and name.endswith(".html")):
                    self._send_json({"error": "Invalid profile name."}, HTTPStatus.BAD_REQUEST)
                    return
                staging_root = self.server.project_root / "data" / "02_staging"
                target = _ensure_within(staging_root / name, staging_root)
                if not target.is_file():
                    self._send_json({"error": "Profile report not found."}, HTTPStatus.NOT_FOUND)
                    return
                self._send_bytes(target.read_bytes(), "text/html; charset=utf-8")
                return

            # Safe download of staging / curated / mapping outputs
            if path == "/api/download":
                rel = q("path")
                if not rel:
                    self._send_json({"error": "Missing path parameter."}, HTTPStatus.BAD_REQUEST)
                    return
                candidate = (self.server.project_root / rel).resolve()
                allowed_roots = [
                    (self.server.project_root / "data" / "02_staging").resolve(),
                    (self.server.project_root / "data" / "03_curated").resolve(),
                    (self.server.project_root / "data" / "mappings").resolve(),
                ]
                ok = False
                for allowed in allowed_roots:
                    try:
                        candidate.relative_to(allowed)
                        ok = True
                        break
                    except ValueError:
                        continue
                if not ok or not candidate.is_file():
                    self._send_json(
                        {
                            "error": (
                                "Plik nie istnieje lub pobieranie z tego katalogu jest zablokowane."
                            )
                        },
                        HTTPStatus.FORBIDDEN,
                    )
                    return
                ctype, _ = mimetypes.guess_type(str(candidate))
                self._send_bytes(
                    candidate.read_bytes(),
                    ctype or "application/octet-stream",
                    download_name=candidate.name,
                )
                return

            # JSON APIs
            svc = self.server.service
            if path == "/api/overview":
                self._send_json(svc.get_overview())
            elif path == "/api/files":
                self._send_json(svc.list_workspace_files())
            elif path == "/api/inspect":
                skip_raw = q("skip_rows", "0")
                skip_rows = int(skip_raw) if skip_raw.isdigit() else 0
                self._send_json(
                    svc.inspect_file(
                        q("path"),
                        sheet=q("sheet") or None,
                        table=q("table") or None,
                        skip_rows=skip_rows,
                        separator=q("sep") or ";",
                    )
                )
            elif path == "/api/sqlite":
                self._send_json(svc.get_sqlite_overview())
            elif path == "/api/settings":
                self._send_json(svc.get_settings())
            elif path == "/api/auth/status":
                self._send_json(svc.get_auth_status())
            elif path == "/api/sharepoint/local":
                self._send_json(svc.list_sharepoint_sync_files(q("subpath")))
            elif path == "/api/pbip/diff":
                rep = q("report")
                ref = q("ref", "HEAD") or "HEAD"
                with track_action(
                    self.server.project_root,
                    tool="pbi.pbip.diff",
                    surface="ui",
                    args={"report": rep, "ref": ref},
                ):
                    res = audit_pbip_against_git(rep, self.server.project_root, ref=ref)
                    record_action_detail(
                        summary=str(res.get("summary") or ""),
                        metrics=dict(res.get("metrics") or {}),
                    )
                self._send_json(res)
            elif path == "/api/logs/actions":
                lim_raw = q("limit", "100")
                limit = int(lim_raw) if lim_raw.isdigit() else 100
                days_raw = q("days", "")
                days = int(days_raw) if days_raw.isdigit() else None
                self._send_json(
                    {
                        "events": read_action_events(
                            self.server.project_root,
                            limit=limit,
                            tool=q("tool") or None,
                            actor=q("actor") or None,
                            surface=q("surface") or None,
                            status=q("status") or None,
                            search=q("search") or None,
                            since_days=days,
                        )
                    }
                )
            elif path == "/api/logs/stats":
                from pbi_cli.main import collect_registered_tool_names, create_app

                days_raw = q("days", "")
                days = int(days_raw) if days_raw.isdigit() else None
                registered = collect_registered_tool_names(create_app())
                self._send_json(
                    compute_action_stats(
                        self.server.project_root,
                        since_days=days,
                        registered_tools=registered,
                    )
                )
            elif path == "/api/logs/dump":
                from pbi_cli.main import collect_registered_tool_names, create_app

                lim_raw = q("limit", "40")
                limit = int(lim_raw) if lim_raw.isdigit() else 40
                fmt = (q("format", "markdown") or "markdown").lower()
                download = q("download", "0") in {"1", "true", "yes"}
                include_probe = q("e2e_probe", "1") not in {"0", "false", "no"}
                registered = collect_registered_tool_names(create_app())

                if download:
                    dump = build_diagnostic_dump(
                        self.server.project_root,
                        limit=limit,
                        include_e2e_probe=include_probe,
                        registered_tools=registered,
                    )
                    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
                    if fmt == "json":
                        body = (json.dumps(dump, indent=2, ensure_ascii=False) + "\n").encode(
                            "utf-8"
                        )
                        self._send_bytes(
                            body,
                            "application/json; charset=utf-8",
                            download_name=f"pbi_diag_{stamp}.json",
                        )
                    else:
                        md = format_diagnostic_dump_markdown(dump)
                        self._send_bytes(
                            md.encode("utf-8"),
                            "text/markdown; charset=utf-8",
                            download_name=f"pbi_diag_{stamp}.md",
                        )
                    return

                dest, dump, content = write_diagnostic_dump(
                    self.server.project_root,
                    fmt="json" if fmt == "json" else "markdown",
                    limit=limit,
                    include_e2e_probe=include_probe,
                    registered_tools=registered,
                )
                self._send_json(
                    {
                        "saved_path": str(dest),
                        "format": "json" if fmt == "json" else "markdown",
                        "content": content,
                        "dump": dump,
                    }
                )
            elif path == "/api/e2e/probe":
                with track_action(
                    self.server.project_root,
                    tool="pbi.e2e.probe",
                    surface="ui",
                    args={},
                ):
                    probe = probe_e2e_environment(self.server.project_root, check_cdp=True)
                    record_action_detail(
                        summary=(
                            f"E2E probe ({probe['platform']}): "
                            f"dax={probe['capabilities']['dax_live']['status']}, "
                            f"playwright={probe['capabilities']['ui_playwright_cdp']['status']}"
                        ),
                        metrics={
                            "platform": probe["platform"],
                            "capabilities": {
                                k: v["status"] for k, v in probe["capabilities"].items()
                            },
                        },
                    )
                self._send_json(probe)
            elif path == "/api/e2e/checklist":
                rep = q("report")
                with track_action(
                    self.server.project_root,
                    tool="pbi.e2e.checklist",
                    surface="ui",
                    args={"report": rep},
                ):
                    chk = build_manual_checklist(rep, self.server.project_root)
                    record_action_detail(
                        summary=(
                            f"Manual checklist for '{chk['report']}' "
                            f"({len(chk['pages'])} pages)"
                        ),
                        metrics={
                            "pages": len(chk["pages"]),
                            "changed_pages": len(chk["changed_pages"]),
                        },
                    )
                self._send_json(chk)
            elif path == "/api/readiness":
                silent = q("silent", "0") in {"1", "true", "yes"}
                if silent:
                    self._send_json(run_readiness_checks(self.server.project_root))
                else:
                    with track_action(
                        self.server.project_root,
                        tool="pbi.doctor",
                        surface="ui",
                        args={"mode": "readiness"},
                    ):
                        res = run_readiness_checks(self.server.project_root)
                        record_action_detail(
                            summary=(
                                f"Readiness check: {res['ok_count']} OK, "
                                f"{res['warn_count']} WARN, {res['info_count']} INFO"
                            ),
                            metrics={
                                "ok_count": res["ok_count"],
                                "warn_count": res["warn_count"],
                                "warning_ids": [w["id"] for w in res["warnings"]],
                            },
                        )
                    self._send_json(res)
            else:
                self._send_json({"error": f"Unknown endpoint: {path}"}, HTTPStatus.NOT_FOUND)
        except (PbiCliError, ValueError) as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:  # pragma: no cover - defensive server guard
            self._send_json({"error": f"Internal error: {exc}"}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self) -> None:  # noqa: N802
        if not self._is_valid_host():
            self._send_json({"error": "Forbidden Host header."}, HTTPStatus.FORBIDDEN)
            return
        if not self._is_valid_csrf():
            self._send_json(
                {"error": "Brak lub nieprawidłowy token sesji X-PBI-Token. Odśwież stronę."},
                HTTPStatus.FORBIDDEN,
            )
            return

        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        def q(name: str, default: str = "") -> str:
            vals = qs.get(name)
            return vals[0] if vals else default

        svc = self.server.service
        root = self.server.project_root
        try:
            if path == "/api/upload":
                payload = self._read_body(max_bytes=MAX_UPLOAD_BYTES)
                target = q("target", "raw")
                subdir = q("subdir", "")
                filename = unquote(q("filename", ""))
                with track_action(
                    root,
                    tool="pbi.upload",
                    surface="ui",
                    args={
                        "target": target,
                        "subdir": subdir,
                        "filename": filename,
                        "size_bytes": len(payload),
                    },
                ):
                    res = svc.save_upload(
                        target=target,
                        subdir=subdir,
                        filename=filename,
                        payload=payload,
                    )
                    record_action_detail(
                        summary=f"Uploaded {filename} -> {res['saved_path']}",
                        outputs=[res["saved_path"]],
                        metrics={"size_kb": res["size_kb"]},
                    )
                self._send_json(res, HTTPStatus.CREATED)
                return

            if path == "/api/adopt-pbix":
                payload = self._read_body(max_bytes=MAX_UPLOAD_BYTES)
                rep_name = q("name", "")
                filename = unquote(q("filename", ""))
                src_type = q("source_type", "local_file")
                req_txt = unquote(q("requirements", "")).strip() or None
                with track_action(
                    root,
                    tool="pbi.init",
                    surface="ui",
                    args={
                        "name": rep_name,
                        "mode": "adopt_pbix",
                        "filename": filename,
                        "size_bytes": len(payload),
                    },
                ):
                    res = svc.adopt_uploaded_pbix(
                        name=rep_name,
                        filename=filename,
                        payload=payload,
                        source_type=src_type,
                        requirements_text=req_txt,
                    )
                    record_action_detail(
                        summary=f"Adopted existing .pbix report '{rep_name}'",
                        outputs=[res["pbix_file"]] if res.get("pbix_file") else [],
                    )
                self._send_json(res, HTTPStatus.CREATED)
                return

            if path == "/api/report-doc":
                payload = self._read_body(max_bytes=25 * 1024 * 1024)
                rep_name = q("name", "")
                filename = unquote(q("filename", ""))
                with track_action(
                    root,
                    tool="pbi.upload",
                    surface="ui",
                    args={"target": "report_prd", "report": rep_name, "filename": filename},
                ):
                    res = svc.attach_report_requirement(
                        name=rep_name, filename=filename, payload=payload
                    )
                    record_action_detail(
                        summary=f"Attached requirements doc '{filename}' to report '{rep_name}'",
                        outputs=[res["saved_path"], res["prd_file"]],
                    )
                self._send_json(res, HTTPStatus.CREATED)
                return

            body = self._read_json()

            if path == "/api/logs/clear":
                reset_stats = bool(body.get("reset_stats", False))
                cleared = clear_action_log(root, reset_stats=reset_stats)
                self._send_json({"cleared": cleared, "reset_stats": reset_stats})
                return

            if path == "/api/run":
                args = {
                    "target": str(body.get("target") or "all"),
                    "skip_missing": bool(body.get("skip_missing", True)),
                    "dry_run": bool(body.get("dry_run", False)),
                }
                with track_action(root, tool="pbi.run", surface="ui", args=args):
                    res = svc.run_pipelines(**args)
                    outs = [
                        o
                        for r in res.get("results", [])
                        for d in r.get("datasets", [])
                        for o in d.get("outputs", [])
                    ]
                    record_action_detail(
                        summary=f"UI run ({args['target']}): {res['status']}",
                        outputs=outs,
                        metrics={"pipelines": len(res.get("results", []))},
                    )
                self._send_json(res)
            elif path == "/api/transform":
                args = {
                    "input_path": str(body.get("input_path") or ""),
                    "recipe": str(body.get("recipe") or ""),
                    "output_path": body.get("output_path"),
                    "dry_run": bool(body.get("dry_run", False)),
                }
                with track_action(root, tool="pbi.transform", surface="ui", args=args):
                    res = svc.run_transform(**args)
                    outs = [o for d in res.get("datasets", []) for o in d.get("outputs", [])]
                    record_action_detail(
                        summary=f"UI transform ({args['recipe']}): {res['status']}",
                        outputs=outs,
                    )
                self._send_json(res)
            elif path == "/api/join":
                with track_action(root, tool="pbi.join", surface="ui", args=body):
                    res = svc.run_join(body)
                    record_action_detail(
                        summary=res.get("diagnostic", ""),
                        outputs=[res["saved_output"]] if res.get("saved_output") else [],
                        metrics={
                            "rows_left": res.get("rows_left"),
                            "rows_right": res.get("rows_right"),
                            "rows_out": res.get("rows_out"),
                        },
                    )
                self._send_json(res)
            elif path == "/api/flow":
                flow_name = str(body.get("name") or "")
                with track_action(
                    root, tool="pbi.flow.run", surface="ui", args={"target": flow_name}
                ):
                    res = svc.run_flow_by_name(flow_name)
                    record_action_detail(
                        summary=f"Flow {flow_name}: {res['status']}",
                        metrics={"steps": len(res.get("steps", []))},
                    )
                self._send_json(res)
            elif path == "/api/profile":
                target_path = str(body.get("path") or "")
                with track_action(
                    root, tool="pbi.profile", surface="ui", args={"path": target_path}
                ):
                    res = svc.generate_profile_report(target_path)
                    record_action_detail(
                        summary=f"Generated HTML profile for {target_path}",
                        outputs=[res["path"]],
                    )
                self._send_json(res)
            elif path == "/api/sqlite/import":
                args = {
                    "source_path": str(body.get("source_path") or ""),
                    "table_name": body.get("table_name"),
                    "if_exists": str(body.get("if_exists") or "replace"),
                    "separator": str(body.get("separator") or ";"),
                    "as_strings": bool(body.get("as_strings", True)),
                    "clean_cols": bool(body.get("clean_columns", True)),
                }
                with track_action(root, tool="pbi.db.import", surface="ui", args=args):
                    res = svc.import_to_sqlite(**args)
                    record_action_detail(
                        summary=f"Imported {res['rows']} rows into SQLite table '{res['table']}'",
                        outputs=[res["db_path"]],
                        metrics={"rows": res["rows"], "cols": res["cols"]},
                    )
                self._send_json(res)
            elif path == "/api/sqlite/query":
                sql_txt = str(body.get("sql") or "")
                with track_action(
                    root, tool="pbi.db.query", surface="ui", args={"sql": sql_txt}
                ):
                    res = svc.query_sqlite(sql_txt)
                    record_action_detail(
                        summary=f"SQLite SELECT returned {res['rows_total']} rows",
                        metrics={"rows_total": res["rows_total"]},
                    )
                self._send_json(res)
            elif path == "/api/sqlite/export":
                args = {
                    "mode": str(body.get("mode") or "single_workbook"),
                    "fmt": str(body.get("format") or "both"),
                }
                with track_action(root, tool="pbi.db.export", surface="ui", args=args):
                    res = svc.export_sqlite(**args)
                    record_action_detail(
                        summary=f"Exported {res['tables_count']} SQLite tables ({args['mode']})",
                        outputs=res["files"],
                        metrics={"files_count": len(res["files"])},
                    )
                self._send_json(res)
            elif path == "/api/init":
                args = {
                    "name": str(body.get("name") or ""),
                    "kind": str(body.get("kind") or "report"),
                    "source_type": str(body.get("source_type") or "local_file"),
                    "with_pbip": bool(body.get("with_pbip", True)),
                    "from_existing": str(body.get("from_existing") or "").strip() or None,
                    "requirements_text": str(body.get("requirements_text") or "").strip() or None,
                }
                with track_action(root, tool="pbi.init", surface="ui", args=args):
                    res = svc.create_report_or_recipe(**args)
                    out_p = (
                        res.get("pbip_file")
                        or res.get("pbix_file")
                        or res.get("created_path")
                        or res.get("report_dir")
                    )
                    verb = "Adopted existing" if args["from_existing"] else "Initialized"
                    record_action_detail(
                        summary=f"{verb} {args['kind']} '{args['name']}'",
                        outputs=[out_p] if out_p else [],
                    )
                self._send_json(res, HTTPStatus.CREATED)
            elif path == "/api/pbip/param":
                rep = str(body.get("report") or "")
                pname = str(body.get("param_name") or "pDataRoot")
                pval = str(body.get("value") or "")
                with track_action(
                    root,
                    tool="pbi.pbip.set-param",
                    surface="ui",
                    args={"report": rep, "param_name": pname},
                ):
                    res = svc.update_pbip_param(rep, pname, pval)
                    record_action_detail(
                        summary=f"Updated PBIP parameter {pname} for '{rep}'",
                        outputs=[res["updated"]],
                    )
                self._send_json(res)
            elif path == "/api/pbip/add-table":
                rep = str(body.get("report") or "")
                src_p = str(body.get("source_path") or "")
                tname = body.get("table_name")
                with track_action(
                    root,
                    tool="pbi.pbip.add-table",
                    surface="ui",
                    args={"report": rep, "source_path": src_p, "table_name": tname},
                ):
                    res = svc.pbip_add_table(rep, src_p, table_name=tname)
                    record_action_detail(
                        summary=f"Added TMDL table ({res['columns']} cols) to '{rep}'",
                        outputs=[res["tmdl"]],
                    )
                self._send_json(res)
            elif path == "/api/settings":
                # Security: log ONLY which key names were updated, NEVER their values
                with track_action(
                    root,
                    tool="pbi.settings.update",
                    surface="ui",
                    args={"updated_keys": sorted(str(k) for k in body)},
                ):
                    res = svc.update_settings(body)
                self._send_json(res)
            elif path == "/api/auth/login":
                method = str(body.get("method") or "interactive")
                with track_action(
                    root, tool="pbi.auth.login", surface="ui", args={"method": method}
                ):
                    res = svc.auth_login(method=method)
                self._send_json(res)
            elif path == "/api/auth/logout":
                with track_action(root, tool="pbi.auth.logout", surface="ui", args={}):
                    res = svc.auth_logout()
                self._send_json(res)
            elif path == "/api/sharepoint/copy":
                sp_p = str(body.get("sp_path") or "")
                dest_s = str(body.get("dest_subdir") or "")
                with track_action(
                    root,
                    tool="pbi.sharepoint.copy",
                    surface="ui",
                    args={"sp_path": sp_p, "dest_subdir": dest_s},
                ):
                    res = svc.copy_from_sharepoint_sync(sp_p, dest_s)
                    record_action_detail(
                        summary=f"Copied SharePoint file -> {res['copied_to']}",
                        outputs=[res["copied_to"]],
                    )
                self._send_json(res)
            else:
                self._send_json({"error": f"Unknown endpoint: {path}"}, HTTPStatus.NOT_FOUND)
        except (PbiCliError, ValueError) as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:  # pragma: no cover - defensive server guard
            self._send_json({"error": f"Internal error: {exc}"}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_DELETE(self) -> None:  # noqa: N802
        if not self._is_valid_host():
            self._send_json({"error": "Forbidden Host header."}, HTTPStatus.FORBIDDEN)
            return
        if not self._is_valid_csrf():
            self._send_json(
                {"error": "Brak lub nieprawidłowy token sesji X-PBI-Token."},
                HTTPStatus.FORBIDDEN,
            )
            return

        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        try:
            if parsed.path == "/api/files/raw":
                rel = qs.get("path", [""])[0]
                with track_action(
                    self.server.project_root,
                    tool="pbi.files.delete",
                    surface="ui",
                    args={"path": rel},
                ):
                    res = self.server.service.delete_raw_file(rel)
                    record_action_detail(summary=f"Deleted raw file {rel}")
                self._send_json(res)
            else:
                self._send_json(
                    {"error": f"Unknown endpoint: {parsed.path}"}, HTTPStatus.NOT_FOUND
                )
        except (PbiCliError, ValueError) as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)


def create_ui_server(
    project_root: Path,
    *,
    port: int = 8765,
    csrf_token: str | None = None,
) -> PbiUiHTTPServer:
    """Create a localhost-only UI server (never binds non-loopback interfaces)."""
    return PbiUiHTTPServer(("127.0.0.1", port), project_root, csrf_token=csrf_token)


def run_ui_server(
    project_root: Path,
    *,
    port: int = 8765,
    open_browser: bool = True,
) -> None:
    """Start the local UI server and block until interrupted (Ctrl+C)."""
    server = create_ui_server(project_root, port=port)
    url = f"http://127.0.0.1:{server.server_port}/"
    if open_browser:
        threading.Timer(0.35, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=0.25)
    finally:
        server.server_close()
