"""Root Typer application for `pbi` with automatic plugin discovery and MCP-style action logging."""

from __future__ import annotations

import sys
from typing import Annotated, Any

import typer
import typer.core

from pbi_cli import __version__
from pbi_cli.action_log import set_cli_actor_override, track_action
from pbi_cli.commands.auth_cmd import auth_app
from pbi_cli.commands.db_cmd import db_app
from pbi_cli.commands.diff_cmd import diff_files
from pbi_cli.commands.doctor import doctor
from pbi_cli.commands.e2e_cmd import e2e_app
from pbi_cli.commands.flow_cmd import flow_app
from pbi_cli.commands.init_report import init_report
from pbi_cli.commands.inspect_cmd import inspect_file
from pbi_cli.commands.join_cmd import join_files
from pbi_cli.commands.list_cmd import list_items
from pbi_cli.commands.log_cmd import log_app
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
from pbi_cli.reporting import set_compact_output_override

_SKIP_SELF_LOG_TOOLS = frozenset(
    {"pbi.log.tail", "pbi.log.stats", "pbi.log.clear", "pbi.log.dump", "pbi.pbip.hook"}
)


class ActionLoggingCommand(typer.core.TyperCommand):
    """Click/Typer leaf command wrapper recording every CLI call as an MCP-style action."""

    def invoke(self, ctx: typer.Context) -> Any:
        parts = [p for p in ctx.command_path.split() if p]
        if parts:
            parts[0] = "pbi"
        tool_name = ".".join(parts) if parts else f"pbi.{self.name or 'unknown'}"

        if tool_name in _SKIP_SELF_LOG_TOOLS:
            return super().invoke(ctx)

        root = find_project_root()
        with track_action(root, tool=tool_name, surface="cli", args=dict(ctx.params)):
            return super().invoke(ctx)


def _attach_action_logging(typer_app: typer.Typer) -> None:
    """Recursively equip all built-in and plugin leaf commands with `ActionLoggingCommand`."""
    for cmd_info in typer_app.registered_commands:
        if cmd_info.cls is None or cmd_info.cls is typer.core.TyperCommand:
            cmd_info.cls = ActionLoggingCommand
    for grp_info in typer_app.registered_groups:
        if grp_info.typer_instance is not None:
            _attach_action_logging(grp_info.typer_instance)


def collect_registered_tool_names(typer_app: typer.Typer, prefix: str = "pbi") -> list[str]:
    """Return canonical `pbi.<cmd>[.<subcmd>]` names for all registered CLI commands & plugins."""
    tools: list[str] = []
    for cmd_info in typer_app.registered_commands:
        fallback = cmd_info.callback.__name__.replace("_", "-") if cmd_info.callback else ""
        name = cmd_info.name or fallback
        if not name:
            continue
        full = f"{prefix}.{name}"
        if full not in _SKIP_SELF_LOG_TOOLS:
            tools.append(full)
    for grp_info in typer_app.registered_groups:
        grp_name = grp_info.name
        if not grp_name or grp_info.typer_instance is None:
            continue
        tools.extend(collect_registered_tool_names(grp_info.typer_instance, f"{prefix}.{grp_name}"))
    return sorted(set(tools))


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
        actor: Annotated[
            str | None,
            typer.Option(
                "--actor",
                "-A",
                help=(
                    "Optional caller tag for action logs "
                    "(e.g. copilot, antigravity, human, scheduler)."
                ),
            ),
        ] = None,
        compact: Annotated[
            bool | None,
            typer.Option(
                "--compact/--pretty",
                help=(
                    "Force compact minified JSON (saves ~30% AI tokens) or indented JSON. "
                    "Defaults to compact automatically for AI agent actors."
                ),
            ),
        ] = None,
    ) -> None:
        """Power BI development toolkit."""
        set_cli_actor_override(actor)
        set_compact_output_override(compact)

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
    app.add_typer(e2e_app, name="e2e")
    app.add_typer(flow_app, name="flow")
    app.add_typer(log_app, name="log")
    app.add_typer(pbip_app, name="pbip")
    app.add_typer(sharepoint_app, name="sharepoint")

    discover_plugins(find_project_root(), app=app)
    _attach_action_logging(app)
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
