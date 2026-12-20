"""`pbi log` — inspect chronological local action logs and tool-usage statistics."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import polars as pl
import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from pbi_cli.action_log import (
    action_log_path,
    clear_action_log,
    compute_action_stats,
    read_action_events,
    tool_stats_path,
)
from pbi_cli.config import find_project_root, load_settings
from pbi_cli.context import RunContext
from pbi_cli.diagnostics import write_diagnostic_dump
from pbi_cli.io_utils import resolve_path
from pbi_cli.writers.builtin import write_csv, write_xlsx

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
        int | None,
        typer.Option(
            "--days",
            "-d",
            help="Analyze only events from the last N days (omit for permanent lifetime stats).",
        ),
    ] = None,
    dormant_days: Annotated[
        int,
        typer.Option(
            "--dormant-days",
            help="Flag previously used tools not invoked for at least N days.",
        ),
    ] = 30,
    export: Annotated[
        Path | None,
        typer.Option(
            "--export",
            "-o",
            help="Optional XLSX or CSV output path to export tool-usage stats (e.g. for Power BI).",
        ),
    ] = None,
    json_output: Annotated[
        bool, typer.Option("--json", help="Emit machine-readable JSON analytics.")
    ] = False,
) -> None:
    """Show permanent tool usage statistics, monthly trends, dormant & UNUSED tools."""
    from pbi_cli.main import collect_registered_tool_names, create_app

    root = find_project_root()
    registered = collect_registered_tool_names(create_app())
    stats = compute_action_stats(
        root,
        since_days=days,
        registered_tools=registered,
        dormant_days=dormant_days,
    )

    if export is not None:
        all_rows = [
            {
                "tool": r["tool"],
                "category": r["category"],
                "status": "used",
                "calls": r["calls"],
                "ok": r["ok"],
                "failed": r["failed"],
                "success_rate_pct": r["success_rate_pct"],
                "agent_calls": r["agent_calls"],
                "human_calls": r["human_calls"],
                "automation_calls": r["automation_calls"],
                "avg_ms": r["avg_ms"],
                "first_used_utc": r["first_used_utc"],
                "last_used_utc": r["last_used_utc"],
                "days_since_last_used": r["days_since_last_used"],
            }
            for r in stats["tools"]
        ] + [
            {
                "tool": t,
                "category": t.split(".")[1] if "." in t else "other",
                "status": "unused",
                "calls": 0,
                "ok": 0,
                "failed": 0,
                "success_rate_pct": 0.0,
                "agent_calls": 0,
                "human_calls": 0,
                "automation_calls": 0,
                "avg_ms": 0.0,
                "first_used_utc": "",
                "last_used_utc": "",
                "days_since_last_used": None,
            }
            for t in stats["unused_tools"]
        ]
        df = pl.DataFrame(all_rows)
        dest = resolve_path(export, root)
        settings, env = load_settings(root)
        ctx = RunContext(
            project_root=root,
            pipeline_dir=root,
            pipeline_name="log_stats",
            run_id="log_stats",
            settings=settings,
            env=env,
        )
        if dest.suffix.lower() == ".csv":
            write_csv(df, dest, ctx, separator=";", encoding="utf-8-sig")
        else:
            if dest.suffix.lower() != ".xlsx":
                dest = dest.with_suffix(".xlsx")
            write_xlsx(df, dest, ctx, sheet_name="tool_stats", table_name="tool_stats")
        if not json_output:
            console.print(
                f"[green]Wyeksportowano statystyki narzędzi:[/green] {dest}", soft_wrap=True
            )

    if json_output:
        typer.echo(json.dumps(stats, indent=2, ensure_ascii=False))
        return

    since_txt = str(stats.get("tracking_since_utc") or "")[:10]
    period = (
        f"ostatnie {days} dni"
        if days
        else (f"stałe statystyki od {since_txt}" if since_txt else "stałe statystyki")
    )
    console.print(
        f"[bold]Statystyki narzędzi ({period}):[/bold] "
        f"łącznie [cyan]{stats['total_calls']}[/cyan] akcji · "
        f"sukces [green]{stats['success_rate_pct']}%[/green] · "
        f"błędy [red]{stats['failed_calls']}[/red] · "
        f"agenci AI [magenta]{stats['agent_calls']}[/magenta] · "
        f"użyte narzędzia [cyan]{stats['unique_tools_used']}/{stats['total_catalog_tools']}[/cyan]"
    )

    if stats["tools"]:
        tbl = Table(title="Najczęściej używane narzędzia (stały rejestr tool_stats.json)")
        tbl.add_column("Tool", style="cyan")
        tbl.add_column("Kategoria", style="dim")
        tbl.add_column("Wywołania", justify="right")
        tbl.add_column("Sukces %", justify="right")
        tbl.add_column("Błędy", justify="right")
        tbl.add_column("Agenci", justify="right")
        tbl.add_column("Śr. ms", justify="right")
        tbl.add_column("Ostatnio", style="dim")

        for row in stats["tools"]:
            err_cell = f"[red]{row['failed']}[/red]" if row["failed"] else "0"
            d_ago = row.get("days_since_last_used")
            last_str = str(row["last_used_utc"])[:10]
            if d_ago is not None:
                last_str = f"{last_str} ({d_ago}d)"
            tbl.add_row(
                escape(row["tool"]),
                escape(row["category"]),
                str(row["calls"]),
                f"{row['success_rate_pct']}%",
                err_cell,
                str(row["agent_calls"]),
                str(row["avg_ms"]),
                last_str,
            )
        console.print(tbl)

    if stats.get("by_month"):
        months_txt = ", ".join(
            f"{m}: {d['calls']} (agenci: {d.get('agent_calls', 0)})"
            for m, d in stats["by_month"].items()
        )
        console.print(f"\n[bold]Miesiące:[/bold] {escape(months_txt)}", soft_wrap=True)

    if stats["by_actor_detail"]:
        actors_txt = ", ".join(f"{k}: {v}" for k, v in stats["by_actor_detail"].items())
        surfaces_txt = ", ".join(f"{k}: {v}" for k, v in stats["by_surface"].items())
        console.print(f"[bold]Aktorzy:[/bold] {escape(actors_txt)}")
        console.print(f"[bold]Powierzchnie:[/bold] {escape(surfaces_txt)}")

    dormant = stats.get("dormant_tools") or []
    if dormant:
        dormant_txt = ", ".join(
            f"{d['tool']} ({d['days_since_last_used']}d temu)" for d in dormant
        )
        console.print(
            f"\n[bold yellow]Dawno nieużywane (>= {dormant_days} dni):[/bold yellow] "
            + escape(dormant_txt),
            soft_wrap=True,
        )

    unused = stats["unused_tools"]
    if unused:
        console.print(
            f"\n[bold yellow]Nigdy nieużywane narzędzia ({len(unused)}):[/bold yellow] "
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
    reset_stats: Annotated[
        bool,
        typer.Option(
            "--reset-stats",
            help="Also reset permanent cumulative `tool_stats.json` (kept intact by default).",
        ),
    ] = False,
) -> None:
    """Clear `actions.jsonl` (preserves permanent `tool_stats.json` unless `--reset-stats`)."""
    root = find_project_root()
    if not yes:
        console.print(
            "[yellow]Podaj flagę `--yes`, aby wyczyścić szczegółowy dziennik akcji.[/yellow]"
        )
        raise typer.Exit(code=1)
    removed = clear_action_log(root, reset_stats=reset_stats)
    if removed:
        console.print(
            f"[green]Wyczyszczono dziennik akcji:[/green] {action_log_path(root)}", soft_wrap=True
        )
        if reset_stats:
            console.print(
                f"[yellow]Zresetowano też stałe statystyki:[/yellow] {tool_stats_path(root)}",
                soft_wrap=True,
            )
        else:
            console.print(
                f"[dim]Stałe statystyki użycia narzędzi zachowano w: {tool_stats_path(root)}[/dim]",
                soft_wrap=True,
            )
    else:
        console.print("[dim]Plik logu akcji jeszcze nie istnieje.[/dim]")


@log_app.command("dump")
def log_dump(
    limit: Annotated[
        int,
        typer.Option("--limit", "-n", help="Number of recent chronological actions to include."),
    ] = 40,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Optional output path (defaults to `logs/diagnostics/diag_<timestamp>.md|json`).",
        ),
    ] = None,
    json_output: Annotated[
        bool, typer.Option("--json", help="Generate JSON dump instead of Markdown.")
    ] = False,
    stdout: Annotated[
        bool,
        typer.Option(
            "--stdout",
            help="Print full dump to stdout (e.g. `pbi log dump --stdout | Set-Clipboard`).",
        ),
    ] = False,
    no_e2e_probe: Annotated[
        bool,
        typer.Option("--no-e2e-probe", help="Skip the read-only Power BI Desktop E2E probe."),
    ] = False,
) -> None:
    """Create a secret-free diagnostic dump (environment, E2E probe, errors, recent actions)."""
    from pbi_cli.main import collect_registered_tool_names, create_app

    root = find_project_root()
    registered = collect_registered_tool_names(create_app())
    dest_opt = resolve_path(output, root) if output is not None else None
    fmt = "json" if json_output else "markdown"

    if not stdout:
        console.print("[bold]Generowanie zrzutu diagnostycznego (krok po kroku):[/bold]")

    def _progress(msg: str) -> None:
        if not stdout:
            console.print(f"  [dim]•[/dim] {escape(msg)}", soft_wrap=True)

    dest, dump, content = write_diagnostic_dump(
        root,
        fmt=fmt,
        output_path=dest_opt,
        limit=limit,
        include_e2e_probe=not no_e2e_probe,
        registered_tools=registered,
        on_progress=_progress,
    )

    if stdout:
        typer.echo(content)
        return

    fails = len(dump.get("recent_failures") or [])
    acts = len(dump.get("recent_actions") or [])
    readiness = dump.get("readiness") or {}
    warns = readiness.get("warnings") or []

    console.print(
        f"\n[green]Wygenerowano zrzut diagnostyczny ({fmt}):[/green] {dest}",
        soft_wrap=True,
    )
    console.print(
        f"Zawiera: wymagania Windows ({readiness.get('ok_count', 0)} OK, "
        f"[yellow]{len(warns)} ostrzeżeń[/yellow]), sondę E2E, [cyan]{acts}[/cyan] akcji i "
        f"[red]{fails}[/red] błędów (zero haseł, tokenów, danych i nazwy użytkownika)."
    )
    if warns:
        console.print(
            "\n[bold yellow]Zalecane kroki konfiguracji "
            "(ostrzeżenia — nie blokują pracy):[/bold yellow]"
        )
        for w in warns:
            console.print(
                f"  [yellow]![/yellow] [bold]{escape(str(w['title']))}[/bold]: "
                f"{escape(str(w['summary']))}",
                soft_wrap=True,
            )
            if w.get("action"):
                console.print(
                    f"      [dim]↳ Jak naprawić: {escape(str(w['action']))}[/dim]",
                    soft_wrap=True,
                )
    console.print(
        "\n[dim]Wskazówka (Windows PowerShell): "
        "`pbi log dump --stdout | Set-Clipboard` kopiuje zrzut prosto do schowka, "
        "aby wkleić go do czatu.[/dim]",
        soft_wrap=True,
    )
