"""Pure-stdlib backward-compatible shim forwarding to `eprjphys.core.build_info`."""

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path

_SHIM_NAME = __name__
_SHIM_PACKAGE = __package__

try:
    _core = importlib.import_module("eprjphys.core.build_info")
except ModuleNotFoundError:
    _core_path = Path(__file__).resolve().parents[1] / "core" / "build_info.py"
    _spec = importlib.util.spec_from_file_location("eprjphys.core.build_info", _core_path)
    if _spec is None or _spec.loader is None:
        raise
    _core = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_core)

if _SHIM_PACKAGE:
    sys.modules[_SHIM_NAME] = _core
else:
    for _k, _v in _core.__dict__.items():
        if not (_k.startswith("__") and _k.endswith("__")):
            globals()[_k] = _v
