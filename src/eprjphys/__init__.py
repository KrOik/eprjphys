"""EprjPhys: deterministic board-level electro-thermal and return-path pre-check kernel."""

from __future__ import annotations

from importlib import import_module
from typing import Any

from eprjphys.version import __version__

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "generate_additive_patches": ("eprjphys.patching.generator", "generate_additive_patches"),
    "load_jlc_board": ("eprjphys.adapters.jlc_eprj3", "load_jlc_board"),
    "scan_board_return_paths": ("eprjphys.solvers.return_path", "scan_board_return_paths"),
    "solve_coupled_electro_thermal_from_board": (
        "eprjphys.solvers.thermal_25d",
        "solve_coupled_electro_thermal_from_board",
    ),
    "solve_dc_ir_from_board": ("eprjphys.solvers.dc_ir_25d", "solve_dc_ir_from_board"),
    "write_interactive_html_report": (
        "eprjphys.report.html_report",
        "write_interactive_html_report",
    ),
}


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is not None:
        module_name, attr_name = target
        value = getattr(import_module(module_name), attr_name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


__all__ = [
    "__version__",
    "generate_additive_patches",
    "load_jlc_board",
    "scan_board_return_paths",
    "solve_coupled_electro_thermal_from_board",
    "solve_dc_ir_from_board",
    "write_interactive_html_report",
]
