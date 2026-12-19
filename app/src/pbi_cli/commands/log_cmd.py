"""`pbi log` — inspect chronological local action logs and tool-usage statistics."""

from __future__ import annotations

import json
from typing import Annotated

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from pbi_cli.action_log import (
    action_log_path,
    clear_action_log,
    compute_action_stats,
    read_action_events,
)
from pbi_cli.config import find_project_root

console = Console()
log_app = typer.Typer(
    help="Inspect chronological local action logs and tool-usage analytics.",
    no_args_is_help=True,
)


@log_app.command("tail")
def log_tail(
    limit: Annotated[
        int, typer.Option("--limit", "-n", help="Maximum number of recent events to show.")
    ] = 30,
    tool: Annotated[
        str | None,
        typer.Option("--tool", "-t", help="Filter by tool name substring (e.g. pbi.run)."),
    ] = None,
    actor: Annotated[
        str | None,
        typer.Option(
            "--actor", "-a", help="Filter by actor or detail (e.g. agent, copilot, human)."
        ),
    ] = None,
    surface: Annotated[
        str | None, typer.Option("--surface", "-s", help="Filter by surface: cli, ui, or flow.")
    ] = None,
    status: Annotated[
        str | None, typer.Option("--status", help="Filter by status: ok, failed, interrupted.")
    ] = None,
    search: Annotated[
        str | None, typer.Option("--search", "-q", help="Free-text search across sanitized events.")
    ] = None,
    days: Annotated[
        int | None, typer.Option("--days", help="Only include events from the last N days.")
    ] = None,
    json_output: Annotated[
        bool, typer.Option("--json", help="Emit machine-readable JSON array.")
    ] = False,
) -> None:
    """Show recent recorded CLI and UI tool invocations chronologically."""
    root = find_project_root()
    events = read_action_events(
        root,
        limit=limit,
        tool=tool,
        actor=actor,
        surface=surface,
        status=status,
        search=search,
        since_days=days,
        newest_first=True,
    )

    if json_output:
        typer.echo(json.dumps(events, indent=2, ensure_ascii=False))
        return

    if not events:
        console.print(
            f"[yellow]Brak pasujących wpisów w logu akcji:[/yellow] {action_log_path(root)}",
            soft_wrap=True,
        )
        return

    tbl = Table(title=f"Action Log — ostatnie {len(events)} akcji (logs/actions/actions.jsonl)")
    tbl.add_column("Czas UTC", style="dim")
    tbl.add_column("Tool", style="cyan")
    tbl.add_column("Aktor")
    tbl.add_column("Pow.")
    tbl.add_column("Status")
    tbl.add_column("ms", justify="right")
    tbl.add_column("Szczegóły / Argumenty", overflow="fold")

    for ev in events:
        st = str(ev.get("status", "ok"))
        st_badge = (
            "[green]ok[/green]"
            if st == "ok"
            else ("[yellow]interrupted[/yellow]" if st == "interrupted" else "[red]failed[/red]")
        )
        ts_short = str(ev.get("timestamp_utc", ""))[5:19].replace("T", " ")
        actor_txt = str(ev.get("actor_detail") or ev.get("actor") or "")
        detail_parts: list[str] = []
        if ev.get("summary"):
            detail_parts.append(str(ev["summary"]))
        elif ev.get("args"):
            args_str = ", ".join(
                f"{k}={v}" for k, v in list(ev["args"].items())[:4] if v not in (None, "", False)
            )
            if args_str:
                detail_parts.append(args_str)
        if ev.get("error"):
            detail_parts.append(f"ERROR: {ev['error']}")

        tbl.add_row(
            ts_short,
            escape(str(ev.get("tool", ""))),
            escape(actor_txt),
            escape(str(ev.get("surface", ""))),
            st_badge,
            str(ev.get("duration_ms", 0)),
            escape(" | ".join(detail_parts)),
        )

    console.print(tbl)


@log_app.command("stats")
def log_stats(
    days: Annotated[
        int | None, typer.Option("--days", "-d", help="Analyze events from the last N days.")
    ] = None,
    json_output: Annotated[
        bool, typer.Option("--json", help="Emit machine-readable JSON analytics.")
    ] = False,
) -> None:
    """Show tool usage statistics, actor breakdown, error hotspots, and UNUSED tools."""
    from pbi_cli.main import collect_registered_tool_names, create_app

    root = find_project_root()
    registered = collect_registered_tool_names(create_app())
    stats = compute_action_stats(root, since_days=days, registered_tools=registered)

    if json_output:
        typer.echo(json.dumps(stats, indent=2, ensure_ascii=False))
        return

    period = f"ostatnie {days} dni" if days else "cała historia"
    console.print(
        f"[bold]Statystyki narzędzi ({period}):[/bold] "
        f"łącznie [cyan]{stats['total_calls']}[/cyan] akcji · "
        f"sukces [green]{stats['success_rate_pct']}%[/green] · "
        f"błędy [red]{stats['failed_calls']}[/red] · "
        f"agenci AI [magenta]{stats['agent_calls']}[/magenta] · "
        f"użyte narzędzia [cyan]{stats['unique_tools_used']}/{stats['total_catalog_tools']}[/cyan]"
    )

    if stats["tools"]:
        tbl = Table(title="Najczęściej używane narzędzia (MCP-style tool calls)")
        tbl.add_column("Tool", style="cyan")
        tbl.add_column("Kategoria", style="dim")
        tbl.add_column("Wywołania", justify="right")
        tbl.add_column("Sukces %", justify="right")
        tbl.add_column("Błędy", justify="right")
        tbl.add_column("Agenci", justify="right")
        tbl.add_column("Śr. ms", justify="right")
        tbl.add_column("Ostatnio (UTC)", style="dim")

        for row in stats["tools"]:
            err_cell = f"[red]{row['failed']}[/red]" if row["failed"] else "0"
            tbl.add_row(
                escape(row["tool"]),
                escape(row["category"]),
                str(row["calls"]),
                f"{row['success_rate_pct']}%",
                err_cell,
                str(row["agent_calls"]),
                str(row["avg_ms"]),
                str(row["last_used_utc"])[:19].replace("T", " "),
            )
        console.print(tbl)

    if stats["by_actor_detail"]:
        actors_txt = ", ".join(f"{k}: {v}" for k, v in stats["by_actor_detail"].items())
        surfaces_txt = ", ".join(f"{k}: {v}" for k, v in stats["by_surface"].items())
        console.print(f"\n[bold]Aktorzy:[/bold] {escape(actors_txt)}")
        console.print(f"[bold]Powierzchnie:[/bold] {escape(surfaces_txt)}")

    unused = stats["unused_tools"]
    if unused:
        console.print(
            f"\n[bold yellow]Nieużywane narzędzia ({len(unused)}):[/bold yellow] "
            + escape(", ".join(unused)),
            soft_wrap=True,
        )

    if stats["recent_errors"]:
        console.print("\n[bold red]Ostatnie błędy:[/bold red]")
        for err in stats["recent_errors"][:5]:
            ts = str(err.get("timestamp_utc", ""))[:19].replace("T", " ")
            console.print(
                f"  {ts} [cyan]{escape(str(err['tool']))}[/cyan] "
                f"({escape(str(err.get('actor', '')))}): "
                f"[red]{escape(str(err.get('error', '')))}[/red]",
                soft_wrap=True,
            )


@log_app.command("clear")
def log_clear(
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Confirm clearing the local action log file.")
    ] = False,
) -> None:
    """Clear the local `logs/actions/actions.jsonl` file."""
    root = find_project_root()
    if not yes:
        console.print(
            "[yellow]Podaj flagę `--yes`, aby wyczyścić lokalny plik logu akcji.[/yellow]"
        )
        raise typer.Exit(code=1)
    removed = clear_action_log(root)
    if removed:
        console.print(
            f"[green]Wyczyszczono log akcji:[/green] {action_log_path(root)}", soft_wrap=True
        )
    else:
        console.print("[dim]Plik logu akcji jeszcze nie istnieje.[/dim]")
