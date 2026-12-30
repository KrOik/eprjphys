"""Scoped script-loading and ``sys.path`` helpers with automatic teardown."""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType


@contextmanager
def temporary_sys_path(path: Path | str) -> Iterator[None]:
    """Prepend *path* to ``sys.path`` for the block and restore ``sys.path`` on exit."""
    path_str = str(path)
    original = list(sys.path)
    if path_str not in sys.path:
        sys.path.insert(0, path_str)
    try:
        yield
    finally:
        sys.path[:] = original


@contextmanager
def load_script_module(
    script_path: Path | str,
    *,
    module_name: str | None = None,
    add_parent_to_sys_path: bool = False,
) -> Iterator[ModuleType]:
    """Load a standalone Python script as a module and restore global state on exit."""
    resolved = Path(script_path).resolve()
    name = module_name or f"_script_loader_{resolved.stem}"
    had_prev = name in sys.modules
    prev_mod = sys.modules.get(name)
    original_path = list(sys.path)

    if add_parent_to_sys_path and str(resolved.parent) not in sys.path:
        sys.path.insert(0, str(resolved.parent))

    spec = importlib.util.spec_from_file_location(name, resolved)
    if spec is None or spec.loader is None:
        sys.path[:] = original_path
        raise ImportError(f"Cannot load script module from {resolved}")

    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        if had_prev and prev_mod is not None:
            sys.modules[name] = prev_mod
        else:
            sys.modules.pop(name, None)
        sys.path[:] = original_path
