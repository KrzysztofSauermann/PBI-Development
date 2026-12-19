"""Filesystem and dynamic Python module utilities."""

from __future__ import annotations

import importlib
import importlib.util
import os
import sys
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from pbi_cli.context import ConfigError


def resolve_path(raw: str | Path, base: Path) -> Path:
    """Resolve a relative path against `base`, leaving absolute paths intact."""
    path = Path(raw).expanduser()
    return path if path.is_absolute() else (base / path).resolve()


@contextmanager
def atomic_write_path(target: Path) -> Iterator[Path]:
    """Yield a sibling temp path and atomically replace `target` on success."""
    target.parent.mkdir(parents=True, exist_ok=True)
    # Preserve the final extension so writers like xlsxwriter recognize the format.
    suffix = target.suffix
    tmp_name = f".{target.stem}.{uuid.uuid4().hex[:8]}.tmp{suffix}"
    tmp_path = target.parent / tmp_name
    try:
        yield tmp_path
        if not tmp_path.exists():
            raise FileNotFoundError(f"Writer did not create expected temporary file: {tmp_path}")
        try:
            os.replace(tmp_path, target)
        except PermissionError as exc:
            raise PermissionError(
                f"Cannot overwrite '{target}'. Is the file currently open in Excel or "
                "Power BI Desktop?"
            ) from exc
    except BaseException:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def load_python_callable(module_ref: str, func_name: str, base_dir: Path) -> Callable[..., Any]:
    """Load a callable from a `.py` file path (relative to `base_dir`) or dotted import."""
    if module_ref.endswith(".py") or "/" in module_ref or "\\" in module_ref:
        mod_path = resolve_path(module_ref, base_dir)
        if not mod_path.is_file():
            raise ConfigError(f"Python module file not found: {mod_path}")
        mod_key = f"_pbi_user_mod_{abs(hash(mod_path))}_{mod_path.stem}"
        spec = importlib.util.spec_from_file_location(mod_key, mod_path)
        if spec is None or spec.loader is None:
            raise ConfigError(f"Unable to load Python module spec from: {mod_path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod_key] = module
        spec.loader.exec_module(module)
    else:
        try:
            module = importlib.import_module(module_ref)
        except ImportError as exc:
            raise ConfigError(f"Unable to import Python module '{module_ref}': {exc}") from exc

    fn = getattr(module, func_name, None)
    if not callable(fn):
        raise ConfigError(f"Callable '{func_name}' not found in module '{module_ref}'.")
    return fn
