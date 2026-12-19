"""Pipeline validation, dependency resolution, and execution engine."""

from __future__ import annotations

import json
import logging
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pbi_cli.config import load_pipeline, load_settings
from pbi_cli.context import ConfigError, RunContext
from pbi_cli.io_utils import atomic_write_path, load_python_callable, resolve_path
from pbi_cli.models import (
    CheckResult,
    DatasetRunResult,
    DatasetSpec,
    PipelineRunResult,
    PipelineSpec,
)
from pbi_cli.registry import CONNECTORS, TRANSFORMS, VALIDATORS, WRITERS, discover_plugins

__all__ = ["RunContext", "run_pipeline", "topological_datasets", "validate_pipeline_file"]


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def topological_datasets(
    datasets: list[DatasetSpec],
    selected: list[str] | None = None,
) -> list[DatasetSpec]:
    """Order datasets respecting `depends_on`; optionally keep only `selected` + ancestors."""
    by_name = {ds.name: ds for ds in datasets}
    for ds in datasets:
        for dep in ds.depends_on:
            if dep not in by_name:
                raise ConfigError(
                    f"Dataset '{ds.name}' depends on unknown dataset '{dep}'."
                )

    targets: set[str] | None = None
    if selected:
        targets = set()
        stack = list(selected)
        while stack:
            current = stack.pop()
            if current not in by_name:
                raise ConfigError(f"Unknown dataset '{current}'.")
            if current not in targets:
                targets.add(current)
                stack.extend(by_name[current].depends_on)

    state: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=visited
    ordered: list[DatasetSpec] = []

    def visit(name: str) -> None:
        if targets is not None and name not in targets:
            return
        mark = state.get(name, 0)
        if mark == 1:
            raise ConfigError(f"Circular dataset dependency detected involving '{name}'.")
        if mark == 2:
            return
        state[name] = 1
        for dep in by_name[name].depends_on:
            visit(dep)
        state[name] = 2
        ordered.append(by_name[name])

    for ds in datasets:
        visit(ds.name)
    return ordered


def validate_pipeline_file(
    pipeline_path: Path,
    project_root: Path,
    *,
    param_overrides: dict[str, Any] | None = None,
) -> tuple[PipelineSpec | None, list[str], list[str]]:
    """Validate a pipeline YAML against schemas, registry, hooks, and env vars."""
    discover_plugins(project_root)
    _, env = load_settings(project_root)
    errors: list[str] = []
    warnings: list[str] = []

    try:
        spec, missing_env = load_pipeline(
            pipeline_path,
            env=env,
            param_overrides=param_overrides,
            resolve_env=False,
        )
    except ConfigError as exc:
        return None, [str(exc)], warnings

    for var in missing_env:
        warnings.append(f"Environment variable '${{{var}}}' is currently unset.")

    try:
        topological_datasets(spec.datasets)
    except ConfigError as exc:
        errors.append(str(exc))

    referenced_as_dep = {dep for ds in spec.datasets for dep in ds.depends_on}
    pipeline_dir = pipeline_path.parent

    for ds in spec.datasets:
        if ds.source.type not in CONNECTORS:
            errors.append(f"[{ds.name}] Unknown connector '{ds.source.type}'.")
        elif ds.source.type == "database":
            query_file = ds.source.options().get("query_file")
            if query_file and "${" not in str(query_file):
                qf_path = resolve_path(query_file, pipeline_dir)
                if not qf_path.is_file():
                    errors.append(f"[{ds.name}] SQL query_file not found: {qf_path}")

        for step in ds.transforms:
            if step.op not in TRANSFORMS:
                errors.append(f"[{ds.name}] Unknown transform '{step.op}'.")
            elif step.op == "python":
                opts = step.options()
                mod = opts.get("module")
                func = opts.get("function")
                if not mod or not func:
                    errors.append(
                        f"[{ds.name}] 'python' transform requires 'module' and 'function'."
                    )
                elif "${" not in str(mod):
                    try:
                        load_python_callable(str(mod), str(func), pipeline_dir)
                    except ConfigError as exc:
                        errors.append(f"[{ds.name}] {exc}")

        for check in ds.checks:
            if check.rule not in VALIDATORS:
                errors.append(f"[{ds.name}] Unknown validator '{check.rule}'.")

        for out in ds.outputs:
            if out.format not in WRITERS:
                errors.append(f"[{ds.name}] Unknown writer format '{out.format}'.")

        if not ds.outputs and ds.name not in referenced_as_dep:
            warnings.append(f"[{ds.name}] Dataset has no outputs and is not used as a dependency.")

    return spec, errors, warnings


def _update_manifest(output_dir: Path, result: PipelineRunResult) -> None:
    manifest_path = output_dir / "_manifest.json"
    payload: dict[str, Any] = {"pipelines": {}}
    if manifest_path.is_file():
        try:
            existing = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(existing, dict) and isinstance(existing.get("pipelines"), dict):
                payload = existing
        except (OSError, json.JSONDecodeError):
            payload = {"pipelines": {}}

    payload["updated_at_utc"] = result.finished_at_utc
    payload["pipelines"][result.pipeline] = result.model_dump()

    with atomic_write_path(manifest_path) as tmp:
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def run_pipeline(
    pipeline_path: Path,
    project_root: Path,
    *,
    datasets: list[str] | None = None,
    param_overrides: dict[str, Any] | None = None,
    dry_run: bool = False,
    fail_fast: bool = False,
    skip_missing: bool = False,
) -> PipelineRunResult:
    """Execute a pipeline YAML and write curated outputs plus `_manifest.json`."""
    discover_plugins(project_root)
    settings, env = load_settings(project_root)
    spec, _ = load_pipeline(
        pipeline_path,
        env=env,
        param_overrides=param_overrides,
        resolve_env=not dry_run,
    )
    ordered = topological_datasets(spec.datasets, selected=datasets)

    started_at = _utc_now_iso()
    run_id = f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}_{uuid.uuid4().hex[:6]}"
    ctx = RunContext(
        project_root=project_root,
        pipeline_dir=pipeline_path.parent,
        pipeline_name=spec.name,
        run_id=run_id,
        settings=settings,
        params=dict(spec.params),
        env=env,
        dry_run=dry_run,
        logger=logging.getLogger(f"pbi_cli.{spec.name}"),
    )

    results: list[DatasetRunResult] = []
    manifest_dirs: set[Path] = set()
    skipped_datasets: set[str] = set()
    any_failed = False

    for ds in ordered:
        t0 = time.perf_counter()
        rows_in = 0
        rows_out = 0
        check_results: list[CheckResult] = []
        ctx.audit_log = []
        if dry_run:
            planned_outputs = [
                str(resolve_path(out.path, project_root)) for out in ds.outputs
            ]
            results.append(
                DatasetRunResult(
                    name=ds.name,
                    status="dry_run",
                    outputs=planned_outputs,
                    duration_ms=int((time.perf_counter() - t0) * 1000),
                )
            )
            continue

        skipped_deps = [dep for dep in ds.depends_on if dep in skipped_datasets]
        if skipped_deps:
            skipped_datasets.add(ds.name)
            results.append(
                DatasetRunResult(
                    name=ds.name,
                    status="skipped",
                    duration_ms=int((time.perf_counter() - t0) * 1000),
                    error=f"Pominięto — zależność została pominięta: {', '.join(skipped_deps)}",
                )
            )
            continue

        failed_deps = [dep for dep in ds.depends_on if dep not in ctx.datasets]
        if failed_deps:
            any_failed = True
            results.append(
                DatasetRunResult(
                    name=ds.name,
                    status="failed",
                    duration_ms=int((time.perf_counter() - t0) * 1000),
                    error=f"Skipped because dependency failed: {', '.join(failed_deps)}",
                )
            )
            if fail_fast:
                break
            continue

        try:
            connector_entry = CONNECTORS.get(ds.source.type)
            if connector_entry is None:
                raise ConfigError(f"Unknown connector '{ds.source.type}'.")
            df = connector_entry.fn(ctx, **ds.source.options())
            rows_in = df.height

            for step in ds.transforms:
                transform_entry = TRANSFORMS.get(step.op)
                if transform_entry is None:
                    raise ConfigError(f"Unknown transform '{step.op}'.")
                df = transform_entry.fn(df, ctx, **step.options())

            rows_out = df.height
            blocking_failures: list[str] = []
            for check in ds.checks:
                validator_entry = VALIDATORS.get(check.rule)
                if validator_entry is None:
                    raise ConfigError(f"Unknown validator '{check.rule}'.")
                passed, message = validator_entry.fn(df, ctx, **check.options())
                check_results.append(
                    CheckResult(
                        rule=check.rule,
                        severity=check.severity,
                        passed=bool(passed),
                        message=str(message),
                    )
                )
                if not passed and check.severity == "error":
                    blocking_failures.append(f"{check.rule}: {message}")

            if blocking_failures:
                raise ValueError("Data quality check(s) failed: " + "; ".join(blocking_failures))

            written_paths: list[str] = []
            for out in ds.outputs:
                writer_entry = WRITERS.get(out.format)
                if writer_entry is None:
                    raise ConfigError(f"Unknown writer format '{out.format}'.")
                target = resolve_path(out.path, project_root)
                writer_entry.fn(df, target, ctx, **out.options())
                written_paths.append(str(target))
                manifest_dirs.add(target.parent)

            ctx.datasets[ds.name] = df
            results.append(
                DatasetRunResult(
                    name=ds.name,
                    status="ok",
                    rows_in=rows_in,
                    rows_out=rows_out,
                    columns={
                        name: str(dtype)
                        for name, dtype in zip(df.columns, df.dtypes, strict=True)
                    },
                    duration_ms=int((time.perf_counter() - t0) * 1000),
                    outputs=written_paths,
                    checks=check_results,
                    audit=list(ctx.audit_log),
                )
            )
        except FileNotFoundError as exc:
            if skip_missing:
                skipped_datasets.add(ds.name)
                results.append(
                    DatasetRunResult(
                        name=ds.name,
                        status="skipped",
                        duration_ms=int((time.perf_counter() - t0) * 1000),
                        error=f"Pominięto (brak pliku): {exc}",
                    )
                )
                continue
            any_failed = True
            results.append(
                DatasetRunResult(
                    name=ds.name,
                    status="failed",
                    rows_in=rows_in,
                    rows_out=rows_out,
                    duration_ms=int((time.perf_counter() - t0) * 1000),
                    checks=check_results,
                    audit=list(ctx.audit_log),
                    error=str(exc),
                )
            )
            if fail_fast:
                break
        except Exception as exc:
            any_failed = True
            results.append(
                DatasetRunResult(
                    name=ds.name,
                    status="failed",
                    rows_in=rows_in,
                    rows_out=rows_out,
                    duration_ms=int((time.perf_counter() - t0) * 1000),
                    checks=check_results,
                    audit=list(ctx.audit_log),
                    error=str(exc),
                )
            )
            if fail_fast:
                break

    if dry_run:
        status = "dry_run"
    elif any_failed:
        status = "failed"
    elif results and all(r.status == "skipped" for r in results):
        status = "skipped"
    else:
        status = "ok"
    pipeline_result = PipelineRunResult(
        pipeline=spec.name,
        run_id=run_id,
        started_at_utc=started_at,
        finished_at_utc=_utc_now_iso(),
        status=status,
        params=dict(spec.params),
        datasets=results,
    )

    if not dry_run:
        for out_dir in sorted(manifest_dirs):
            _update_manifest(out_dir, pipeline_result)

    return pipeline_result
