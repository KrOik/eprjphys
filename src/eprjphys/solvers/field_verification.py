"""Two-grid sensitivity and unit-checked comparisons to independent field references."""

from __future__ import annotations

import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.core.intent import PowerIntent
from eprjphys.core.ir import BoardGeometry, copper_layer_z_mm
from eprjphys.core.telemetry import get_telemetry_tracker
from eprjphys.solvers.benchmark_reference import (
    CaseComparisonResult,
    ReferenceCase,
    evaluate_reference_case,
)
from eprjphys.solvers.dc_ir_25d import DcIr25DResult, TerminalSpec, solve_dc_ir_from_board
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.multiphysics_core import (
    ConservationAudit,
    PhysicsProvenance,
    evaluate_refinement_series,
)
from eprjphys.solvers.thermal_25d import (
    HeatSourceSpec,
    Thermal25DResult,
    ThermalLayerSpec,
    ThermalMaterialProps,
    _extract_stackup_layer_thermal_k,
    build_thermal_material_props,
    compute_board_outline_and_edge,
    compute_board_thermal_copper_fill,
    default_thermal_material_props,
    extract_board_end_heat_sinks,
    extract_board_thermal_vias,
    extract_device_heat_sources_from_board,
    solve_thermal_25d,
)


def compare_field_reference(
    case: ReferenceCase,
    *,
    dc: DcIr25DResult | None = None,
    thermal: Thermal25DResult | None = None,
) -> CaseComparisonResult:
    """Compare only named observables with explicit units. Missing metrics fail closed."""
    observed: dict[str, tuple[float, str]] = {}
    if dc is not None:
        observed.update(
            {
                "max_ir_drop_mv": (dc.max_ir_drop_v * 1e3, "mV"),
                "sink_avg_ir_drop_mv": (dc.sink_avg_ir_drop_v * 1e3, "mV"),
                "effective_resistance_mohm": (dc.effective_resistance_ohm * 1e3, "mOhm"),
                "joule_power_w": (dc.joule_power_w, "W"),
                "peak_current_density_a_per_mm2": (dc.peak_current_density_a_per_mm2, "A/mm2"),
            }
        )
        for name, voltage in dc.sink_voltages_v.items():
            observed[f"sink_voltage_v/{name}"] = voltage, "V"
        for via in dc.via_currents:
            if via.via_id and via.connected:
                key = f"via_peak_abs_a/{via.via_id}"
                if key in observed:
                    raise ValueError("Via identities must be unique for reference comparison.")
                observed[key] = via.abs_current_a, "A"
    if thermal is not None:
        observed["peak_temp_c"] = thermal.peak_temp_c, "degC"
        observed["peak_temp_rise_c"] = thermal.peak_temp_rise_c, "K"
    actual = {}
    for metric in case.metrics:
        if metric.name in observed:
            value, unit = observed[metric.name]
            if metric.unit != unit:
                raise ValueError(f"{metric.name} requires {unit}, received {metric.unit!r}.")
            actual[metric.name] = value
    return evaluate_reference_case(case, actual)


@dataclass(frozen=True, slots=True)
class GridComparison:
    coarse: DcIr25DResult
    fine: DcIr25DResult | None
    change: Mapping[str, float]
    stable: Mapping[str, bool]
    issues: tuple[str, ...]
    reference: CaseComparisonResult | None

    @property
    def drop_stable(self) -> bool:
        return not self.issues and self.stable.get("max_ir_drop_mv", False)


def dc_bounds(result):
    """Outer grid faces, not the centers of the end cells."""
    x, y = result.x_coords_mm, result.y_coords_mm
    hx, hy = result.dx_mm / 2, result.dy_mm / 2
    return x[0] - hx, y[0] - hy, x[-1] + hx, y[-1] + hy


def dc_metrics(result):
    """Observable, physical unit and near-zero absolute tolerance."""
    return {
        "max_ir_drop_mv": (result.max_ir_drop_v * 1e3, "mV", 0.01),
        "sink_avg_ir_drop_mv": (result.sink_avg_ir_drop_v * 1e3, "mV", 0.01),
        "joule_power_w": (result.joule_power_w, "W", 1e-9),
        "peak_current_density_a_per_mm2": (result.peak_current_density_a_per_mm2, "A/mm²", 0.01),
    }


def _require_real_float(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a real number, got {type(value).__name__}.")
    val = float(value)
    if not math.isfinite(val):
        raise ValueError(f"{name} must be finite, got {value!r}.")
    return val


def verify_dc_grid(
    board: BoardGeometry,
    net: str,
    sources: Sequence[TerminalSpec] | None = None,
    sinks: Sequence[TerminalSpec] | None = None,
    *,
    source_refs: Sequence[str] = (),
    sink_refs: Sequence[str] = (),
    v_source: float = 3.3,
    total_current_a: float | None = None,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    dx_mm: float = 0.5,
    temp_c: float = 25.0,
    max_grid_cells: int = 500_000,
    relative_tolerance: float = 0.05,
    reference: ReferenceCase | None = None,
) -> GridComparison:
    """Solve at h and h/2 with identical domain, physical terminals and temperature.

    Stability is a two-sample indicator. A failed or unaffordable second solve
    cannot certify the coarse result. A reference is compared to the fine solve.
    """
    relative_tolerance = _require_real_float(relative_tolerance, "relative_tolerance")
    if relative_tolerance < 0:
        raise ValueError("relative_tolerance must be finite and nonnegative.")
    dx_mm = _require_real_float(dx_mm, "dx_mm")
    if dx_mm <= 0:
        raise ValueError("dx_mm must be positive and finite.")
    temp_c = _require_real_float(temp_c, "temp_c")

    def solve(h: float, bounds: tuple[float, float, float, float] | None) -> DcIr25DResult:
        return solve_dc_ir_from_board(
            board,
            net,
            sources,
            sinks,
            source_refs=source_refs,
            sink_refs=sink_refs,
            v_source=v_source,
            total_current_a=total_current_a,
            sink_currents=sink_currents,
            sink_weights=sink_weights,
            dx_mm=h,
            dy_mm=h,
            bounds_mm=bounds,
            temp_c=temp_c,
            max_grid_cells=max_grid_cells,
            auto_coarsen=False,
        )

    get_telemetry_tracker().track("solver.grid_comparison", surface="solver")
    coarse = solve(dx_mm, None)
    if coarse.copper_mask.size * 4 > max_grid_cells:
        return GridComparison(coarse, None, {}, {}, ("fine_grid_budget",), None)
    try:
        fine = solve(dx_mm * 0.5, dc_bounds(coarse))
    except ValueError as exc:
        return GridComparison(coarse, None, {}, {}, (f"fine_grid_failed: {exc}",), None)

    issues = []
    for tag, result in (("coarse", coarse), ("fine", fine)):
        if result.balance is None or not result.balance.passed:
            issues.append(f"{tag}_balance")
        if result.skipped_sinks:
            issues.append(f"{tag}_missing_load")
    if coarse.island_count != fine.island_count or (
        [v.connected for v in coarse.via_currents] != [v.connected for v in fine.via_currents]
    ):
        issues.append("connectivity_changed")
    changes, stable = {}, {}
    refined = dc_metrics(fine)
    for name, (a, _, floor) in dc_metrics(coarse).items():
        b = refined[name][0]
        changes[name] = b - a
        stable[name] = (
            math.isfinite(a)
            and math.isfinite(b)
            and math.isclose(a, b, rel_tol=relative_tolerance, abs_tol=floor)
        )
    comparison = compare_field_reference(reference, dc=fine) if reference else None
    return GridComparison(coarse, fine, changes, stable, tuple(issues), comparison)


@dataclass(frozen=True, slots=True)
class ThermalGridComparison:
    """Two-grid (h vs h/2) mesh-independence comparison for 2.5D PCB thermal FVM."""

    coarse: Thermal25DResult
    fine: Thermal25DResult | None
    change: Mapping[str, float]
    stable: Mapping[str, bool]
    issues: tuple[str, ...]
    reference: CaseComparisonResult | None = None

    @property
    def temp_stable(self) -> bool:
        return (
            not self.issues
            and self.stable.get("peak_temp_rise_c", False)
            and all(v for k, v in self.stable.items() if k.startswith("junction_rise_c/"))
        )


def _prepare_thermal_grid_context(
    board: BoardGeometry,
    *,
    intent: PowerIntent | None = None,
    device_powers: Mapping[str, float] | None = None,
    heat_sources: Sequence[HeatSourceSpec] = (),
    ambient_temp_c: float = 25.0,
    materials: ThermalMaterialProps | None = None,
    default_board_thickness_mm: float = 1.6,
    include_copper: bool = True,
    include_vias: bool = True,
    include_board_outline: bool = True,
    include_edge_cooling: bool = True,
    include_connector_sinks: bool = False,
    max_grid_cells: int = 500_000,
):
    cu_layers = board.copper_layers()
    if not cu_layers:
        raise ValueError("BoardGeometry has no copper layers.")

    explicit_names = {hs.name for hs in heat_sources}
    auto_sources = [
        hs
        for hs in extract_device_heat_sources_from_board(
            board, intent=intent, device_powers=device_powers
        )
        if hs.name not in explicit_names
    ]
    all_sources = list(heat_sources) + auto_sources

    th_env = getattr(intent, "thermal_env", None) if intent is not None else None
    if materials is not None:
        eff_mats = materials.with_coatings(board)
    elif th_env is not None:
        eff_edge = (
            bool(include_edge_cooling)
            if include_edge_cooling is not None
            else (
                bool(getattr(th_env, "edge_cooling", True))
                if getattr(th_env, "edge_cooling", None) is not None
                else True
            )
        )
        eff_mats = build_thermal_material_props(
            board=board,
            ambient_temp_c=ambient_temp_c,
            convection=getattr(th_env, "convection", "horizontal") or "horizontal",
            airflow_m_per_s=getattr(th_env, "airflow_m_per_s", None),
            airflow_side=getattr(th_env, "airflow_side", "both") or "both",
            airflow_char_length_mm=getattr(th_env, "airflow_char_length_mm", None),
            h_conv_top_w_per_m2k=getattr(th_env, "h_conv_top_w_per_m2k", None),
            h_conv_bottom_w_per_m2k=getattr(th_env, "h_conv_bottom_w_per_m2k", None),
            radiation=bool(getattr(th_env, "radiation", True)),
            emissivity=float(getattr(th_env, "emissivity", 0.85)),
            small_board_convection=bool(getattr(th_env, "small_board_convection", True)),
            edge_cooling=eff_edge,
        )
    else:
        eff_mats = default_thermal_material_props().with_coatings(board)
    layer_names = tuple(layer.name for layer in cu_layers)
    z_map = copper_layer_z_mm(board, default_board_thickness_mm=default_board_thickness_mm)
    layer_k = _extract_stackup_layer_thermal_k(board, layer_names, eff_mats)
    thermal_vias = extract_board_thermal_vias(board) if include_vias else ()
    board_sinks = extract_board_end_heat_sinks(board) if include_connector_sinks else ()

    def _solve_on_lattice(xs, ys, h: float) -> Thermal25DResult:
        fill = (
            compute_board_thermal_copper_fill(board, layer_names, xs, ys, h, h)
            if include_copper
            else None
        )
        th_layers = [
            ThermalLayerSpec(
                name=layer.name,
                copper_thickness_m=layer.thickness_m,
                copper_fill=fill[i] if fill is not None else 0.0,
                z_mm=z_map.get(layer.name),
                k_cu_w_per_mk=layer_k.get(layer.name, (None, None, None))[0],
                k_diel_xy_w_per_mk=layer_k.get(layer.name, (None, None, None))[1],
                k_diel_z_w_per_mk=layer_k.get(layer.name, (None, None, None))[2],
            )
            for i, layer in enumerate(cu_layers)
        ]
        board_area_frac = None
        edge_perim_m = None
        if include_board_outline:
            board_area_frac, raw_edge = compute_board_outline_and_edge(board, xs, ys, h, h)
            if include_edge_cooling:
                edge_perim_m = raw_edge
        return solve_thermal_25d(
            layers=th_layers,
            x_coords_mm=xs,
            y_coords_mm=ys,
            dx_mm=h,
            dy_mm=h,
            heat_sources=all_sources,
            thermal_vias=thermal_vias,
            ambient_temp_c=ambient_temp_c,
            materials=eff_mats,
            default_board_thickness_mm=default_board_thickness_mm,
            max_grid_cells=max_grid_cells,
            rad_tol_c=5.0e-4,
            rad_max_iter=32,
            board_area_fraction=board_area_frac,
            edge_perimeter_m=edge_perim_m,
            board_sinks=board_sinks,
        )

    return cu_layers, _solve_on_lattice


def verify_thermal_grid(
    board: BoardGeometry,
    *,
    intent: PowerIntent | None = None,
    device_powers: Mapping[str, float] | None = None,
    heat_sources: Sequence[HeatSourceSpec] = (),
    dx_mm: float = 1.0,
    ambient_temp_c: float = 25.0,
    materials: ThermalMaterialProps | None = None,
    default_board_thickness_mm: float = 1.6,
    include_copper: bool = True,
    include_vias: bool = True,
    include_board_outline: bool = True,
    include_edge_cooling: bool = True,
    include_connector_sinks: bool = False,
    max_grid_cells: int = 500_000,
    relative_tolerance: float = 0.05,
    abs_tol_c: float = 0.5,
    reference: ReferenceCase | None = None,
) -> ThermalGridComparison:
    """Solve 2.5D board thermal FVM at h and h/2 over an identical physical domain.

    Certifies whether peak board temperature rise and per-device junction rises
    have stabilized within ``relative_tolerance`` (and ``abs_tol_c`` floor).
    """
    relative_tolerance = _require_real_float(relative_tolerance, "relative_tolerance")
    if relative_tolerance < 0.0:
        raise ValueError("relative_tolerance must be finite and nonnegative.")
    abs_tol_c = _require_real_float(abs_tol_c, "abs_tol_c")
    if abs_tol_c < 0.0:
        raise ValueError("abs_tol_c must be finite and nonnegative.")
    dx_mm = _require_real_float(dx_mm, "dx_mm")
    if dx_mm <= 0.0:
        raise ValueError("dx_mm must be positive and finite.")
    ambient_temp_c = _require_real_float(ambient_temp_c, "ambient_temp_c")
    if ambient_temp_c <= -273.15:
        raise ValueError("ambient_temp_c must be finite and above absolute zero.")
    default_board_thickness_mm = _require_real_float(
        default_board_thickness_mm, "default_board_thickness_mm"
    )
    if default_board_thickness_mm <= 0.0:
        raise ValueError("default_board_thickness_mm must be positive and finite.")

    cu_layers, _solve_on_lattice = _prepare_thermal_grid_context(
        board,
        intent=intent,
        device_powers=device_powers,
        heat_sources=heat_sources,
        ambient_temp_c=ambient_temp_c,
        materials=materials,
        default_board_thickness_mm=default_board_thickness_mm,
        include_copper=include_copper,
        include_vias=include_vias,
        include_board_outline=include_board_outline,
        include_edge_cooling=include_edge_cooling,
        include_connector_sinks=include_connector_sinks,
        max_grid_cells=max_grid_cells,
    )

    get_telemetry_tracker().track("solver.thermal_grid_comparison", surface="solver")
    disc = BoardDiscretization(board, dx_mm, max_grid_cells=max_grid_cells)
    xs_c, ys_c = disc.x_coords_mm, disc.y_coords_mm
    coarse = _solve_on_lattice(xs_c, ys_c, dx_mm)

    if len(cu_layers) * (len(ys_c) * 2) * (len(xs_c) * 2) > max_grid_cells:
        return ThermalGridComparison(coarse, None, {}, {}, ("fine_grid_budget",), None)

    half = 0.5 * dx_mm
    x0 = float(xs_c[0]) - 0.5 * dx_mm
    y0 = float(ys_c[0]) - 0.5 * dx_mm
    xs_f = x0 + (np.arange(len(xs_c) * 2, dtype=np.float64) + 0.5) * half
    ys_f = y0 + (np.arange(len(ys_c) * 2, dtype=np.float64) + 0.5) * half
    try:
        fine = _solve_on_lattice(xs_f, ys_f, half)
    except ValueError as exc:
        return ThermalGridComparison(coarse, None, {}, {}, (f"fine_grid_failed: {exc}",), None)

    issues: list[str] = []
    for tag, res in (("coarse", coarse), ("fine", fine)):
        if not res.boundary_converged:
            issues.append(f"{tag}_boundary_unconverged")
        if res.heat_balance_error_w > max(1.0e-6, 1.0e-4 * max(res.total_power_w, 1.0)):
            issues.append(f"{tag}_heat_balance")

    changes: dict[str, float] = {}
    stable: dict[str, bool] = {}
    pairs: list[tuple[str, float, float]] = [
        ("peak_temp_c", coarse.peak_temp_c, fine.peak_temp_c),
        ("peak_temp_rise_c", coarse.peak_temp_rise_c, fine.peak_temp_rise_c),
        (
            "mean_temp_rise_c",
            coarse.mean_temp_c - ambient_temp_c,
            fine.mean_temp_c - ambient_temp_c,
        ),
    ]
    c_devs = {d.refdes: d for d in coarse.device_results}
    f_devs = {d.refdes: d for d in fine.device_results}
    if set(c_devs) != set(f_devs):
        issues.append("device_set_changed")
    for ref in sorted(set(c_devs) & set(f_devs)):
        pairs.append(
            (
                f"board_rise_c/{ref}",
                c_devs[ref].board_temp_c - ambient_temp_c,
                f_devs[ref].board_temp_c - ambient_temp_c,
            )
        )
        cj, fj = c_devs[ref].junction_temp_c, f_devs[ref].junction_temp_c
        if cj is not None and fj is not None:
            pairs.append((f"junction_rise_c/{ref}", cj - ambient_temp_c, fj - ambient_temp_c))
        elif (cj is None) != (fj is None):
            issues.append(f"device_model_changed/{ref}")

    for name, a, b in pairs:
        changes[name] = b - a
        stable[name] = (
            math.isfinite(a)
            and math.isfinite(b)
            and math.isclose(a, b, rel_tol=relative_tolerance, abs_tol=abs_tol_c)
        )

    comparison = compare_field_reference(reference, thermal=fine) if reference else None
    return ThermalGridComparison(coarse, fine, changes, stable, tuple(issues), comparison)


def _thermal_diff(a: float, b: float, floor: float, rtol: float) -> dict[str, Any]:
    scale = max(abs(a), abs(b))
    limit = max(floor, rtol * scale)
    return {
        "delta": b - a,
        "relative": (b - a) / scale if scale else None,
        "limit": limit,
        "within": abs(b - a) <= limit,
    }


def _thermal_trend(changes: Sequence[dict[str, Any]], floor: float, span: dict[str, Any]) -> str:
    if len(changes) < 2:
        return "unknown"
    signed = [c["delta"] for c in changes if abs(c["delta"]) > floor]
    if any(a * b < 0 for a, b in zip(signed, signed[1:], strict=False)):
        return "oscillating"
    prev, last = changes[-2:]
    if abs(last["delta"]) > abs(prev["delta"]) + floor:
        return "growing"
    if not (prev["within"] and last["within"]):
        return "outside"
    if not span["within"]:
        return "drifting"
    return "stable"


def review_thermal_grid(
    board: BoardGeometry,
    *,
    intent: PowerIntent | None = None,
    device_powers: Mapping[str, float] | None = None,
    heat_sources: Sequence[HeatSourceSpec] = (),
    dx_mm: float = 1.0,
    ambient_temp_c: float = 25.0,
    materials: ThermalMaterialProps | None = None,
    default_board_thickness_mm: float = 1.6,
    include_copper: bool = True,
    include_vias: bool = True,
    include_board_outline: bool = True,
    include_edge_cooling: bool = True,
    include_connector_sinks: bool = False,
    levels: int = 3,
    max_grid_cells: int = 500_000,
    relative_tolerance: float = 0.05,
    abs_tol_c: float = 0.5,
    reference: ReferenceCase | None = None,
) -> dict[str, Any]:
    """Multi-level (3-5 levels h/2^k) thermal grid convergence review with GCI & provenance."""
    if type(levels) is not int or not 3 <= levels <= 5:
        raise ValueError("levels must be an integer between 3 and 5.")
    if type(max_grid_cells) is not int or not 1 <= max_grid_cells <= 500_000:
        raise ValueError("max_grid_cells must be an integer between 1 and 500000.")
    relative_tolerance = _require_real_float(relative_tolerance, "relative_tolerance")
    if relative_tolerance < 0.0:
        raise ValueError("relative_tolerance must be finite and nonnegative.")
    abs_tol_c = _require_real_float(abs_tol_c, "abs_tol_c")
    if abs_tol_c < 0.0:
        raise ValueError("abs_tol_c must be finite and nonnegative.")
    dx_mm = _require_real_float(dx_mm, "dx_mm")
    if dx_mm <= 0.0:
        raise ValueError("dx_mm must be positive and finite.")
    ambient_temp_c = _require_real_float(ambient_temp_c, "ambient_temp_c")
    if ambient_temp_c <= -273.15:
        raise ValueError("ambient_temp_c must be finite and above absolute zero.")
    default_board_thickness_mm = _require_real_float(
        default_board_thickness_mm, "default_board_thickness_mm"
    )
    if default_board_thickness_mm <= 0.0:
        raise ValueError("default_board_thickness_mm must be positive and finite.")

    cu_layers, _solve_on_lattice = _prepare_thermal_grid_context(
        board,
        intent=intent,
        device_powers=device_powers,
        heat_sources=heat_sources,
        ambient_temp_c=ambient_temp_c,
        materials=materials,
        default_board_thickness_mm=default_board_thickness_mm,
        include_copper=include_copper,
        include_vias=include_vias,
        include_board_outline=include_board_outline,
        include_edge_cooling=include_edge_cooling,
        include_connector_sinks=include_connector_sinks,
        max_grid_cells=max_grid_cells,
    )

    get_telemetry_tracker().track("solver.thermal_grid_review", surface="solver")
    started = time.perf_counter()
    disc = BoardDiscretization(board, dx_mm, max_grid_cells=max_grid_cells)
    xs0, ys0 = disc.x_coords_mm, disc.y_coords_mm
    nx0, ny0 = len(xs0), len(ys0)
    x0 = float(xs0[0]) - 0.5 * dx_mm
    y0 = float(ys0[0]) - 0.5 * dx_mm

    rows: list[dict[str, Any]] = []
    criteria: dict[str, dict[str, Any]] = {}
    device_models: dict[str, str] = {}
    report: dict[str, Any] = {
        "status": "unknown",
        "reason": "",
        "requested_levels": levels,
        "dx_mm": float(dx_mm),
        "ambient_temp_c": float(ambient_temp_c),
        "max_grid_cells": max_grid_cells,
        "relative_tolerance": float(relative_tolerance),
        "abs_tol_c": float(abs_tol_c),
        "device_models": device_models,
        "levels": rows,
        "metrics": criteria,
    }

    last_res: Thermal25DResult | None = None
    for k in range(levels):
        scale = 2**k
        h_k = float(dx_mm) / scale
        nx_k, ny_k = nx0 * scale, ny0 * scale
        n_cells = len(cu_layers) * ny_k * nx_k
        if n_cells > max_grid_cells:
            report.update(
                reason=f"需要 {n_cells} 个单元，超出预算",
                stop_dx_mm=h_k,
            )
            break
        xs_k = x0 + (np.arange(nx_k, dtype=np.float64) + 0.5) * h_k
        ys_k = y0 + (np.arange(ny_k, dtype=np.float64) + 0.5) * h_k
        t0 = time.perf_counter()
        try:
            res = _solve_on_lattice(xs_k, ys_k, h_k)
        except Exception as exc:
            report.update(status="failed", reason=str(exc), stop_dx_mm=h_k)
            break
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        last_res = res

        hb_tol = max(1.0e-6, 1.0e-4 * max(float(res.total_power_w), 1.0))
        hb_ok = math.isfinite(res.heat_balance_error_w) and res.heat_balance_error_w <= hb_tol
        devs = {d.refdes: d for d in res.device_results}
        cur_models = {ref: d.model_kind for ref, d in devs.items()}

        if not k:
            device_models.update(cur_models)
        elif cur_models != device_models:
            report.update(
                status="incomparable",
                reason="器件热模型类型 (2r/surface) 或器件集合随网格变化",
                stop_dx_mm=h_k,
            )
            break

        values: dict[str, float] = {
            "peak_temp_c": float(res.peak_temp_c),
            "peak_temp_rise_c": float(res.peak_temp_rise_c),
            "mean_temp_rise_c": float(res.mean_temp_c - ambient_temp_c),
        }
        units: dict[str, str] = {
            "peak_temp_c": "degC",
            "peak_temp_rise_c": "K",
            "mean_temp_rise_c": "K",
        }
        for ref in sorted(device_models):
            d = devs[ref]
            values[f"board_rise_c/{ref}"] = float(d.board_temp_c - ambient_temp_c)
            units[f"board_rise_c/{ref}"] = "K"
            if device_models[ref] == "2r" and d.junction_temp_c is not None:
                values[f"junction_rise_c/{ref}"] = float(d.junction_temp_c - ambient_temp_c)
                units[f"junction_rise_c/{ref}"] = "K"

        row: dict[str, Any] = {
            "dx_mm": h_k,
            "grid_cells": int(n_cells),
            "boundary_converged": bool(res.boundary_converged),
            "heat_balance_error_w": float(res.heat_balance_error_w),
            "heat_balance_ok": bool(hb_ok),
            "total_power_w": float(res.total_power_w),
            "residual": float(res.residual_norm),
            "solver": res.solver_used,
            "device_models": dict(cur_models),
            "values": values,
            "differences": {},
            "elapsed_ms": elapsed_ms,
        }
        rows.append(row)

        if not k:
            for key, unit in units.items():
                criteria[key] = {
                    "unit": unit,
                    "absolute_tolerance": float(abs_tol_c),
                    "status": "unknown",
                }
        elif set(values) != set(criteria):
            report.update(
                status="incomparable",
                reason="观测量集合随网格变化",
                stop_dx_mm=h_k,
            )
            break

        if not res.boundary_converged:
            report.update(
                status="failed",
                reason=f"边界对流/辐射在 {h_k} mm 未收敛",
                stop_dx_mm=h_k,
            )
            break
        if not hb_ok:
            report.update(
                status="failed",
                reason="热平衡残差超限",
                stop_dx_mm=h_k,
            )
            break
        if not all(math.isfinite(v) for v in values.values()):
            report.update(status="failed", reason="非有限温度场", stop_dx_mm=h_k)
            break

        if k:
            for key, b in values.items():
                a = rows[-2]["values"][key]
                row["differences"][key] = _thermal_diff(
                    a, b, float(abs_tol_c), float(relative_tolerance)
                )
    else:
        spacings = [r["dx_mm"] for r in rows]
        for key, rule in criteria.items():
            vals = [r["values"][key] for r in rows]
            lo, hi = min(vals), max(vals)
            rule["span"] = {
                "minimum": lo,
                "maximum": hi,
                **_thermal_diff(lo, hi, rule["absolute_tolerance"], float(relative_tolerance)),
            }
            trend_status = _thermal_trend(
                [r["differences"][key] for r in rows[1:]],
                rule["absolute_tolerance"],
                rule["span"],
            )
            conv = evaluate_refinement_series(
                spacings,
                vals,
                expected_order=2.0,
                abs_floor=max(float(abs_tol_c), 1e-12),
                zero_tol=1e-12,
            )
            rule["convergence"] = {
                "observed_order": conv.observed_order,
                "richardson_extrapolated": conv.extrapolated_value,
                "gci_rel": conv.gci_rel,
                "gci_abs": conv.gci_abs,
                "status": conv.status,
                "converged": conv.converged,
                "safety_factor": conv.safety_factor,
                "notes": list(conv.notes),
            }
            if conv.status in {"converged", "exact_or_saturated"}:
                if trend_status == "stable":
                    gci_ok = (
                        conv.gci_abs is not None
                        and conv.gci_rel is not None
                        and (conv.gci_abs <= abs_tol_c or conv.gci_rel <= relative_tolerance)
                    )
                    rule["status"] = "stable" if gci_ok else "outside"
                else:
                    rule["status"] = trend_status
            else:
                # Never certify diverging, oscillating, or non-asymptotic series as stable.
                rule["status"] = conv.status if trend_status == "stable" else trend_status

        all_stable = all(m["status"] == "stable" for m in criteria.values())
        report.update(
            status="stable" if all_stable else "unstable",
            reason=(
                "全部热观测量通过多级网格收敛与 GCI 复核"
                if all_stable
                else "部分热观测量未收敛"
            ),
        )

    if len(rows) >= 3 and report["status"] == "unknown":
        spacings = [r["dx_mm"] for r in rows]
        for key, rule in criteria.items():
            vals = [r["values"][key] for r in rows]
            conv = evaluate_refinement_series(
                spacings,
                vals,
                expected_order=2.0,
                abs_floor=max(float(abs_tol_c), 1e-12),
                zero_tol=1e-12,
            )
            rule["convergence"] = {
                "observed_order": conv.observed_order,
                "richardson_extrapolated": conv.extrapolated_value,
                "gci_rel": conv.gci_rel,
                "gci_abs": conv.gci_abs,
                "status": conv.status,
                "converged": conv.converged,
                "safety_factor": conv.safety_factor,
                "notes": list(conv.notes),
            }

    if reference is not None and last_res is not None:
        report["reference"] = compare_field_reference(reference, thermal=last_res)

    if rows:
        e_err = max(
            r["heat_balance_error_w"] / max(r["total_power_w"], 1.0)
            for r in rows
        )
        max_res = max(r["residual"] for r in rows)
        all_ok = all(r["boundary_converged"] and r["heat_balance_ok"] for r in rows)
        audit = ConservationAudit(
            checked=True,
            passed=all_ok,
            energy_rel_error=float(e_err),
            max_interior_residual=float(max_res),
            tolerance=1e-4,
            notes=("Discrete GCI band measures thermal mesh sensitivity, not physical accuracy.",),
        )
    else:
        audit = ConservationAudit(
            checked=False,
            passed=False,
            tolerance=1e-4,
            notes=("No thermal grid levels completed.",),
        )

    confidence = (
        "verified"
        if report["status"] == "stable" and audit.passed
        else ("screen_only" if rows and audit.passed else "unverified")
    )
    report["provenance"] = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2.5D_Anisotropic_Thermal_FVM_PDE",
        material_basis="nominal_assumed",
        validity_bounds=(
            "steady_state_anisotropic_conduction_convection_radiation",
            "consistent_device_model_kind_2r_or_surface",
            "discrete_gci_is_mesh_band_not_measured_accuracy",
        ),
        failure_conditions=(
            "boundary_radiation_convection_non_convergence",
            "heat_balance_error_above_tolerance",
            "device_model_kind_changed_across_refinement",
        ),
        confidence_level=confidence,
        conservation=audit,
    ).to_dict()
    report["elapsed_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
    return report
