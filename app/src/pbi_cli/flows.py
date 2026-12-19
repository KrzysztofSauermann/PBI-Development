"""Local CI/CD workflow runner (`flows/*.yaml`) for automating multi-step BI pipelines."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic import ValidationError as PydanticValidationError

from pbi_cli.config import (
    _expand_recursive,
    _UniqueKeySafeLoader,
    discover_pipeline_paths,
    discover_recipe_paths,
    load_settings,
    resolve_app_subdir,
    resolve_pipeline_path,
    resolve_recipe_path,
)
from pbi_cli.context import ConfigError
from pbi_cli.io_utils import atomic_write_path, resolve_path
from pbi_cli.pbip import validate_pbip
from pbi_cli.runner import run_pipeline, validate_pipeline_file


class FlowStepSpec(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    name: str = ""
    type: Literal[
        "validate",
        "lint",
        "pytest",
        "pipeline",
        "transform",
        "join",
        "db_import",
        "db_query",
        "db_export",
        "sharepoint_download",
        "profile",
        "schema",
        "shell",
    ]
    when: Literal["on_success", "on_failure", "always"] = "on_success"
    continue_on_error: bool = False
    enabled: bool = True

    def options(self) -> dict[str, Any]:
        return dict(self.model_extra or {})


class FlowSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str = ""
    params: dict[str, Any] = Field(default_factory=dict)
    steps: list[FlowStepSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_steps(self) -> FlowSpec:
        if not self.steps:
            raise ValueError("Flow must define at least one step.")
        seen: set[str] = set()
        for step in self.steps:
            if step.id in seen:
                raise ValueError(f"Duplicate flow step id: '{step.id}'.")
            seen.add(step.id)
        return self


class StepRunResult(BaseModel):
    id: str
    name: str
    type: str
    status: Literal["ok", "failed", "skipped", "dry_run"]
    duration_ms: int = 0
    detail: str = ""


class FlowRunResult(BaseModel):
    flow: str
    run_id: str
    started_at_utc: str
    finished_at_utc: str
    status: Literal["ok", "failed", "dry_run"]
    log_path: str | None = None
    steps: list[StepRunResult] = Field(default_factory=list)


def discover_flow_paths(project_root: Path) -> list[Path]:
    """Return sorted flow YAML paths under `app/flows/`."""
    found: list[Path] = []
    for flows_dir in (project_root / "app" / "flows", project_root / "flows"):
        if flows_dir.is_dir():
            found.extend(sorted(p for p in flows_dir.iterdir() if p.suffix in {".yaml", ".yml"}))
    return found


def resolve_flow_path(target: str, project_root: Path) -> Path:
    """Resolve a flow target by path, YAML `name`, or filename stem in `flows/`."""
    candidate = Path(target).expanduser()
    if candidate.is_file():
        return candidate.resolve()
    rel = project_root / candidate
    if rel.is_file():
        return rel.resolve()

    for path in discover_flow_paths(project_root):
        if path.stem == target:
            return path
        try:
            raw = yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueKeySafeLoader) or {}
        except yaml.YAMLError:
            continue
        if isinstance(raw, dict) and raw.get("name") == target:
            return path

    raise ConfigError(f"Flow '{target}' not found. Run `pbi flow list` to see available flows.")


def load_flow(
    path: Path,
    *,
    env: dict[str, str],
    param_overrides: dict[str, Any] | None = None,
    resolve_env: bool = True,
) -> FlowSpec:
    """Load and validate a `flows/*.yaml` file with `{{param}}` and `${ENV}` expansion."""
    if not path.is_file():
        raise ConfigError(f"Flow file not found: {path}")
    try:
        raw = yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueKeySafeLoader)
    except yaml.YAMLError as exc:
        raise ConfigError(f"Failed to parse flow YAML {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"Flow YAML must be a mapping at top level: {path}")

    raw_params = dict(raw.get("params") or {})
    if param_overrides:
        raw_params.update(param_overrides)

    missing_env: list[str] = []
    expanded = {
        k: (
            raw_params
            if k == "params"
            else _expand_recursive(
                v, raw_params, env, resolve_env=resolve_env, missing_env=missing_env
            )
        )
        for k, v in raw.items()
    }
    expanded["params"] = raw_params

    try:
        return FlowSpec.model_validate(expanded)
    except PydanticValidationError as exc:
        raise ConfigError(f"Invalid flow schema in {path}:\n{exc}") from exc


def _run_subprocess(
    cmd: list[str] | str,
    *,
    cwd: Path,
    use_shell: bool = False,
    extra_env: dict[str, str] | None = None,
) -> tuple[bool, str]:
    env = None
    if extra_env:
        env = dict(os.environ)
        env.update(extra_env)
    proc = subprocess.run(
        cmd,
        cwd=str(cwd),
        shell=use_shell,
        capture_output=True,
        text=True,
        env=env,
    )
    output = (proc.stdout + "\n" + proc.stderr).strip()
    tail = "\n".join(output.splitlines()[-6:]) if output else ""
    if proc.returncode != 0:
        return False, tail or f"Command exited with code {proc.returncode}"
    return True, tail or "ok"


def _run_pbi_subcommand(args: list[str], cwd: Path) -> tuple[bool, str]:
    return _run_subprocess(
        [sys.executable, "-m", "pbi_cli.main", *args],
        cwd=cwd,
        extra_env={"PBI_ACTOR": "pbi-flow"},
    )


def _execute_step(step: FlowStepSpec, project_root: Path) -> tuple[bool, str]:
    opts = step.options()

    if step.type == "validate":
        target = opts.get("target")
        if target:
            try:
                paths = [resolve_pipeline_path(str(target), project_root)]
            except ConfigError:
                paths = [resolve_recipe_path(str(target), project_root)]
        else:
            paths = discover_pipeline_paths(project_root) + discover_recipe_paths(project_root)
        all_errors: list[str] = []
        for p in paths:
            _, errs, _ = validate_pipeline_file(p, project_root)
            all_errors.extend(f"{p.name}: {e}" for e in errs)
        pbip_count = 0
        if not target:
            reports_dir = resolve_app_subdir(project_root, "reports")
            if reports_dir.is_dir():
                for rep in sorted(reports_dir.iterdir()):
                    pbip_dir = rep / "pbip"
                    if pbip_dir.is_dir() and list(pbip_dir.glob("*.pbip")):
                        pbip_count += 1
                        p_errs, _ = validate_pbip(pbip_dir)
                        all_errors.extend(f"pbip/{rep.name}: {e}" for e in p_errs)
        if all_errors:
            return False, "; ".join(all_errors[:5])
        extra_txt = f" + {pbip_count} .pbip project(s)" if pbip_count else ""
        return True, f"Validated {len(paths)} pipeline(s)/recipe(s){extra_txt}"

    if step.type == "lint":
        extra = [str(a) for a in (opts.get("args") or ["."])]
        return _run_subprocess([sys.executable, "-m", "ruff", "check", *extra], cwd=project_root)

    if step.type == "pytest":
        extra = [str(a) for a in (opts.get("args") or [])]
        return _run_subprocess([sys.executable, "-m", "pytest", *extra], cwd=project_root)

    if step.type == "pipeline":
        target = opts.get("target")
        if not target:
            raise ConfigError(f"Flow step '{step.id}' (pipeline) requires 'target'.")
        path = resolve_pipeline_path(str(target), project_root)
        res = run_pipeline(
            path,
            project_root,
            datasets=opts.get("datasets"),
            param_overrides=opts.get("params"),
            fail_fast=bool(opts.get("fail_fast", False)),
        )
        if res.status != "ok":
            errs = [f"{d.name}: {d.error}" for d in res.datasets if d.error]
            return False, "; ".join(errs) or "pipeline failed"
        rows = sum(d.rows_out for d in res.datasets)
        return True, f"{len(res.datasets)} dataset(s), {rows} total row(s)"

    if step.type == "transform":
        recipe = opts.get("recipe")
        input_file = opts.get("input_file")
        if not recipe or not input_file:
            raise ConfigError(
                f"Flow step '{step.id}' (transform) requires 'recipe' and 'input_file'."
            )
        cli_args = ["transform", str(input_file), "--recipe", str(recipe)]
        if opts.get("output"):
            cli_args.extend(["--output", str(opts["output"])])
        for k, v in (opts.get("params") or {}).items():
            cli_args.extend(["--param", f"{k}={v}"])
        return _run_pbi_subcommand(cli_args, project_root)

    if step.type == "join":
        left = opts.get("left")
        right = opts.get("right")
        if not left or not right:
            raise ConfigError(f"Flow step '{step.id}' (join) requires 'left' and 'right'.")
        cli_args = ["join", str(left), str(right), "--how", str(opts.get("how", "left"))]
        for key, flag in (
            ("on", "--on"),
            ("left_on", "--left-on"),
            ("right_on", "--right-on"),
            ("left_cols", "--left-cols"),
            ("right_cols", "--right-cols"),
            ("output", "--output"),
            ("output_table", "--output-table"),
            ("left_sheet", "--left-sheet"),
            ("right_sheet", "--right-sheet"),
            ("left_table", "--left-table"),
            ("right_table", "--right-table"),
        ):
            if opts.get(key) is not None:
                val = opts[key]
                cli_args.extend([flag, ",".join(val) if isinstance(val, list) else str(val)])
        for flag_key, flag in (
            ("clean_columns", "--clean-columns"),
            ("strip_accents", "--strip-accents"),
            ("as_strings", "--as-strings"),
        ):
            if opts.get(flag_key):
                cli_args.append(flag)
        return _run_pbi_subcommand(cli_args, project_root)

    if step.type == "db_import":
        src = opts.get("source")
        if not src:
            raise ConfigError(f"Flow step '{step.id}' (db_import) requires 'source'.")
        cli_args = ["db", "import", str(src)]
        for key, flag in (
            ("table", "--table"),
            ("db", "--db"),
            ("if_exists", "--if-exists"),
            ("sheet", "--sheet"),
            ("excel_table", "--excel-table"),
            ("skip_rows", "--skip-rows"),
            ("separator", "--sep"),
            ("encoding", "--encoding"),
            ("add_source_column", "--add-source-column"),
            ("index", "--index"),
        ):
            if opts.get(key) is not None:
                val = opts[key]
                cli_args.extend([flag, ",".join(val) if isinstance(val, list) else str(val)])
        if opts.get("all_sheets_to_tables"):
            cli_args.append("--all-sheets-to-tables")
        if opts.get("unmerge_cells"):
            cli_args.append("--unmerge-cells")
        if opts.get("as_strings"):
            cli_args.append("--as-strings")
        return _run_pbi_subcommand(cli_args, project_root)

    if step.type == "db_query":
        cli_args = ["db", "query"]
        for key, flag in (
            ("sql", "--sql"),
            ("sql_file", "--sql-file"),
            ("db", "--db"),
            ("create_view", "--create-view"),
            ("into_table", "--into-table"),
            ("if_exists", "--if-exists"),
            ("export", "--export"),
        ):
            if opts.get(key) is not None:
                cli_args.extend([flag, str(opts[key])])
        for k, v in (opts.get("params") or {}).items():
            cli_args.extend(["--param", f"{k}={v}"])
        return _run_pbi_subcommand(cli_args, project_root)

    if step.type == "db_export":
        cli_args = ["db", "export"]
        if opts.get("all"):
            cli_args.append("--all")
        for key, flag in (
            ("table", "--table"),
            ("query", "--query"),
            ("query_file", "--query-file"),
            ("output", "--output"),
            ("format", "--format"),
            ("single_workbook", "--single-workbook"),
            ("db", "--db"),
        ):
            if opts.get(key) is not None:
                val = opts[key]
                cli_args.extend([flag, ",".join(val) if isinstance(val, list) else str(val)])
        return _run_pbi_subcommand(cli_args, project_root)

    if step.type == "sharepoint_download":
        path = opts.get("path", "")
        cli_args = ["sharepoint", "download", "--path", str(path)]
        for key, flag in (
            ("dest", "--dest"),
            ("pattern", "--pattern"),
            ("auth", "--auth"),
            ("sync_root", "--sync-root"),
            ("site_url", "--site-url"),
            ("drive", "--drive"),
        ):
            if opts.get(key) is not None:
                cli_args.extend([flag, str(opts[key])])
        return _run_pbi_subcommand(cli_args, project_root)

    if step.type == "profile":
        path = opts.get("path")
        if not path:
            raise ConfigError(f"Flow step '{step.id}' (profile) requires 'path'.")
        cli_args = ["profile", str(path)]
        for key, flag in (("output", "--output"), ("table", "--table"), ("sheet", "--sheet")):
            if opts.get(key) is not None:
                cli_args.extend([flag, str(opts[key])])
        return _run_pbi_subcommand(cli_args, project_root)

    if step.type == "schema":
        cli_args = ["schema"]
        if opts.get("output"):
            cli_args.extend(["--output", str(opts["output"])])
        return _run_pbi_subcommand(cli_args, project_root)

    if step.type == "shell":
        cmd = opts.get("command")
        if not cmd:
            raise ConfigError(f"Flow step '{step.id}' (shell) requires 'command'.")
        cwd = resolve_path(opts["cwd"], project_root) if opts.get("cwd") else project_root
        if isinstance(cmd, list):
            return _run_subprocess([str(c) for c in cmd], cwd=cwd, use_shell=False)
        return _run_subprocess(str(cmd), cwd=cwd, use_shell=True)

    raise ConfigError(f"Unsupported flow step type: '{step.type}'.")


def run_flow(
    flow_path: Path,
    project_root: Path,
    *,
    param_overrides: dict[str, Any] | None = None,
    only: list[str] | None = None,
    from_step: str | None = None,
    dry_run: bool = False,
) -> FlowRunResult:
    """Execute a local CI/CD flow YAML step-by-step and save a JSON run log."""
    _, env = load_settings(project_root)
    spec = load_flow(
        flow_path,
        env=env,
        param_overrides=param_overrides,
        resolve_env=not dry_run,
    )

    step_ids = [s.id for s in spec.steps]
    if from_step and from_step not in step_ids:
        raise ConfigError(f"Unknown --from-step '{from_step}'. Available: {step_ids}")
    only_set = set(only) if only else None
    if only_set:
        unknown = sorted(only_set - set(step_ids))
        if unknown:
            raise ConfigError(f"Unknown --only step id(s): {unknown}. Available: {step_ids}")

    started_at = datetime.now(UTC).isoformat(timespec="seconds")
    run_id = f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}_{uuid.uuid4().hex[:6]}"

    results: list[StepRunResult] = []
    started_slice = from_step is None
    flow_failed = False

    for step in spec.steps:
        label = step.name or step.id
        if not started_slice:
            if step.id == from_step:
                started_slice = True
            else:
                results.append(
                    StepRunResult(
                        id=step.id, name=label, type=step.type, status="skipped",
                        detail="before --from-step",
                    )
                )
                continue

        if only_set is not None and step.id not in only_set:
            results.append(
                StepRunResult(
                    id=step.id, name=label, type=step.type, status="skipped",
                    detail="not in --only",
                )
            )
            continue

        if not step.enabled:
            results.append(
                StepRunResult(
                    id=step.id, name=label, type=step.type, status="skipped", detail="disabled"
                )
            )
            continue

        should_run = (
            step.when == "always"
            or (step.when == "on_success" and not flow_failed)
            or (step.when == "on_failure" and flow_failed)
        )
        if not should_run:
            results.append(
                StepRunResult(
                    id=step.id,
                    name=label,
                    type=step.type,
                    status="skipped",
                    detail=f"when={step.when}",
                )
            )
            continue

        if dry_run:
            results.append(
                StepRunResult(
                    id=step.id, name=label, type=step.type, status="dry_run", detail="planned"
                )
            )
            continue

        t0 = time.perf_counter()
        try:
            ok, detail = _execute_step(step, project_root)
        except Exception as exc:
            ok, detail = False, str(exc)
        elapsed = int((time.perf_counter() - t0) * 1000)

        if ok:
            results.append(
                StepRunResult(
                    id=step.id, name=label, type=step.type, status="ok",
                    duration_ms=elapsed, detail=detail,
                )
            )
        else:
            if not step.continue_on_error:
                flow_failed = True
            results.append(
                StepRunResult(
                    id=step.id, name=label, type=step.type, status="failed",
                    duration_ms=elapsed, detail=detail,
                )
            )

    finished_at = datetime.now(UTC).isoformat(timespec="seconds")
    status: Literal["ok", "failed", "dry_run"] = (
        "dry_run" if dry_run else ("failed" if flow_failed else "ok")
    )

    log_path_str: str | None = None
    if not dry_run:
        safe_slug = spec.name.replace("/", "_").replace(" ", "_")
        log_file = project_root / "logs" / "flows" / f"{run_id}_{safe_slug}.json"
        flow_res = FlowRunResult(
            flow=spec.name,
            run_id=run_id,
            started_at_utc=started_at,
            finished_at_utc=finished_at,
            status=status,
            log_path=str(log_file),
            steps=results,
        )
        with atomic_write_path(log_file) as tmp:
            tmp.write_text(
                json.dumps(flow_res.model_dump(), indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
        log_path_str = str(log_file)

    return FlowRunResult(
        flow=spec.name,
        run_id=run_id,
        started_at_utc=started_at,
        finished_at_utc=finished_at,
        status=status,
        log_path=log_path_str,
        steps=results,
    )
