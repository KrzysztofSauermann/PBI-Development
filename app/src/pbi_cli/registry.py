"""Component registry and plugin discovery for pbi_cli."""

from __future__ import annotations

import importlib.metadata
import importlib.util
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import typer


@dataclass(frozen=True)
class RegisteredComponent:
    name: str
    fn: Callable[..., Any]
    summary: str
    source: str


CONNECTORS: dict[str, RegisteredComponent] = {}
TRANSFORMS: dict[str, RegisteredComponent] = {}
VALIDATORS: dict[str, RegisteredComponent] = {}
WRITERS: dict[str, RegisteredComponent] = {}

LOADED_PLUGINS: dict[str, Any] = {}
PLUGIN_ERRORS: list[str] = []
_REGISTERED_APPS: set[tuple[int, str]] = set()
_BUILTINS_LOADED = False


def _first_line(doc: str | None) -> str:
    if not doc:
        return ""
    for line in doc.strip().splitlines():
        cleaned = line.strip()
        if cleaned:
            return cleaned
    return ""


def _make_registrar(bucket: dict[str, RegisteredComponent]) -> Callable[[str], Callable[..., Any]]:
    def decorator(name: str) -> Callable[..., Any]:
        def wrapper(fn: Callable[..., Any]) -> Callable[..., Any]:
            bucket[name] = RegisteredComponent(
                name=name,
                fn=fn,
                summary=_first_line(fn.__doc__),
                source=getattr(fn, "__module__", "unknown"),
            )
            return fn

        return wrapper

    return decorator


register_connector = _make_registrar(CONNECTORS)
register_transform = _make_registrar(TRANSFORMS)
register_validator = _make_registrar(VALIDATORS)
register_writer = _make_registrar(WRITERS)


def load_builtins() -> None:
    """Import all built-in connectors, transforms, validators, and writers."""
    global _BUILTINS_LOADED
    if _BUILTINS_LOADED:
        return
    import pbi_cli.connectors  # noqa: F401
    import pbi_cli.transforms  # noqa: F401
    import pbi_cli.validators  # noqa: F401
    import pbi_cli.writers  # noqa: F401

    _BUILTINS_LOADED = True


def _apply_app_hook(plugin_id: str, module: Any, app: typer.Typer | None) -> None:
    if app is None:
        return
    register_fn = getattr(module, "register", None)
    if not callable(register_fn):
        return
    key = (id(app), plugin_id)
    if key in _REGISTERED_APPS:
        return
    register_fn(app)
    _REGISTERED_APPS.add(key)


def _load_file_plugin(path: Path) -> Any:
    mod_name = f"pbi_cli_ext.{path.stem}_{abs(hash(path.resolve()))}"
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not create module spec for {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module


def discover_plugins(project_root: Path, app: typer.Typer | None = None) -> None:
    """Load drop-in `app/extensions/*.py` files and `pbi_cli.plugins` entry points."""
    load_builtins()

    ext_dirs = [
        d for d in (project_root / "app" / "extensions", project_root / "extensions") if d.is_dir()
    ]
    for ext_dir in ext_dirs:
        for file_path in sorted(ext_dir.glob("*.py")):
            if file_path.name.startswith("_"):
                continue
            plugin_id = f"file:{file_path.resolve()}"
            if plugin_id not in LOADED_PLUGINS:
                try:
                    LOADED_PLUGINS[plugin_id] = _load_file_plugin(file_path)
                except Exception as exc:  # pragma: no cover - defensive plugin boundary
                    PLUGIN_ERRORS.append(f"{file_path.name}: {exc}")
                    continue
            try:
                _apply_app_hook(plugin_id, LOADED_PLUGINS[plugin_id], app)
            except Exception as exc:  # pragma: no cover - defensive plugin boundary
                PLUGIN_ERRORS.append(f"{file_path.name} (register): {exc}")

    eps = importlib.metadata.entry_points().select(group="pbi_cli.plugins")
    for ep in eps:
        plugin_id = f"entrypoint:{ep.name}"
        if plugin_id not in LOADED_PLUGINS:
            try:
                LOADED_PLUGINS[plugin_id] = ep.load()
            except Exception as exc:  # pragma: no cover - defensive plugin boundary
                PLUGIN_ERRORS.append(f"entry_point {ep.name}: {exc}")
                continue
        obj = LOADED_PLUGINS[plugin_id]
        try:
            if callable(obj) and app is not None and (id(app), plugin_id) not in _REGISTERED_APPS:
                obj(app)
                _REGISTERED_APPS.add((id(app), plugin_id))
            else:
                _apply_app_hook(plugin_id, obj, app)
        except Exception as exc:  # pragma: no cover - defensive plugin boundary
            PLUGIN_ERRORS.append(f"entry_point {ep.name} (register): {exc}")
