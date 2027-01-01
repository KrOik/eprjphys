"""Steady, transient, and coupled electro-thermal 2.5D solver entrypoints."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any

import numpy as np

from eprjphys.core.ir import ThermalEdgeClamp, Via
from eprjphys.core.progressive import current_progressive_tracker
from eprjphys.core.units import CU_ALPHA_20C
from eprjphys.solvers.collision_3d import BoardSurface3D
from eprjphys.solvers.dc_ir_25d import (
    CachedDCIRModel,
    DcIr25DResult,
    LayerCopperSpec,
    TerminalSpec,
    ViaSpec,
    solve_dc_ir_25d,
)
from eprjphys.solvers.dc_types import ContactCalibration, CoupledRoiConfig
from eprjphys.solvers.electro_thermal import is_electro_thermal_diverging
from eprjphys.solvers.progressive_hooks import check_solver_cancelled, record_progress_hook
from eprjphys.solvers.thermal_3d_mesh_voxel import (
    DEFAULT_CONTACT_TOL_MM,
    DEFAULT_MAX_TOTAL_VOXELS,
    DEFAULT_MAX_VOXELS_PER_SOLID,
    Solid3DThermalSpec,
)
from eprjphys.solvers.thermal_3d_voxel import (
    DEFAULT_MAX_SOLID_VOXELS,
    AirGapSpec,
    ThermalSolid3DSpec,
)
from eprjphys.solvers.thermal_convection import heat_balance_ok
from eprjphys.solvers.thermal_model import CachedThermalModel
from eprjphys.solvers.thermal_specs import (
    RHO_CP_CU_J_PER_M3K,
    RHO_CP_FR4_J_PER_M3K,
    BoardHeatSinkSpec,
    ChassisContactSpec,
    CoupledElectroThermal25DResult,
    ElectroThermalIteration,
    HeatSourceSpec,
    Thermal25DResult,
    ThermalLayerSpec,
    ThermalMaterialProps,
    ThermalViaSpec,
    TransientThermal25DResult,
    default_thermal_material_props,
)
from eprjphys.solvers.via_check import check_via_currents


def solve_thermal_25d(
    layers: Sequence[ThermalLayerSpec],
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    *,
    joule_power_map_w: np.ndarray | None = None,
    heat_sources: Sequence[HeatSourceSpec] = (),
    thermal_vias: Sequence[ThermalViaSpec | ViaSpec | Via] = (),
    ambient_temp_c: float = 25.0,
    materials: ThermalMaterialProps | None = None,
    default_board_thickness_mm: float = 1.6,
    top_n_hotspots: int = 10,
    min_hotspot_separation_mm: float | None = None,
    max_grid_cells: int = 500_000,
    solver: str = "auto",
    amg_threshold: int = 4_000,
    rad_tol_c: float = 1.0e-3,
    rad_max_iter: int = 24,
    initial_temp_c: np.ndarray | None = None,
    edge_clamps: Sequence[ThermalEdgeClamp] = (),
    board_area_fraction: np.ndarray | None = None,
    edge_perimeter_m: np.ndarray | None = None,
    board_sinks: Sequence[BoardHeatSinkSpec] = (),
    solids_3d: Sequence[ThermalSolid3DSpec] = (),
    air_gaps: Sequence[AirGapSpec] = (),
    board_surface_3d: BoardSurface3D | None = None,
    max_solid_voxels: int = DEFAULT_MAX_SOLID_VOXELS,
    solid_3d_specs: Sequence[Solid3DThermalSpec] = (),
    contact_tol_mm: float = DEFAULT_CONTACT_TOL_MM,
    max_voxels_per_solid: int = DEFAULT_MAX_VOXELS_PER_SOLID,
    max_total_voxels: int = DEFAULT_MAX_TOTAL_VOXELS,
    chassis_contacts: Sequence[ChassisContactSpec] = (),
) -> Thermal25DResult:
    """Solve steady-state 2.5D anisotropic PCB thermal conduction + convection/radiation."""
    if edge_clamps:
        materials = replace(materials or default_thermal_material_props(), edge_clamps=edge_clamps)
    model = CachedThermalModel.from_specs(
        layers=layers,
        x_coords_mm=x_coords_mm,
        y_coords_mm=y_coords_mm,
        dx_mm=dx_mm,
        dy_mm=dy_mm,
        heat_sources=heat_sources,
        thermal_vias=thermal_vias,
        ambient_temp_c=ambient_temp_c,
        materials=materials,
        default_board_thickness_mm=default_board_thickness_mm,
        top_n_hotspots=top_n_hotspots,
        min_hotspot_separation_mm=min_hotspot_separation_mm,
        max_grid_cells=max_grid_cells,
        solver=solver,
        amg_threshold=amg_threshold,
        board_area_fraction=board_area_fraction,
        edge_perimeter_m=edge_perimeter_m,
        board_sinks=board_sinks,
        solids_3d=solids_3d,
        air_gaps=air_gaps,
        board_surface_3d=board_surface_3d,
        max_solid_voxels=max_solid_voxels,
        solid_3d_specs=solid_3d_specs,
        contact_tol_mm=contact_tol_mm,
        max_voxels_per_solid=max_voxels_per_solid,
        max_total_voxels=max_total_voxels,
        chassis_contacts=chassis_contacts,
    )
    return model.solve_with_joule(
        joule_power_map_w=joule_power_map_w,
        initial_temp_c=initial_temp_c,
        rad_tol_c=rad_tol_c,
        rad_max_iter=rad_max_iter,
    )


def solve_transient_thermal_25d(
    layers: Sequence[ThermalLayerSpec],
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    *,
    duration_s: float | None = None,
    dt_s: float | None = None,
    n_steps: int | None = None,
    time_points_s: Sequence[float] | np.ndarray | None = None,
    time_grid_mode: str = "uniform",
    joule_power_map_w: np.ndarray | Callable[[float], np.ndarray | None] | None = None,
    power_scale: float | Callable[[float], float] = 1.0,
    device_power_scale: (
        Mapping[str, float | Callable[[float], float]]
        | Callable[[float], Mapping[str, float]]
        | None
    ) = None,
    device_waveforms: Mapping[str, Mapping[str, Any]] | None = None,
    joule_power_scale: float | Callable[[float], float] | None = None,
    joule_ref_temp_c: np.ndarray | float | None = None,
    joule_temp_coeff_per_k: float = CU_ALPHA_20C,
    heat_sources: Sequence[HeatSourceSpec] = (),
    thermal_vias: Sequence[ThermalViaSpec | ViaSpec | Via] = (),
    ambient_temp_c: float = 25.0,
    materials: ThermalMaterialProps | None = None,
    default_board_thickness_mm: float = 1.6,
    initial_temp_c: np.ndarray | float | None = None,
    initial_junction_temp_c: Mapping[str, float] | float | None = None,
    rho_cp_cu_j_per_m3k: float = RHO_CP_CU_J_PER_M3K,
    rho_cp_fr4_j_per_m3k: float = RHO_CP_FR4_J_PER_M3K,
    junction_capacitance_j_per_k: float | Mapping[str, float] | None = None,
    use_default_junction_capacitance: bool = True,
    top_n_hotspots: int = 10,
    min_hotspot_separation_mm: float | None = None,
    max_grid_cells: int = 500_000,
    solver: str = "auto",
    amg_threshold: int = 4_000,
    rad_tol_c: float = 1.0e-3,
    rad_max_iter: int = 6,
    edge_clamps: Sequence[ThermalEdgeClamp] = (),
    board_area_fraction: np.ndarray | None = None,
    edge_perimeter_m: np.ndarray | None = None,
    board_sinks: Sequence[BoardHeatSinkSpec] = (),
    solids_3d: Sequence[ThermalSolid3DSpec] = (),
    air_gaps: Sequence[AirGapSpec] = (),
    board_surface_3d: BoardSurface3D | None = None,
    max_solid_voxels: int = DEFAULT_MAX_SOLID_VOXELS,
    solid_3d_specs: Sequence[Solid3DThermalSpec] = (),
    contact_tol_mm: float = DEFAULT_CONTACT_TOL_MM,
    max_voxels_per_solid: int = DEFAULT_MAX_VOXELS_PER_SOLID,
    max_total_voxels: int = DEFAULT_MAX_TOTAL_VOXELS,
    chassis_contacts: Sequence[ChassisContactSpec] = (),
    record_snapshots: bool = False,
    max_snapshots: int | None = None,
) -> TransientThermal25DResult:
    """Solve transient / pulsed 2.5D anisotropic PCB thermal FVM using Backward Euler."""
    if edge_clamps:
        materials = replace(materials or default_thermal_material_props(), edge_clamps=edge_clamps)
    model = CachedThermalModel.from_specs(
        layers=layers,
        x_coords_mm=x_coords_mm,
        y_coords_mm=y_coords_mm,
        dx_mm=dx_mm,
        dy_mm=dy_mm,
        heat_sources=heat_sources,
        thermal_vias=thermal_vias,
        ambient_temp_c=ambient_temp_c,
        materials=materials,
        default_board_thickness_mm=default_board_thickness_mm,
        top_n_hotspots=top_n_hotspots,
        min_hotspot_separation_mm=min_hotspot_separation_mm,
        max_grid_cells=max_grid_cells,
        solver=solver,
        amg_threshold=amg_threshold,
        board_area_fraction=board_area_fraction,
        edge_perimeter_m=edge_perimeter_m,
        board_sinks=board_sinks,
        solids_3d=solids_3d,
        air_gaps=air_gaps,
        board_surface_3d=board_surface_3d,
        max_solid_voxels=max_solid_voxels,
        solid_3d_specs=solid_3d_specs,
        contact_tol_mm=contact_tol_mm,
        max_voxels_per_solid=max_voxels_per_solid,
        max_total_voxels=max_total_voxels,
        chassis_contacts=chassis_contacts,
    )
    return model.solve_transient(
        duration_s=duration_s,
        dt_s=dt_s,
        n_steps=n_steps,
        time_points_s=time_points_s,
        time_grid_mode=time_grid_mode,
        joule_power_map_w=joule_power_map_w,
        power_scale=power_scale,
        device_power_scale=device_power_scale,
        device_waveforms=device_waveforms,
        joule_power_scale=joule_power_scale,
        joule_ref_temp_c=joule_ref_temp_c,
        joule_temp_coeff_per_k=joule_temp_coeff_per_k,
        initial_temp_c=initial_temp_c,
        initial_junction_temp_c=initial_junction_temp_c,
        rho_cp_cu_j_per_m3k=rho_cp_cu_j_per_m3k,
        rho_cp_fr4_j_per_m3k=rho_cp_fr4_j_per_m3k,
        junction_capacitance_j_per_k=junction_capacitance_j_per_k,
        use_default_junction_capacitance=use_default_junction_capacitance,
        rad_tol_c=rad_tol_c,
        rad_max_iter=rad_max_iter,
        top_n_hotspots=top_n_hotspots,
        record_snapshots=record_snapshots,
        max_snapshots=max_snapshots,
    )


def _report_iteration(step: int, limit: int, delta: float, tol: float) -> None:
    tracker = current_progressive_tracker()
    if tracker is not None:
        detail = f"电热耦合迭代第 {step} 轮（最大温差 {delta:.3g} K）"
        tracker.update_subprogress(
            "thermal_coupled", 1.0 if delta <= tol else step / limit, detail, step, limit
        )
        tracker.emit_solver_event("thermal_iteration", {
            "iteration": step, "max_iter": limit, "max_delta_t_c": delta, "detail_zh": detail,
        })
        if step == 1:
            record_progress_hook("thermal_iteration", limit)
    check_solver_cancelled()


def solve_coupled_electro_thermal_25d(
    layers: Sequence[LayerCopperSpec | Mapping[str, Any]],
    sources: Sequence[TerminalSpec],
    sinks: Sequence[TerminalSpec],
    vias: Sequence[ViaSpec | Via] = (),
    *,
    thermal_vias: Sequence[ThermalViaSpec | ViaSpec | Via] = (),
    heat_sources: Sequence[HeatSourceSpec] = (),
    copper_fill_override: np.ndarray | None = None,
    background_copper_fill: float = 0.15,
    dx_mm: float = 0.5,
    dy_mm: float = 0.5,
    bounds_mm: tuple[float, float, float, float] | None = None,
    ambient_temp_c: float = 25.0,
    materials: ThermalMaterialProps | None = None,
    default_board_thickness_mm: float = 1.6,
    damping: float = 0.7,
    tol_c: float = 1.0e-2,
    max_iter: int = 30,
    max_safe_temp_c: float = 250.0,
    top_n_hotspots: int = 10,
    max_grid_cells: int = 500_000,
    auto_coarsen: bool = False,
    solver: str = "auto",
    ignore_disconnected_sinks: bool = False,
    use_cache: bool = True,
    coupled_roi: CoupledRoiConfig | None = None,
    contact_calibration: ContactCalibration | None = None,
) -> CoupledElectroThermal25DResult:
    """Bidirectionally couple 2.5D DC IR-Drop Joule heating and 2.5D anisotropic thermal FVM.

    When `use_cache=True` (default), geometry rasterization, island detection, via stencils,
    and static thermal conductance matrices are built ONCE and reused across all fixed-point
    iterations for a multi-x speedup with identical numerical results.
    """
    if not (0.0 < damping <= 1.0):
        raise ValueError("damping must be in (0, 1].")
    if tol_c <= 0.0:
        raise ValueError("tol_c must be positive.")
    if max_iter <= 0:
        raise ValueError("max_iter must be positive.")
    check_solver_cancelled()

    all_thermal_vias: list[ThermalViaSpec | ViaSpec | Via] = list(vias) + list(thermal_vias)
    device_power_w = float(sum(max(hs.power_w, 0.0) for hs in heat_sources))

    trace: list[ElectroThermalIteration] = []
    raw_diffs: list[float] = []
    peak_temps: list[float] = []

    last_ir: DcIr25DResult | None = None
    last_th: Thermal25DResult | None = None

    ir_model: CachedDCIRModel | None = None
    th_model: CachedThermalModel | None = None

    if use_cache:
        ir_model = CachedDCIRModel.from_specs(
            layers=layers,
            sources=sources,
            sinks=sinks,
            vias=vias,
            dx_mm=dx_mm,
            dy_mm=dy_mm,
            bounds_mm=bounds_mm,
            default_board_thickness_mm=default_board_thickness_mm,
            top_n_hotspots=top_n_hotspots,
            max_grid_cells=max_grid_cells,
            auto_coarsen=auto_coarsen,
            solver=solver,
            ignore_disconnected_sinks=ignore_disconnected_sinks,
        )
        if copper_fill_override is not None:
            fill_3d = np.clip(np.asarray(copper_fill_override, dtype=np.float64), 0.0, 1.0)
        else:
            fill_3d = np.where(ir_model.copper_mask, 1.0, float(background_copper_fill))

        th_layers = [
            ThermalLayerSpec(
                name=name,
                copper_thickness_m=float(thick),
                copper_fill=fill_3d[i],
                z_mm=z_val,
            )
            for i, (name, thick, z_val) in enumerate(
                zip(
                    ir_model.layer_names,
                    ir_model.thicknesses_m,
                    ir_model.layer_z_mm,
                    strict=True,
                )
            )
        ]
        th_model = CachedThermalModel.from_specs(
            layers=th_layers,
            x_coords_mm=ir_model.x_coords_mm,
            y_coords_mm=ir_model.y_coords_mm,
            dx_mm=ir_model.dx_mm,
            dy_mm=ir_model.dy_mm,
            heat_sources=heat_sources,
            thermal_vias=all_thermal_vias,
            ambient_temp_c=ambient_temp_c,
            materials=materials,
            default_board_thickness_mm=default_board_thickness_mm,
            top_n_hotspots=top_n_hotspots,
            max_grid_cells=max_grid_cells,
            solver=solver,
        )
        temp_field: float | np.ndarray = np.full(
            ir_model.copper_mask.shape, float(ambient_temp_c), dtype=np.float64
        )
    else:
        temp_field = float(ambient_temp_c)

    actual_dx_mm = dx_mm
    actual_dy_mm = dy_mm
    actual_bounds = bounds_mm
    prev_peak_map: np.ndarray | None = None

    for step in range(1, max_iter + 1):
        check_solver_cancelled()
        if ir_model is not None and th_model is not None:
            ir_res = ir_model.solve_with_temperature(
                temp_field, coupled_roi=coupled_roi, contact_calibration=contact_calibration,
            )
            th_res = th_model.solve_with_joule(
                joule_power_map_w=ir_res.joule_power_map_w,
                initial_temp_c=temp_field if isinstance(temp_field, np.ndarray) else None,
            )
        else:
            ir_res = solve_dc_ir_25d(
                layers=layers,
                sources=sources,
                sinks=sinks,
                vias=vias,
                dx_mm=actual_dx_mm,
                dy_mm=actual_dy_mm,
                bounds_mm=actual_bounds,
                temp_c=temp_field,
                default_board_thickness_mm=default_board_thickness_mm,
                top_n_hotspots=top_n_hotspots,
                max_grid_cells=max_grid_cells,
                auto_coarsen=auto_coarsen if step == 1 else False,
                solver=solver,
                ignore_disconnected_sinks=ignore_disconnected_sinks,
                coupled_roi=coupled_roi, contact_calibration=contact_calibration,
            )
            if step == 1:
                actual_dx_mm = ir_res.dx_mm
                actual_dy_mm = ir_res.dy_mm
                actual_bounds = (
                    float(ir_res.x_coords_mm[0] - 0.5 * actual_dx_mm),
                    float(ir_res.y_coords_mm[0] - 0.5 * actual_dy_mm),
                    float(ir_res.x_coords_mm[-1] + 0.5 * actual_dx_mm),
                    float(ir_res.y_coords_mm[-1] + 0.5 * actual_dy_mm),
                )
                temp_field = np.full_like(ir_res.voltage_v, float(ambient_temp_c), dtype=np.float64)

            if copper_fill_override is not None:
                fill_3d = np.clip(np.asarray(copper_fill_override, dtype=np.float64), 0.0, 1.0)
            else:
                fill_3d = np.where(ir_res.copper_mask, 1.0, float(background_copper_fill))

            th_layers = [
                ThermalLayerSpec(
                    name=name,
                    copper_thickness_m=thick,
                    copper_fill=fill_3d[i],
                    z_mm=z_val,
                )
                for i, (name, thick, z_val) in enumerate(
                    zip(
                        ir_res.layer_names,
                        ir_res.layer_thicknesses_m,
                        ir_res.layer_z_mm,
                        strict=True,
                    )
                )
            ]

            th_res = solve_thermal_25d(
                layers=th_layers,
                x_coords_mm=ir_res.x_coords_mm,
                y_coords_mm=ir_res.y_coords_mm,
                dx_mm=ir_res.dx_mm,
                dy_mm=ir_res.dy_mm,
                joule_power_map_w=ir_res.joule_power_map_w,
                heat_sources=heat_sources,
                thermal_vias=all_thermal_vias,
                ambient_temp_c=ambient_temp_c,
                materials=materials,
                default_board_thickness_mm=default_board_thickness_mm,
                top_n_hotspots=top_n_hotspots,
                max_grid_cells=max_grid_cells,
                solver=solver,
                initial_temp_c=temp_field if isinstance(temp_field, np.ndarray) else None,
            )

        last_ir = ir_res
        last_th = th_res

        assert isinstance(temp_field, np.ndarray)
        if prev_peak_map is None:
            prev_peak_map = temp_field.copy()
        curr_peak_map = th_res.peak_map_c if th_res.peak_map_c is not None else th_res.temperature_c
        raw_diff = max(
            float(np.max(np.abs(th_res.temperature_c - temp_field))),
            float(np.max(np.abs(curr_peak_map - prev_peak_map))),
        )
        raw_diffs.append(raw_diff)
        peak_temps.append(th_res.peak_temp_c)
        _report_iteration(step, max_iter, raw_diff, tol_c)

        trace.append(
            ElectroThermalIteration(
                iteration=step,
                peak_temp_c=th_res.peak_temp_c,
                mean_temp_c=th_res.mean_temp_c,
                max_delta_t_c=raw_diff,
                joule_power_w=ir_res.joule_power_w,
                max_ir_drop_v=ir_res.max_ir_drop_v,
            )
        )

        diverging = is_electro_thermal_diverging(raw_diffs, peak_temps)
        if not np.isfinite(th_res.peak_temp_c) or th_res.peak_temp_c > max_safe_temp_c or diverging:
            via_report = check_via_currents(ir_res.via_currents, ambient_temp_c=ambient_temp_c)
            return CoupledElectroThermal25DResult(
                converged=False,
                thermal_runaway_risk=True,
                iterations=step,
                ambient_temp_c=float(ambient_temp_c),
                peak_temp_c=th_res.peak_temp_c,
                peak_temp_rise_c=th_res.peak_temp_rise_c,
                joule_power_w=ir_res.joule_power_w,
                device_power_w=device_power_w,
                total_power_w=ir_res.joule_power_w + device_power_w,
                thermal_result=th_res,
                final_ir_result=ir_res,
                via_check=via_report,
                trace=trace,
            )

        if raw_diff <= tol_c and th_res.boundary_converged and heat_balance_ok(th_res):
            via_report = check_via_currents(ir_res.via_currents, ambient_temp_c=ambient_temp_c)
            return CoupledElectroThermal25DResult(
                converged=True,
                thermal_runaway_risk=False,
                iterations=step,
                ambient_temp_c=float(ambient_temp_c),
                peak_temp_c=th_res.peak_temp_c,
                peak_temp_rise_c=th_res.peak_temp_rise_c,
                joule_power_w=ir_res.joule_power_w,
                device_power_w=device_power_w,
                total_power_w=ir_res.joule_power_w + device_power_w,
                thermal_result=th_res,
                final_ir_result=ir_res,
                via_check=via_report,
                trace=trace,
            )

        if step == 1:
            temp_field = th_res.temperature_c.copy()
            prev_peak_map = curr_peak_map.copy()
        else:
            temp_field = damping * th_res.temperature_c + (1.0 - damping) * temp_field
            prev_peak_map = damping * curr_peak_map + (1.0 - damping) * prev_peak_map

    assert last_ir is not None and last_th is not None
    via_report = check_via_currents(last_ir.via_currents, ambient_temp_c=ambient_temp_c)
    return CoupledElectroThermal25DResult(
        converged=False,
        thermal_runaway_risk=False,
        iterations=max_iter,
        ambient_temp_c=float(ambient_temp_c),
        peak_temp_c=last_th.peak_temp_c,
        peak_temp_rise_c=last_th.peak_temp_rise_c,
        joule_power_w=last_ir.joule_power_w,
        device_power_w=device_power_w,
        total_power_w=last_ir.joule_power_w + device_power_w,
        thermal_result=last_th,
        final_ir_result=last_ir,
        via_check=via_report,
        trace=trace,
    )
