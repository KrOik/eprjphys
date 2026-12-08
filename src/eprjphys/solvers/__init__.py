"""Deterministic physical solvers (zero LLM dependency)."""

from __future__ import annotations

from eprjphys.solvers.analytical import (
    TraceAnalyticalResult,
    copper_resistivity,
    ipc2152_approx_current_a,
    trace_dc_resistance_ohm,
    trace_ir_drop_and_power,
    via_barrel_resistance_ohm,
)
from eprjphys.solvers.dc_ir import DcIrGridResult, solve_dc_ir_grid
from eprjphys.solvers.electro_thermal import (
    ElectroThermalResult,
    solve_coupled_electro_thermal,
)
from eprjphys.solvers.return_path import (
    ReturnPathCheckResult,
    SplitCrossing,
    check_trace_return_path,
)

__all__ = [
    "DcIrGridResult",
    "ElectroThermalResult",
    "ReturnPathCheckResult",
    "SplitCrossing",
    "TraceAnalyticalResult",
    "check_trace_return_path",
    "copper_resistivity",
    "ipc2152_approx_current_a",
    "solve_coupled_electro_thermal",
    "solve_dc_ir_grid",
    "trace_dc_resistance_ohm",
    "trace_ir_drop_and_power",
    "via_barrel_resistance_ohm",
]
