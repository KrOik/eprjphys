"""Two-grid sensitivity and unit-checked comparisons to independent field references."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from eprjphys.core.ir import BoardGeometry
from eprjphys.core.telemetry import get_telemetry_tracker
from eprjphys.solvers.benchmark_reference import (
    CaseComparisonResult,
    ReferenceCase,
    evaluate_reference_case,
)
from eprjphys.solvers.dc_ir_25d import DcIr25DResult, TerminalSpec, solve_dc_ir_from_board
from eprjphys.solvers.thermal_25d import Thermal25DResult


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
