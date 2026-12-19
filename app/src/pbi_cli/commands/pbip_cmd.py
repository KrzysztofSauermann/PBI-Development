"""`pbi pbip` — inspect, validate, parameterize, and sync tables in Power BI Projects (`.pbip`)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from pbi_cli.config import find_project_root, resolve_app_subdir
from pbi_cli.context import PbiCliError
from pbi_cli.pbip import (
    add_table_from_file,
    inspect_pbip,
    resolve_pbip_dir,
    scaffold_pbip,
    set_pbip_parameter,
    validate_pbip,
)
from pbi_cli.reporting import format_missing_input_message, print_generated_files

console = Console()
pbip_app = typer.Typer(
    help="Manage Power BI Projects (.pbip — TMDL + PBIR) for agent-assisted report building.",
    no_args_is_help=True,
)


@pbip_app.command("init")
def pbip_init(
    report: Annotated[str, typer.Argument(help="Report slug under `app/reports/<report>/pbip/`.")],
    data_root: Annotated[
        str | None,
        typer.Option("--data-root", help="Initial `pDataRoot` Power Query parameter value."),
    ] = None,
    force: Annotated[bool, typer.Option(help="Overwrite existing `.pbip` files.")] = False,
) -> None:
    """Create a starter `.pbip` (TMDL + PBIR) project inside `app/reports/<report>/pbip/`."""
    root = find_project_root()
    pbip_dir = resolve_app_subdir(root, "reports") / report / "pbip"
    template_dir = resolve_app_subdir(root, "templates") / "pbip-base"
    default_root = data_root or str((root / "data" / "03_curated").resolve())
    try:
        pbip_file = scaffold_pbip(
            pbip_dir,
            report,
            data_root=default_root,
            template_dir=template_dir if template_dir.is_dir() else None,
            force=force,
        )
    except PbiCliError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]", soft_wrap=True)
        raise typer.Exit(code=1) from exc

    console.print(f"[green]Utworzono projekt Power BI (.pbip — TMDL + PBIR):[/green] {pbip_file}")
    console.print(
        "Otwórz w Power BI Desktop (Windows) → Odśwież → Opublikuj lub Plik → Zapisz jako `.pbix`."
    )


@pbip_app.command("inspect")
def pbip_inspect(
    target: Annotated[str, typer.Argument(help="Report name or path to `.pbip` file/folder.")],
) -> None:
    """Inspect semantic model tables, measures, parameters, relationships, and PBIR pages."""
    root = find_project_root()
    try:
        pbip_dir = resolve_pbip_dir(target, root)
        info = inspect_pbip(pbip_dir)
    except (PbiCliError, Exception) as exc:
        console.print(f"[red]{escape(str(exc))}[/red]", soft_wrap=True)
        raise typer.Exit(code=1) from exc

    console.print(f"[bold]PBIP:[/bold] {info['pbip_file']}", soft_wrap=True)
    console.print(f"Model:  {info['semantic_model_dir']}", soft_wrap=True)
    console.print(f"Report: {info['report_dir']}", soft_wrap=True)

    if info["parameters"]:
        p_tbl = Table(title="Power Query Parameters")
        p_tbl.add_column("Name", style="cyan")
        p_tbl.add_column("Value", overflow="fold")
        for p in info["parameters"]:
            p_tbl.add_row(p["name"], escape(p["value"]))
        console.print(p_tbl)

    t_tbl = Table(title=f"Semantic Model Tables ({len(info['tables'])})")
    t_tbl.add_column("Table", style="cyan")
    t_tbl.add_column("Columns", justify="right")
    t_tbl.add_column("Measures", justify="right")
    t_tbl.add_column("Measure Names", style="dim", overflow="fold")
    for t in info["tables"]:
        t_tbl.add_row(
            t["name"],
            str(len(t["columns"])),
            str(len(t["measures"])),
            ", ".join(t["measures"][:6]) or "-",
        )
    console.print(t_tbl)

    if info["relationships"]:
        r_tbl = Table(title=f"Relationships ({len(info['relationships'])})")
        r_tbl.add_column("From", style="cyan")
        r_tbl.add_column("To", style="green")
        for r in info["relationships"]:
            r_tbl.add_row(r["from"], r["to"])
        console.print(r_tbl)

    pg_tbl = Table(title=f"Report Pages ({len(info['pages'])})")
    pg_tbl.add_column("Page ID", style="dim")
    pg_tbl.add_column("Display Name", style="cyan")
    pg_tbl.add_column("Visuals", justify="right")
    for pg in info["pages"]:
        pg_tbl.add_row(pg["id"], pg["displayName"], str(len(pg["visuals"])))
    console.print(pg_tbl)


@pbip_app.command("validate")
def pbip_validate(
    target: Annotated[str, typer.Argument(help="Report name or path to `.pbip` file/folder.")],
) -> None:
    """Validate `.pbip` wiring, PBIR JSON syntax, TMDL tab indentation, and table refs."""
    root = find_project_root()
    try:
        pbip_dir = resolve_pbip_dir(target, root)
    except PbiCliError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]", soft_wrap=True)
        raise typer.Exit(code=1) from exc

    errors, warnings = validate_pbip(pbip_dir)
    if errors:
        console.print(f"[red]FAIL[/red] {pbip_dir}")
        for err in errors:
            console.print(f"  [red]✗[/red] {escape(err)}", soft_wrap=True)
    else:
        console.print(f"[green]OK[/green]   {pbip_dir}")
    for warn in warnings:
        console.print(f"  [yellow]![/yellow] {escape(warn)}", soft_wrap=True)

    if errors:
        raise typer.Exit(code=1)


@pbip_app.command("set-param")
def pbip_set_param(
    target: Annotated[str, typer.Argument(help="Report name or path to `.pbip` file/folder.")],
    name: Annotated[
        str, typer.Argument(help="Parameter name in `expressions.tmdl` (e.g. pDataRoot).")
    ],
    value: Annotated[str, typer.Argument(help="New text value for the parameter.")],
) -> None:
    """Safely update a Power Query parameter inside `expressions.tmdl`."""
    root = find_project_root()
    try:
        pbip_dir = resolve_pbip_dir(target, root)
        expr_path = set_pbip_parameter(pbip_dir, name, value)
    except (PbiCliError, Exception) as exc:
        console.print(f"[red]{escape(str(exc))}[/red]", soft_wrap=True)
        raise typer.Exit(code=1) from exc

    console.print(f"[green]Zaktualizowano parametr[/green] `{name}` = `{escape(value)}`")
    print_generated_files(console, [expr_path])


@pbip_app.command("add-table")
def pbip_add_table(
    target: Annotated[str, typer.Argument(help="Report name or path to `.pbip` file/folder.")],
    source_file: Annotated[
        Path, typer.Argument(help="Curated Excel/CSV/Parquet file to register as a TMDL table.")
    ],
    table_name: Annotated[
        str | None, typer.Option("--name", "-n", help="Model table name (defaults to file stem).")
    ] = None,
    sheet: Annotated[str | None, typer.Option("--sheet", help="Excel sheet name or index.")] = None,
    excel_table: Annotated[
        str | None, typer.Option("--excel-table", help="Named Excel Table in the workbook.")
    ] = None,
    separator: Annotated[str, typer.Option("--sep", help="CSV delimiter.")] = ";",
    force: Annotated[bool, typer.Option(help="Overwrite existing `.tmdl` table file.")] = False,
) -> None:
    """Generate a valid TMDL table + Power Query M partition from a curated XLSX/CSV/Parquet."""
    root = find_project_root()
    src = source_file.expanduser()
    resolved_src = src.resolve() if src.is_absolute() else (Path.cwd() / src).resolve()
    if not resolved_src.is_file():
        alt = (root / src).resolve()
        if alt.is_file():
            resolved_src = alt
        else:
            console.print(
                f"[red]{escape(format_missing_input_message(source_file, root))}[/red]",
                soft_wrap=True,
            )
            raise typer.Exit(code=1)

    try:
        pbip_dir = resolve_pbip_dir(target, root)
        tmdl_path, col_count = add_table_from_file(
            pbip_dir,
            resolved_src,
            root,
            table_name=table_name,
            sheet_name=sheet,
            excel_table=excel_table,
            separator=separator,
            force=force,
        )
    except (PbiCliError, Exception) as exc:
        console.print(f"[red]{escape(str(exc))}[/red]", soft_wrap=True)
        raise typer.Exit(code=1) from exc

    console.print(
        f"[green]Dodano tabelę TMDL:[/green] `{tmdl_path.stem}` ({col_count} kolumn, "
        "zarejestrowana w `model.tmdl`)."
    )
    print_generated_files(console, [tmdl_path])
