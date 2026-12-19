"""`pbi ui` — launch the 100% local web UI bound strictly to 127.0.0.1."""

from __future__ import annotations

import errno
from typing import Annotated

import typer
from rich.console import Console
from rich.panel import Panel

from pbi_cli.config import find_project_root
from pbi_cli.ui.server import create_ui_server

console = Console()


def launch_ui(
    port: Annotated[
        int,
        typer.Option("--port", "-p", help="Local TCP port on 127.0.0.1 (0 picks any free port)."),
    ] = 8765,
    no_browser: Annotated[
        bool,
        typer.Option("--no-browser", help="Start the local server without opening a browser tab."),
    ] = False,
) -> None:
    """Launch the local browser UI for dropping files, running pipelines, and managing settings."""
    root = find_project_root()
    try:
        server = create_ui_server(root, port=port)
    except OSError as exc:
        if exc.errno in {errno.EADDRINUSE, 10048}:
            console.print(
                f"[red]Port 127.0.0.1:{port} jest już zajęty.[/red] "
                f"Uruchom na innym porcie, np. `pbi ui --port {port + 1}` lub `--port 0`."
            )
            raise typer.Exit(code=1) from exc
        raise

    url = f"http://127.0.0.1:{server.server_port}/"
    console.print(
        Panel.fit(
            f"[bold green]pbi-development — Lokalny Panel UI[/bold green]\n"
            f"Adres lokalny: [bold cyan]{url}[/bold cyan]\n"
            f"Workspace:     {root}\n"
            f"Bezpieczeństwo: tylko 127.0.0.1 + token sesyjny CSRF\n"
            f"[dim]Naciśnij Ctrl+C, aby zatrzymać serwer.[/dim]",
            border_style="cyan",
        )
    )

    if not no_browser:
        import threading
        import webbrowser

        threading.Timer(0.35, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        console.print("\n[yellow]Zatrzymano lokalny serwer UI.[/yellow]")
    finally:
        server.server_close()
