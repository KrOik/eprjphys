"""Pure-stdlib backward-compatible shim forwarding to `eprjphys.core.build_info`."""

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path

_SHIM_NAME = __name__
_SHIM_PACKAGE = __package__

# Load core/build_info.py directly by file path so pure-stdlib callers (e.g.
# packaging scripts or alternate interpreters without PyYAML) do not execute
# eprjphys/core/__init__.py.
_core_path = Path(__file__).resolve().parents[1] / "core" / "build_info.py"
_spec = importlib.util.spec_from_file_location("eprjphys._stdlib_build_info", _core_path)
if _spec is None or _spec.loader is None:
    raise ImportError(f"Cannot load {_core_path}")
_core = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_core)


def _legacy_server_compiled_build_info() -> object | None:
    mod = sys.modules.get("eprjphys.server._compiled_build_info")
    if mod is not None:
        return mod
    try:
        return importlib.import_module("eprjphys.server._compiled_build_info")
    except ImportError:
        return None


_core.register_compiled_build_info_fallback(_legacy_server_compiled_build_info)

if _SHIM_PACKAGE:
    sys.modules[_SHIM_NAME] = _core
else:
    for _k, _v in _core.__dict__.items():
        if not (_k.startswith("__") and _k.endswith("__")):
            globals()[_k] = _v
