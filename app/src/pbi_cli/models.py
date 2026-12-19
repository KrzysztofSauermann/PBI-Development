"""Pydantic schemas for pipeline definitions and run reports."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _ExtensibleSpec(BaseModel):
    """Base spec allowing arbitrary component-specific keyword options."""

    model_config = ConfigDict(extra="allow")

    def options(self) -> dict[str, Any]:
        """Return extra YAML fields passed to the component implementation."""
        return dict(self.model_extra or {})


class SourceSpec(_ExtensibleSpec):
    type: str


class TransformSpec(_ExtensibleSpec):
    op: str


class CheckSpec(_ExtensibleSpec):
    rule: str
    severity: Literal["error", "warn"] = "error"


class OutputSpec(_ExtensibleSpec):
    format: str = "xlsx"
    path: str


class DatasetSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str = ""
    depends_on: list[str] = Field(default_factory=list)
    source: SourceSpec
    transforms: list[TransformSpec] = Field(default_factory=list)
    checks: list[CheckSpec] = Field(default_factory=list)
    outputs: list[OutputSpec] = Field(default_factory=list)


class PipelineSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str = ""
    report: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    datasets: list[DatasetSpec] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _support_single_dataset_shorthand(cls, data: Any) -> Any:
        if isinstance(data, dict) and "source" in data and "datasets" not in data:
            copied = dict(data)
            dataset = {
                "name": copied.pop("dataset_name", "main"),
                "source": copied.pop("source"),
                "transforms": copied.pop("transforms", []),
                "checks": copied.pop("checks", []),
                "outputs": copied.pop("outputs", []),
            }
            copied["datasets"] = [dataset]
            return copied
        return data

    @model_validator(mode="after")
    def _validate_unique_datasets(self) -> PipelineSpec:
        if not self.datasets:
            raise ValueError("Pipeline must define at least one dataset.")
        seen: set[str] = set()
        for ds in self.datasets:
            if ds.name in seen:
                raise ValueError(f"Duplicate dataset name: '{ds.name}'.")
            seen.add(ds.name)
        return self


class CheckResult(BaseModel):
    rule: str
    severity: Literal["error", "warn"]
    passed: bool
    message: str


class DatasetRunResult(BaseModel):
    name: str
    status: Literal["ok", "failed", "dry_run", "skipped"]
    rows_in: int = 0
    rows_out: int = 0
    columns: dict[str, str] = Field(default_factory=dict)
    duration_ms: int = 0
    outputs: list[str] = Field(default_factory=list)
    checks: list[CheckResult] = Field(default_factory=list)
    audit: list[dict[str, Any]] = Field(default_factory=list)
    error: str | None = None


class PipelineRunResult(BaseModel):
    pipeline: str
    run_id: str
    started_at_utc: str
    finished_at_utc: str
    status: Literal["ok", "failed", "dry_run", "skipped"]
    params: dict[str, Any] = Field(default_factory=dict)
    datasets: list[DatasetRunResult] = Field(default_factory=list)
