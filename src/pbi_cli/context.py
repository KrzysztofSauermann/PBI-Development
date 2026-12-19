"""Execution context and exception hierarchy for pbi_cli."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import polars as pl

    from pbi_cli.config import Settings


class PbiCliError(Exception):
    """Base exception for all pbi_cli errors."""


class ConfigError(PbiCliError):
    """Raised when configuration or pipeline YAML is invalid."""


class PipelineError(PbiCliError):
    """Raised when a pipeline fails during execution."""


class MissingDependencyError(PbiCliError):
    """Raised when an optional dependency extra is required but not installed."""


@dataclass
class RunContext:
    """Shared state passed into connectors, transforms, validators, and writers."""

    project_root: Path
    pipeline_dir: Path
    pipeline_name: str
    run_id: str
    settings: Settings
    params: dict[str, Any] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)
    datasets: dict[str, pl.DataFrame] = field(default_factory=dict)
    audit_log: list[dict[str, Any]] = field(default_factory=list)
    dry_run: bool = False
    logger: logging.Logger = field(default_factory=lambda: logging.getLogger("pbi_cli"))

    def record_audit(self, step: str, message: str, **metrics: Any) -> None:
        """Append a structured transformation/mapping audit event for the current dataset."""
        entry: dict[str, Any] = {"step": step, "message": message}
        if metrics:
            entry["metrics"] = metrics
        self.audit_log.append(entry)
