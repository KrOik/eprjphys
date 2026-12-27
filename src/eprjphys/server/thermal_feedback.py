"""Temperature-dependent rail losses for the thermal workbench."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import numpy as np

from eprjphys.core.ir import BoardGeometry
from eprjphys.solvers.dc_ir_25d import CachedDCIRModel, DcIr25DResult
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.thermal_25d import CachedThermalModel, Thermal25DResult

_MAX_ITERATIONS = 30
_TOL_C = 1.0e-2
_DAMPING = 0.7
_MAX_SAFE_TEMP_C = 250.0


def solve_feedback(
    board: BoardGeometry,
    dc: Mapping[str, Any],
    grid: BoardDiscretization,
    model: CachedThermalModel,
    ambient: float,
    *,
    initial_delta: np.ndarray | None = None,
) -> tuple[DcIr25DResult, Thermal25DResult, int, bool]:
    """Iterate local copper temperatures and losses on the shared board grid."""
    rail = CachedDCIRModel.from_board(
        board,
        **dc,
        dx_mm=grid.dx_mm,
        dy_mm=grid.dx_mm,
        max_grid_cells=grid.max_grid_cells,
        discretization=grid,
        ignore_disconnected_sinks=True,
    )
    temperature = (
        np.full(rail.copper_mask.shape, ambient, dtype=float)
        if initial_delta is None
        else ambient + initial_delta[:model.n_grid].reshape(rail.copper_mask.shape)
    )
    coupling = model.bind_rail_fragments(rail)
    fragment_c = (None if initial_delta is None else ambient + initial_delta[model.sec_all_nodes])
    for iteration in range(1, _MAX_ITERATIONS + 1):
        check_solver_cancelled()
        active = coupling.at_temperature(fragment_c)
        ir = active.solve_with_temperature(temp_c=temperature)
        if not np.isfinite(ir.joule_power_map_w).all():
            raise ValueError("焦耳热功率场无效，请核对边界和电流")
        # Keep this solve last so device self-heating uses the same boundary matrix.
        result = model.solve_with_joule(
            joule_power_map_w=ir.joule_power_map_w,
            initial_temp_c=temperature,
            _fragment_w=coupling.losses(active, ir, temperature),
            _initial_delta_t_full=initial_delta if iteration == 1 else None,
            rad_tol_c=5.0e-4,
            rad_max_iter=32,
        )
        if not np.isfinite(result.temperature_c).all():
            raise ValueError("温度场无效，请核对边界和功耗")
        if not np.isfinite(result.peak_temp_c) or max(result.peak_temp_c, float(np.max(result.temperature_c))) > _MAX_SAFE_TEMP_C:
            return ir, result, iteration, False
        residual = float(np.max(np.abs(result.temperature_c - temperature)))
        if len(coupling.src):
            next_c = ambient + model._last_delta_t_flat[model.sec_all_nodes]
            old = ambient if fragment_c is None else fragment_c
            residual = max(residual, float(np.max(abs(next_c-old))))
            fragment_c = next_c if iteration == 1 else _DAMPING*next_c + (1-_DAMPING)*old
        if residual <= _TOL_C and result.boundary_converged:
            return ir, result, iteration, True
        if iteration == 1:
            temperature = result.temperature_c
        else:
            temperature = _DAMPING * result.temperature_c + (1.0 - _DAMPING) * temperature
    return ir, result, iteration, False
