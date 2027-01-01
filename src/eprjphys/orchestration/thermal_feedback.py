"""Temperature-dependent rail losses for the thermal workbench."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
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


@dataclass
class FeedbackRunResult:
    ir: DcIr25DResult
    result: Thermal25DResult
    iterations: int
    converged: bool
    total_joule_map_w: np.ndarray
    supply_joule_power_w: float
    ground_joule_power_w: float
    joule_power_w: float
    drop_mv: float
    rail_losses: tuple[dict[str, Any], ...]


def _normalize_dc_specs(dc: Mapping[str, Any] | Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    if isinstance(dc, Mapping):
        return [dict(dc)]
    specs = [dict(item) for item in dc]
    if not specs:
        raise ValueError("计入焦耳热需要至少指定一个供电网络。")
    seen: set[str] = set()
    for spec in specs:
        net_name = str(spec.get("net") or "").strip()
        if not net_name:
            raise ValueError("焦耳热网络名称不能为空。")
        if net_name in seen:
            raise ValueError(f"焦耳热网络重复: {net_name}")
        seen.add(net_name)
    return specs


def solve_feedback_rails(
    board: BoardGeometry,
    dc: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    grid: BoardDiscretization,
    model: CachedThermalModel,
    ambient: float,
    *,
    initial_delta: np.ndarray | None = None,
) -> FeedbackRunResult:
    """Iterate local copper temperatures and additive multi-rail losses on the shared board grid."""
    specs = _normalize_dc_specs(dc)
    rail_entries: list[dict[str, Any]] = []
    for raw_spec in specs:
        rail_dc = dict(raw_spec)
        include_ground = bool(rail_dc.pop("include_loop_gnd", False))
        ground_net = rail_dc.pop("gnd_net", None)
        rail_model = CachedDCIRModel.from_board(
            board,
            **rail_dc,
            dx_mm=grid.dx_mm,
            dy_mm=grid.dx_mm,
            max_grid_cells=grid.max_grid_cells,
            discretization=grid,
            ignore_disconnected_sinks=True,
        )
        rail_entries.append(
            {
                "dc": rail_dc,
                "net": str(rail_dc["net"]),
                "current_a": float(rail_dc["total_current_a"]),
                "include_ground": include_ground,
                "ground_net": ground_net,
                "rail": rail_model,
                "coupling": model.bind_rail_fragments(rail_model),
                "ground_coupling": None,
                "return_path": None,
            }
        )

    grid_shape = rail_entries[0]["rail"].copper_mask.shape
    temperature = (
        np.full(grid_shape, ambient, dtype=float)
        if initial_delta is None
        else ambient + initial_delta[: model.n_grid].reshape(grid_shape)
    )
    fragment_c = None if initial_delta is None else ambient + initial_delta[model.sec_all_nodes]
    residuals: list[float] = []
    peak_temps: list[float] = []

    primary_ir: DcIr25DResult | None = None
    result: Thermal25DResult | None = None
    total_watts = np.zeros(grid_shape, dtype=float)
    total_supply_w = 0.0
    total_ground_w = 0.0
    max_drop_mv = 0.0
    rail_losses: list[dict[str, Any]] = []

    for iteration in range(1, _MAX_ITERATIONS + 1):
        check_solver_cancelled()
        watts: np.ndarray | None = None
        fragment_w: np.ndarray | None = None
        total_supply_w = 0.0
        total_ground_w = 0.0
        max_drop_mv = 0.0
        return_nets: list[str] = []
        return_notes: list[str] = []
        rail_losses = []

        for entry in rail_entries:
            coupling = entry["coupling"]
            active = coupling.at_temperature(fragment_c)
            ir = active.solve_with_temperature(temp_c=temperature)
            if primary_ir is None or entry is rail_entries[0]:
                primary_ir = ir
            rail_supply_w = float(ir.joule_power_map_w.sum())
            rail_drop_mv = 1000.0 * float(ir.max_ir_drop_v)
            total_supply_w += rail_supply_w
            if rail_drop_mv > max_drop_mv:
                max_drop_mv = rail_drop_mv
            watts = ir.joule_power_map_w if watts is None else watts + ir.joule_power_map_w
            fw = coupling.losses(active, ir, temperature)
            if fw is not None:
                fragment_w = fw if fragment_w is None else fragment_w + fw

            rail_ground_w = 0.0
            rail_return_net: str | None = None
            rail_return_notes: tuple[str, ...] = ()
            if entry["include_ground"]:
                if entry["ground_coupling"] is None:
                    path, ground = build_return_model(
                        board,
                        power=ir,
                        **entry["dc"],
                        gnd_net=entry["ground_net"],
                        max_grid_cells=grid.max_grid_cells,
                    )
                    entry["ground_net"] = path.net
                    entry["return_path"] = path
                    entry["ground_coupling"] = model.bind_rail_fragments(ground)
                active_ground = entry["ground_coupling"].at_temperature(fragment_c)
                ground_ir = active_ground.solve_with_temperature(temp_c=temperature)
                watts = watts + ground_ir.joule_power_map_w
                extra = entry["ground_coupling"].losses(active_ground, ground_ir, temperature)
                if extra is not None:
                    fragment_w = extra if fragment_w is None else fragment_w + extra
                rail_ground_w = float(ground_ir.joule_power_w)
                total_ground_w += rail_ground_w
                rail_return_net = entry["ground_net"]
                if rail_return_net and rail_return_net not in return_nets:
                    return_nets.append(rail_return_net)
                path = entry["return_path"]
                rail_return_notes = tuple(path.notes) if path is not None else ()
                for note in rail_return_notes:
                    if note not in return_notes:
                        return_notes.append(note)

            rail_losses.append(
                {
                    "net": entry["net"],
                    "current_a": entry["current_a"],
                    "supply_joule_power_w": rail_supply_w,
                    "ground_joule_power_w": rail_ground_w,
                    "joule_power_w": rail_supply_w + rail_ground_w,
                    "drop_mv": rail_drop_mv,
                    "include_loop_gnd": entry["include_ground"],
                    "return_net": rail_return_net,
                    "ground_return_estimated": bool(rail_return_notes),
                    "return_notes": list(rail_return_notes),
                }
            )

        assert watts is not None
        assert primary_ir is not None
        total_watts = watts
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
        if return_nets:
            result.ground_joule_power_w = total_ground_w
            result.return_net = return_nets[0] if len(return_nets) == 1 else ", ".join(return_nets)
            result.return_notes = tuple(return_notes)
        if not np.isfinite(result.temperature_c).all():
            raise ValueError("温度场无效，请核对边界和功耗")
        peak_c = max(float(result.peak_temp_c), float(np.max(result.temperature_c)))
        if not np.isfinite(result.peak_temp_c) or peak_c > _MAX_SAFE_TEMP_C:
            return FeedbackRunResult(
                ir=primary_ir,
                result=result,
                iterations=iteration,
                converged=False,
                total_joule_map_w=total_watts,
                supply_joule_power_w=total_supply_w,
                ground_joule_power_w=total_ground_w,
                joule_power_w=total_supply_w + total_ground_w,
                drop_mv=max_drop_mv,
                rail_losses=tuple(rail_losses),
            )
        residual = float(np.max(np.abs(result.temperature_c - temperature)))
        has_fragments = any(
            len(e["coupling"].src)
            or (e["ground_coupling"] is not None and len(e["ground_coupling"].src))
            for e in rail_entries
        )
        if has_fragments:
            next_c = ambient + model._last_delta_t_flat[model.sec_all_nodes]
            old = ambient if fragment_c is None else fragment_c
            residual = max(residual, float(np.max(abs(next_c - old))))
            fragment_c = next_c if iteration == 1 else _DAMPING * next_c + (1 - _DAMPING) * old
        residuals.append(residual)
        peak_temps.append(peak_c)
        if is_electro_thermal_diverging(residuals, peak_temps):
            return FeedbackRunResult(
                ir=primary_ir,
                result=result,
                iterations=iteration,
                converged=False,
                total_joule_map_w=total_watts,
                supply_joule_power_w=total_supply_w,
                ground_joule_power_w=total_ground_w,
                joule_power_w=total_supply_w + total_ground_w,
                drop_mv=max_drop_mv,
                rail_losses=tuple(rail_losses),
            )
        if residual <= _TOL_C and result.boundary_converged and _heat_balance_ok(result):
            return FeedbackRunResult(
                ir=primary_ir,
                result=result,
                iterations=iteration,
                converged=True,
                total_joule_map_w=total_watts,
                supply_joule_power_w=total_supply_w,
                ground_joule_power_w=total_ground_w,
                joule_power_w=total_supply_w + total_ground_w,
                drop_mv=max_drop_mv,
                rail_losses=tuple(rail_losses),
            )
        if iteration == 1:
            temperature = result.temperature_c
        else:
            temperature = _DAMPING * result.temperature_c + (1.0 - _DAMPING) * temperature

    assert primary_ir is not None and result is not None
    return FeedbackRunResult(
        ir=primary_ir,
        result=result,
        iterations=_MAX_ITERATIONS,
        converged=False,
        total_joule_map_w=total_watts,
        supply_joule_power_w=total_supply_w,
        ground_joule_power_w=total_ground_w,
        joule_power_w=total_supply_w + total_ground_w,
        drop_mv=max_drop_mv,
        rail_losses=tuple(rail_losses),
    )


def solve_feedback(
    board: BoardGeometry,
    dc: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    grid: BoardDiscretization,
    model: CachedThermalModel,
    ambient: float,
    *,
    initial_delta: np.ndarray | None = None,
) -> tuple[DcIr25DResult, Thermal25DResult, int, bool]:
    """Iterate local copper temperatures and losses on the shared board grid."""
    run = solve_feedback_rails(
        board, dc, grid, model, ambient, initial_delta=initial_delta
    )
    return run.ir, run.result, run.iterations, run.converged
