"""Project root discovery, environment settings, and pipeline YAML loading."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml
from dotenv import dotenv_values
from pydantic import ValidationError as PydanticValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from pbi_cli.context import ConfigError
from pbi_cli.models import PipelineSpec

_PARAM_PATTERN = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}")
_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-(.*?))?\}")


class _UniqueKeySafeLoader(yaml.SafeLoader):
    """YAML SafeLoader that rejects duplicate mapping keys instead of silently overwriting them."""


def _construct_unique_mapping(
    loader: _UniqueKeySafeLoader, node: yaml.nodes.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"found duplicate key {key!r}",
                key_node.start_mark,
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeySafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping
)


class Settings(BaseSettings):
    """Workspace-level settings loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    pbi_env: str = "dev"
    pbi_default_output_dir: str = "data/03_curated"
    pbi_raw_dir: str = "data/01_raw"
    pbi_sqlite_path: str = "data/02_staging/warehouse.sqlite"
    pbi_log_level: str = "INFO"

    sharepoint_sync_dir: str = ""
    sharepoint_tenant_id: str = ""
    sharepoint_client_id: str = ""
    sharepoint_client_secret: str = ""
    sharepoint_site_url: str = ""
    sharepoint_drive_name: str = "Documents"
    sharepoint_token_cache: str = ""


def resolve_app_subdir(project_root: Path, name: str) -> Path:
    """Return `app/<name>` when the `app/` layout is used, else `<name>`."""
    app_dir = project_root / "app"
    return app_dir / name if app_dir.is_dir() else project_root / name


def _candidate_app_subdirs(project_root: Path, name: str) -> list[Path]:
    dirs: list[Path] = []
    for candidate in (project_root / "app" / name, project_root / name):
        if candidate.is_dir() and candidate not in dirs:
            dirs.append(candidate)
    return dirs


def find_project_root(start: Path | None = None) -> Path:
    """Locate the `pbi-development` root directory."""
    env_root = os.environ.get("PBI_PROJECT_ROOT")
    if env_root:
        return Path(env_root).expanduser().resolve()

    cursor = (start or Path.cwd()).resolve()
    if cursor.is_file():
        cursor = cursor.parent

    for candidate in (cursor, *cursor.parents):
        pyproject = candidate / "pyproject.toml"
        if pyproject.is_file():
            try:
                if 'name = "pbi-development"' in pyproject.read_text(encoding="utf-8"):
                    return candidate
            except OSError:
                pass
        if (candidate / "app").is_dir() and (candidate / "data").is_dir():
            return candidate
        if (candidate / "reports").is_dir() and (
            (candidate / "extensions").is_dir() or (candidate / "shared").is_dir()
        ):
            return candidate
        if (candidate / ".pbi-root").exists():
            return candidate
    return cursor


def load_env_map(project_root: Path) -> dict[str, str]:
    """Combine `.env` values with current OS environment (OS environment wins)."""
    merged: dict[str, str] = {}
    env_file = project_root / ".env"
    if env_file.is_file():
        for key, val in dotenv_values(env_file).items():
            if val is not None:
                merged[key] = val
    merged.update(os.environ)
    return merged


def load_settings(project_root: Path) -> tuple[Settings, dict[str, str]]:
    """Load Settings and merged env map for `project_root`."""
    env_file = project_root / ".env"
    settings = Settings(_env_file=env_file if env_file.is_file() else None)  # type: ignore[call-arg]
    return settings, load_env_map(project_root)


def parse_param_overrides(items: list[str]) -> dict[str, Any]:
    """Parse repeatable `key=value` CLI parameter strings."""
    parsed: dict[str, Any] = {}
    for item in items:
        if "=" not in item:
            raise ConfigError(f"Invalid --param '{item}'. Expected format: key=value.")
        key, raw_val = item.split("=", 1)
        key = key.strip()
        if not key:
            raise ConfigError(f"Invalid --param '{item}'. Parameter name cannot be empty.")
        parsed[key] = raw_val
    return parsed


def _expand_string(
    text: str,
    params: dict[str, Any],
    env: dict[str, str],
    *,
    resolve_env: bool,
    missing_env: list[str],
) -> str:
    def _replace_param(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in params:
            raise ConfigError(f"Unknown pipeline parameter '{{{{{name}}}}}'.")
        return str(params[name])

    text = _PARAM_PATTERN.sub(_replace_param, text)

    def _replace_env(match: re.Match[str]) -> str:
        var_name = match.group(1)
        default = match.group(2)
        if var_name in env and env[var_name] != "":
            return env[var_name]
        if default is not None:
            return default
        if var_name not in missing_env:
            missing_env.append(var_name)
        if resolve_env:
            raise ConfigError(
                f"Required environment variable '${{{var_name}}}' is not set. "
                "Define it in `.env` or your shell environment."
            )
        return match.group(0)

    return _ENV_PATTERN.sub(_replace_env, text)


def _expand_recursive(
    value: Any,
    params: dict[str, Any],
    env: dict[str, str],
    *,
    resolve_env: bool,
    missing_env: list[str],
) -> Any:
    if isinstance(value, str):
        return _expand_string(
            value, params, env, resolve_env=resolve_env, missing_env=missing_env
        )
    if isinstance(value, list):
        return [
            _expand_recursive(
                item, params, env, resolve_env=resolve_env, missing_env=missing_env
            )
            for item in value
        ]
    if isinstance(value, dict):
        return {
            k: _expand_recursive(
                v, params, env, resolve_env=resolve_env, missing_env=missing_env
            )
            for k, v in value.items()
        }
    return value


def load_pipeline(
    path: Path,
    *,
    env: dict[str, str] | None = None,
    param_overrides: dict[str, Any] | None = None,
    resolve_env: bool = True,
) -> tuple[PipelineSpec, list[str]]:
    """Load and validate a pipeline YAML file, returning `(spec, missing_env_vars)`."""
    if not path.is_file():
        raise ConfigError(f"Pipeline file not found: {path}")

    try:
        raw = yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueKeySafeLoader)
    except yaml.YAMLError as exc:
        raise ConfigError(f"Failed to parse YAML in {path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ConfigError(f"Pipeline YAML must be a mapping at top level: {path}")

    env_map = env if env is not None else dict(os.environ)
    raw_params = dict(raw.get("params") or {})
    if param_overrides:
        raw_params.update(param_overrides)

    missing_env: list[str] = []
    expanded = {
        k: (
            raw_params
            if k == "params"
            else _expand_recursive(
                v, raw_params, env_map, resolve_env=resolve_env, missing_env=missing_env
            )
        )
        for k, v in raw.items()
    }
    expanded["params"] = raw_params

    try:
        spec = PipelineSpec.model_validate(expanded)
    except PydanticValidationError as exc:
        raise ConfigError(f"Invalid pipeline schema in {path}:\n{exc}") from exc

    return spec, missing_env


def discover_recipe_paths(project_root: Path) -> list[Path]:
    """Return sorted standalone transformation recipe YAML paths under `app/recipes/`."""
    found: list[Path] = []
    for recipes_dir in _candidate_app_subdirs(project_root, "recipes"):
        found.extend(sorted(p for p in recipes_dir.iterdir() if p.suffix in {".yaml", ".yml"}))
    return found


def resolve_recipe_path(target: str, project_root: Path) -> Path:
    """Resolve a recipe target by file path, YAML `name`, or filename stem in `recipes/`."""
    candidate = Path(target).expanduser()
    if candidate.is_file():
        return candidate.resolve()
    rel_candidate = project_root / candidate
    if rel_candidate.is_file():
        return rel_candidate.resolve()

    for path in discover_recipe_paths(project_root):
        if path.stem == target:
            return path
        try:
            raw = yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueKeySafeLoader) or {}
        except yaml.YAMLError:
            continue
        if isinstance(raw, dict) and raw.get("name") == target:
            return path

    raise ConfigError(
        f"Recipe '{target}' not found. Run `pbi list recipes` to see available recipes."
    )


def discover_pipeline_paths(project_root: Path) -> list[Path]:
    """Return sorted pipeline YAML paths under `app/shared/` and `app/reports/`."""
    found: list[Path] = []
    for shared_base in _candidate_app_subdirs(project_root, "shared"):
        shared_dir = shared_base / "pipelines"
        if shared_dir.is_dir():
            found.extend(sorted(p for p in shared_dir.iterdir() if p.suffix in {".yaml", ".yml"}))

    for reports_dir in _candidate_app_subdirs(project_root, "reports"):
        for report_dir in sorted(reports_dir.iterdir()):
            pipe_dir = report_dir / "pipelines"
            if pipe_dir.is_dir():
                found.extend(
                    sorted(p for p in pipe_dir.iterdir() if p.suffix in {".yaml", ".yml"})
                )
    return found


def resolve_pipeline_path(target: str, project_root: Path) -> Path:
    """Resolve a pipeline target by file path, YAML `name`, or report folder name."""
    candidate = Path(target).expanduser()
    if candidate.is_file():
        return candidate.resolve()
    rel_candidate = project_root / candidate
    if rel_candidate.is_file():
        return rel_candidate.resolve()

    paths = discover_pipeline_paths(project_root)
    report_matches: list[Path] = []
    for path in paths:
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            continue
        if isinstance(raw, dict) and raw.get("name") == target:
            return path
        if path.parent.name == "pipelines" and path.parent.parent.name == target:
            report_matches.append(path)

    if len(report_matches) == 1:
        return report_matches[0]
    if len(report_matches) > 1:
        names = ", ".join(p.name for p in report_matches)
        raise ConfigError(
            f"Report '{target}' contains multiple pipelines ({names}). Specify one explicitly."
        )

    raise ConfigError(f"Pipeline '{target}' not found. Run `pbi list` to see available pipelines.")
