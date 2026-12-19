"""`pbi sharepoint` — standalone helpers to browse and download SharePoint files."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from pbi_cli.commands.auth_cmd import resolve_token_store
from pbi_cli.config import find_project_root, load_settings
from pbi_cli.connectors.sharepoint import SharePointGraphClient, _list_local_sync
from pbi_cli.context import PbiCliError
from pbi_cli.io_utils import resolve_path

console = Console()
sharepoint_app = typer.Typer(
    help="Browse and download files from SharePoint Online (or a locally synced folder).",
    no_args_is_help=True,
)


def _build_client(
    auth: str, site_url: str | None = None, drive_name: str | None = None
) -> SharePointGraphClient:
    root = find_project_root()
    settings, _ = load_settings(root)
    return SharePointGraphClient(
        tenant_id=settings.sharepoint_tenant_id,
        client_id=settings.sharepoint_client_id,
        client_secret=settings.sharepoint_client_secret,
        site_url=site_url or settings.sharepoint_site_url,
        drive_name=drive_name or settings.sharepoint_drive_name,
        auth=auth,
        token_store=resolve_token_store(root, settings.sharepoint_token_cache),
    )


@sharepoint_app.command("list")
def sp_list(
    path: Annotated[
        str, typer.Option("--path", help="Folder or file path inside the library.")
    ] = "",
    pattern: Annotated[str, typer.Option("--pattern", help="Filename glob filter.")] = "*",
    auth: Annotated[
        str,
        typer.Option(
            "--auth",
            help="local_sync (default), interactive (DPAPI), device_code, or client_credentials.",
        ),
    ] = "local_sync",
    sync_root: Annotated[str | None, typer.Option(help="Override SHAREPOINT_SYNC_DIR.")] = None,
    site_url: Annotated[str | None, typer.Option(help="Override SHAREPOINT_SITE_URL.")] = None,
    drive: Annotated[str | None, typer.Option(help="Override SHAREPOINT_DRIVE_NAME.")] = None,
) -> None:
    """List matching files in a SharePoint folder."""
    root = find_project_root()
    settings, _ = load_settings(root)
    table = Table(title=f"SharePoint: {path or '/'}")
    table.add_column("Name", style="cyan")
    table.add_column("Size (KB)", justify="right")

    try:
        if auth == "local_sync":
            raw_root = sync_root or settings.sharepoint_sync_dir
            if not raw_root:
                raise PbiCliError("Set SHAREPOINT_SYNC_DIR in `.env` or pass --sync-root.")
            files = _list_local_sync(resolve_path(raw_root, root), path, pattern)
            for f in files:
                table.add_row(f.name, f"{f.stat().st_size / 1024:.1f}")
        else:
            client = _build_client(auth, site_url, drive)
            items = client.list_items(remote_path=path, pattern=pattern)
            for item in items:
                table.add_row(str(item["name"]), f"{int(item.get('size', 0)) / 1024:.1f}")
    except (PbiCliError, Exception) as exc:
        console.print(f"[red]SharePoint error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    console.print(table)


@sharepoint_app.command("download")
def sp_download(
    path: Annotated[str, typer.Option("--path", help="Folder or file path inside the library.")],
    dest: Annotated[Path | None, typer.Option("--dest", help="Local destination folder.")] = None,
    pattern: Annotated[str, typer.Option("--pattern", help="Filename glob filter.")] = "*",
    auth: Annotated[
        str,
        typer.Option(
            "--auth",
            help="local_sync (default), interactive (DPAPI), device_code, or client_credentials.",
        ),
    ] = "local_sync",
    sync_root: Annotated[str | None, typer.Option(help="Override SHAREPOINT_SYNC_DIR.")] = None,
    site_url: Annotated[str | None, typer.Option(help="Override SHAREPOINT_SITE_URL.")] = None,
    drive: Annotated[str | None, typer.Option(help="Override SHAREPOINT_DRIVE_NAME.")] = None,
) -> None:
    """Download matching files from SharePoint into `data/01_raw/` (or `--dest`)."""
    root = find_project_root()
    settings, _ = load_settings(root)
    slug = path.strip("/").replace("/", "_")
    target_dir = (
        resolve_path(dest, root)
        if dest
        else resolve_path(settings.pbi_raw_dir, root) / "sharepoint" / slug
    )
    target_dir.mkdir(parents=True, exist_ok=True)

    try:
        if auth == "local_sync":
            raw_root = sync_root or settings.sharepoint_sync_dir
            if not raw_root:
                raise PbiCliError("Set SHAREPOINT_SYNC_DIR in `.env` or pass --sync-root.")
            files = _list_local_sync(resolve_path(raw_root, root), path, pattern)
            copied: list[Path] = []
            for src in files:
                out = target_dir / src.name
                shutil.copy2(src, out)
                copied.append(out)
        else:
            client = _build_client(auth, site_url, drive)
            copied = client.download(remote_path=path, dest_dir=target_dir, pattern=pattern)
    except (PbiCliError, Exception) as exc:
        console.print(f"[red]SharePoint error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    console.print(f"[green]Downloaded {len(copied)} file(s)[/green] to {target_dir}")
    for f in copied:
        console.print(f"  • {f.name}")


@sharepoint_app.command("sites")
def sp_sites(
    search: Annotated[
        str, typer.Option("--search", "-s", help="Filter SharePoint/Teams sites by name.")
    ] = "*",
    auth: Annotated[
        str, typer.Option("--auth", help="interactive (DPAPI, default) or device_code.")
    ] = "interactive",
) -> None:
    """Discover SharePoint & Teams sites accessible to your Microsoft 365 account."""
    try:
        client = _build_client(auth=auth)
        sites = client.search_sites(query=search)
    except (PbiCliError, Exception) as exc:
        console.print(f"[red]SharePoint error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    table = Table(title=f"Accessible SharePoint / Teams Sites ({len(sites)})")
    table.add_column("Display Name", style="cyan")
    table.add_column("Web URL", overflow="fold")
    for site in sites:
        name = str(site.get("displayName") or site.get("name", ""))
        table.add_row(name, str(site.get("webUrl", "")))
    console.print(table)


@sharepoint_app.command("shared")
def sp_shared(
    pattern: Annotated[str, typer.Option("--pattern", help="Filename glob filter.")] = "*",
    download_to: Annotated[
        Path | None,
        typer.Option("--download-to", help="Optional local folder to download matched files."),
    ] = None,
    auth: Annotated[
        str, typer.Option("--auth", help="interactive (DPAPI, default) or device_code.")
    ] = "interactive",
) -> None:
    """List (and optionally download) files shared with you in OneDrive / Microsoft Teams."""
    root = find_project_root()
    try:
        client = _build_client(auth=auth)
        items = client.list_shared_with_me(pattern=pattern)
        table = Table(title=f"Files Shared With Me ({len(items)})")
        table.add_column("Name", style="cyan")
        table.add_column("Size (KB)", justify="right")
        table.add_column("Drive ID / Item ID", style="dim", overflow="fold")

        downloaded: list[Path] = []
        dest_dir = resolve_path(download_to, root) if download_to else None

        for item in items:
            remote = item.get("remoteItem") or item
            drive_id = str((remote.get("parentReference") or {}).get("driveId", ""))
            item_id = str(remote.get("id", ""))
            size_kb = int(remote.get("size") or item.get("size") or 0) / 1024
            name = str(item.get("name", ""))
            table.add_row(name, f"{size_kb:.1f}", f"{drive_id} / {item_id}")

            if dest_dir and drive_id and item_id and "file" in remote:
                downloaded.append(
                    client.download_by_drive_item(drive_id, item_id, dest_dir, filename=name)
                )
    except (PbiCliError, Exception) as exc:
        console.print(f"[red]SharePoint error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    console.print(table)
    if downloaded:
        console.print(f"[green]Downloaded {len(downloaded)} shared file(s)[/green] to {dest_dir}")
