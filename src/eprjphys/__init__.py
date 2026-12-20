"""EprjPhys: deterministic board-level electro-thermal and return-path pre-check kernel."""

from __future__ import annotations

from eprjphys.adapters.jlc_eprj3 import load_jlc_board
from eprjphys.patching.generator import generate_additive_patches
from eprjphys.report.html_report import write_interactive_html_report
from eprjphys.solvers.dc_ir_25d import solve_dc_ir_from_board
from eprjphys.solvers.return_path import scan_board_return_paths
from eprjphys.solvers.thermal_25d import solve_coupled_electro_thermal_from_board
from eprjphys.version import __version__

__all__ = [
    "__version__",
    "generate_additive_patches",
    "load_jlc_board",
    "scan_board_return_paths",
    "solve_coupled_electro_thermal_from_board",
    "solve_dc_ir_from_board",
    "write_interactive_html_report",
]
