"""Hardened localhost-only HTTP server for `pbi ui` (127.0.0.1, CSRF token, Host check)."""

from __future__ import annotations

import hmac
import json
import mimetypes
import secrets
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from pbi_cli.context import PbiCliError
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
        try:
            if path == "/api/upload":
                payload = self._read_body(max_bytes=MAX_UPLOAD_BYTES)
                res = svc.save_upload(
                    target=q("target", "raw"),
                    subdir=q("subdir", ""),
                    filename=unquote(q("filename", "")),
                    payload=payload,
                )
                self._send_json(res, HTTPStatus.CREATED)
                return

            body = self._read_json()

            if path == "/api/run":
                self._send_json(
                    svc.run_pipelines(
                        target=str(body.get("target") or "all"),
                        skip_missing=bool(body.get("skip_missing", True)),
                        dry_run=bool(body.get("dry_run", False)),
                    )
                )
            elif path == "/api/transform":
                self._send_json(
                    svc.run_transform(
                        input_path=str(body.get("input_path") or ""),
                        recipe=str(body.get("recipe") or ""),
                        output_path=body.get("output_path"),
                        dry_run=bool(body.get("dry_run", False)),
                    )
                )
            elif path == "/api/join":
                self._send_json(svc.run_join(body))
            elif path == "/api/flow":
                self._send_json(svc.run_flow_by_name(str(body.get("name") or "")))
            elif path == "/api/profile":
                self._send_json(svc.generate_profile_report(str(body.get("path") or "")))
            elif path == "/api/sqlite/import":
                self._send_json(
                    svc.import_to_sqlite(
                        source_path=str(body.get("source_path") or ""),
                        table_name=body.get("table_name"),
                        if_exists=str(body.get("if_exists") or "replace"),
                        separator=str(body.get("separator") or ";"),
                        as_strings=bool(body.get("as_strings", True)),
                        clean_cols=bool(body.get("clean_columns", True)),
                    )
                )
            elif path == "/api/sqlite/query":
                self._send_json(svc.query_sqlite(str(body.get("sql") or "")))
            elif path == "/api/sqlite/export":
                self._send_json(
                    svc.export_sqlite(
                        mode=str(body.get("mode") or "single_workbook"),
                        fmt=str(body.get("format") or "both"),
                    )
                )
            elif path == "/api/init":
                self._send_json(
                    svc.create_report_or_recipe(
                        name=str(body.get("name") or ""),
                        kind=str(body.get("kind") or "report"),
                        source_type=str(body.get("source_type") or "local_file"),
                        with_pbip=bool(body.get("with_pbip", True)),
                    ),
                    HTTPStatus.CREATED,
                )
            elif path == "/api/pbip/param":
                self._send_json(
                    svc.update_pbip_param(
                        str(body.get("report") or ""),
                        str(body.get("param_name") or "pDataRoot"),
                        str(body.get("value") or ""),
                    )
                )
            elif path == "/api/pbip/add-table":
                self._send_json(
                    svc.pbip_add_table(
                        str(body.get("report") or ""),
                        str(body.get("source_path") or ""),
                        table_name=body.get("table_name"),
                    )
                )
            elif path == "/api/settings":
                self._send_json(svc.update_settings(body))
            elif path == "/api/auth/login":
                self._send_json(svc.auth_login(method=str(body.get("method") or "interactive")))
            elif path == "/api/auth/logout":
                self._send_json(svc.auth_logout())
            elif path == "/api/sharepoint/copy":
                self._send_json(
                    svc.copy_from_sharepoint_sync(
                        str(body.get("sp_path") or ""),
                        str(body.get("dest_subdir") or ""),
                    )
                )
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
                self._send_json(self.server.service.delete_raw_file(rel))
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
