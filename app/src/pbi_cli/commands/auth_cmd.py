"""`pbi auth` — interactive Microsoft 365 login with Windows DPAPI token caching."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from pbi_cli.auth import DpapiTokenStore, default_token_cache_path
from pbi_cli.config import find_project_root, load_settings
from pbi_cli.context import ConfigError, MissingDependencyError, PbiCliError
from pbi_cli.io_utils import resolve_path

console = Console()
auth_app = typer.Typer(
    help="Authenticate with your Microsoft 365 account (browser login + Windows DPAPI cache).",
    no_args_is_help=True,
)

DEFAULT_DELEGATED_SCOPES = [
    "https://graph.microsoft.com/User.Read",
    "https://graph.microsoft.com/Files.Read",
    "https://graph.microsoft.com/Sites.Read.All",
]


def resolve_token_store(project_root: Path, configured_path: str) -> DpapiTokenStore:
    if configured_path and configured_path.strip():
        return DpapiTokenStore(resolve_path(configured_path, project_root))
    return DpapiTokenStore(default_token_cache_path())


def _import_msal() -> Any:
    try:
        import msal
    except ImportError as exc:
        raise MissingDependencyError(
            "Microsoft 365 login requires optional dependencies. "
            'Install with: pip install -e ".[sharepoint]".'
        ) from exc
    return msal


def acquire_delegated_token(
    *,
    tenant_id: str,
    client_id: str,
    store: DpapiTokenStore,
    scopes: list[str] | None = None,
    method: str = "interactive",
    allow_prompt: bool = True,
    login_hint: str | None = None,
) -> dict[str, Any]:
    """Acquire a delegated Microsoft Graph token via DPAPI cache + browser/device login."""
    if not tenant_id or not client_id:
        raise ConfigError(
            "Microsoft login requires SHAREPOINT_TENANT_ID and SHAREPOINT_CLIENT_ID in `.env`.\n"
            "Register a Public Client app in Entra ID (Redirect URI: http://localhost) or ask IT "
            "for an approved client ID. If IT blocks app registrations, use `auth: local_sync` "
            "(OneDrive sync for SharePoint & Teams folders)."
        )

    msal = _import_msal()
    req_scopes = scopes or list(DEFAULT_DELEGATED_SCOPES)
    authority = f"https://login.microsoftonline.com/{tenant_id}"

    cache = msal.SerializableTokenCache()
    existing = store.load_text()
    if existing:
        cache.deserialize(existing)

    app = msal.PublicClientApplication(
        client_id,
        authority=authority,
        token_cache=cache,
    )

    result: dict[str, Any] | None = None
    accounts = app.get_accounts(username=login_hint) if login_hint else app.get_accounts()
    if accounts:
        result = app.acquire_token_silent(req_scopes, account=accounts[0])

    if not result:
        if not allow_prompt:
            raise ConfigError(
                "No valid cached Microsoft token found. Run `pbi auth login` first."
            )
        if method == "interactive":
            result = app.acquire_token_interactive(
                scopes=req_scopes,
                login_hint=login_hint,
                prompt="select_account",
            )
        elif method == "device_code":
            flow = app.initiate_device_flow(scopes=req_scopes)
            if "user_code" not in flow:
                raise ConfigError(f"Failed to initiate device code flow: {flow}")
            console.print(f"[cyan]{flow['message']}[/cyan]")
            result = app.acquire_token_by_device_flow(flow)
        else:
            raise ConfigError(
                f"Unsupported login method '{method}'. Use 'interactive' or 'device_code'."
            )

    if cache.has_state_changed:
        store.save_text(cache.serialize())

    if not result or "access_token" not in result:
        err = (result or {}).get("error_description") or (result or {}).get("error") or str(result)
        hint = ""
        if any(code in str(err) for code in ("AADSTS65001", "AADSTS50105", "consent")):
            hint = (
                "\nHint: Your organization's Entra ID tenant requires admin consent for these "
                "Graph scopes. Request delegated `Files.Read` + `Sites.Read.All` approval from IT, "
                "or use OneDrive `local_sync` in the meantime."
            )
        raise RuntimeError(f"Microsoft sign-in failed: {err}{hint}")

    return result


@auth_app.command("login")
def auth_login(
    method: Annotated[
        str,
        typer.Option(
            "--method",
            "-m",
            help="Login method: interactive (opens browser window, default) or device_code.",
        ),
    ] = "interactive",
    scopes: Annotated[
        str | None,
        typer.Option(
            "--scopes",
            help="Comma-separated Graph scopes (defaults to User.Read,Files.Read,Sites.Read.All).",
        ),
    ] = None,
    login_hint: Annotated[
        str | None, typer.Option("--email", help="Optional corporate email pre-filled in login.")
    ] = None,
    tenant_id: Annotated[str | None, typer.Option(help="Override SHAREPOINT_TENANT_ID.")] = None,
    client_id: Annotated[str | None, typer.Option(help="Override SHAREPOINT_CLIENT_ID.")] = None,
) -> None:
    """Open Microsoft login window and store the resulting token cache encrypted via DPAPI."""
    root = find_project_root()
    settings, _ = load_settings(root)
    store = resolve_token_store(root, settings.sharepoint_token_cache)

    scope_list = (
        [
            s.strip()
            if s.strip().startswith("https://")
            else f"https://graph.microsoft.com/{s.strip()}"
            for s in scopes.split(",")
            if s.strip()
        ]
        if scopes
        else None
    )

    try:
        result = acquire_delegated_token(
            tenant_id=tenant_id or settings.sharepoint_tenant_id,
            client_id=client_id or settings.sharepoint_client_id,
            store=store,
            scopes=scope_list,
            method=method,
            allow_prompt=True,
            login_hint=login_hint,
        )
    except (PbiCliError, Exception) as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(code=1) from exc

    claims = result.get("id_token_claims") or {}
    user = (
        claims.get("preferred_username")
        or claims.get("upn")
        or claims.get("name")
        or "signed-in"
    )
    granted = ", ".join(result.get("scope", "").split())
    console.print(f"[green]Signed in as:[/green] {escape(str(user))}")
    console.print(f"Cache backend: [cyan]{store.backend_name}[/cyan]")
    console.print(f"Cache path:    {store.path}")
    if granted:
        console.print(f"Scopes:        [dim]{escape(granted)}[/dim]")


@auth_app.command("status")
def auth_status() -> None:
    """Show Microsoft 365 login status and DPAPI token cache details (never prints secrets)."""
    root = find_project_root()
    settings, _ = load_settings(root)
    store = resolve_token_store(root, settings.sharepoint_token_cache)

    console.print(f"Cache backend: [cyan]{store.backend_name}[/cyan]")
    console.print(f"Cache path:    {store.path}")
    console.print(
        f"Entra config:  tenant={'set' if settings.sharepoint_tenant_id else 'missing'}, "
        f"client_id={'set' if settings.sharepoint_client_id else 'missing'}"
    )

    if not store.exists():
        console.print("[yellow]Status: not signed in (no cached token).[/yellow]")
        console.print("Run [cyan]pbi auth login[/cyan] to open the Microsoft login window.")
        return

    try:
        raw = store.load_text() or "{}"
        data = json.loads(raw)
    except Exception as exc:
        console.print(f"[red]Failed to decrypt/read token cache:[/red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc

    accounts = list((data.get("Account") or {}).values())
    refresh_count = len(data.get("RefreshToken") or {})
    if not accounts:
        console.print(
            "[yellow]Status: cache file exists but contains no signed-in account.[/yellow]"
        )
        return

    tbl = Table(title="Cached Microsoft Accounts")
    tbl.add_column("Username", style="cyan")
    tbl.add_column("Tenant / Realm")
    tbl.add_column("Environment", style="dim")
    for acc in accounts:
        tbl.add_row(
            str(acc.get("username", "?")),
            str(acc.get("realm", "?")),
            str(acc.get("environment", "?")),
        )
    console.print(tbl)
    console.print(f"Refresh tokens stored: [green]{refresh_count}[/green]")


@auth_app.command("logout")
def auth_logout() -> None:
    """Delete the local DPAPI-encrypted Microsoft token cache."""
    root = find_project_root()
    settings, _ = load_settings(root)
    store = resolve_token_store(root, settings.sharepoint_token_cache)
    if store.clear():
        console.print(f"[green]Signed out and removed token cache:[/green] {store.path}")
    else:
        console.print("[yellow]No cached token file found.[/yellow]")
