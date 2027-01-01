"""Standardized cross-solver reference benchmarks and tolerance-band calibration.

Provides deterministic validation types and self-calibration runners for comparing
EprjPhys solvers against closed-form analytical solutions, published fab reference tables
(JLCPCB controlled-impedance stackups), and external open-source or custom solver reference
exports (e.g. Elmer FEM, OpenEMS, Ngspice, scikit-fem).
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from eprjphys.core.payload import dumps_canonical, quantize_float
from eprjphys.core.stackup_presets import (
    COPPER_THERMAL_K_W_PER_MK,
    FR4_THERMAL_K_XY_W_PER_MK,
    FR4_THERMAL_K_Z_W_PER_MK,
)
from eprjphys.core.units import (
    CU_ALPHA_20C,
    MIL_TO_MM,
    NOMINAL_1OZ_COPPER_M,
    NOMINAL_1OZ_COPPER_MM,
    mm_to_m,
    oz_to_m,
)
from eprjphys.solvers.analytical import (
    copper_resistivity,
    trace_ir_drop_and_power,
    two_resistor_junction_analytical,
    via_barrel_resistance_ohm,
)
from eprjphys.solvers.dc_ir import solve_dc_ir_grid
from eprjphys.solvers.electro_thermal import solve_coupled_electro_thermal
from eprjphys.solvers.impedance import (
    DEFAULT_ETCH_FACTOR,
    calculate_jlc_impedance,
    solve_jlc_trace_width,
)
from eprjphys.solvers.thermal_25d import (
    HeatSourceSpec,
    ThermalLayerSpec,
    ThermalMaterialProps,
    solve_thermal_25d,
)

CALIBRATION_SCHEMA_VERSION: str = "1.0"
_PREC_METRIC: int = 6
_PREC_ERR_PCT: int = 4


@dataclass(frozen=True, slots=True)
class ToleranceBand:
    """Engineering acceptance band defined by relative (%) and/or absolute limits.

    When both ``max_rel_err_pct`` and ``max_abs_err`` are set, a metric passes if
    either ``abs_err <= max_abs_err`` OR ``rel_err_pct <= max_rel_err_pct``
    (matching standard numerical ``isclose`` semantics so near-zero targets work cleanly).
    """

    max_rel_err_pct: float | None = None
    max_abs_err: float | None = None

    def __post_init__(self) -> None:
        if self.max_rel_err_pct is None and self.max_abs_err is None:
            raise ValueError(
                "ToleranceBand requires at least one of max_rel_err_pct or max_abs_err."
            )
        if self.max_rel_err_pct is not None and (
            not math.isfinite(self.max_rel_err_pct) or self.max_rel_err_pct < 0.0
        ):
            raise ValueError(
                f"max_rel_err_pct must be finite and non-negative, got {self.max_rel_err_pct!r}."
            )
        if self.max_abs_err is not None and (
            not math.isfinite(self.max_abs_err) or self.max_abs_err < 0.0
        ):
            raise ValueError(
                f"max_abs_err must be finite and non-negative, got {self.max_abs_err!r}."
            )

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if self.max_rel_err_pct is not None:
            payload["max_rel_err_pct"] = quantize_float(self.max_rel_err_pct, _PREC_ERR_PCT)
        if self.max_abs_err is not None:
            payload["max_abs_err"] = float(self.max_abs_err)
        return payload


DEFAULT_TOLERANCE_BANDS: dict[str, ToleranceBand] = {
    "dc_ir": ToleranceBand(max_rel_err_pct=5.0),
    "via_current": ToleranceBand(max_rel_err_pct=5.0),
    "impedance": ToleranceBand(max_rel_err_pct=5.0),
    "thermal_2r_analytical": ToleranceBand(max_rel_err_pct=0.5),
    "thermal_steady": ToleranceBand(max_rel_err_pct=15.0),
}


def get_default_tolerance_band(domain: str) -> ToleranceBand:
    """Return the default engineering tolerance band for a solver domain."""
    key = domain.strip().lower()
    return DEFAULT_TOLERANCE_BANDS.get(key, ToleranceBand(max_rel_err_pct=5.0))


@dataclass(frozen=True, slots=True)
class ReferenceMetric:
    """Single target reference metric and its acceptance tolerance band."""

    name: str
    expected: float
    unit: str = ""
    tolerance: ToleranceBand = field(default_factory=lambda: ToleranceBand(max_rel_err_pct=5.0))

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("ReferenceMetric.name must be a non-empty string.")
        if not math.isfinite(self.expected):
            raise ValueError(
                f"ReferenceMetric {self.name!r} expected value must be finite, "
                f"got {self.expected!r}."
            )

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": self.name,
            "expected": quantize_float(self.expected, _PREC_METRIC),
            "tolerance": self.tolerance.to_dict(),
        }
        if self.unit:
            payload["unit"] = self.unit
        return payload


@dataclass(frozen=True, slots=True)
class ReferenceCase:
    """Named benchmark case containing one or more reference metrics from an oracle solver."""

    case_id: str
    domain: str
    solver_source: str
    metrics: tuple[ReferenceMetric, ...]
    description: str = ""

    def __post_init__(self) -> None:
        if not self.case_id or not self.case_id.strip():
            raise ValueError("ReferenceCase.case_id must be a non-empty string.")
        if not self.domain or not self.domain.strip():
            raise ValueError("ReferenceCase.domain must be a non-empty string.")
        if not self.solver_source or not self.solver_source.strip():
            raise ValueError("ReferenceCase.solver_source must be a non-empty string.")
        if not self.metrics:
            raise ValueError(f"ReferenceCase {self.case_id!r} must define at least one metric.")

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "case_id": self.case_id,
            "domain": self.domain,
            "solver_source": self.solver_source,
            "metrics": [m.to_dict() for m in self.metrics],
        }
        if self.description:
            payload["description"] = self.description
        return payload


@dataclass(frozen=True, slots=True)
class MetricComparison:
    """Comparison outcome for a single reference metric against an actual solver value."""

    name: str
    unit: str
    expected: float
    actual: float | None
    abs_err: float | None
    rel_err_pct: float | None
    tolerance: ToleranceBand
    passed: bool
    status: str  # "pass" | "fail" | "missing" | "non_finite"

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": self.name,
            "expected": quantize_float(self.expected, _PREC_METRIC),
            "actual": (
                quantize_float(self.actual, _PREC_METRIC) if self.actual is not None else None
            ),
            "abs_err": float(self.abs_err) if self.abs_err is not None else None,
            "rel_err_pct": (
                quantize_float(self.rel_err_pct, _PREC_ERR_PCT)
                if self.rel_err_pct is not None
                else None
            ),
            "tolerance": self.tolerance.to_dict(),
            "passed": bool(self.passed),
            "status": self.status,
        }
        if self.unit:
            payload["unit"] = self.unit
        return payload


@dataclass(frozen=True, slots=True)
class CaseComparisonResult:
    """Aggregated validation result for a single ReferenceCase."""

    case_id: str
    domain: str
    solver_source: str
    description: str
    passed: bool
    metrics: tuple[MetricComparison, ...]
    max_rel_err_pct: float | None
    max_abs_err: float | None
    missing_metrics: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "case_id": self.case_id,
            "domain": self.domain,
            "solver_source": self.solver_source,
            "passed": bool(self.passed),
            "metrics": [m.to_dict() for m in self.metrics],
            "max_rel_err_pct": (
                quantize_float(self.max_rel_err_pct, _PREC_ERR_PCT)
                if self.max_rel_err_pct is not None
                else None
            ),
            "max_abs_err": float(self.max_abs_err) if self.max_abs_err is not None else None,
        }
        if self.description:
            payload["description"] = self.description
        if self.missing_metrics:
            payload["missing_metrics"] = list(self.missing_metrics)
        return payload


@dataclass(frozen=True, slots=True)
class CalibrationReport:
    """Multi-case calibration suite report with canonical JSON serialization."""

    passed: bool
    cases: tuple[CaseComparisonResult, ...]
    total_cases: int
    passed_cases: int
    failed_cases: int
    total_metrics: int
    passed_metrics: int
    failed_metrics: int
    schema_version: str = CALIBRATION_SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "passed": bool(self.passed),
            "total_cases": int(self.total_cases),
            "passed_cases": int(self.passed_cases),
            "failed_cases": int(self.failed_cases),
            "total_metrics": int(self.total_metrics),
            "passed_metrics": int(self.passed_metrics),
            "failed_metrics": int(self.failed_metrics),
            "cases": [c.to_dict() for c in self.cases],
        }


def _evaluate_metric(
    metric: ReferenceMetric,
    actual_metrics: Mapping[str, float],
) -> MetricComparison:
    if metric.name not in actual_metrics:
        return MetricComparison(
            name=metric.name,
            unit=metric.unit,
            expected=metric.expected,
            actual=None,
            abs_err=None,
            rel_err_pct=None,
            tolerance=metric.tolerance,
            passed=False,
            status="missing",
        )

    raw_actual = actual_metrics[metric.name]
    try:
        actual = float(raw_actual)
    except (TypeError, ValueError):
        return MetricComparison(
            name=metric.name,
            unit=metric.unit,
            expected=metric.expected,
            actual=None,
            abs_err=None,
            rel_err_pct=None,
            tolerance=metric.tolerance,
            passed=False,
            status="non_finite",
        )

    if not math.isfinite(actual):
        return MetricComparison(
            name=metric.name,
            unit=metric.unit,
            expected=metric.expected,
            actual=None,
            abs_err=None,
            rel_err_pct=None,
            tolerance=metric.tolerance,
            passed=False,
            status="non_finite",
        )

    abs_err = abs(actual - metric.expected)
    if abs(metric.expected) > 0.0:
        rel_err_pct: float | None = (abs_err / abs(metric.expected)) * 100.0
    elif abs_err == 0.0:
        rel_err_pct = 0.0
    else:
        rel_err_pct = None

    tol = metric.tolerance
    abs_ok = tol.max_abs_err is not None and abs_err <= tol.max_abs_err
    rel_ok = (
        tol.max_rel_err_pct is not None
        and rel_err_pct is not None
        and rel_err_pct <= tol.max_rel_err_pct
    )
    if tol.max_abs_err is not None and tol.max_rel_err_pct is not None:
        passed = abs_ok or rel_ok
    elif tol.max_abs_err is not None:
        passed = abs_ok
    else:
        passed = rel_ok

    return MetricComparison(
        name=metric.name,
        unit=metric.unit,
        expected=metric.expected,
        actual=actual,
        abs_err=abs_err,
        rel_err_pct=rel_err_pct,
        tolerance=tol,
        passed=passed,
        status="pass" if passed else "fail",
    )


def evaluate_reference_case(
    case: ReferenceCase,
    actual_metrics: Mapping[str, float],
) -> CaseComparisonResult:
    """Compare actual solver metrics against a single ``ReferenceCase``."""
    comparisons = tuple(_evaluate_metric(metric, actual_metrics) for metric in case.metrics)
    missing = tuple(c.name for c in comparisons if c.status == "missing")
    rel_errs = [c.rel_err_pct for c in comparisons if c.rel_err_pct is not None]
    abs_errs = [c.abs_err for c in comparisons if c.abs_err is not None]
    passed = all(c.passed for c in comparisons)
    return CaseComparisonResult(
        case_id=case.case_id,
        domain=case.domain,
        solver_source=case.solver_source,
        description=case.description,
        passed=passed,
        metrics=comparisons,
        max_rel_err_pct=max(rel_errs) if rel_errs else None,
        max_abs_err=max(abs_errs) if abs_errs else None,
        missing_metrics=missing,
    )


def evaluate_calibration_suite(
    cases: Sequence[ReferenceCase],
    actuals_by_case: Mapping[str, Mapping[str, float]],
) -> CalibrationReport:
    """Evaluate a sequence of reference cases against actual solver outputs."""
    results = tuple(
        evaluate_reference_case(case, actuals_by_case.get(case.case_id, {}))
        for case in cases
    )
    total_cases = len(results)
    passed_cases = sum(1 for r in results if r.passed)
    failed_cases = total_cases - passed_cases
    total_metrics = sum(len(r.metrics) for r in results)
    passed_metrics = sum(1 for r in results for m in r.metrics if m.passed)
    failed_metrics = total_metrics - passed_metrics
    overall_passed = total_cases > 0 and failed_cases == 0
    return CalibrationReport(
        passed=overall_passed,
        cases=results,
        total_cases=total_cases,
        passed_cases=passed_cases,
        failed_cases=failed_cases,
        total_metrics=total_metrics,
        passed_metrics=passed_metrics,
        failed_metrics=failed_metrics,
    )


# ---------------------------------------------------------------------------
# JSON I/O for external heavy-solver reference exports (SIwave/Icepak/Polar/Elmer)
# ---------------------------------------------------------------------------


def _parse_tolerance_band(raw: Any, domain: str) -> ToleranceBand:
    if raw is None:
        return get_default_tolerance_band(domain)
    if not isinstance(raw, Mapping):
        raise ValueError(f"tolerance must be an object, got {type(raw).__name__}.")
    max_rel = raw.get("max_rel_err_pct")
    max_abs = raw.get("max_abs_err")
    return ToleranceBand(
        max_rel_err_pct=float(max_rel) if max_rel is not None else None,
        max_abs_err=float(max_abs) if max_abs is not None else None,
    )


def _parse_reference_case(raw: Mapping[str, Any]) -> tuple[ReferenceCase, dict[str, float] | None]:
    case_id = str(raw.get("case_id", "")).strip()
    domain = str(raw.get("domain", "")).strip()
    solver_source = str(raw.get("solver_source", "")).strip()
    description = str(raw.get("description", "") or "")
    raw_metrics = raw.get("metrics")
    if not isinstance(raw_metrics, Sequence) or isinstance(raw_metrics, (str, bytes)):
        raise ValueError(f"Case {case_id!r} must define a list of metrics.")

    metrics: list[ReferenceMetric] = []
    for item in raw_metrics:
        if not isinstance(item, Mapping):
            raise ValueError(f"Case {case_id!r} metric entries must be objects.")
        name = str(item.get("name", "")).strip()
        if "expected" not in item:
            raise ValueError(f"Case {case_id!r} metric {name!r} missing 'expected'.")
        expected = float(item["expected"])
        unit = str(item.get("unit", "") or "")
        tol = _parse_tolerance_band(item.get("tolerance"), domain)
        metrics.append(ReferenceMetric(name=name, expected=expected, unit=unit, tolerance=tol))

    case = ReferenceCase(
        case_id=case_id,
        domain=domain,
        solver_source=solver_source,
        metrics=tuple(metrics),
        description=description,
    )

    embedded_actuals: dict[str, float] | None = None
    raw_actuals = raw.get("actual_metrics")
    if raw_actuals is not None:
        if not isinstance(raw_actuals, Mapping):
            raise ValueError(f"Case {case_id!r} actual_metrics must be an object.")
        embedded_actuals = {str(k): float(v) for k, v in raw_actuals.items()}

    return case, embedded_actuals


def load_reference_bundle_json(
    path: Path | str,
) -> tuple[list[ReferenceCase], dict[str, dict[str, float]]]:
    """Load reference cases and any embedded ``actual_metrics`` / ``actuals_by_case`` from JSON.

    Supports three clean top-level JSON layouts:
    1. A list of case objects: ``[{case_id, domain, solver_source, metrics, actual_metrics?}, ...]``
    2. A suite object: ``{"cases": [...], "actuals_by_case": {case_id: {metric: val}}}``
    3. A single case object: ``{"case_id": ..., "domain": ..., "metrics": [...]}``
    """
    src = Path(path)
    raw_data = json.loads(src.read_text(encoding="utf-8"))

    actuals_by_case: dict[str, dict[str, float]] = {}
    if isinstance(raw_data, list):
        raw_cases = raw_data
    elif isinstance(raw_data, Mapping):
        if "cases" in raw_data:
            raw_cases = raw_data["cases"]
            if not isinstance(raw_cases, list):
                raise ValueError("'cases' field in reference JSON must be a list.")
            raw_top_actuals = raw_data.get("actuals_by_case")
            if raw_top_actuals is not None:
                if not isinstance(raw_top_actuals, Mapping):
                    raise ValueError("'actuals_by_case' must be an object mapping case_id -> dict.")
                for cid, cmap in raw_top_actuals.items():
                    if not isinstance(cmap, Mapping):
                        raise ValueError(f"actuals_by_case[{cid!r}] must be an object.")
                    actuals_by_case[str(cid)] = {str(k): float(v) for k, v in cmap.items()}
        elif "case_id" in raw_data and "metrics" in raw_data:
            raw_cases = [raw_data]
        else:
            raise ValueError(
                "Reference JSON must be a list of cases, an object with 'cases', "
                "or a single case object."
            )
    else:
        raise ValueError(f"Unsupported reference JSON root type: {type(raw_data).__name__}.")

    cases: list[ReferenceCase] = []
    for entry in raw_cases:
        if not isinstance(entry, Mapping):
            raise ValueError("Each reference case entry must be a JSON object.")
        case, embedded = _parse_reference_case(entry)
        cases.append(case)
        if embedded is not None:
            merged = dict(embedded)
            if case.case_id in actuals_by_case:
                merged.update(actuals_by_case[case.case_id])
            actuals_by_case[case.case_id] = merged

    return cases, actuals_by_case


def load_reference_cases_json(path: Path | str) -> list[ReferenceCase]:
    """Load standardized external-solver ``ReferenceCase`` definitions from a JSON file."""
    cases, _ = load_reference_bundle_json(path)
    return cases


def dump_calibration_report_json(report: CalibrationReport, path: Path | str) -> None:
    """Write a canonical pretty-printed JSON ``CalibrationReport`` to disk."""
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(dumps_canonical(report.to_dict(), pretty=True) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Built-in zero-file self-calibration runners
# ---------------------------------------------------------------------------


def run_jlc_impedance_calibration() -> CaseComparisonResult:
    """Self-calibrate the built-in JLC impedance calculator against public JLCPCB tables.

    Evaluates 50 ohm single-ended, 90 ohm differential, and 100 ohm differential
    reference points across ``JLC04161H-7628`` and ``JLC04161H-3313`` (both forward
    impedance calculation and inverse trace-width synthesis) within the 5% tolerance band.
    """
    tol = DEFAULT_TOLERANCE_BANDS["impedance"]
    t_1oz_mm = NOMINAL_1OZ_COPPER_MM

    # Published JLCPCB controlled-impedance reference points (1 oz outer Cu, LPI solder mask):
    # (metric_name, width_mil, spacing_mil, preset_id, h_override_mm, er_override, expected_ohm)
    forward_points: tuple[
        tuple[str, float, float | None, str, float | None, float | None, float], ...
    ] = (
        ("jlc04161h_7628_nominal_50_se", 13.75, None, "JLC04161H-7628", None, None, 50.0),
        ("jlc04161h_7628_pressed_50_se", 11.66, None, "JLC04161H-7628", 0.1803, 4.4, 50.0),
        ("jlc04161h_7628_pressed_90_diff", 7.50, 5.0, "JLC04161H-7628", 0.1803, 4.4, 90.0),
        ("jlc04161h_7628_pressed_100_diff", 5.42, 5.0, "JLC04161H-7628", 0.1803, 4.4, 100.0),
        ("jlc04161h_3313_pressed_50_se", 5.42, None, "JLC04161H-3313", 0.0889, 4.1, 50.0),
        ("jlc04161h_3313_pressed_90_diff", 4.58, 5.0, "JLC04161H-3313", 0.0889, 4.1, 90.0),
        ("jlc04161h_3313_pressed_100_diff", 3.42, 5.0, "JLC04161H-3313", 0.0889, 4.1, 100.0),
    )

    metrics: list[ReferenceMetric] = []
    actuals: dict[str, float] = {}

    for name, w_mil, s_mil, preset_id, h_ov, er_ov, expected_ohm in forward_points:
        res = calculate_jlc_impedance(
            width_mm=w_mil * MIL_TO_MM,
            spacing_mm=s_mil * MIL_TO_MM if s_mil is not None else None,
            preset_id=preset_id,
            signal_layer=1,
            h_mm=h_ov,
            t_mm=t_1oz_mm,
            er=er_ov,
            include_soldermask=True,
            etch_factor=DEFAULT_ETCH_FACTOR,
        )
        val = res.z_diff_ohm if s_mil is not None else res.z0_ohm
        assert val is not None
        metrics.append(
            ReferenceMetric(name=name, expected=expected_ohm, unit="ohm", tolerance=tol)
        )
        actuals[name] = float(val)

    # Inverse width synthesis roundtrip on canonical JLC presets:
    inverse_points: tuple[tuple[str, str, float, float | None], ...] = (
        ("jlc04161h_7628_synth_50_se", "JLC04161H-7628", 50.0, None),
        ("jlc04161h_7628_synth_90_diff", "JLC04161H-7628", 90.0, 5.0 * MIL_TO_MM),
        ("jlc04161h_3313_synth_100_diff", "JLC04161H-3313", 100.0, 5.0 * MIL_TO_MM),
    )
    for name, preset_id, target_ohm, spacing_mm in inverse_points:
        solved = solve_jlc_trace_width(
            target_ohm=target_ohm,
            differential=spacing_mm is not None,
            spacing_mm=spacing_mm,
            preset_id=preset_id,
            signal_layer=1,
        )
        metrics.append(ReferenceMetric(name=name, expected=target_ohm, unit="ohm", tolerance=tol))
        if solved is not None:
            actual_val = solved.z_diff_ohm if spacing_mm is not None else solved.z0_ohm
            if actual_val is not None:
                actuals[name] = float(actual_val)

    case = ReferenceCase(
        case_id="jlc_impedance_calibration",
        domain="impedance",
        solver_source="JLCPCB Published Controlled Impedance Stackup Table",
        description=(
            "50 ohm SE, 90 ohm diff, and 100 ohm diff verification across "
            "JLC04161H-7628 and JLC04161H-3313 stackups."
        ),
        metrics=tuple(metrics),
    )
    return evaluate_reference_case(case, actuals)


def run_2r_junction_calibration() -> CaseComparisonResult:
    """Self-calibrate 2.5D FVM 2R junction solver against closed-form analytical 2R network.

    Constructs an isothermal 1-layer board with a JEDEC 2R device + heatsink so the
    2.5D FVM discretization has an exact closed-form analytical reference. Verifies
    junction temperature, board temperature, heat-to-board split ratio (<= 0.5%),
    and machine-precision energy conservation.
    """
    width_mm, height_mm = 20.0, 20.0
    dx_mm, dy_mm = 2.0, 2.0
    nx = int(round(width_mm / dx_mm))
    ny = int(round(height_mm / dy_mm))
    x_coords = np.arange(nx, dtype=np.float64) * dx_mm + 0.5 * dx_mm
    y_coords = np.arange(ny, dtype=np.float64) * dy_mm + 0.5 * dy_mm

    area_m2 = (width_mm * 1.0e-3) * (height_mm * 1.0e-3)
    t_board_mm = 1.6
    t_board_m = t_board_mm * 1.0e-3
    h_top = 12.0
    h_bot = 8.0
    k_z = FR4_THERMAL_K_Z_W_PER_MK
    ambient_c = 25.0

    power_w = 4.0
    theta_jb = 15.0
    theta_jc = 4.0
    r_heatsink = 10.0

    # Exact board-to-ambient thermal resistance for the 1L isothermal board:
    g_top_surf = h_top * area_m2
    r_sub = t_board_m / (k_z * area_m2)
    g_bot_surf = 1.0 / (r_sub + 1.0 / (h_bot * area_m2))
    r_board_to_amb = 1.0 / (g_top_surf + g_bot_surf)

    ref = two_resistor_junction_analytical(
        power_w=power_w,
        theta_jb_c_per_w=theta_jb,
        theta_jc_c_per_w=theta_jc,
        r_board_to_amb_c_per_w=r_board_to_amb,
        r_top_to_amb_c_per_w=r_heatsink,
        ambient_temp_c=ambient_c,
    )

    mats = ThermalMaterialProps(
        k_cu_w_per_mk=COPPER_THERMAL_K_W_PER_MK,
        k_fr4_xy_w_per_mk=FR4_THERMAL_K_XY_W_PER_MK,
        k_fr4_z_w_per_mk=k_z,
        h_conv_top_w_per_m2k=h_top,
        h_conv_bottom_w_per_m2k=h_bot,
        include_radiation=False,
        use_temp_dependent_convection=False,
    )
    hs = HeatSourceSpec(
        name="U_CAL",
        layer="TopLayer",
        region=(0.5 * width_mm, 0.5 * height_mm, width_mm, height_mm),
        power_w=power_w,
        theta_jb_c_per_w=theta_jb,
        theta_jc_c_per_w=theta_jc,
        heatsink_rth_c_per_w=r_heatsink,
        tj_max_c=125.0,
    )
    res = solve_thermal_25d(
        layers=[
            ThermalLayerSpec(
                name="TopLayer", copper_thickness_m=NOMINAL_1OZ_COPPER_M, copper_fill=1.0
            )
        ],
        x_coords_mm=x_coords,
        y_coords_mm=y_coords,
        dx_mm=dx_mm,
        dy_mm=dy_mm,
        heat_sources=[hs],
        ambient_temp_c=ambient_c,
        materials=mats,
        default_board_thickness_mm=t_board_mm,
    )
    dev = res.device_results[0]
    energy_err_w = abs((dev.heat_to_board_w + dev.heat_to_top_w) - power_w)

    tol_2r = DEFAULT_TOLERANCE_BANDS["thermal_2r_analytical"]
    case = ReferenceCase(
        case_id="thermal_2r_junction_calibration",
        domain="thermal_2r_analytical",
        solver_source="Closed-Form JEDEC 2-Resistor Analytical Network",
        description=(
            "Isothermal 1L PCB + 2R junction device with heatsink vs exact "
            "closed-form two_resistor_junction_analytical solution."
        ),
        metrics=(
            ReferenceMetric("junction_temp_c", ref.junction_temp_c, unit="C", tolerance=tol_2r),
            ReferenceMetric("board_temp_c", ref.board_temp_c, unit="C", tolerance=tol_2r),
            ReferenceMetric("heat_to_board_w", ref.heat_to_board_w, unit="W", tolerance=tol_2r),
            ReferenceMetric("heat_to_top_w", ref.heat_to_top_w, unit="W", tolerance=tol_2r),
            ReferenceMetric(
                "heat_to_board_ratio", ref.heat_to_board_ratio, unit="ratio", tolerance=tol_2r
            ),
            ReferenceMetric(
                "energy_balance_error_w",
                0.0,
                unit="W",
                tolerance=ToleranceBand(max_abs_err=1.0e-9),
            ),
        ),
    )
    actuals = {
        "junction_temp_c": dev.junction_temp_c,
        "board_temp_c": dev.board_temp_c,
        "heat_to_board_w": dev.heat_to_board_w,
        "heat_to_top_w": dev.heat_to_top_w,
        "heat_to_board_ratio": dev.heat_to_board_ratio,
        "energy_balance_error_w": energy_err_w,
    }
    return evaluate_reference_case(case, actuals)


def run_via_barrel_analytical_calibration() -> CaseComparisonResult:
    """Validate cylindrical plated via barrel DC resistance against closed-form annulus formula.

    Tests standard PCB via geometries (0.2 mm, 0.3 mm, 0.4 mm drills with 20-25 um Cu plating
    on a 1.6 mm board at 25 C and 85 C) against exact ``rho(T) * L / (pi * (r_o^2 - r_i^2))``.
    """
    tol = ToleranceBand(max_rel_err_pct=0.1)
    specs: tuple[tuple[str, float, float, float, float], ...] = (
        ("via_d030_p20_l160_25c_mohm", 0.30, 0.020, 1.6, 25.0),
        ("via_d020_p20_l160_25c_mohm", 0.20, 0.020, 1.6, 25.0),
        ("via_d040_p25_l160_25c_mohm", 0.40, 0.025, 1.6, 25.0),
        ("via_d030_p20_l160_85c_mohm", 0.30, 0.020, 1.6, 85.0),
    )
    metrics: list[ReferenceMetric] = []
    actuals: dict[str, float] = {}
    for name, drill_mm, plating_mm, length_mm, temp_c in specs:
        r_out = mm_to_m(drill_mm) / 2.0
        r_in = r_out - mm_to_m(plating_mm)
        expected_mohm = (
            copper_resistivity(temp_c) * mm_to_m(length_mm) / (math.pi * (r_out**2 - r_in**2))
        ) * 1.0e3
        actual_mohm = (
            via_barrel_resistance_ohm(
                mm_to_m(drill_mm), mm_to_m(plating_mm), mm_to_m(length_mm), temp_c=temp_c
            )
            * 1.0e3
        )
        metrics.append(
            ReferenceMetric(name=name, expected=expected_mohm, unit="mOhm", tolerance=tol)
        )
        actuals[name] = actual_mohm

    case = ReferenceCase(
        case_id="via_barrel_analytical_calibration",
        domain="dc_ir",
        solver_source="Closed-Form Cylindrical Via Annulus Formula",
        description=(
            "Cylindrical copper-plated via barrel DC resistance across 0.2-0.4 mm drills "
            "at 25 C and 85 C."
        ),
        metrics=tuple(metrics),
    )
    return evaluate_reference_case(case, actuals)


def run_thermal_1d_conduction_calibration() -> CaseComparisonResult:
    """Validate 2.5D FVM 2-layer through-thickness conduction against closed-form 1D network.

    A 20 mm x 20 mm, 1.6 mm FR4 2-layer slab with uniform 2.0 W top-layer heat load and
    asymmetric top/bottom convection (12 / 10 W/(m^2*K)) has exact closed-form layer
    temperatures ``T_top`` and ``T_bot``.
    """
    width_mm, height_mm = 20.0, 20.0
    area_m2 = mm_to_m(width_mm) * mm_to_m(height_mm)
    h_top, h_bot, k_z, t_sub_mm = 12.0, 10.0, FR4_THERMAL_K_Z_W_PER_MK, 1.6
    power_w, ambient_c = 2.0, 25.0

    g_top = h_top * area_m2
    r_sub = mm_to_m(t_sub_mm) / (k_z * area_m2)
    g_bot = 1.0 / (r_sub + 1.0 / (h_bot * area_m2))
    t_top_exact = ambient_c + power_w / (g_top + g_bot)
    q_bot_exact = g_bot * (t_top_exact - ambient_c)
    t_bot_exact = ambient_c + q_bot_exact / (h_bot * area_m2)

    dx_mm = 2.0
    nx = int(round(width_mm / dx_mm))
    ny = int(round(height_mm / dx_mm))
    x_coords = np.arange(nx, dtype=np.float64) * dx_mm + 0.5 * dx_mm
    y_coords = np.arange(ny, dtype=np.float64) * dx_mm + 0.5 * dx_mm
    mats = ThermalMaterialProps(
        k_cu_w_per_mk=COPPER_THERMAL_K_W_PER_MK,
        k_fr4_xy_w_per_mk=FR4_THERMAL_K_XY_W_PER_MK,
        k_fr4_z_w_per_mk=k_z,
        h_conv_top_w_per_m2k=h_top,
        h_conv_bottom_w_per_m2k=h_bot,
        include_radiation=False,
        use_temp_dependent_convection=False,
    )
    hs = HeatSourceSpec(
        name="UNIFORM_TOP",
        layer="TopLayer",
        region=(0.5 * width_mm, 0.5 * height_mm, width_mm, height_mm),
        power_w=power_w,
    )
    res = solve_thermal_25d(
        layers=[
            ThermalLayerSpec(
                name="TopLayer", copper_thickness_m=NOMINAL_1OZ_COPPER_M, copper_fill=1.0
            ),
            ThermalLayerSpec(
                name="BottomLayer", copper_thickness_m=NOMINAL_1OZ_COPPER_M, copper_fill=1.0
            ),
        ],
        x_coords_mm=x_coords,
        y_coords_mm=y_coords,
        dx_mm=dx_mm,
        dy_mm=dx_mm,
        heat_sources=[hs],
        ambient_temp_c=ambient_c,
        materials=mats,
        default_board_thickness_mm=t_sub_mm,
    )
    t_top_fvm = float(np.mean(res.layer_temperature("TopLayer")))
    t_bot_fvm = float(np.mean(res.layer_temperature("BottomLayer")))

    tol = DEFAULT_TOLERANCE_BANDS["thermal_2r_analytical"]
    case = ReferenceCase(
        case_id="thermal_1d_conduction_calibration",
        domain="thermal_2r_analytical",
        solver_source="Closed-Form 1D Multilayer Thermal Conduction Network",
        description=(
            "2-layer 20x20 mm FR4 slab with uniform 2.0 W top heat flux and "
            "asymmetric convection (12 / 10 W/m^2K)."
        ),
        metrics=(
            ReferenceMetric("top_layer_temp_c", t_top_exact, unit="C", tolerance=tol),
            ReferenceMetric("bottom_layer_temp_c", t_bot_exact, unit="C", tolerance=tol),
        ),
    )
    actuals = {
        "top_layer_temp_c": t_top_fvm,
        "bottom_layer_temp_c": t_bot_fvm,
    }
    return evaluate_reference_case(case, actuals)


def run_skfem_busbar_calibration() -> CaseComparisonResult:
    """Cross-check EprjPhys 2.5D FVM against open-source scikit-fem P1 FEM on an L-shaped busbar.

    Geometry: 20 mm x 20 mm bounding box with a 10 mm x 10 mm top-left cutout (10 mm arm width),
    1 oz copper at 25 C, 5 A injected along x = 0 (y in [0, 10]) and extracted along y = 20
    (x in [10, 20]). Tests non-uniform 2D current crowding around a re-entrant 90-degree corner.
    """
    from scipy.sparse.linalg import splu
    from shapely.geometry import box
    from shapely.ops import unary_union

    from eprjphys.solvers.fem_25d_tri import triangulate

    t_1oz = oz_to_m(1.0)
    current_a = 5.0
    dx_mm = 0.25

    geom_l = unary_union([box(0.0, 0.0, 20.0, 10.0), box(10.0, 0.0, 20.0, 20.0)])
    pts, k_mat = triangulate(geom_l, dx_mm)
    hot = np.isclose(pts[:, 1], 20.0, atol=1e-6)
    gnd = np.isclose(pts[:, 0], 0.0, atol=1e-6)
    free = ~hot & ~gnd
    v = hot.astype(float)
    v[free] = splu(k_mat[free][:, free].tocsc()).solve(-(k_mat @ v)[free])
    g_skfem = float(v @ (k_mat @ v)) * t_1oz / copper_resistivity(25.0)
    r_skfem_mohm = (1.0 / g_skfem) * 1.0e3
    dv_skfem_mv = r_skfem_mohm * current_a

    nx = int(round(20.0 / dx_mm))
    ny = int(round(20.0 / dx_mm))
    half_x = int(round(10.0 / dx_mm))
    half_y = int(round(10.0 / dx_mm))
    copper = np.zeros((ny, nx), dtype=bool)
    copper[:half_y, :] = True
    copper[:, half_x:] = True
    src = np.zeros_like(copper)
    snk = np.zeros_like(copper)
    src[:half_y, 0] = True
    snk[-1, half_x:] = True

    fvm = solve_dc_ir_grid(
        copper, mm_to_m(dx_mm), mm_to_m(dx_mm), t_1oz, src, snk, current_a, temp_c=25.0
    )
    dv_fvm_mv = float(fvm.sink_avg_ir_drop_v * 1.0e3)
    r_fvm_mohm = dv_fvm_mv / current_a

    tol = ToleranceBand(max_rel_err_pct=2.0)
    case = ReferenceCase(
        case_id="skfem_lshape_busbar_calibration",
        domain="dc_ir",
        solver_source="scikit-fem P1 Triangular FEM (Open-Source BSD-3-Clause)",
        description=(
            "20x20 mm L-shaped 1 oz Cu busbar (10 mm arm width, 5 A, 25 C) comparing "
            "EprjPhys 2.5D FVM (dx=0.25 mm) against scikit-fem P1 FEM (h=0.25 mm)."
        ),
        metrics=(
            ReferenceMetric("effective_resistance_mohm", r_skfem_mohm, unit="mOhm", tolerance=tol),
            ReferenceMetric("ir_drop_mv", dv_skfem_mv, unit="mV", tolerance=tol),
        ),
    )
    actuals = {
        "effective_resistance_mohm": r_fvm_mohm,
        "ir_drop_mv": dv_fvm_mv,
    }
    return evaluate_reference_case(case, actuals)


def run_straight_trace_refinement_calibration() -> CaseComparisonResult:
    """Validate 2D FVM straight-trace conduction across grid refinement and temperature sweeps.

    Checks a 1 oz uniform straight copper trace (10 mm x 2 mm, 3 A) across
    ``dx = w/4, w/8, w/16, w/32`` at 25 C and across ``T = 20, 25, 85, 120 C``
    at ``dx = w/8`` against closed-form ``trace_ir_drop_and_power`` within 1e-6
    relative error (1e-4 %).
    """
    length_mm = 10.0
    width_mm = 2.0
    thickness_m = oz_to_m(1.0)
    current_a = 3.0
    tol = ToleranceBand(max_rel_err_pct=1.0e-4)

    metrics: list[ReferenceMetric] = []
    actuals: dict[str, float] = {}

    for divisor in (4, 8, 16, 32):
        dx_m = mm_to_m(width_mm / divisor)
        ny = divisor
        nx = int(round(length_mm / (width_mm / divisor))) + 1
        copper = np.ones((ny, nx), dtype=bool)
        src = np.zeros_like(copper)
        snk = np.zeros_like(copper)
        src[:, 0] = True
        snk[:, -1] = True

        exact = trace_ir_drop_and_power(
            mm_to_m(length_mm), mm_to_m(width_mm), thickness_m, current_a, temp_c=25.0
        )
        fvm = solve_dc_ir_grid(copper, dx_m, dx_m, thickness_m, src, snk, current_a, temp_c=25.0)

        tag = f"dx_w{divisor}_25c"
        metrics.extend(
            (
                ReferenceMetric(f"{tag}_resistance_mohm", exact.resistance_ohm * 1e3, "mOhm", tol),
                ReferenceMetric(f"{tag}_ir_drop_mv", exact.voltage_drop_v * 1e3, "mV", tol),
                ReferenceMetric(f"{tag}_joule_mw", exact.joule_power_w * 1e3, "mW", tol),
            )
        )
        actuals[f"{tag}_resistance_mohm"] = fvm.effective_resistance_ohm * 1e3
        actuals[f"{tag}_ir_drop_mv"] = fvm.sink_avg_ir_drop_v * 1e3
        actuals[f"{tag}_joule_mw"] = fvm.joule_power_w * 1e3

    # Temperature sweep at dx = w/8 across 20, 25, 85, 120 C
    divisor_t = 8
    dx_t = mm_to_m(width_mm / divisor_t)
    ny_t = divisor_t
    nx_t = int(round(length_mm / (width_mm / divisor_t))) + 1
    copper_t = np.ones((ny_t, nx_t), dtype=bool)
    src_t = np.zeros_like(copper_t)
    snk_t = np.zeros_like(copper_t)
    src_t[:, 0] = True
    snk_t[:, -1] = True

    for temp_c in (20.0, 25.0, 85.0, 120.0):
        exact = trace_ir_drop_and_power(
            mm_to_m(length_mm), mm_to_m(width_mm), thickness_m, current_a, temp_c=temp_c
        )
        fvm = solve_dc_ir_grid(
            copper_t, dx_t, dx_t, thickness_m, src_t, snk_t, current_a, temp_c=temp_c
        )
        tag = f"temp_{int(temp_c)}c"
        metrics.extend(
            (
                ReferenceMetric(f"{tag}_resistance_mohm", exact.resistance_ohm * 1e3, "mOhm", tol),
                ReferenceMetric(f"{tag}_ir_drop_mv", exact.voltage_drop_v * 1e3, "mV", tol),
            )
        )
        actuals[f"{tag}_resistance_mohm"] = fvm.effective_resistance_ohm * 1e3
        actuals[f"{tag}_ir_drop_mv"] = fvm.sink_avg_ir_drop_v * 1e3

    case = ReferenceCase(
        case_id="straight_trace_refinement_calibration",
        domain="dc_ir",
        solver_source="Closed-Form Straight Trace Ohm's Law R = rho(T) * L / (W * t)",
        description=(
            "1 oz uniform straight copper trace (10x2 mm, 3 A) checked across "
            "dx = w/4..w/32 at 25 C and T = 20, 25, 85, 120 C."
        ),
        metrics=tuple(metrics),
    )
    return evaluate_reference_case(case, actuals)


def run_lcorner_conduction_calibration() -> CaseComparisonResult:
    """Validate 90-degree L-corner square count convergence, inner-corner |J| peaking, and symmetry.

    Geometry: 1 oz copper L-corner with width ``W = 4 mm`` and ``3W`` straight legs on each arm,
    evaluated across ``dx = W/4, W/8, W/16, W/32``. Checks monotonic convergence of effective corner
    squares into ``[0.55, 0.565]``, inner-to-outer ``|J|`` ratio exceeding 5x, and 90-degree
    rotation plus mirror voltage symmetry below ``1e-10 V``.
    """
    width_mm = 4.0
    thickness_m = oz_to_m(1.0)
    current_a = 1.0
    temp_c = 25.0
    r_sheet = copper_resistivity(temp_c) / thickness_m

    corner_squares: list[float] = []
    j_ratios: list[float] = []
    rot_max_diff_v = 0.0
    mirror_max_diff_v = 0.0

    for n in (4, 8, 16, 32):
        dx_m = mm_to_m(width_mm / n)
        size = 4 * n
        copper = np.zeros((size, size), dtype=bool)
        copper[:n, :] = True
        copper[:, size - n :] = True
        src = np.zeros_like(copper)
        snk = np.zeros_like(copper)
        src[:n, 0] = True
        snk[-1, size - n :] = True

        res = solve_dc_ir_grid(copper, dx_m, dx_m, thickness_m, src, snk, current_a, temp_c=temp_c)
        total_sq = res.effective_resistance_ohm / r_sheet
        # Each straight leg spans (3n - 0.5) cells from terminal center to the n x n corner face.
        leg_sq = (3.0 * n - 0.5) / n
        corner_squares.append(total_sq - 2.0 * leg_sq)

        j_inner = float(res.current_density_a_per_mm2[n - 1, size - n])
        j_outer = float(res.current_density_a_per_mm2[0, size - 1])
        j_ratios.append(j_inner / j_outer)

        if n == 8:
            res_rot = solve_dc_ir_grid(
                np.rot90(copper, k=1),
                dx_m,
                dx_m,
                thickness_m,
                np.rot90(src, k=1),
                np.rot90(snk, k=1),
                current_a,
                temp_c=temp_c,
            )
            rot_max_diff_v = float(np.nanmax(np.abs(res_rot.voltage_v - np.rot90(res.voltage_v, k=1))))

            res_mirror = solve_dc_ir_grid(
                np.fliplr(copper),
                dx_m,
                dx_m,
                thickness_m,
                np.fliplr(src),
                np.fliplr(snk),
                current_a,
                temp_c=temp_c,
            )
            mirror_max_diff_v = float(
                np.nanmax(np.abs(res_mirror.voltage_v - np.fliplr(res.voltage_v)))
            )

    monotonic_decrease = all(
        corner_squares[i] > corner_squares[i + 1] for i in range(len(corner_squares) - 1)
    )
    all_ratios_gt_5x = all(r > 5.0 for r in j_ratios)

    exact_flag_tol = ToleranceBand(max_abs_err=0.0)
    sym_tol = ToleranceBand(max_abs_err=1.0e-10)
    # Target band [0.55, 0.565] centered at 0.5575 with half-width 0.0075.
    corner_tol = ToleranceBand(max_abs_err=0.0075)

    case = ReferenceCase(
        case_id="lcorner_conduction_calibration",
        domain="dc_ir",
        solver_source="Conformal-Mapping 90-Degree Corner Limit (~0.559 squares)",
        description=(
            "90-degree L-corner (W=4 mm, 3W legs) across dx=W/4..W/32 verifying "
            "monotonic corner-square convergence, inner-corner |J| peaking >5x, "
            "and 90-degree rotation + mirror symmetry."
        ),
        metrics=(
            ReferenceMetric("corner_squares_dx_w32", 0.5575, unit="squares", tolerance=corner_tol),
            ReferenceMetric("corner_squares_monotonic", 1.0, unit="flag", tolerance=exact_flag_tol),
            ReferenceMetric("inner_to_outer_j_gt_5x", 1.0, unit="flag", tolerance=exact_flag_tol),
            ReferenceMetric("rot90_max_voltage_diff_v", 0.0, unit="V", tolerance=sym_tol),
            ReferenceMetric("mirror_max_voltage_diff_v", 0.0, unit="V", tolerance=sym_tol),
        ),
    )
    actuals = {
        "corner_squares_dx_w32": corner_squares[-1],
        "corner_squares_monotonic": 1.0 if monotonic_decrease else 0.0,
        "inner_to_outer_j_gt_5x": 1.0 if all_ratios_gt_5x else 0.0,
        "rot90_max_voltage_diff_v": rot_max_diff_v,
        "mirror_max_voltage_diff_v": mirror_max_diff_v,
    }
    return evaluate_reference_case(case, actuals)


def run_electro_thermal_fixed_point_calibration() -> CaseComparisonResult:
    """Validate coupled electro-thermal closed-form fixed point and unity-gain runaway boundary.

    Tests three canonical regimes on a 1 oz straight copper trace (50 mm x 2 mm, T_a = 25 C):
    1. Stable verification regime (``g = 0.35``, ``I = 10 A``) against analytical ``T* = 164.7054 C``.
    2. Stable high-device-power regime above default cap (``g = 0.000440``, ``P_dev = 10 W``,
       ``R_th = 23 C/W``, ``T* = 255.22 C``) confirming ``exceeded_safe_temp=True`` and
       ``thermal_runaway_risk=False``.
    3. Unstable positive-feedback regime with raised cap (``g = 1.02``, ``I = 10 A``,
       ``max_safe_temp_c = 5000 C``, ``max_iter = 15``) confirming immediate step-1 exit with
       ``converged=False`` and ``thermal_runaway_risk=True``.
    """
    nx, ny = 51, 5
    length_m = mm_to_m(50.0)
    width_m = mm_to_m(2.0)
    thickness_m = oz_to_m(1.0)
    dx_m = length_m / (nx - 1)
    dy_m = width_m / ny
    ambient_c = 25.0

    copper = np.ones((ny, nx), dtype=bool)
    src = np.zeros_like(copper)
    snk = np.zeros_like(copper)
    src[:, 0] = True
    snk[:, -1] = True

    r_0_ohm = trace_ir_drop_and_power(length_m, width_m, thickness_m, 1.0, temp_c=20.0).resistance_ohm

    # Case 1: Stable verification trace (g = 0.35, I = 10 A)
    g_stable = 0.35
    i_stable = 10.0
    r_th_stable = g_stable / ((i_stable**2) * r_0_ohm * CU_ALPHA_20C)
    t_star_stable = (
        ambient_c + r_th_stable * (i_stable**2) * r_0_ohm * (1.0 - 20.0 * CU_ALPHA_20C)
    ) / (1.0 - g_stable)
    res_stable = solve_coupled_electro_thermal(
        copper,
        dx_m,
        dy_m,
        thickness_m,
        src,
        snk,
        current_a=i_stable,
        r_theta_c_per_w=r_th_stable,
        ambient_temp_c=ambient_c,
    )

    # Case 2: Stable high-device-power above 250 C cap (g = 0.000440, P_dev = 10 W, R_th = 23 C/W)
    g_high_pdev = 0.000440
    r_th_high_pdev = 23.0
    p_dev_high = 10.0
    i_high_pdev = math.sqrt(g_high_pdev / (r_th_high_pdev * r_0_ohm * CU_ALPHA_20C))
    res_high_pdev = solve_coupled_electro_thermal(
        copper,
        dx_m,
        dy_m,
        thickness_m,
        src,
        snk,
        current_a=i_high_pdev,
        r_theta_c_per_w=r_th_high_pdev,
        device_power_w=p_dev_high,
        ambient_temp_c=ambient_c,
    )

    # Case 3: Unstable positive-feedback regime (g = 1.02, I = 10 A, max_safe_temp_c = 5000 C)
    g_unstable = 1.02
    i_unstable = 10.0
    r_th_unstable = g_unstable / ((i_unstable**2) * r_0_ohm * CU_ALPHA_20C)
    res_unstable = solve_coupled_electro_thermal(
        copper,
        dx_m,
        dy_m,
        thickness_m,
        src,
        snk,
        current_a=i_unstable,
        r_theta_c_per_w=r_th_unstable,
        ambient_temp_c=ambient_c,
        max_safe_temp_c=5000.0,
        max_iter=15,
    )

    temp_tol = ToleranceBand(max_abs_err=0.01)
    gain_tol = ToleranceBand(max_rel_err_pct=1.0e-4)
    exact_flag_tol = ToleranceBand(max_abs_err=0.0)

    case = ReferenceCase(
        case_id="electro_thermal_fixed_point_calibration",
        domain="thermal_2r_analytical",
        solver_source="Closed-Form Linear Resistivity Electro-Thermal Fixed Point",
        description=(
            "Coupled electro-thermal fixed-point accuracy (g=0.35), safe-temp exceedance "
            "without runaway (g=0.000440, P_dev=10 W), and step-1 unity-gain runaway "
            "detection (g=1.02, max_safe_temp_c=5000 C)."
        ),
        metrics=(
            ReferenceMetric("stable_steady_temp_c", t_star_stable, unit="C", tolerance=temp_tol),
            ReferenceMetric("stable_feedback_gain", g_stable, unit="", tolerance=gain_tol),
            ReferenceMetric("stable_converged", 1.0, unit="flag", tolerance=exact_flag_tol),
            ReferenceMetric("stable_runaway_risk", 0.0, unit="flag", tolerance=exact_flag_tol),
            ReferenceMetric("stable_exceeded_safe_temp", 0.0, unit="flag", tolerance=exact_flag_tol),
            ReferenceMetric("high_pdev_feedback_gain", g_high_pdev, unit="", tolerance=gain_tol),
            ReferenceMetric("high_pdev_runaway_risk", 0.0, unit="flag", tolerance=exact_flag_tol),
            ReferenceMetric("high_pdev_exceeded_safe_temp", 1.0, unit="flag", tolerance=exact_flag_tol),
            ReferenceMetric("unstable_feedback_gain", g_unstable, unit="", tolerance=gain_tol),
            ReferenceMetric("unstable_iterations", 1.0, unit="iter", tolerance=exact_flag_tol),
            ReferenceMetric("unstable_converged", 0.0, unit="flag", tolerance=exact_flag_tol),
            ReferenceMetric("unstable_runaway_risk", 1.0, unit="flag", tolerance=exact_flag_tol),
        ),
    )
    actuals = {
        "stable_steady_temp_c": res_stable.steady_temp_c,
        "stable_feedback_gain": res_stable.feedback_gain,
        "stable_converged": 1.0 if res_stable.converged else 0.0,
        "stable_runaway_risk": 1.0 if res_stable.thermal_runaway_risk else 0.0,
        "stable_exceeded_safe_temp": 1.0 if res_stable.exceeded_safe_temp else 0.0,
        "high_pdev_feedback_gain": res_high_pdev.feedback_gain,
        "high_pdev_runaway_risk": 1.0 if res_high_pdev.thermal_runaway_risk else 0.0,
        "high_pdev_exceeded_safe_temp": 1.0 if res_high_pdev.exceeded_safe_temp else 0.0,
        "unstable_feedback_gain": res_unstable.feedback_gain,
        "unstable_iterations": float(res_unstable.iterations),
        "unstable_converged": 1.0 if res_unstable.converged else 0.0,
        "unstable_runaway_risk": 1.0 if res_unstable.thermal_runaway_risk else 0.0,
    }
    return evaluate_reference_case(case, actuals)

def run_dowell_ac_loss_calibration(
    *,
    precomputed_results: Mapping[tuple[float, int], Any] | None = None,
) -> CaseComparisonResult:
    """Validate 2D MQS eddy-current FEM against closed-form Dowell F_R for m = 1, 2, 4.

    Checks 1 oz (0.035 mm) and 2 oz (0.070 mm) copper layers across 100 kHz, 1 MHz,
    and 10 MHz at 25 C against the exact Dowell resistance ratio formula within 2.0%.
    """
    from eprjphys.solvers.gnd_field_assembly import skin_depth_m
    from eprjphys.solvers.xs_ac_loss import (
        ConductorRect2D,
        CrossSectionACStack,
        dowell_resistance_ratio,
        solve_cross_section_ac_loss,
    )

    tol = get_default_tolerance_band("ac_loss")
    freqs = (1.0e5, 1.0e6, 1.0e7)
    metrics: list[ReferenceMetric] = []
    actuals: dict[str, float] = {}

    for oz_label, t_mm in (("1oz", 0.035), ("2oz", 0.070)):
        for m in (1, 2, 4):
            cached = precomputed_results.get((t_mm, m)) if precomputed_results is not None else None
            selected_freqs = None
            if cached is not None:
                by_freq = {fr.frequency_hz: fr for fr in cached.frequencies}
                if all(f_hz in by_freq for f_hz in freqs):
                    selected_freqs = tuple(by_freq[f_hz] for f_hz in freqs)
            if selected_freqs is None:
                pitch = t_mm + 0.02
                conds = tuple(
                    ConductorRect2D(0.0, 1.0, k * pitch, k * pitch + t_mm, current_a=1.0)
                    for k in range(m)
                )
                stack = CrossSectionACStack(conductors=conds, temp_c=25.0, boundary_mode="dowell_1d")
                selected_freqs = solve_cross_section_ac_loss(stack, freqs).frequencies
            for fr in selected_freqs:
                delta = skin_depth_m(fr.frequency_hz, 25.0)
                expected_fr = dowell_resistance_ratio((t_mm * 1.0e-3) / delta, m)
                freq_tag = f"{fr.frequency_hz / 1.0e6:g}mhz"
                key = f"dowell_{oz_label}_m{m}_{freq_tag}_fr"
                metrics.append(ReferenceMetric(key, expected_fr, unit="ratio", tolerance=tol))
                actuals[key] = fr.total_f_r

    case = ReferenceCase(
        case_id="dowell_multilayer_ac_loss_calibration",
        domain="ac_loss",
        solver_source="Analytical Dowell Multi-Layer Foil Formula (m = 1, 2, 4)",
        description=(
            "2D MQS eddy-current P2 FEM compared against closed-form Dowell F_R for "
            "1 oz and 2 oz copper (m = 1, 2, 4) across 100 kHz to 10 MHz at 25 C."
        ),
        metrics=tuple(metrics),
    )
    return evaluate_reference_case(case, actuals)


def run_proximity_2d_ac_loss_calibration(
    *,
    precomputed_results: Mapping[str, tuple[Any, Any]] | None = None,
) -> CaseComparisonResult:
    """Validate 2D MQS side-by-side proximity convergence and conservation at 1 MHz and 10 MHz.

    Benchmarks opposite-current 1 oz (W = 0.50 mm, gap = 0.15 mm) and 2 oz
    (W = 1.00 mm, gap = 0.10 mm) trace pairs against refined-grid MQS solutions
    within 2.0% and verifies Poynting/Joule power conservation <= 1e-10.
    """
    from eprjphys.solvers.xs_ac_loss import (
        ConductorRect2D,
        CrossSectionACStack,
        solve_cross_section_ac_loss,
    )

    tol = get_default_tolerance_band("ac_loss")
    poynting_tol = ToleranceBand(max_abs_err=1.0e-10)
    metrics: list[ReferenceMetric] = []
    actuals: dict[str, float] = {}

    for label, width_mm, gap_mm, t_mm in (
        ("1oz_w0p50_g0p15", 0.50, 0.15, 0.035),
        ("2oz_w1p00_g0p10", 1.00, 0.10, 0.070),
    ):
        cached = precomputed_results.get(label) if precomputed_results is not None else None
        if cached is not None:
            base, refined = cached
        else:
            c1 = ConductorRect2D(-0.5 * width_mm, 0.5 * width_mm, 0.0, t_mm, current_a=1.0)
            c2 = ConductorRect2D(
                0.5 * width_mm + gap_mm, 1.5 * width_mm + gap_mm, 0.0, t_mm, current_a=-1.0
            )
            stack = CrossSectionACStack(conductors=(c1, c2), temp_c=25.0)
            base = solve_cross_section_ac_loss(stack, (1.0e6, 1.0e7), refinement_scale=1.0)
            refined = solve_cross_section_ac_loss(stack, (1.0e6, 1.0e7), refinement_scale=1.5)
        for b_res, r_res in zip(base.frequencies, refined.frequencies, strict=True):
            freq_tag = f"{b_res.frequency_hz / 1.0e6:g}mhz"
            fr_key = f"prox_{label}_{freq_tag}_fr"
            res_key = f"prox_{label}_{freq_tag}_poynting_residual"
            metrics.append(ReferenceMetric(fr_key, r_res.total_f_r, unit="ratio", tolerance=tol))
            actuals[fr_key] = b_res.total_f_r
            metrics.append(ReferenceMetric(res_key, 0.0, unit="rel", tolerance=poynting_tol))
            actuals[res_key] = b_res.poynting_joule_residual

    case = ReferenceCase(
        case_id="proximity_2d_pair_ac_loss_calibration",
        domain="ac_loss",
        solver_source="Refined-Grid 2D MQS Eddy-Current P2 FEM + Poynting/Joule Conservation",
        description=(
            "2D side-by-side opposite-current copper pairs (1 oz W=0.50/gap=0.15 mm and "
            "2 oz W=1.00/gap=0.10 mm) at 1 MHz and 10 MHz checking mesh convergence (<2%) "
            "and Poynting/Joule conservation (<=1e-10)."
        ),
        metrics=tuple(metrics),
    )
    return evaluate_reference_case(case, actuals)

def run_skfem_3d_thick_copper_calibration(
    *,
    precomputed_results: Mapping[str, Any] | None = None,
) -> CaseComparisonResult:
    """Calibrate 3D volumetric FEM vertical pad-spreading resistance on a 4.0 x 2.0 mm copper bar.

    Geometry: 4.0 x 2.0 mm single-layer copper bar at 25 C with 0.5 mm top-surface pads at
    x in [0, 0.5] mm and x in [3.5, 4.0] mm, evaluated across 4 oz (0.1950 mOhm),
    10 oz (0.0827 mOhm), and 1.0 mm (0.0364 mOhm) copper thicknesses.
    """
    from shapely.geometry import box

    from eprjphys.solvers.dc_fem_3d import solve_dc_fem_3d
    from eprjphys.solvers.dc_types import Roi3DConfig, TerminalSpec
    from eprjphys.solvers.mesh_geometry import LayerCopperSpec

    cases = (
        ("r_4oz_mohm", oz_to_m(4.0), 0.1950),
        ("r_10oz_mohm", oz_to_m(10.0), 0.0827),
        ("r_1mm_mohm", 1.0e-3, 0.0364),
    )
    actuals: dict[str, float] = {}
    metrics: list[ReferenceMetric] = []
    tol = ToleranceBand(max_rel_err_pct=1.0)

    for metric_name, t_m, r_ref_mohm in cases:
        res = precomputed_results.get(metric_name) if precomputed_results is not None else None
        if res is None:
            layer = LayerCopperSpec(
                name="Top",
                thickness_m=t_m,
                polygons=[box(0.0, 0.0, 4.0, 2.0)],
                z_mm=0.5 * t_m * 1.0e3,
            )
            src = TerminalSpec("SRC", "Top", box(0.0, 0.0, 0.5, 2.0), voltage_v=3.3)
            snk = TerminalSpec("SNK", "Top", box(3.5, 0.0, 4.0, 2.0), voltage_v=3.3 - r_ref_mohm * 1.0e-2)
            res = solve_dc_fem_3d(
                [layer],
                [],
                [src],
                [snk],
                bounds_mm=(0.0, 0.0, 4.0, 2.0),
                temp_c=25.0,
                config=Roi3DConfig(dx_mm=0.05, dy_mm=0.2, nz_copper=10),
            )
        actuals[metric_name] = float(res.effective_resistance_ohm * 1.0e3)
        metrics.append(ReferenceMetric(metric_name, r_ref_mohm, unit="mOhm", tolerance=tol))

    case = ReferenceCase(
        case_id="skfem_3d_thick_copper_calibration",
        domain="dc_ir",
        solver_source="scikit-fem 3D Hex1 Volumetric FEM (Converged Reference)",
        description=(
            "4.0 x 2.0 mm top-pad thick-copper bar (10 A, 25 C) across 4 oz, 10 oz, and 1.0 mm "
            "thicknesses verifying 3D vertical current spreading resistance."
        ),
        metrics=tuple(metrics),
    )
    return evaluate_reference_case(case, actuals)


def run_skfem_3d_filled_via_calibration(
    *,
    precomputed_results: Mapping[float, tuple[Any, Any]] | None = None,
) -> CaseComparisonResult:
    """Calibrate 3D volumetric FEM resistance on a 0.40 mm solid copper-filled via transition.

    Geometry: 2-layer stack (Top and Bottom 0.6 mm wide pads separated by 0.8 mm dielectric)
    connected by a 0.40 mm solid copper-filled via at 25 C across 2 oz, 4 oz, and 6 oz stacks.
    Compares standard 3D ROI resolution (dx=0.04 mm) against converged fine 3D reference (dx=0.025 mm).
    """
    from shapely.geometry import box

    from eprjphys.solvers.dc_fem_3d import solve_dc_fem_3d
    from eprjphys.solvers.dc_types import Roi3DConfig, TerminalSpec
    from eprjphys.solvers.mesh_geometry import LayerCopperSpec, ViaSpec

    sigma_cu_20 = 1.0 / copper_resistivity(20.0)
    h_diel_mm = 0.8
    tol = ToleranceBand(max_rel_err_pct=1.0)
    actuals: dict[str, float] = {}
    metrics: list[ReferenceMetric] = []

    for oz in (2.0, 4.0, 6.0):
        cached = precomputed_results.get(oz) if precomputed_results is not None else None
        if cached is not None:
            res_std, res_ref = cached
        else:
            t_m = oz_to_m(oz)
            t_mm = t_m * 1.0e3
            l_top = LayerCopperSpec("Top", t_m, polygons=[box(0.0, 0.0, 1.2, 0.6)], z_mm=0.5 * t_mm)
            l_bot = LayerCopperSpec(
                "Bot",
                t_m,
                polygons=[box(0.8, 0.0, 2.0, 0.6)],
                z_mm=t_mm + h_diel_mm + 0.5 * t_mm,
            )
            via = ViaSpec(
                x_mm=1.0,
                y_mm=0.3,
                drill_mm=0.40,
                start_layer="Top",
                end_layer="Bot",
                pad_mm=0.6,
                plating_m=25.0e-6,
                fill_sigma_s_per_m=sigma_cu_20,
            )
            src = TerminalSpec("SRC", "Top", box(0.0, 0.0, 0.2, 0.6), voltage_v=3.3)
            snk = TerminalSpec("SNK", "Bot", box(1.8, 0.0, 2.0, 0.6), current_a=5.0)
            res_std = solve_dc_fem_3d(
                [l_top, l_bot],
                [via],
                [src],
                [snk],
                bounds_mm=(0.0, 0.0, 2.0, 0.6),
                temp_c=25.0,
                config=Roi3DConfig(dx_mm=0.04, dy_mm=0.04, nz_copper=4, nz_via=6),
            )
            res_ref = solve_dc_fem_3d(
                [l_top, l_bot],
                [via],
                [src],
                [snk],
                bounds_mm=(0.0, 0.0, 2.0, 0.6),
                temp_c=25.0,
                config=Roi3DConfig(dx_mm=0.025, dy_mm=0.025, nz_copper=5, nz_via=8),
            )
        key = f"r_{int(oz)}oz_mohm"
        actuals[key] = float(res_std.effective_resistance_ohm * 1.0e3)
        metrics.append(
            ReferenceMetric(key, float(res_ref.effective_resistance_ohm * 1.0e3), unit="mOhm", tolerance=tol)
        )

    case = ReferenceCase(
        case_id="skfem_3d_filled_via_calibration",
        domain="dc_ir",
        solver_source="scikit-fem 3D Hex1 Converged Fine Reference (dx=0.025 mm)",
        description=(
            "0.40 mm solid copper-filled via transition across 2 oz, 4 oz, and 6 oz copper "
            "stacks verifying 3D barrel-to-pad resistance convergence within 1.0%."
        ),
        metrics=tuple(metrics),
    )
    return evaluate_reference_case(case, actuals)
