"""Two-grid sensitivity and unit-checked comparisons to independent field references."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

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
    if not math.isfinite(relative_tolerance) or relative_tolerance < 0:
        raise ValueError("relative_tolerance must be finite and nonnegative.")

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
    xs, ys, half = coarse.x_coords_mm, coarse.y_coords_mm, dx_mm * 0.5
    try:
        fine = solve(half, (xs[0] - half, ys[0] - half, xs[-1] + half, ys[-1] + half))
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
    for name, a, b, floor in (
        ("max_ir_drop_mv", coarse.max_ir_drop_v * 1e3, fine.max_ir_drop_v * 1e3, 0.01),
        (
            "sink_avg_ir_drop_mv",
            coarse.sink_avg_ir_drop_v * 1e3,
            fine.sink_avg_ir_drop_v * 1e3,
            0.01,
        ),
        ("joule_power_w", coarse.joule_power_w, fine.joule_power_w, 1.0e-9),
        (
            "peak_current_density_a_per_mm2",
            coarse.peak_current_density_a_per_mm2,
            fine.peak_current_density_a_per_mm2,
            0.01,
        ),
    ):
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
    if not math.isfinite(relative_tolerance) or relative_tolerance < 0.0:
        raise ValueError("relative_tolerance must be finite and nonnegative.")
    if not math.isfinite(abs_tol_c) or abs_tol_c < 0.0:
        raise ValueError("abs_tol_c must be finite and nonnegative.")
    if not math.isfinite(dx_mm) or dx_mm <= 0.0:
        raise ValueError("dx_mm must be positive and finite.")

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

    get_telemetry_tracker().track("solver.thermal_grid_comparison", surface="solver")
    disc = BoardDiscretization(board, dx_mm, max_grid_cells=max_grid_cells)
    xs_c, ys_c = disc.x_coords_mm, disc.y_coords_mm
    coarse = _solve_on_lattice(xs_c, ys_c, dx_mm)

    if len(cu_layers) * (len(ys_c) * 2) * (len(xs_c) * 2) > max_grid_cells:
        return ThermalGridComparison(coarse, None, {}, {}, ("fine_grid_budget",), None)

    half = 0.5 * dx_mm
    x0 = float(xs_c[0]) - 0.5 * dx_mm
    y0 = float(ys_c[0]) - 0.5 * dx_mm
    import numpy as np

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
