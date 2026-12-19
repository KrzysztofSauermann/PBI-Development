"""SharePoint Online connector (local OneDrive sync + Microsoft Graph API)."""

from __future__ import annotations

import fnmatch
import shutil
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import polars as pl

from pbi_cli.auth import DpapiTokenStore
from pbi_cli.commands.auth_cmd import acquire_delegated_token, resolve_token_store
from pbi_cli.connectors.local_file import read_local_files
from pbi_cli.context import ConfigError, MissingDependencyError, RunContext
from pbi_cli.io_utils import resolve_path
from pbi_cli.registry import register_connector
from pbi_cli.reporting import format_missing_input_message

_GRAPH_BASE = "https://graph.microsoft.com/v1.0"


def _import_graph_deps() -> tuple[Any, Any]:
    try:
        import httpx
        import msal
    except ImportError as exc:
        raise MissingDependencyError(
            "SharePoint Graph API requires optional dependencies. "
            'Install with: pip install -e ".[sharepoint]".'
        ) from exc
    return msal, httpx


class SharePointGraphClient:
    """Minimal Microsoft Graph client for SharePoint document libraries and lists."""

    def __init__(
        self,
        *,
        tenant_id: str,
        client_id: str,
        site_url: str = "",
        auth: str = "interactive",
        client_secret: str = "",
        drive_name: str = "Documents",
        token_store: DpapiTokenStore | None = None,
        token_cache_path: Path | None = None,
    ) -> None:
        if not tenant_id or not client_id:
            raise ConfigError(
                "SharePoint/Teams Graph access requires SHAREPOINT_TENANT_ID and "
                "SHAREPOINT_CLIENT_ID in `.env`."
            )
        self.tenant_id = tenant_id
        self.client_id = client_id
        self.client_secret = client_secret
        self.site_url = site_url.rstrip("/")
        self.auth = auth
        self.drive_name = drive_name
        self.token_store = token_store or DpapiTokenStore(token_cache_path)
        self._msal, self._httpx = _import_graph_deps()
        self._token: str | None = None
        self._site_id: str | None = None
        self._drive_id: str | None = None

    def _acquire_token(self) -> str:
        if self._token:
            return self._token
        authority = f"https://login.microsoftonline.com/{self.tenant_id}"

        if self.auth == "client_credentials":
            if not self.client_secret:
                raise ConfigError(
                    "client_credentials auth requires SHAREPOINT_CLIENT_SECRET."
                )
            app = self._msal.ConfidentialClientApplication(
                self.client_id,
                authority=authority,
                client_credential=self.client_secret,
            )
            result = app.acquire_token_for_client(
                scopes=["https://graph.microsoft.com/.default"]
            )
        elif self.auth in {"interactive", "device_code"}:
            result = acquire_delegated_token(
                tenant_id=self.tenant_id,
                client_id=self.client_id,
                store=self.token_store,
                method=self.auth,
                allow_prompt=True,
            )
        else:
            raise ConfigError(
                f"Unsupported SharePoint auth '{self.auth}'. "
                "Use 'local_sync', 'interactive', 'device_code', or 'client_credentials'."
            )

        if "access_token" not in result:
            detail = result.get("error_description") or result.get("error") or str(result)
            raise RuntimeError(f"SharePoint authentication failed: {detail}")
        self._token = str(result["access_token"])
        return self._token

    def _request(self, method: str, url: str, *, max_retries: int = 4) -> Any:
        headers = {
            "Authorization": f"Bearer {self._acquire_token()}",
            "User-Agent": "pbi-development-cli/0.1",
        }
        with self._httpx.Client(follow_redirects=True, timeout=60.0) as client:
            for attempt in range(max_retries):
                resp = client.request(method, url, headers=headers)
                if resp.status_code in {429, 503} and attempt < max_retries - 1:
                    retry_after = float(resp.headers.get("Retry-After", 2 ** attempt))
                    time.sleep(min(retry_after, 60.0))
                    continue
                resp.raise_for_status()
                return resp
        raise RuntimeError(f"SharePoint request failed after {max_retries} attempts: {url}")

    def _get_paginated(self, url: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        next_url: str | None = url
        while next_url:
            data = self._request("GET", next_url).json()
            items.extend(data.get("value", []))
            next_url = data.get("@odata.nextLink")
        return items

    def _resolve_site_id(self) -> str:
        if self._site_id:
            return self._site_id
        if not self.site_url:
            raise ConfigError(
                "SharePoint site_url is required (set SHAREPOINT_SITE_URL in `.env` "
                "or pass --site-url). Run `pbi sharepoint sites --search <name>` to find it."
            )
        parsed = urlparse(self.site_url)
        host = parsed.netloc
        site_path = parsed.path.rstrip("/")
        url = (
            f"{_GRAPH_BASE}/sites/{host}:{site_path}"
            if site_path
            else f"{_GRAPH_BASE}/sites/{host}"
        )
        self._site_id = str(self._request("GET", url).json()["id"])
        return self._site_id

    def _resolve_drive_id(self) -> str:
        if self._drive_id:
            return self._drive_id
        site_id = self._resolve_site_id()
        drives = self._get_paginated(f"{_GRAPH_BASE}/sites/{site_id}/drives")
        for drive in drives:
            if drive.get("name", "").lower() == self.drive_name.lower():
                self._drive_id = str(drive["id"])
                return self._drive_id
        available = [d.get("name", "") for d in drives]
        raise ConfigError(
            f"SharePoint drive '{self.drive_name}' not found. Available: {available}"
        )

    def list_items(self, remote_path: str = "", pattern: str = "*") -> list[dict[str, Any]]:
        """List files in a SharePoint folder (or return a single file item)."""
        drive_id = self._resolve_drive_id()
        clean = remote_path.strip("/")
        if clean:
            meta_url = f"{_GRAPH_BASE}/drives/{drive_id}/root:/{quote(clean, safe='/')}"
            meta = self._request("GET", meta_url).json()
            if "file" in meta:
                return [meta]
            children_url = f"{_GRAPH_BASE}/drives/{drive_id}/items/{meta['id']}/children"
        else:
            children_url = f"{_GRAPH_BASE}/drives/{drive_id}/root/children"

        results: list[dict[str, Any]] = []
        for item in self._get_paginated(children_url):
            name = item.get("name", "")
            if "file" not in item or name.startswith("~$"):
                continue
            if fnmatch.fnmatch(name, pattern):
                results.append(item)
        return sorted(results, key=lambda x: x.get("name", ""))

    def download(
        self, remote_path: str, dest_dir: Path, *, pattern: str = "*"
    ) -> list[Path]:
        """Download matching SharePoint files into `dest_dir`."""
        drive_id = self._resolve_drive_id()
        dest_dir.mkdir(parents=True, exist_ok=True)
        items = self.list_items(remote_path=remote_path, pattern=pattern)
        downloaded: list[Path] = []
        for item in items:
            name = Path(item["name"]).name
            content_url = f"{_GRAPH_BASE}/drives/{drive_id}/items/{item['id']}/content"
            resp = self._request("GET", content_url)
            target = dest_dir / name
            target.write_bytes(resp.content)
            downloaded.append(target)
        return downloaded

    def search_sites(self, query: str = "*") -> list[dict[str, Any]]:
        """Search SharePoint & Teams sites accessible to the signed-in user."""
        q = quote(query or "*", safe="")
        return self._get_paginated(f"{_GRAPH_BASE}/sites?search={q}")

    def list_shared_with_me(self, pattern: str = "*") -> list[dict[str, Any]]:
        """List files shared with the signed-in user in OneDrive / Teams."""
        items = self._get_paginated(f"{_GRAPH_BASE}/me/drive/sharedWithMe")
        results: list[dict[str, Any]] = []
        for item in items:
            name = item.get("name", "")
            if name.startswith("~$"):
                continue
            if fnmatch.fnmatch(name, pattern):
                results.append(item)
        return sorted(results, key=lambda x: x.get("name", ""))

    def download_by_drive_item(
        self, drive_id: str, item_id: str, dest_dir: Path, filename: str | None = None
    ) -> Path:
        """Download a specific Graph drive item (e.g. from `sharedWithMe` or Teams)."""
        dest_dir.mkdir(parents=True, exist_ok=True)
        meta_url = f"{_GRAPH_BASE}/drives/{drive_id}/items/{item_id}"
        name = filename or str(self._request("GET", meta_url).json()["name"])
        safe_name = Path(name).name
        resp = self._request("GET", f"{meta_url}/content")
        target = dest_dir / safe_name
        target.write_bytes(resp.content)
        return target

    def read_list(self, list_name: str) -> pl.DataFrame:
        """Read all items from a SharePoint List into a Polars DataFrame."""
        site_id = self._resolve_site_id()
        lists = self._get_paginated(f"{_GRAPH_BASE}/sites/{site_id}/lists")
        list_id: str | None = None
        for entry in lists:
            if entry.get("name") == list_name or entry.get("displayName") == list_name:
                list_id = str(entry["id"])
                break
        if not list_id:
            raise ConfigError(f"SharePoint list '{list_name}' not found.")
        raw_items = self._get_paginated(
            f"{_GRAPH_BASE}/sites/{site_id}/lists/{list_id}/items?expand=fields"
        )
        rows = [item.get("fields", {}) for item in raw_items]
        return pl.DataFrame(rows) if rows else pl.DataFrame()


def _list_local_sync(root: Path, remote_path: str, pattern: str) -> list[Path]:
    resolved_root = root.resolve()
    target = (resolved_root / remote_path.strip("/")).resolve()
    if not target.is_relative_to(resolved_root):
        raise ConfigError(f"remote_path '{remote_path}' escapes sync root '{resolved_root}'.")
    if not target.exists():
        raise FileNotFoundError(
            f"Nie znaleziono zsynchronizowanego folderu SharePoint: {target}. "
            "Sprawdź SHAREPOINT_SYNC_DIR w `.env` lub zsynchronizuj folder w OneDrive."
        )
    if target.is_file():
        return [target]
    return sorted(
        p
        for p in target.iterdir()
        if p.is_file() and not p.name.startswith("~$") and fnmatch.fnmatch(p.name, pattern)
    )


@register_connector("sharepoint")
def sharepoint_connector(
    ctx: RunContext,
    remote_path: str = "",
    pattern: str = "*",
    auth: str = "local_sync",
    item_type: str = "file",
    list_name: str | None = None,
    sync_root: str | None = None,
    site_url: str | None = None,
    drive_name: str | None = None,
    download_dir: str | None = None,
    save_raw: bool = True,
    file_format: str | None = None,
    add_source_column: str | None = None,
    **reader_options: Any,
) -> pl.DataFrame:
    """Read files or lists from SharePoint Online via synced folder or Microsoft Graph API."""
    if auth == "local_sync":
        if item_type == "list":
            raise ConfigError("SharePoint lists require Graph API auth, not 'local_sync'.")
        root_raw = sync_root or ctx.settings.sharepoint_sync_dir
        if not root_raw:
            raise ConfigError(
                "local_sync auth requires 'sync_root' or SHAREPOINT_SYNC_DIR in `.env`."
            )
        root_path = resolve_path(root_raw, ctx.project_root)
        matches = _list_local_sync(root_path, remote_path, pattern)
        if not matches:
            target_dir = (root_path / remote_path.strip("/")).resolve()
            raise FileNotFoundError(
                format_missing_input_message(
                    target_dir / pattern, root_path, label="pliku SharePoint (local_sync)"
                )
            )
        if save_raw:
            safe_pipe = ctx.pipeline_name.replace("/", "_")
            archive_dir = resolve_path(ctx.settings.pbi_raw_dir, ctx.project_root) / safe_pipe
            archive_dir.mkdir(parents=True, exist_ok=True)
            for src in matches:
                shutil.copy2(src, archive_dir / src.name)
        return read_local_files(
            matches,
            file_format=file_format,
            add_source_column=add_source_column,
            **reader_options,
        )

    token_store = resolve_token_store(ctx.project_root, ctx.settings.sharepoint_token_cache)
    client = SharePointGraphClient(
        tenant_id=ctx.settings.sharepoint_tenant_id,
        client_id=ctx.settings.sharepoint_client_id,
        client_secret=ctx.settings.sharepoint_client_secret,
        site_url=site_url or ctx.settings.sharepoint_site_url,
        drive_name=drive_name or ctx.settings.sharepoint_drive_name,
        auth=auth,
        token_store=token_store,
    )

    if item_type == "list":
        if not list_name:
            raise ConfigError("SharePoint connector with item_type='list' requires 'list_name'.")
        return client.read_list(list_name)

    safe_pipe = ctx.pipeline_name.replace("/", "_")
    dest = (
        resolve_path(download_dir, ctx.project_root)
        if download_dir
        else resolve_path(ctx.settings.pbi_raw_dir, ctx.project_root) / safe_pipe / ctx.run_id
    )
    downloaded = client.download(remote_path=remote_path, dest_dir=dest, pattern=pattern)
    if not downloaded:
        raise FileNotFoundError(
            f"No SharePoint files matched '{pattern}' in '{remote_path}'."
        )
    return read_local_files(
        downloaded,
        file_format=file_format,
        add_source_column=add_source_column,
        **reader_options,
    )
