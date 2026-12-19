"""Root Typer application for `pbi` with automatic plugin discovery."""

from __future__ import annotations

import sys
from typing import Annotated

import typer

from pbi_cli import __version__
from pbi_cli.commands.auth_cmd import auth_app
from pbi_cli.commands.db_cmd import db_app
from pbi_cli.commands.diff_cmd import diff_files
from pbi_cli.commands.doctor import doctor
from pbi_cli.commands.flow_cmd import flow_app
from pbi_cli.commands.init_report import init_report
from pbi_cli.commands.inspect_cmd import inspect_file
from pbi_cli.commands.join_cmd import join_files
from pbi_cli.commands.list_cmd import list_items
from pbi_cli.commands.pbip_cmd import pbip_app
from pbi_cli.commands.profile_cmd import profile_data
from pbi_cli.commands.run import run
from pbi_cli.commands.schema_cmd import export_schema
from pbi_cli.commands.sharepoint_cmd import sharepoint_app
from pbi_cli.commands.transform_cmd import transform_file
from pbi_cli.commands.ui_cmd import launch_ui
from pbi_cli.commands.validate_cmd import validate
from pbi_cli.config import find_project_root
from pbi_cli.registry import discover_plugins


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"pbi {__version__}")
        raise typer.Exit()


def create_app() -> typer.Typer:
    """Build the `pbi` Typer app and attach built-in commands plus plugins."""
    app = typer.Typer(
        name="pbi",
        help="Extensible CLI for automating Power BI data preparation and report workflows.",
        no_args_is_help=True,
        rich_markup_mode="rich",
    )

    @app.callback()
    def _root(
        version: Annotated[
            bool,
            typer.Option("--version", "-V", callback=_version_callback, is_eager=True),
        ] = False,
    ) -> None:
        """Power BI development toolkit."""

    app.command("doctor")(doctor)
    app.command("list")(list_items)
    app.command("inspect")(inspect_file)
    app.command("init")(init_report)
    app.command("validate")(validate)
    app.command("run")(run)
    app.command("transform")(transform_file)
    app.command("join")(join_files)
    app.command("diff")(diff_files)
    app.command("profile")(profile_data)
    app.command("schema")(export_schema)
    app.command("ui")(launch_ui)
    app.add_typer(auth_app, name="auth")
    app.add_typer(db_app, name="db")
    app.add_typer(flow_app, name="flow")
    app.add_typer(pbip_app, name="pbip")
    app.add_typer(sharepoint_app, name="sharepoint")

    discover_plugins(find_project_root(), app=app)
    return app


app = create_app()


def main() -> None:
    """Console script entry point."""
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            reconfigure = getattr(stream, "reconfigure", None)
            if callable(reconfigure):
                reconfigure(encoding="utf-8", errors="replace")
    create_app()()


if __name__ == "__main__":
    main()
