"""`pbi e2e` — optional, non-blocking local Power BI Desktop E2E tests & manual checklists."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from pbi_cli.action_log import record_action_detail
from pbi_cli.config import find_project_root
from pbi_cli.context import PbiCliError
from pbi_cli.e2e import (
    DEFAULT_CDP_PORT,
    build_manual_checklist,
    launch_pbi_desktop_for_e2e,
    probe_e2e_environment,
    run_dax_e2e,
    run_ui_e2e,
    scaffold_e2e_tests,
)
from pbi_cli.reporting import print_generated_files

console = Console()
e2e_app = typer.Typer(
    help=(
        "Optional, non-blocking E2E checks for local Power BI Desktop "
        "(probe, live DAX via msmdsrv, Playwright WebView2 CDP / pywinauto, manual checklist)."
    ),
    no_args_is_help=True,
)


def _status_badge(status: str) -> str:
    if status in {"ready", "passed", "ok"}:
        return f"[green]{status}[/green]"
    if status in {
        "needs_open_desktop",
        "needs_cdp_launch",
        "needs_package",
        "basic_exact_only",
        "skipped",
    }:
        return f"[yellow]{status}[/yellow]"
    return f"[red]{status}[/red]"


def _print_checklist(checklist: dict[str, object]) -> None:
    console.print(
        f"\n[bold]Ręczna checklista wizualna dla `{escape(str(checklist['report']))}`:[/bold]"
    )
    pages = checklist.get("pages") or []
    if isinstance(pages, list) and pages:
        for pg in pages:
            if not isinstance(pg, dict):
                continue
            mark = " [yellow](zmieniona od HEAD!)[/yellow]" if pg.get("changed_since_head") else ""
            console.print(
                f"  • Strona [cyan]{escape(str(pg['name']))}[/cyan] "
                f"({pg.get('visuals_count', 0)} wizualizacji){mark}"
            )
    steps = checklist.get("steps") or []
    if isinstance(steps, list):
        for i, step in enumerate(steps, start=1):
            console.print(f"  {i}. {escape(str(step))}", soft_wrap=True)


@e2e_app.command("probe")
def e2e_probe(
    cdp_port: Annotated[
        int, typer.Option("--cdp-port", help="WebView2 remote debugging port to check.")
    ] = DEFAULT_CDP_PORT,
    json_output: Annotated[
        bool, typer.Option("--json", help="Emit machine-readable JSON diagnostics.")
    ] = False,
) -> None:
    """Inspect local Windows/Power BI Desktop E2E readiness (read-only, never blocks)."""
    root = find_project_root()
    info = probe_e2e_environment(root, cdp_port=cdp_port, check_cdp=True)

    record_action_detail(
        summary=(
            f"E2E probe ({info['platform']}): "
            f"dax={info['capabilities']['dax_live']['status']}, "
            f"playwright={info['capabilities']['ui_playwright_cdp']['status']}, "
            f"pywinauto={info['capabilities']['ui_pywinauto']['status']}"
        ),
        metrics={
            "platform": info["platform"],
            "pbi_desktop_found": bool(info["pbi_desktop_exe"]),
            "adomd_dll_found": bool(info["adomd_dll"]),
            "live_msmdsrv_count": len(info["live_msmdsrv_ports"]),
            "cdp_reachable": bool(info["webview2_cdp"].get("reachable")),
            "packages": info["packages"],
            "capabilities": {k: v["status"] for k, v in info["capabilities"].items()},
        },
    )

    if json_output:
        typer.echo(json.dumps(info, indent=2, ensure_ascii=False))
        return

    console.print(
        f"[bold]Diagnostyka opcjonalnego E2E[/bold] ({escape(info['platform_detail'])})",
        soft_wrap=True,
    )
    console.print(f"PBIDesktop.exe:  {escape(info['pbi_desktop_exe'] or 'nie wykryto')}")
    console.print(f"AdomdClient.dll: {escape(info['adomd_dll'] or 'nie wykryto')}")
    console.print(f"PowerShell:      {escape(info['powershell_exe'] or 'nie wykryto')}")
    ports_txt = (
        ", ".join(str(p) for p in info["live_msmdsrv_ports"])
        or "brak (PBI Desktop zamknięty)"
    )
    console.print(f"Aktywne porty msmdsrv: {ports_txt}")
    cdp = info["webview2_cdp"]
    cdp_txt = (
        f"[green]aktywny[/green] (port {cdp['port']}, {cdp.get('targets_count', 0)} celów)"
        if cdp.get("reachable")
        else f"[yellow]niedostępny[/yellow] (port {cdp['port']})"
    )
    console.print(f"WebView2 CDP:    {cdp_txt}")

    tbl = Table(title="Dostępne tryby E2E (100% opcjonalne)")
    tbl.add_column("Warstwa", style="cyan")
    tbl.add_column("Status")
    tbl.add_column("Szczegóły", overflow="fold")
    for cap_name, cap_info in info["capabilities"].items():
        tbl.add_row(cap_name, _status_badge(cap_info["status"]), escape(cap_info["reason"]))
    console.print(tbl)

    if info["recommendations"]:
        console.print("\n[bold]Rekomendacje:[/bold]")
        for rec in info["recommendations"]:
            console.print(f"  • {escape(rec)}", soft_wrap=True)


@e2e_app.command("init")
def e2e_init(
    report: Annotated[str, typer.Argument(help="Report slug under `app/reports/<report>/`.")],
    force: Annotated[bool, typer.Option(help="Overwrite existing E2E config files.")] = False,
) -> None:
    """Scaffold optional `tests/dax_assertions.yaml`, `ui_checks.yaml`, and manual checklist."""
    root = find_project_root()
    try:
        res = scaffold_e2e_tests(report, root, force=force)
    except PbiCliError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]", soft_wrap=True)
        raise typer.Exit(code=1) from exc

    record_action_detail(
        summary=(
            f"Scaffolded optional E2E tests for '{res['report']}' "
            f"({len(res['created'])} created)"
        ),
        outputs=res["created"],
        metrics={
            "tables_seeded": res["tables_seeded"],
            "measures_seeded": res["measures_seeded"],
            "pages_seeded": res["pages_seeded"],
        },
    )

    if res["created"]:
        console.print(
            f"[green]Utworzono opcjonalne pliki E2E dla raportu `{escape(res['report'])}`[/green] "
            f"(zainicjowano z `.pbip`: {res['tables_seeded']} tabel, "
            f"{res['measures_seeded']} miar, {res['pages_seeded']} stron)."
        )
        print_generated_files(console, [Path(p) for p in res["created"]])
    if res["skipped"]:
        console.print(
            "[dim]Pominięto istniejące pliki (użyj `--force`, aby nadpisać): "
            + ", ".join(Path(p).name for p in res["skipped"])
            + "[/dim]"
        )


@e2e_app.command("launch")
def e2e_launch(
    report: Annotated[str, typer.Argument(help="Report slug under `app/reports/<report>/`.")],
    cdp_port: Annotated[
        int, typer.Option("--cdp-port", help="WebView2 remote debugging port.")
    ] = DEFAULT_CDP_PORT,
    wait: Annotated[
        int, typer.Option("--wait", help="Seconds to wait for WebView2 CDP readiness.")
    ] = 8,
    json_output: Annotated[
        bool, typer.Option("--json", help="Emit machine-readable JSON result.")
    ] = False,
) -> None:
    """Launch Power BI Desktop on Windows with isolated WebView2 CDP args (best-effort)."""
    root = find_project_root()
    try:
        res = launch_pbi_desktop_for_e2e(report, root, cdp_port=cdp_port, wait_seconds=wait)
    except PbiCliError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]", soft_wrap=True)
        raise typer.Exit(code=1) from exc

    record_action_detail(
        summary=(
            f"E2E launch '{res['report']}': {res['status']} "
            f"(cdp={res.get('cdp_reachable', False)})"
        ),
        metrics={
            "status": res["status"],
            "cdp_port": cdp_port,
            "cdp_reachable": bool(res.get("cdp_reachable", False)),
        },
    )

    if json_output:
        typer.echo(json.dumps(res, indent=2, ensure_ascii=False))
        return

    if res["status"] == "skipped":
        console.print(f"[yellow][SKIPPED][/yellow] {escape(str(res['reason']))}", soft_wrap=True)
        return

    console.print(f"[green][OK][/green] {escape(str(res['note']))}", soft_wrap=True)
    if res.get("target_file"):
        console.print(f"Otwarty plik: [cyan]{escape(str(res['target_file']))}[/cyan]")


@e2e_app.command("dax")
def e2e_dax(
    report: Annotated[str, typer.Argument(help="Report slug under `app/reports/<report>/`.")],
    port: Annotated[
        int | None,
        typer.Option(
            "--port",
            "-p",
            help="Explicit local msmdsrv TCP port (auto-detected if omitted).",
        ),
    ] = None,
    assertions: Annotated[
        Path | None,
        typer.Option("--assertions", "-a", help="Custom `dax_assertions.yaml` path."),
    ] = None,
    timeout: Annotated[
        int, typer.Option("--timeout", help="Per-query DAX timeout in seconds.")
    ] = 30,
    require: Annotated[
        bool,
        typer.Option(
            "--require",
            help="Exit with code 2 when skipped/unavailable (default: exit 0 — non-blocking).",
        ),
    ] = False,
    json_output: Annotated[
        bool, typer.Option("--json", help="Emit machine-readable JSON results.")
    ] = False,
) -> None:
    """Run live DAX smoke tests & YAML assertions against an open Power BI Desktop report."""
    root = find_project_root()
    try:
        res = run_dax_e2e(
            report,
            root,
            port=port,
            assertions_path=assertions,
            timeout_sec=timeout,
        )
    except PbiCliError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]", soft_wrap=True)
        raise typer.Exit(code=1) from exc

    record_action_detail(
        summary=(
            f"E2E DAX '{res['report']}': {res['status']} "
            f"(passed={res['passed']}, failed={res['failed']}, planned={res['cases_planned']})"
        ),
        metrics={
            "status": res["status"],
            "port": res.get("port"),
            "cases_planned": res["cases_planned"],
            "passed": res["passed"],
            "failed": res["failed"],
            "reason": res.get("reason"),
        },
    )

    if json_output:
        typer.echo(json.dumps(res, indent=2, ensure_ascii=False))
    elif res["status"] == "skipped":
        console.print(
            f"[yellow][SKIPPED — tryb nieblokujący][/yellow] {escape(str(res['reason']))}",
            soft_wrap=True,
        )
        _print_checklist(res["manual_checklist"])
    else:
        badge = "[green]PASSED[/green]" if res["status"] == "passed" else "[red]FAILED[/red]"
        console.print(
            f"{badge} E2E DAX `{escape(res['report'])}` (port {res.get('port')}): "
            f"{res['passed']}/{res['cases_planned']} OK, {res['failed']} błędów."
        )
        tbl = Table(title=f"Wyniki DAX E2E — {res['report']}")
        tbl.add_column("Test", style="cyan")
        tbl.add_column("Typ", style="dim")
        tbl.add_column("Wynik")
        tbl.add_column("ms", justify="right")
        tbl.add_column("Szczegóły", overflow="fold")
        for row in res["results"]:
            st = "[green]OK[/green]" if row["passed"] else "[red]FAIL[/red]"
            tbl.add_row(
                escape(str(row["name"])),
                escape(str(row["kind"])),
                st,
                str(row.get("duration_ms", 0)),
                escape(str(row["detail"])),
            )
        console.print(tbl)

    if res["status"] == "failed":
        raise typer.Exit(code=1)
    if res["status"] == "skipped" and require:
        raise typer.Exit(code=2)


@e2e_app.command("ui")
def e2e_ui(
    report: Annotated[str, typer.Argument(help="Report slug under `app/reports/<report>/`.")],
    mode: Annotated[
        str,
        typer.Option(
            "--mode", "-m", help="UI runner mode: auto, playwright, pywinauto, or manual."
        ),
    ] = "auto",
    cdp_port: Annotated[
        int, typer.Option("--cdp-port", help="WebView2 CDP port for Playwright mode.")
    ] = DEFAULT_CDP_PORT,
    threshold: Annotated[
        float | None,
        typer.Option(
            "--threshold",
            help="Max allowed visual diff percentage (default from YAML or 1.0%).",
        ),
    ] = None,
    update_baseline: Annotated[
        bool,
        typer.Option(
            "--update-baseline",
            help="Overwrite baseline PNG screenshots with current captures.",
        ),
    ] = False,
    require: Annotated[
        bool,
        typer.Option(
            "--require",
            help=(
                "Exit with code 2 when UI automation is unavailable "
                "(default: exit 0 + manual checklist)."
            ),
        ),
    ] = False,
    json_output: Annotated[
        bool, typer.Option("--json", help="Emit machine-readable JSON results.")
    ] = False,
) -> None:
    """Run optional UI/visual checks (Playwright WebView2 CDP -> pywinauto -> manual checklist)."""
    root = find_project_root()
    try:
        res = run_ui_e2e(
            report,
            root,
            mode=mode,
            cdp_port=cdp_port,
            threshold_pct=threshold,
            update_baseline=update_baseline,
        )
    except PbiCliError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]", soft_wrap=True)
        raise typer.Exit(code=1) from exc

    record_action_detail(
        summary=f"E2E UI '{res['report']}' (mode={res['mode']}): {res['status']}",
        metrics={
            "mode": res["mode"],
            "status": res["status"],
            "passed": res.get("passed", 0),
            "failed": res.get("failed", 0),
            "reason": res.get("reason"),
        },
    )

    if json_output:
        typer.echo(json.dumps(res, indent=2, ensure_ascii=False))
    elif res["status"] == "skipped":
        console.print(
            f"[yellow][SKIPPED — tryb nieblokujący ({escape(res['mode'])})][/yellow] "
            f"{escape(str(res.get('reason', '')))}",
            soft_wrap=True,
        )
        if res.get("manual_checklist"):
            _print_checklist(res["manual_checklist"])
    else:
        badge = "[green]PASSED[/green]" if res["status"] == "passed" else "[red]FAILED[/red]"
        console.print(
            f"{badge} E2E UI `{escape(res['report'])}` ({escape(res['mode'])}): "
            f"{res.get('passed', 0)} OK, {res.get('failed', 0)} błędów."
        )
        for pg in res.get("pages", []):
            p_badge = "[green]OK[/green]" if pg["passed"] else "[red]FAIL[/red]"
            console.print(f"  {p_badge} {escape(str(pg['page']))}")
            if pg.get("visual_diff"):
                console.print(
                    f"     [dim]Visual diff: {escape(str(pg['visual_diff']['detail']))}[/dim]"
                )
            for err in pg.get("errors", []):
                console.print(f"     [red]✗[/red] {escape(str(err))}", soft_wrap=True)

    if res["status"] == "failed":
        raise typer.Exit(code=1)
    if res["status"] == "skipped" and require:
        raise typer.Exit(code=2)


@e2e_app.command("checklist")
def e2e_checklist(
    report: Annotated[str, typer.Argument(help="Report slug under `app/reports/<report>/`.")],
    json_output: Annotated[
        bool, typer.Option("--json", help="Emit machine-readable JSON checklist.")
    ] = False,
) -> None:
    """Print an offline manual visual verification checklist highlighting changes since HEAD."""
    root = find_project_root()
    try:
        checklist = build_manual_checklist(report, root)
    except PbiCliError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]", soft_wrap=True)
        raise typer.Exit(code=1) from exc

    record_action_detail(
        summary=(
            f"Generated manual checklist for '{checklist['report']}': "
            f"{len(checklist['pages'])} pages, {len(checklist['changed_pages'])} changed"
        ),
        metrics={
            "pages": len(checklist["pages"]),
            "changed_pages": len(checklist["changed_pages"]),
            "changed_measures": len(checklist["changed_measures"]),
            "static_regressions": checklist["static_regressions_count"],
        },
    )

    if json_output:
        typer.echo(json.dumps(checklist, indent=2, ensure_ascii=False))
        return

    _print_checklist(checklist)
