"""Temperature-dependent rail losses for the thermal workbench."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import numpy as np

from eprjphys.core.ir import BoardGeometry
from eprjphys.solvers.dc_ir_25d import CachedDCIRModel, DcIr25DResult
from eprjphys.solvers.electro_thermal import is_electro_thermal_diverging
from eprjphys.solvers.loop_ir import build_return_model
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.thermal_25d import CachedThermalModel, Thermal25DResult
from eprjphys.solvers.thermal_25d import heat_balance_ok as _heat_balance_ok
from eprjphys.solvers.thermal_runtime import initial_board_rise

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
    dc = dict(dc)
    include_ground = dc.pop("include_loop_gnd", False)
    ground_net = dc.pop("gnd_net", None)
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
    ground_coupling = None
    fragment_c = (None if initial_delta is None else ambient + initial_delta[model.sec_all_nodes])
    residuals: list[float] = []
    peak_temps: list[float] = []
    for iteration in range(1, _MAX_ITERATIONS + 1):
        check_solver_cancelled()
        active = coupling.at_temperature(fragment_c)
        ir = active.solve_with_temperature(temp_c=temperature)
        watts = ir.joule_power_map_w
        fragment_w = coupling.losses(active, ir, temperature)
        if include_ground:
            if ground_coupling is None:
                path, ground = build_return_model(
                    board, power=ir, **dc, gnd_net=ground_net,
                    max_grid_cells=grid.max_grid_cells,
                )
                ground_net = path.net
                ground_coupling = model.bind_rail_fragments(ground)
            active_ground = ground_coupling.at_temperature(fragment_c)
            ground_ir = active_ground.solve_with_temperature(temp_c=temperature)
            watts = watts + ground_ir.joule_power_map_w
            extra = ground_coupling.losses(active_ground, ground_ir, temperature)
            if extra is not None:
                fragment_w = extra if fragment_w is None else fragment_w + extra
        if not np.isfinite(watts).all():
            raise ValueError("焦耳热功率场无效，请核对边界和电流")
        # The first DC solve above still uses the actual initial temperature.
        # Only the inner heat solve uses a bulk rise estimate on a cold start.
        seed = initial_delta if iteration == 1 else model._last_delta_t_flat
        if seed is None:
            seed = initial_board_rise(model, float(model.port_power_w.sum() + watts.sum()))
        # Keep this solve last so device self-heating uses the same boundary matrix.
        result = model.solve_with_joule(
            joule_power_map_w=watts,
            initial_temp_c=temperature,
            _fragment_w=fragment_w,
            # Warm start the inner solve from the complete previous solution.
            # The damped electrical input above still determines the new losses.
            # A board raster alone loses the junction and split-foil temperatures.
            _initial_delta_t_full=seed,
            _feedback_update=iteration > 1,
            rad_tol_c=5.0e-4,
            rad_max_iter=32,
        )
        result.joule_power_map_w = np.asarray(watts, dtype=np.float64).copy()
        if include_ground:
            result.ground_joule_power_w = ground_ir.joule_power_w
            result.return_net = ground_net
            result.return_notes = tuple(path.notes)
        if not np.isfinite(result.temperature_c).all():
            raise ValueError("温度场无效，请核对边界和功耗")
        peak_c = max(float(result.peak_temp_c), float(np.max(result.temperature_c)))
        if not np.isfinite(result.peak_temp_c) or peak_c > _MAX_SAFE_TEMP_C:
            return ir, result, iteration, False
        residual = float(np.max(np.abs(result.temperature_c - temperature)))
        if len(coupling.src) or (ground_coupling is not None and len(ground_coupling.src)):
            next_c = ambient + model._last_delta_t_flat[model.sec_all_nodes]
            old = ambient if fragment_c is None else fragment_c
            residual = max(residual, float(np.max(abs(next_c-old))))
            fragment_c = next_c if iteration == 1 else _DAMPING*next_c + (1-_DAMPING)*old
        residuals.append(residual)
        peak_temps.append(peak_c)
        if is_electro_thermal_diverging(residuals, peak_temps):
            return ir, result, iteration, False
        if residual <= _TOL_C and result.boundary_converged and _heat_balance_ok(result):
            return ir, result, iteration, True
        if iteration == 1:
            temperature = result.temperature_c
        else:
            temperature = _DAMPING * result.temperature_c + (1.0 - _DAMPING) * temperature
    return ir, result, iteration, False
