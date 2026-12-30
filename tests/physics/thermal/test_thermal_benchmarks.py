"""Thermal 2R reference benchmarks, IPC-2152 1 oz calibration, 2.5D coupled thermal, mesh
calibration, and staged preview benchmarks."""

from __future__ import annotations

import json
import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import shapely as sh
from shapely.geometry import LineString, box

from eprjphys.core.component_catalog import match_component_spec
from eprjphys.core.intent import (
    DevicePowerIntent,
    PowerIntent,
    PowerRailIntent,
)
from eprjphys.core.ir import (
    BoardGeometry,
    Component,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.thermal_packages import (
    _DATASHEET_2R_OVERRIDES,
    match_package_template,
    resolve_component_thermal_spec,
)
from eprjphys.core.units import MIL_TO_METERS, mm_to_m, oz_to_m
from eprjphys.pipeline import compute_geometry_hash
from eprjphys.server import thermal_study as study
from eprjphys.server.thermal_study import thermal_catalog, thermal_trial
from eprjphys.solvers import (
    IPC2152_TEST_BOARD_PROPS,
    IPC2152_TEST_BOARD_THICKNESS_MM,
    HeatSourceSpec,
    ThermalLayerSpec,
    ThermalMaterialProps,
    ViaCurrentResult,
    copper_resistivity,
    extract_device_heat_sources_from_board,
    ipc2152_approx_current_a,
    solve_coupled_electro_thermal_from_board,
    solve_dc_ir_from_board,
    solve_thermal_25d,
    trace_ir_drop_and_power,
    via_barrel_resistance_ohm,
)
from eprjphys.solvers.analytical import (
    TwoResistorThermalResult,
    trace_dc_resistance_ohm,
    two_resistor_junction_analytical,
)
from eprjphys.solvers.benchmark_reference import (
    DEFAULT_TOLERANCE_BANDS,
    CalibrationReport,
    CaseComparisonResult,
    ReferenceCase,
    ReferenceMetric,
    ToleranceBand,
    dump_calibration_report_json,
    evaluate_calibration_suite,
    evaluate_reference_case,
    get_default_tolerance_band,
    load_reference_bundle_json,
    load_reference_cases_json,
    run_2r_junction_calibration,
    run_jlc_impedance_calibration,
    run_skfem_busbar_calibration,
    run_thermal_1d_conduction_calibration,
    run_via_barrel_analytical_calibration,
)
from eprjphys.solvers.dc_ir_25d import (
    LayerCopperSpec,
    TerminalSpec,
    ViaSpec,
    solve_dc_ir_25d,
)
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.thermal_25d import (
    _AIR_K_300K,
    _AIR_NU_300K,
    _AIR_PR,
    STEFAN_BOLTZMANN,
    CachedThermalModel,
    ThermalViaSpec,
    _detect_epad_pad,
    solve_coupled_electro_thermal_25d,
)
from eprjphys.solvers.thermal_escape import evaluate as evaluate_escape
from helpers.board_builders import _make_board_with_ic_footprints

pytestmark = pytest.mark.numerical


# ===========================================================================
# Source: test_benchmark_reference.py
# ===========================================================================


def test_two_resistor_junction_analytical_exact_values_and_energy_balance() -> None:
    res = two_resistor_junction_analytical(
        power_w=5.0,
        theta_jb_c_per_w=10.0,
        theta_jc_c_per_w=4.0,
        r_board_to_amb_c_per_w=20.0,
        r_top_to_amb_c_per_w=16.0,
        ambient_temp_c=25.0,
    )
    assert isinstance(res, TwoResistorThermalResult)
    # Board branch = 30 C/W, Top branch = 20 C/W -> R_eff = (30 * 20) / (30 + 20) = 12 C/W.
    assert res.r_eff_ja_c_per_w == pytest.approx(12.0, rel=1e-12)
    assert res.junction_temp_c == pytest.approx(25.0 + 5.0 * 12.0, rel=1e-12)
    # Q_board = 60 / 30 = 2.0 W, Q_top = 60 / 20 = 3.0 W.
    assert res.heat_to_board_w == pytest.approx(2.0, rel=1e-12)
    assert res.heat_to_top_w == pytest.approx(3.0, rel=1e-12)
    assert res.heat_to_board_w + res.heat_to_top_w == pytest.approx(5.0, abs=1e-12)
    assert res.heat_to_board_ratio == pytest.approx(0.4, rel=1e-12)
    # T_b = 25 + 2.0 * 20 = 65 C; T_c = 25 + 3.0 * 16 = 73 C.
    assert res.board_temp_c == pytest.approx(65.0, rel=1e-12)
    assert res.case_temp_c == pytest.approx(73.0, rel=1e-12)


def test_two_resistor_junction_analytical_adiabatic_and_zero_power_limits() -> None:
    # Adiabatic top (r_top_to_amb = +inf): 100% heat into board, case_temp == junction_temp.
    res_no_top = two_resistor_junction_analytical(
        power_w=2.0,
        theta_jb_c_per_w=8.0,
        theta_jc_c_per_w=5.0,
        r_board_to_amb_c_per_w=12.0,
        r_top_to_amb_c_per_w=math.inf,
        ambient_temp_c=30.0,
    )
    assert res_no_top.r_eff_ja_c_per_w == pytest.approx(20.0)
    assert res_no_top.junction_temp_c == pytest.approx(70.0)
    assert res_no_top.case_temp_c == pytest.approx(70.0)
    assert res_no_top.board_temp_c == pytest.approx(54.0)
    assert res_no_top.heat_to_board_w == pytest.approx(2.0)
    assert res_no_top.heat_to_top_w == pytest.approx(0.0)
    assert res_no_top.heat_to_board_ratio == pytest.approx(1.0)

    # Zero power: all nodes at ambient, ratio still reflects conductance split.
    res_zero = two_resistor_junction_analytical(
        power_w=0.0,
        theta_jb_c_per_w=10.0,
        theta_jc_c_per_w=5.0,
        r_board_to_amb_c_per_w=10.0,
        r_top_to_amb_c_per_w=15.0,
        ambient_temp_c=40.0,
    )
    assert res_zero.junction_temp_c == pytest.approx(40.0)
    assert res_zero.board_temp_c == pytest.approx(40.0)
    assert res_zero.case_temp_c == pytest.approx(40.0)
    assert res_zero.heat_to_board_w == pytest.approx(0.0)
    assert res_zero.heat_to_top_w == pytest.approx(0.0)
    assert res_zero.heat_to_board_ratio == pytest.approx(0.5)


def test_two_resistor_junction_analytical_validation_and_existing_functions_intact() -> None:
    with pytest.raises(ValueError):
        two_resistor_junction_analytical(-1.0, 10.0, 5.0, 20.0, 20.0)
    with pytest.raises(ValueError):
        two_resistor_junction_analytical(1.0, 0.0, 5.0, 20.0, 20.0)
    with pytest.raises(ValueError):
        two_resistor_junction_analytical(1.0, 10.0, 0.0, 20.0, 0.0)
    with pytest.raises(ValueError):
        two_resistor_junction_analytical(1.0, 10.0, 5.0, math.inf, math.inf)

    # Smoke-check existing analytical helpers remain untouched.
    assert copper_resistivity(20.0) > 0.0
    assert trace_dc_resistance_ohm(0.05, 0.001, 35e-6) > 0.0
    assert trace_ir_drop_and_power(0.05, 0.001, 35e-6, 2.0).voltage_drop_v > 0.0
    assert via_barrel_resistance_ohm(0.3e-3, 20e-6, 1.6e-3) > 0.0
    assert ipc2152_approx_current_a(50.0, 10.0) > 0.0


def test_tolerance_band_validation_and_defaults() -> None:
    with pytest.raises(ValueError):
        ToleranceBand()
    with pytest.raises(ValueError):
        ToleranceBand(max_rel_err_pct=-1.0)
    with pytest.raises(ValueError):
        ToleranceBand(max_abs_err=-0.1)

    assert DEFAULT_TOLERANCE_BANDS["dc_ir"].max_rel_err_pct == 5.0
    assert DEFAULT_TOLERANCE_BANDS["via_current"].max_rel_err_pct == 5.0
    assert DEFAULT_TOLERANCE_BANDS["impedance"].max_rel_err_pct == 5.0
    assert DEFAULT_TOLERANCE_BANDS["thermal_2r_analytical"].max_rel_err_pct == 0.5
    assert DEFAULT_TOLERANCE_BANDS["thermal_steady"].max_rel_err_pct == 15.0
    assert get_default_tolerance_band("unknown_domain").max_rel_err_pct == 5.0


def test_evaluate_reference_case_pass_fail_missing_and_non_finite() -> None:
    case = ReferenceCase(
        case_id="siwave_ir_case",
        domain="dc_ir",
        solver_source="ANSYS SIwave",
        description="5V rail IR drop check",
        metrics=(
            ReferenceMetric(
                "max_ir_drop_mv",
                25.0,
                unit="mV",
                tolerance=ToleranceBand(max_rel_err_pct=5.0),
            ),
            ReferenceMetric(
                "peak_temp_c",
                60.0,
                unit="C",
                tolerance=ToleranceBand(max_abs_err=2.0),
            ),
            ReferenceMetric(
                "zero_offset_w",
                0.0,
                unit="W",
                tolerance=ToleranceBand(max_abs_err=1e-6),
            ),
        ),
    )

    # Passing case
    ok_res = evaluate_reference_case(
        case,
        {"max_ir_drop_mv": 25.8, "peak_temp_c": 61.5, "zero_offset_w": 1e-8},
    )
    assert ok_res.passed is True
    assert ok_res.missing_metrics == ()
    assert ok_res.max_rel_err_pct == pytest.approx((0.8 / 25.0) * 100.0, rel=1e-6)
    payload = ok_res.to_dict()
    assert payload["passed"] is True
    assert len(payload["metrics"]) == 3

    # Failing tolerance + missing + NaN
    bad_res = evaluate_reference_case(
        case,
        {"max_ir_drop_mv": 30.0, "peak_temp_c": float("nan")},
    )
    assert bad_res.passed is False
    assert bad_res.missing_metrics == ("zero_offset_w",)
    by_name = {m.name: m for m in bad_res.metrics}
    assert by_name["max_ir_drop_mv"].status == "fail"
    assert by_name["peak_temp_c"].status == "non_finite"
    assert by_name["zero_offset_w"].status == "missing"


def test_evaluate_calibration_suite_and_json_roundtrip(tmp_path: Path) -> None:
    ref_payload = {
        "cases": [
            {
                "case_id": "icepak_qfn_case",
                "domain": "thermal_steady",
                "solver_source": "ANSYS Icepak",
                "description": "QFN-32 steady-state thermal benchmark",
                "metrics": [
                    {"name": "junction_temp_c", "expected": 85.0, "unit": "C"},
                    {
                        "name": "board_temp_c",
                        "expected": 62.0,
                        "unit": "C",
                        "tolerance": {"max_rel_err_pct": 10.0, "max_abs_err": 1.0},
                    },
                ],
                "actual_metrics": {"junction_temp_c": 88.0, "board_temp_c": 64.0},
            },
            {
                "case_id": "polar_50ohm_case",
                "domain": "impedance",
                "solver_source": "Polar Si9000",
                "metrics": [
                    {"name": "z0_ohm", "expected": 50.0, "unit": "ohm"},
                ],
            },
        ],
        "actuals_by_case": {
            "polar_50ohm_case": {"z0_ohm": 49.2},
        },
    }
    in_path = tmp_path / "external_ref.json"
    in_path.write_text(json.dumps(ref_payload, indent=2), encoding="utf-8")

    cases_only = load_reference_cases_json(in_path)
    assert len(cases_only) == 2
    assert cases_only[0].metrics[0].tolerance == DEFAULT_TOLERANCE_BANDS["thermal_steady"]

    cases, actuals = load_reference_bundle_json(in_path)
    report = evaluate_calibration_suite(cases, actuals)
    assert isinstance(report, CalibrationReport)
    assert report.passed is True
    assert report.total_cases == 2
    assert report.passed_cases == 2
    assert report.failed_cases == 0
    assert report.total_metrics == 3
    assert report.passed_metrics == 3
    assert report.failed_metrics == 0

    out_path = tmp_path / "nested" / "calibration_report.json"
    dump_calibration_report_json(report, out_path)
    assert out_path.is_file()
    loaded = json.loads(out_path.read_text(encoding="utf-8"))
    assert loaded["passed"] is True
    assert loaded["schema_version"] == "1.0"
    assert len(loaded["cases"]) == 2


def test_run_jlc_impedance_calibration_passes_within_5_pct() -> None:
    res = run_jlc_impedance_calibration()
    assert isinstance(res, CaseComparisonResult)
    assert res.case_id == "jlc_impedance_calibration"
    assert res.domain == "impedance"
    assert res.passed is True
    assert res.missing_metrics == ()
    assert res.max_rel_err_pct is not None
    assert res.max_rel_err_pct <= 5.0
    metric_names = {m.name for m in res.metrics}
    assert "jlc04161h_7628_pressed_50_se" in metric_names
    assert "jlc04161h_7628_pressed_90_diff" in metric_names
    assert "jlc04161h_7628_pressed_100_diff" in metric_names
    assert "jlc04161h_3313_pressed_50_se" in metric_names
    assert "jlc04161h_3313_pressed_90_diff" in metric_names
    assert "jlc04161h_3313_pressed_100_diff" in metric_names
    # Canonical JSON serialization check
    d = res.to_dict()
    assert d["passed"] is True
    assert d["max_rel_err_pct"] <= 5.0


def test_run_2r_junction_calibration_passes_within_0_5_pct_and_conserves_energy() -> None:
    res = run_2r_junction_calibration()
    assert isinstance(res, CaseComparisonResult)
    assert res.case_id == "thermal_2r_junction_calibration"
    assert res.domain == "thermal_2r_analytical"
    assert res.passed is True
    assert res.missing_metrics == ()
    assert res.max_rel_err_pct is not None
    assert res.max_rel_err_pct <= 0.5

    by_name = {m.name: m for m in res.metrics}
    assert by_name["junction_temp_c"].passed is True
    assert by_name["board_temp_c"].passed is True
    assert by_name["heat_to_board_ratio"].passed is True
    assert by_name["energy_balance_error_w"].passed is True
    assert by_name["energy_balance_error_w"].actual is not None
    assert by_name["energy_balance_error_w"].actual <= 1.0e-9


def test_load_reference_json_layouts_and_validation(tmp_path: Path) -> None:
    # Single-case JSON layout
    single_path = tmp_path / "single.json"
    single_path.write_text(
        json.dumps(
            {
                "case_id": "elmer_via_case",
                "domain": "via_current",
                "solver_source": "Elmer FEM",
                "metrics": [{"name": "via_current_a", "expected": 1.25, "unit": "A"}],
                "actual_metrics": {"via_current_a": 1.24},
            }
        ),
        encoding="utf-8",
    )
    cases_single, actuals_single = load_reference_bundle_json(single_path)
    assert len(cases_single) == 1
    assert evaluate_calibration_suite(cases_single, actuals_single).passed is True

    # List JSON layout
    list_path = tmp_path / "list.json"
    list_path.write_text(
        json.dumps(
            [
                {
                    "case_id": "siwave_list_case",
                    "domain": "dc_ir",
                    "solver_source": "ANSYS SIwave",
                    "metrics": [{"name": "vdrop_mv", "expected": 40.0, "unit": "mV"}],
                }
            ]
        ),
        encoding="utf-8",
    )
    assert len(load_reference_cases_json(list_path)) == 1

    # Empty suite fails closed
    empty_report = evaluate_calibration_suite([], {})
    assert empty_report.passed is False
    assert empty_report.total_cases == 0


def test_run_via_barrel_analytical_calibration_passes() -> None:
    res = run_via_barrel_analytical_calibration()
    assert res.case_id == "via_barrel_analytical_calibration"
    assert res.domain == "dc_ir"
    assert res.passed is True
    assert res.max_rel_err_pct is not None
    assert res.max_rel_err_pct <= 0.1
    assert len(res.metrics) == 4


def test_run_thermal_1d_conduction_calibration_passes() -> None:
    res = run_thermal_1d_conduction_calibration()
    assert res.case_id == "thermal_1d_conduction_calibration"
    assert res.domain == "thermal_2r_analytical"
    assert res.passed is True
    assert res.max_rel_err_pct is not None
    assert res.max_rel_err_pct <= 0.5
    metric_names = {m.name for m in res.metrics}
    assert metric_names == {"top_layer_temp_c", "bottom_layer_temp_c"}


def test_run_skfem_busbar_calibration_passes() -> None:
    pytest.importorskip("skfem")
    res = run_skfem_busbar_calibration()
    assert res.case_id == "skfem_lshape_busbar_calibration"
    assert res.domain == "dc_ir"
    assert res.passed is True
    assert res.max_rel_err_pct is not None
    assert res.max_rel_err_pct <= 2.0
    metric_names = {m.name for m in res.metrics}
    assert metric_names == {"effective_resistance_mohm", "ir_drop_mv"}


# ===========================================================================
# Source: test_solver_v02.py
# ===========================================================================

T_1OZ = oz_to_m(1.0)


def _rect(x0: float, y0: float, x1: float, y1: float) -> tuple[tuple[float, float], ...]:
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))


def _two_layer_stackup() -> list[StackupLayer]:
    return [
        StackupLayer("TopLayer", 0, "copper", T_1OZ),
        StackupLayer("Core", 1, "dielectric", 1.5e-3),
        StackupLayer("BottomLayer", 2, "copper", T_1OZ),
    ]


def _loop_board(*, with_gnd: bool = True) -> BoardGeometry:
    """5V and 3V3 traces on Top, identical mirrored GND return traces on Bottom."""
    traces = [
        TraceSegment("5V", "TopLayer", (2.0, 5.0), (28.0, 5.0), 1.0),
        TraceSegment("3V3", "TopLayer", (2.0, 10.0), (28.0, 10.0), 0.5),
    ]
    pads = [
        Pad("J1", "1", "5V", "TopLayer", 2.0, 5.0, 1.5, 1.5),
        Pad("U1", "1", "5V", "TopLayer", 28.0, 5.0, 1.5, 1.5),
        Pad("J1", "3", "3V3", "TopLayer", 2.0, 10.0, 1.0, 1.0),
        Pad("U2", "1", "3V3", "TopLayer", 28.0, 10.0, 1.0, 1.0),
    ]
    if with_gnd:
        traces.append(TraceSegment("GND", "BottomLayer", (2.0, 5.0), (28.0, 5.0), 1.0))
        pads += [
            Pad("J1", "2", "GND", "BottomLayer", 2.0, 5.0, 1.5, 1.5),
            Pad("U1", "2", "GND", "BottomLayer", 28.0, 5.0, 1.5, 1.5),
        ]
    return BoardGeometry(
        name="loop",
        stackup=_two_layer_stackup(),
        traces=traces,
        pads=pads,
        components=[
            Component("U1", "c1", "TopLayer", 28.0, 5.0),
            Component("U9", "c9", "BottomLayer", 15.0, 2.0),
        ],
    )


def _via_result(resistance_ohm: float, current_a: float = 1.5) -> ViaCurrentResult:
    return ViaCurrentResult(
        via_id="V1",
        net="5V",
        x_mm=1.0,
        y_mm=2.0,
        start_layer="TopLayer",
        end_layer="BottomLayer",
        drill_mm=0.3,
        pad_mm=0.6,
        plating_m=20.0e-6,
        barrel_length_m=1.6e-3,
        resistance_ohm=resistance_ohm,
        current_a=current_a,
        joule_power_w=0.0,
    )


def _square_board_thermal(mats: ThermalMaterialProps) -> np.ndarray:
    nx = ny = 30
    xs = (np.arange(nx) + 0.5) * 1.0
    ys = (np.arange(ny) + 0.5) * 1.0
    layers = [
        ThermalLayerSpec("TopLayer", T_1OZ, copper_fill=0.3, z_mm=0.0),
        ThermalLayerSpec("BottomLayer", T_1OZ, copper_fill=0.8, z_mm=1.6),
    ]
    res = solve_thermal_25d(
        layers,
        xs,
        ys,
        1.0,
        1.0,
        heat_sources=[HeatSourceSpec("U1", "TopLayer", (15.0, 15.0, 4.0, 4.0), 1.5)],
        materials=mats,
    )
    return res.temperature_c


def _ipc_trace_current_for_rise(width_mm: float, target_rise_c: float) -> float:
    """Current (A) that heats an isolated 1 oz external trace to `target_rise_c` peak rise.

    Long-trace (2D cross-section) model: a 1 mm slice along the trace with insulated ends,
    80 mm of bare test board on either side, 0.25 mm cells.
    """
    dx = 0.25
    nx, ny = 4, 320
    xs = (np.arange(nx) + 0.5) * dx
    ys = (np.arange(ny) + 0.5) * dx
    n_w = max(1, int(math.ceil(width_mm / dx - 1e-9)))
    r0 = ny // 2 - n_w // 2
    fill = np.zeros((ny, nx))
    fill[r0 : r0 + n_w, :] = width_mm / (n_w * dx)
    layer = [ThermalLayerSpec("TopLayer", T_1OZ, copper_fill=fill, z_mm=0.0)]

    def peak_rise(q_w_per_m: float) -> float:
        q = np.zeros((1, ny, nx))
        q[0, r0 : r0 + n_w, :] = q_w_per_m * dx * 1e-3 / n_w
        res = solve_thermal_25d(
            layer,
            xs,
            ys,
            dx,
            dx,
            joule_power_map_w=q,
            materials=IPC2152_TEST_BOARD_PROPS,
            default_board_thickness_mm=IPC2152_TEST_BOARD_THICKNESS_MM,
            rad_max_iter=60,
            rad_tol_c=1e-4,
            solver="spsolve",
        )
        return float(np.max(res.temp_rise_c))

    q = 1.0
    for _ in range(25):
        rise = peak_rise(q)
        if abs(rise / target_rise_c - 1.0) < 1e-4:
            break
        q *= target_rise_c / rise
    rho_hot = copper_resistivity(25.0 + target_rise_c)
    return math.sqrt(q * width_mm * 1e-3 * T_1OZ / rho_hot)


IPC_WIDTHS_MM = (0.5, 1.0, 2.0, 4.0)


IPC_RISES_C = (10.0, 20.0, 30.0)


@pytest.mark.parametrize("width_mm", IPC_WIDTHS_MM)
def test_ipc2152_external_1oz_calibration_within_15_percent(width_mm: float) -> None:
    area_mil2 = (width_mm * 1e-3 * T_1OZ) / (MIL_TO_METERS * MIL_TO_METERS)
    for rise in IPC_RISES_C:
        ref = ipc2152_approx_current_a(area_mil2, rise, internal=False)
        model = _ipc_trace_current_for_rise(width_mm, rise)
        err = model / ref - 1.0
        assert abs(err) <= 0.15, f"w={width_mm} mm dT={rise} C: {model:.3f} A vs {ref:.3f} A"


def test_ipc2152_preset_is_temp_dependent() -> None:
    assert IPC2152_TEST_BOARD_PROPS.use_temp_dependent_convection is True
    assert IPC2152_TEST_BOARD_PROPS.convection_orientation == "vertical"
    assert math.isclose(IPC2152_TEST_BOARD_THICKNESS_MM, 1.78)


def _single_layer_board(traces: list[TraceSegment], polygons=()) -> BoardGeometry:
    return BoardGeometry(
        name="roi",
        stackup=[StackupLayer("TopLayer", 0, "copper", T_1OZ)],
        traces=traces,
        polygons=list(polygons),
        pads=[
            Pad("J1", "1", "5V", "TopLayer", 2.0, 5.0, 1.5, 1.5),
            Pad("U1", "1", "5V", "TopLayer", 28.0, 5.0, 1.5, 1.5),
        ],
    )


def _coarse(board: BoardGeometry, dx_mm: float = 0.5):
    return solve_dc_ir_from_board(
        board,
        "5V",
        source_refs=["J1"],
        sink_refs=["U1"],
        v_source=5.0,
        total_current_a=3.0,
        dx_mm=dx_mm,
    )


# ===========================================================================
# Source: test_solver_25d.py
# ===========================================================================


def test_thermal_25d_via_array_lowers_peak_temperature() -> None:
    dx_mm = 1.0
    dy_mm = 1.0
    nx, ny = 40, 40
    x_coords = (np.arange(nx, dtype=np.float64) + 0.5) * dx_mm
    y_coords = (np.arange(ny, dtype=np.float64) + 0.5) * dy_mm

    # Top layer has a 6x6 mm thermal pad under a 2.5 W QFN package; Bottom is full GND plane.
    top_fill = np.full((ny, nx), 0.1, dtype=np.float64)
    top_fill[17:23, 17:23] = 1.0
    bot_fill = np.ones((ny, nx), dtype=np.float64)

    layers = [
        ThermalLayerSpec("TopLayer", oz_to_m(1.0), copper_fill=top_fill, z_mm=0.0),
        ThermalLayerSpec("BottomLayer", oz_to_m(1.0), copper_fill=bot_fill, z_mm=1.6),
    ]
    qfn_source = [
        HeatSourceSpec(name="U_QFN", layer="TopLayer", region=(20.0, 20.0, 4.0, 4.0), power_w=2.5)
    ]
    mats = ThermalMaterialProps()

    res_no_vias = solve_thermal_25d(
        layers=layers,
        x_coords_mm=x_coords,
        y_coords_mm=y_coords,
        dx_mm=dx_mm,
        dy_mm=dy_mm,
        heat_sources=qfn_source,
        thermal_vias=(),
        ambient_temp_c=25.0,
        materials=mats,
    )

    # Add a 3x3 array of 0.3 mm drill thermal vias under the QFN exposed pad.
    via_array = [
        ThermalViaSpec(
            x_mm=18.5 + ix * 1.5,
            y_mm=18.5 + iy * 1.5,
            drill_mm=0.3,
            start_layer="TopLayer",
            end_layer="BottomLayer",
            plating_m=20.0e-6,
        )
        for ix in range(3)
        for iy in range(3)
    ]
    res_with_vias = solve_thermal_25d(
        layers=layers,
        x_coords_mm=x_coords,
        y_coords_mm=y_coords,
        dx_mm=dx_mm,
        dy_mm=dy_mm,
        heat_sources=qfn_source,
        thermal_vias=via_array,
        ambient_temp_c=25.0,
        materials=mats,
    )

    # Adding thermal vias must significantly reduce TopLayer peak temp and reduce top-bottom delta.
    assert res_with_vias.peak_temp_c < res_no_vias.peak_temp_c - 5.0
    top_bot_gap_no = float(
        np.max(res_no_vias.layer_temperature("TopLayer"))
        - np.max(res_no_vias.layer_temperature("BottomLayer"))
    )
    top_bot_gap_vias = float(
        np.max(res_with_vias.layer_temperature("TopLayer"))
        - np.max(res_with_vias.layer_temperature("BottomLayer"))
    )
    assert top_bot_gap_vias < top_bot_gap_no * 0.6
    assert res_with_vias.hotspots[0].layer == "TopLayer"
    assert 17.0 <= res_with_vias.hotspots[0].x_mm <= 23.0


def test_coupled_electro_thermal_25d_convergence_and_runaway() -> None:
    thickness_m = oz_to_m(1.0)
    layers = [
        LayerCopperSpec("TopLayer", thickness_m, polygons=[box(0.0, 0.0, 30.0, 2.0)], z_mm=0.0),
        LayerCopperSpec("BottomLayer", thickness_m, polygons=[box(0.0, 0.0, 30.0, 2.0)], z_mm=1.6),
    ]
    vias = [
        ViaSpec(
            via_id="V1",
            x_mm=15.0,
            y_mm=1.0,
            drill_mm=0.3,
            pad_mm=0.6,
            start_layer="TopLayer",
            end_layer="BottomLayer",
            net="VDD",
        )
    ]
    src = [TerminalSpec("SRC", "TopLayer", LineString([(0.0, 0.0), (0.0, 2.0)]), voltage_v=3.3)]
    snk = [
        TerminalSpec("SNK", "BottomLayer", LineString([(30.0, 0.0), (30.0, 2.0)]), current_a=4.5)
    ]
    dev_heat = [HeatSourceSpec("U_REG", "TopLayer", (15.0, 1.0, 3.0, 2.0), power_w=0.6)]

    cold = solve_dc_ir_25d(
        layers=layers,
        sources=src,
        sinks=snk,
        vias=vias,
        dx_mm=0.5,
        dy_mm=0.5,
        bounds_mm=(-5.0, -5.0, 35.0, 7.0),
        temp_c=25.0,
    )
    coupled = solve_coupled_electro_thermal_25d(
        layers=layers,
        sources=src,
        sinks=snk,
        vias=vias,
        heat_sources=dev_heat,
        dx_mm=0.5,
        dy_mm=0.5,
        bounds_mm=(-5.0, -5.0, 35.0, 7.0),
        ambient_temp_c=25.0,
        damping=0.7,
        tol_c=1e-2,
    )

    assert coupled.converged is True
    assert coupled.thermal_runaway_risk is False
    assert coupled.iterations >= 2
    assert coupled.peak_temp_c > 45.0
    # Positive copper tempco must increase IR-drop & Joule heating vs cold 25 C solve.
    assert coupled.final_ir_result.max_ir_drop_v > cold.max_ir_drop_v
    assert coupled.final_ir_result.joule_power_w > cold.joule_power_w
    assert coupled.via_check.total_vias == 1
    assert coupled.via_check.overloaded_count == 1
    assert coupled.trace[-1].max_delta_t_c <= 1e-2

    # Extreme current must trigger thermal runaway guard cleanly.
    extreme_snk = [
        TerminalSpec("SNK", "BottomLayer", LineString([(30.0, 0.0), (30.0, 2.0)]), current_a=40.0)
    ]
    runaway = solve_coupled_electro_thermal_25d(
        layers=layers,
        sources=src,
        sinks=extreme_snk,
        vias=vias,
        dx_mm=0.5,
        dy_mm=0.5,
        bounds_mm=(-5.0, -5.0, 35.0, 7.0),
        ambient_temp_c=25.0,
        max_safe_temp_c=200.0,
    )
    assert runaway.converged is False
    assert runaway.thermal_runaway_risk is True


def test_solve_dc_ir_and_coupled_from_board_geometry() -> None:
    board = BoardGeometry(
        name="synthetic_4layer_buck",
        stackup=[
            StackupLayer("TopLayer", 1, "copper", oz_to_m(1.0)),
            StackupLayer("Prepreg1", 2, "dielectric", mm_to_m(0.2), "FR4"),
            StackupLayer("Inner1_PWR", 3, "copper", oz_to_m(1.0)),
            StackupLayer("Core", 4, "dielectric", mm_to_m(1.1), "FR4"),
            StackupLayer("BottomLayer", 5, "copper", oz_to_m(1.0)),
        ],
        polygons=[
            CopperPolygon(
                net="VDD_3V3",
                layer="Inner1_PWR",
                exterior_mm=((2.0, 0.0), (28.0, 0.0), (28.0, 8.0), (2.0, 8.0)),
            ),
            CopperPolygon(
                net="GND",
                layer="BottomLayer",
                exterior_mm=((0.0, 0.0), (30.0, 0.0), (30.0, 8.0), (0.0, 8.0)),
            ),
        ],
        traces=[
            TraceSegment("VDD_3V3", "TopLayer", (2.0, 4.0), (6.0, 4.0), width_mm=2.0),
            TraceSegment("VDD_3V3", "TopLayer", (24.0, 4.0), (28.0, 4.0), width_mm=2.0),
        ],
        vias=[
            Via("VDD_3V3", 5.5, 4.0, 0.3, 0.6, "TopLayer", "Inner1_PWR"),
            Via("VDD_3V3", 24.5, 4.0, 0.3, 0.6, "TopLayer", "Inner1_PWR"),
            # Foreign-net via punching an antipad through Inner1_PWR at (15, 4).
            Via("GND", 15.0, 4.0, 0.4, 0.8, "TopLayer", "BottomLayer"),
        ],
        pads=[
            Pad("U1", "1", "VDD_3V3", "TopLayer", 2.0, 4.0, 1.5, 2.0),
            Pad("U2", "1", "VDD_3V3", "TopLayer", 28.0, 4.0, 1.5, 2.0),
        ],
    )

    ir_res = solve_dc_ir_from_board(
        board,
        net="VDD_3V3",
        source_refs=["U1"],
        sink_refs=["U2"],
        v_source=3.3,
        total_current_a=2.5,
        dx_mm=0.5,
        dy_mm=0.5,
    )
    assert ir_res.island_count == 0
    assert math.isclose(ir_res.source_current_a, 2.5, rel_tol=1e-7)
    assert len(ir_res.via_currents) == 2
    assert math.isclose(abs(ir_res.via_currents[0].current_a), 2.5, rel_tol=1e-6)
    assert math.isclose(abs(ir_res.via_currents[1].current_a), 2.5, rel_tol=1e-6)
    # Foreign-net via antipad carved a cutout at (15, 4) on Inner1_PWR.
    c_ap = int(np.argmin(np.abs(ir_res.x_coords_mm - 15.0)))
    r_ap = int(np.argmin(np.abs(ir_res.y_coords_mm - 4.0)))
    inner_idx = ir_res.layer_names.index("Inner1_PWR")
    # Cut cells keep the copper corners outside the r=0.5 mm antipad and carve the hole
    # exactly, leaving ~22% copper area in this 0.5 mm cell (vs 100% uncarved).
    assert ir_res.conductance_scale[inner_idx, r_ap, c_ap] < 0.25

    coupled = solve_coupled_electro_thermal_from_board(
        board,
        net="VDD_3V3",
        source_refs=["U1"],
        sink_refs=["U2"],
        v_source=3.3,
        total_current_a=2.5,
        heat_sources=[HeatSourceSpec("U2", "TopLayer", (28.0, 4.0, 2.0, 2.0), power_w=0.8)],
        dx_mm=0.5,
        dy_mm=0.5,
    )
    assert coupled.converged is True
    assert coupled.peak_temp_c > 35.0
    assert coupled.final_ir_result.max_ir_drop_v > ir_res.max_ir_drop_v


# ===========================================================================
# Source: test_solver_phase3.py
# ===========================================================================


def _make_4layer_power_gnd_board(*, choke_gnd: bool = False) -> BoardGeometry:
    """Build a 4-layer board with VDD_3V3 + GND return, 1 source (U1), 2 sinks (U2, U3)."""
    if choke_gnd:
        # Split GND plane bridged by a single narrow 1.0 mm trace + single choked GND via at U2/U3.
        gnd_polys = [
            CopperPolygon(
                net="GND",
                layer="Inner1_GND",
                exterior_mm=((0.0, 0.0), (18.0, 0.0), (18.0, 20.0), (0.0, 20.0)),
            ),
            CopperPolygon(
                net="GND",
                layer="Inner1_GND",
                exterior_mm=((22.0, 0.0), (40.0, 0.0), (40.0, 20.0), (22.0, 20.0)),
            ),
        ]
        gnd_traces = [
            TraceSegment("GND", "Inner1_GND", (18.0, 10.0), (22.0, 10.0), width_mm=0.8),
            TraceSegment("GND", "TopLayer", (4.0, 6.0), (8.0, 6.0), width_mm=2.0),
            TraceSegment("GND", "TopLayer", (26.0, 6.0), (36.0, 6.0), width_mm=2.0),
        ]
        gnd_vias = [
            Via("GND", 7.5, 6.0, 0.3, 0.6, "TopLayer", "Inner1_GND"),
            # Only ONE narrow 0.25 mm GND return via for both loads!
            Via("GND", 26.5, 6.0, 0.25, 0.55, "TopLayer", "Inner1_GND"),
        ]
    else:
        gnd_polys = [
            CopperPolygon(
                net="GND",
                layer="Inner1_GND",
                exterior_mm=((0.0, 0.0), (40.0, 0.0), (40.0, 20.0), (0.0, 20.0)),
            ),
        ]
        gnd_traces = [
            TraceSegment("GND", "TopLayer", (4.0, 6.0), (8.0, 6.0), width_mm=2.5),
            TraceSegment("GND", "TopLayer", (24.0, 6.0), (36.0, 6.0), width_mm=2.5),
        ]
        gnd_vias = [
            Via("GND", 7.5, 5.5, 0.3, 0.6, "TopLayer", "Inner1_GND"),
            Via("GND", 7.5, 6.5, 0.3, 0.6, "TopLayer", "Inner1_GND"),
            Via("GND", 25.0, 5.5, 0.3, 0.6, "TopLayer", "Inner1_GND"),
            Via("GND", 25.0, 6.5, 0.3, 0.6, "TopLayer", "Inner1_GND"),
            Via("GND", 35.0, 5.5, 0.3, 0.6, "TopLayer", "Inner1_GND"),
            Via("GND", 35.0, 6.5, 0.3, 0.6, "TopLayer", "Inner1_GND"),
        ]

    # Add 24 foreign signal vias to exercise antipad carving & geometry caching.
    foreign_vias = [
        Via(
            net=f"SIG_{i}",
            x_mm=10.0 + (i % 6) * 3.0,
            y_mm=3.0 + (i // 6) * 4.0,
            drill_mm=0.3,
            pad_mm=0.6,
            start_layer="TopLayer",
            end_layer="BottomLayer",
        )
        for i in range(24)
    ]

    return BoardGeometry(
        name="phase3_4layer_board",
        stackup=[
            StackupLayer("TopLayer", 1, "copper", oz_to_m(1.0)),
            StackupLayer("PP1", 2, "dielectric", mm_to_m(0.2), "FR4"),
            StackupLayer("Inner1_GND", 3, "copper", oz_to_m(1.0)),
            StackupLayer("Core", 4, "dielectric", mm_to_m(1.0), "FR4"),
            StackupLayer("Inner2_PWR", 5, "copper", oz_to_m(1.0)),
            StackupLayer("PP2", 6, "dielectric", mm_to_m(0.2), "FR4"),
            StackupLayer("BottomLayer", 7, "copper", oz_to_m(1.0)),
        ],
        polygons=[
            CopperPolygon(
                net="VDD_3V3",
                layer="Inner2_PWR",
                exterior_mm=((2.0, 2.0), (38.0, 2.0), (38.0, 18.0), (2.0, 18.0)),
            ),
            *gnd_polys,
        ],
        traces=[
            TraceSegment("VDD_3V3", "TopLayer", (4.0, 14.0), (8.0, 14.0), width_mm=2.5),
            TraceSegment("VDD_3V3", "TopLayer", (24.0, 14.0), (36.0, 14.0), width_mm=2.5),
            *gnd_traces,
        ],
        vias=[
            Via("VDD_3V3", 7.5, 13.5, 0.3, 0.6, "TopLayer", "Inner2_PWR"),
            Via("VDD_3V3", 7.5, 14.5, 0.3, 0.6, "TopLayer", "Inner2_PWR"),
            Via("VDD_3V3", 25.0, 13.5, 0.3, 0.6, "TopLayer", "Inner2_PWR"),
            Via("VDD_3V3", 25.0, 14.5, 0.3, 0.6, "TopLayer", "Inner2_PWR"),
            Via("VDD_3V3", 35.0, 13.5, 0.3, 0.6, "TopLayer", "Inner2_PWR"),
            Via("VDD_3V3", 35.0, 14.5, 0.3, 0.6, "TopLayer", "Inner2_PWR"),
            *gnd_vias,
            *foreign_vias,
        ],
        pads=[
            # Source U1 (VRM)
            Pad("U1", "1", "VDD_3V3", "TopLayer", 4.0, 14.0, 2.0, 2.0),
            Pad("U1", "2", "GND", "TopLayer", 4.0, 6.0, 2.0, 2.0),
            # Sink U2 (multi-pad MCU closer to VRM)
            Pad("U2", "1", "VDD_3V3", "TopLayer", 24.5, 13.5, 1.2, 1.2),
            Pad("U2", "2", "VDD_3V3", "TopLayer", 26.5, 13.5, 1.2, 1.2),
            Pad("U2", "3", "VDD_3V3", "TopLayer", 24.5, 14.5, 1.2, 1.2),
            Pad("U2", "4", "VDD_3V3", "TopLayer", 26.5, 14.5, 1.2, 1.2),
            Pad("U2", "5", "GND", "TopLayer", 25.5, 6.0, 2.0, 2.0),
            # Sink U3 (single-pad load farther from VRM)
            Pad("U3", "1", "VDD_3V3", "TopLayer", 36.0, 14.0, 1.5, 1.5),
            Pad("U3", "2", "GND", "TopLayer", 36.0, 6.0, 1.5, 1.5),
        ],
        components=[
            Component("U1", "c1", "TopLayer", 4.0, 10.0),
            Component("U2", "c2", "TopLayer", 25.5, 10.0),
            Component("U3", "c3", "TopLayer", 36.0, 10.0),
            Component("Q1", "c4", "BottomLayer", 15.0, 10.0),
        ],
    )


def test_real_device_heat_sources_wired_into_coupled_thermal() -> None:
    board = _make_4layer_power_gnd_board(choke_gnd=False)
    intent = PowerIntent(
        ambient_temp_c=25.0,
        ground_nets=["GND"],
        rails=[
            PowerRailIntent(
                net="VDD_3V3",
                nominal_voltage_v=3.3,
                max_current_a=2.5,
                source_refs=["U1"],
                load_refs=["U2", "U3"],
                sink_currents={"U2": 2.0, "U3": 0.5},
            )
        ],
        devices=[
            DevicePowerIntent(refdes="U2", dissipation_w=1.8),
            DevicePowerIntent(refdes="Q1", dissipation_w=0.9),
            DevicePowerIntent(refdes="DNP_99", dissipation_w=5.0),  # Not on board -> skipped
        ],
    )

    extracted = extract_device_heat_sources_from_board(board, intent=intent)
    names = {hs.name for hs in extracted}
    assert names == {"Q1", "U2"}
    q1_hs = next(hs for hs in extracted if hs.name == "Q1")
    u2_hs = next(hs for hs in extracted if hs.name == "U2")
    assert q1_hs.layer == "BottomLayer"
    assert math.isclose(q1_hs.power_w, 0.9, rel_tol=1e-9)
    assert u2_hs.layer == "TopLayer"
    assert math.isclose(u2_hs.power_w, 1.8, rel_tol=1e-9)

    coupled_no_dev = solve_coupled_electro_thermal_from_board(
        board,
        "VDD_3V3",
        source_refs=["U1"],
        sink_refs=["U2", "U3"],
        v_source=3.3,
        total_current_a=2.5,
        dx_mm=1.0,
        dy_mm=1.0,
    )
    coupled_with_intent = solve_coupled_electro_thermal_from_board(
        board,
        "VDD_3V3",
        source_refs=["U1"],
        sink_refs=["U2", "U3"],
        v_source=3.3,
        intent=intent,
        dx_mm=1.0,
        dy_mm=1.0,
    )

    assert coupled_with_intent.converged is True
    assert math.isclose(coupled_with_intent.device_power_w, 2.7, rel_tol=1e-9)
    assert coupled_with_intent.peak_temp_c > coupled_no_dev.peak_temp_c + 15.0
    # Device heat raises copper resistivity, increasing final IR-drop vs Joule-only solve.
    assert (
        coupled_with_intent.final_ir_result.max_ir_drop_v
        > coupled_no_dev.final_ir_result.max_ir_drop_v
    )

    # Explicit heat_sources takes precedence over auto-extracted entry of the same name.
    override_coupled = solve_coupled_electro_thermal_from_board(
        board,
        "VDD_3V3",
        source_refs=["U1"],
        sink_refs=["U2", "U3"],
        v_source=3.3,
        total_current_a=2.5,
        device_powers={"U2": 2.0},
        heat_sources=[HeatSourceSpec("U2", "TopLayer", (25.5, 14.0, 3.0, 2.0), power_w=0.5)],
        dx_mm=1.0,
        dy_mm=1.0,
    )
    assert math.isclose(override_coupled.device_power_w, 0.5, rel_tol=1e-9)

    # Intent-only call (without explicit source_refs/sink_refs) works in both cached & uncached.
    intent_only_cached = solve_coupled_electro_thermal_from_board(
        board,
        "VDD_3V3",
        intent=intent,
        dx_mm=1.0,
        dy_mm=1.0,
        use_cache=True,
    )
    intent_only_uncached = solve_coupled_electro_thermal_from_board(
        board,
        "VDD_3V3",
        intent=intent,
        dx_mm=1.0,
        dy_mm=1.0,
        use_cache=False,
    )
    assert intent_only_uncached.converged is True
    assert math.isclose(
        intent_only_cached.peak_temp_c, intent_only_uncached.peak_temp_c, abs_tol=1e-6
    )


# ===========================================================================
# Source: test_mesh_calibration.py
# ===========================================================================


@pytest.fixture
def cut(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]))
    from scripts import benchmark_cut_cell

    return benchmark_cut_cell


@pytest.fixture
def contact(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]))
    from scripts import benchmark_via_contact

    return benchmark_via_contact


@pytest.mark.parametrize("angle", [0, 30, 45, 60, 135])
def test_strip_affine_patch_with_rotated_tensor(cut, angle):
    for h in (0.5, 0.125):
        for ratio in (1.0, 0.2):
            assert abs(cut.strip_error(angle, h, ratio)) < 1e-9


def test_cut_response_is_passive_conservative_and_respects_disconnection(cut):
    sides = [(0, 0), (0, 1)]
    for radius in (0.0, 0.43, 0.5):
        block = cut.tile_response(cut.neck(radius), sides, 1)
        np.testing.assert_allclose(block.sum(axis=1), 0, atol=1e-11)
        np.testing.assert_allclose(block, block.T, atol=1e-11)
        assert np.min(np.linalg.eigvalsh(block)) > -1e-11
        if radius == 0:
            assert block[0, 0] == pytest.approx(1)
        elif radius == 0.5:
            np.testing.assert_allclose(block, 0, atol=1e-11)
        else:
            assert 0 < block[0, 0] < 1


def test_rounded_neck_orientation_difference_decreases_with_refinement(cut):
    differences = []
    for divisions in (8, 16, 32):
        axis = cut.bridge_conductance(0, divisions)
        diagonal = cut.bridge_conductance(45, divisions)
        differences.append(abs(diagonal / axis - 1))
    assert differences[0] > differences[1] > differences[2]
    assert differences[2] < 0.002


def test_local_dual_probe_and_interface_update(cut):
    result = cut.patch_study()
    assert result.marked == (2, 2)
    assert result.eta > 0
    assert 0 < result.corrected_current < result.coarse_current < 0.5
    assert result.corrected_drop > result.coarse_drop
    assert result.mismatch_before > 0.1
    assert result.mismatch_after < 1e-11
    assert result.rebuild_error < 1e-11
    identity = cut.patch_study(divisions=1)
    assert identity.corrected_drop == pytest.approx(identity.coarse_drop, abs=1e-11)


def test_single_cell_radius_and_negative_resistance_guard(contact):
    ratio = contact.effective_radius_mm(np.array([[0, 0]]), 1.0)
    assert ratio == pytest.approx(0.1985, abs=0.0001)
    dc = contact.study(0.2)
    with pytest.raises(ValueError, match="Enlarge"):
        contact.contact_ohm(dc, dc.src_cell_ids, 0.1)


def test_coupon_contacts_and_two_via_split(contact):
    calibrated = []
    split = []
    for h in (0.5, 0.2, 0.125):
        dc = contact.study(h)
        original = dc.solve_with_temperature(solver="spsolve")
        baseline = contact.measure(dc, via=False, ports=False)
        assert baseline.resistance_mohm == pytest.approx(
            original.effective_resistance_ohm * 1e3, rel=1e-7
        )
        both = contact.measure(dc, via=True, ports=True)
        two = contact.measure(contact.study(h, second_via=True), via=True, ports=True)
        for m in (baseline, both, two):
            assert sum(m.currents_a) == pytest.approx(1, abs=1e-9)
            assert m.kcl_a < 1e-10
            assert m.power_error_w < 1e-11
        assert len(two.currents_a) == 2
        assert 0.5 < two.currents_a[0] < 1
        calibrated.append(both.resistance_mohm)
        split.append(two.currents_a[0])
    assert np.ptp(calibrated) / calibrated[-1] < 5e-4
    assert np.ptp(split) < 1e-5


# ===========================================================================
# Source: test_thermal_kernel.py
# ===========================================================================


@pytest.fixture(autouse=True)
def clear_cache():
    study.clear_thermal_study_cache()
    yield
    study.clear_thermal_study_cache()


def _model(solver="auto", clamps=()):
    axis = np.arange(16, dtype=float)
    sources = [
        HeatSourceSpec("U", "T", (5.0, 7.0, 2.0, 2.0), 0.02, theta_jb_c_per_w=5.0),
        HeatSourceSpec("R", "T", (11.0, 8.0, 3.0, 2.0), 0.01),
        HeatSourceSpec("R2", "T", (11.0, 8.0, 3.0, 2.0), 0.005),
        HeatSourceSpec("C", "T", (0.0, 5.0, 0.5, 0.5), 0.001),
    ]
    return CachedThermalModel.from_specs(
        [ThermalLayerSpec("T", 35e-6, 0.7)],
        axis,
        axis,
        1.0,
        1.0,
        heat_sources=sources,
        solver=solver,
        amg_threshold=0,
        materials=ThermalMaterialProps(edge_clamps=clamps),
    )


def _payload(p=0.2):
    return dict(
        dx_mm=1.0,
        devices=[dict(refdes="U1", dissipation_w=p), dict(refdes="Q1", dissipation_w=0.08)],
    )


def test_staged_completion_and_power_sweep(monkeypatch):
    board = _make_board_with_ic_footprints()
    geom = compute_geometry_hash(board)
    grid = BoardDiscretization(board, 1.0)
    builds, fields = [], []
    build = CachedThermalModel.from_specs
    solve = CachedThermalModel.solve_with_joule

    def counted(*args, **kwargs):
        builds.append(build(*args, **kwargs))
        return builds[-1]

    def steady(m, *args, **kwargs):
        fields.append(kwargs.get("_initial_delta_t_full"))
        return solve(m, *args, **kwargs)

    def run(data, **kwargs):
        return study.cached_thermal_trial(board, data, lambda _: grid, geometry_hash=geom, **kwargs)

    monkeypatch.setattr(CachedThermalModel, "from_specs", staticmethod(counted))
    monkeypatch.setattr(CachedThermalModel, "solve_with_joule", steady)
    first = run(_payload(), stage="temperature")
    assert first["stage"] == "temperature" and first["fields"]
    assert first["thermal_resistance_matrix"] is None
    assert first["devices"][0]["theta_ja_self_c_per_w"] is None
    assert first["devices"][0]["cross_heating_rise_c"] is None
    assert first["resistance_pending"] and not first["thermal_resistance_included"]
    assert run(_payload(), include_thermal_resistance=False) == first
    model = builds[0]
    q, lu = model.heat_injection, model._lu_factor
    assert model._port_solutions is None
    full = run(_payload() | {"stage": "resistance", "include_thermal_resistance": True})
    assert full["thermal_stage"] == "full" and not full["resistance_pending"]
    assert run(_payload() | {"include_thermal_resistance": False}) == full
    assert full["fields"] == first["fields"] and full["thermal_resistance_included"]
    assert full["devices"][0]["theta_ja_self_c_per_w"] > 0
    matrix = full["thermal_resistance_matrix"]
    power = {row["refdes"]: row["power_w"] for row in full["devices"]}
    cross = np.array(matrix["c_per_w"]) * [power[r] for r in matrix["refdes"]]
    np.fill_diagonal(cross, 0.0)
    np.testing.assert_allclose(cross, matrix["cross_heating_c"])
    assert len(fields) == len(builds) == 1
    full["thermal_resistance_matrix"]["c_per_w"][0][0] = -1
    full["fields"][0]["temp_c"][0] = -1
    hit = run(_payload())
    assert hit["fields"] == first["fields"]
    assert hit["thermal_resistance_matrix"]["c_per_w"][0][0] > 0
    changed = run(_payload(0.27))
    assert len(builds) == 1 and len(fields) == 2 and fields[1] is not None
    assert model.heat_injection is q and model._lu_factor is lu
    assert changed["peak_temp_c"] > hit["peak_temp_c"]
    assert changed["thermal_resistance_matrix"] != hit["thermal_resistance_matrix"]
    cold = run(_payload(0.27), force_refresh=True)
    np.testing.assert_allclose(
        cold["thermal_resistance_matrix"]["c_per_w"],
        changed["thermal_resistance_matrix"]["c_per_w"],
        atol=0.001,
    )
    assert changed["peak_temp_c"] == pytest.approx(cold["peak_temp_c"], abs=0.001)
    for update in (
        dict(ambient_temp_c=35.0),
        dict(radiation=False),
        dict(vias=False),
        dict(copper=False),
        dict(convection="vertical"),
    ):
        run(_payload() | update)
    assert len(builds) == 7
    with pytest.raises(ValueError, match="stage"):
        run(_payload(), stage="unknown")


def test_preview_defers_refinement_and_fine_operators_do_not_persist(monkeypatch):
    board = _make_board_with_ic_footprints()
    payload = _payload() | {"mesh_check": True, "mesh_tolerance_c": 5.0}
    pitches = []
    warms = []
    solve = CachedThermalModel.solve_with_joule

    def grid(pitch):
        pitches.append(pitch)
        return BoardDiscretization(board, pitch)

    def record(model, *args, **kwargs):
        if kwargs.get("_refinement"):
            warms.append(kwargs["_initial_delta_t_full"])
        return solve(model, *args, **kwargs)

    monkeypatch.setattr(CachedThermalModel, "solve_with_joule", record)
    preview = study.thermal_trial(board, payload, grid, stage="temperature")
    assert preview["mesh_pending"] and pitches == [1.0]
    full = study.thermal_trial(board, payload, grid, stage="resistance")
    assert not full["mesh_pending"] and full["fields"] == preview["fields"]
    assert len(warms) >= 2 and all(np.any(warm) for warm in warms)
    assert len(study._OPERATORS._idle) == 1


# ===========================================================================
# Source: test_thermal100_integration.py
# ===========================================================================


def _make_grid(board: BoardGeometry, dx: float = 1.0) -> SimpleNamespace:
    xs = np.arange(0.5, 20.0, dx)
    ys = np.arange(0.5, 20.0, dx)
    return SimpleNamespace(
        x_coords_mm=xs,
        y_coords_mm=ys,
        dx_mm=dx,
        dy_mm=dx,
        max_grid_cells=500_000,
    )


def test_datasheet_overrides_and_catalog_corrections():
    assert _DATASHEET_2R_OVERRIDES["ISOUSB211"] == (19.0, 13.9, 44.2)
    assert _DATASHEET_2R_OVERRIDES["USB7206"] == (9.0, 1.3, 19.0)
    assert "AD9959" not in _DATASHEET_2R_OVERRIDES
    assert "FT2232" not in _DATASHEET_2R_OVERRIDES

    cat_path = Path("src/eprjphys/core/data/datasheet_catalog.json")
    entries = {e["id"]: e for e in json.loads(cat_path.read_text(encoding="utf-8"))["entries"]}
    assert entries["fet_bsc014n04ls"]["thermal"]["tj_max_c"] == 175.0
    assert entries["fet_irfh7440"]["thermal"]["tj_max_c"] == 175.0
    assert entries["fet_tph1r403nl"]["thermal"]["tj_max_c"] == 150.0


def test_package_mapping_corrections():
    assert (
        match_package_template("QFN-8_L2.0-W2.0-P0.50-TL-EP1.2", pad_count=9).package_family
        == "QFN-2x2-EP"
    )
    assert (
        match_package_template("LFCSP-8_L3.0-W2.0-P0.50-BL-EP1.6", pad_count=9).package_family
        == "DFN-3x2-EP"
    )
    assert (
        match_package_template("TSSOP-8_L3.0-W4.4-P0.65-LS6.4-BL", pad_count=8).package_family
        == "TSSOP-8"
    )
    assert (
        match_package_template("TSSOP-14_L5.0-W4.4-P0.65-LS6.4-BL", pad_count=14).package_family
        == "TSSOP-14"
    )
    assert (
        match_package_template("SOIC-14_L8.7-W3.9-P1.27-LS6.0-BL", pad_count=14).package_family
        == "SOIC-14"
    )
    assert (
        match_package_template("SOD-523_L1.2-W0.8-LS1.6-RD", pad_count=2).package_family
        == "SOD-523"
    )
    sma = match_package_template("SMA_L4.3-W2.6-LS5.2-RD", pad_count=2)
    assert sma.package_family == "DO-214AC"
    assert sma.has_exposed_pad is False


def test_role_classification_and_v3_passive_no_junction():
    board = BoardGeometry(
        name="class_test",
        stackup=[StackupLayer("Top", 0, "copper", 35e-6)],
        nets={"GND": NetInfo("GND", is_ground=True), "5V": NetInfo("5V")},
        components=[
            Component(
                "J1",
                "RJ45-TH_HR911130A",
                "Top",
                5,
                5,
                value="HR911130A",
                footprint_name="RJ45-TH_HR911130A",
            ),
            Component("H1", "M3_HOLE", "Top", 2, 2, value="M3", footprint_name="M3_HOLE"),
            Component(
                "TP1", "TESTPOINT_1MM", "Top", 3, 3, value="TP", footprint_name="TESTPOINT_1MM"
            ),
            Component("Q1", "SOT-23-3", "Top", 6, 6, value="SS8050", footprint_name="SOT-23-3"),
            Component("D1", "SMA", "Top", 8, 8, value="SS34", footprint_name="SMA"),
            Component("U1", "SOT-23-6", "Top", 10, 10, value="BL9342", footprint_name="SOT-23-6"),
            Component("U2", "SOT-23-6", "Top", 12, 12, value="RY8411", footprint_name="SOT-23-6"),
            Component(
                "U3", "SOT-23-6", "Top", 14, 14, value="SGM6623YN6G/TR", footprint_name="SOT-23-6"
            ),
            Component(
                "U4",
                "QFN-24_L4.0-W4.0-P0.50-TL-EP",
                "Top",
                16,
                16,
                value="",
                footprint_name="QFN-24_L4.0-W4.0-P0.50-TL-EP",
            ),
        ],
        pads=[
            Pad("D1", "1", "5V", "Top", 7.5, 8, 1.5, 1.5),
            Pad("D1", "2", "GND", "Top", 8.5, 8, 1.5, 1.5),
            Pad("H1", "1", "", "Top", 2, 2, 3.2, 3.2, drill_mm=3.2),
            Pad("TP1", "1", "5V", "Top", 3, 3, 1.0, 1.0),
        ],
    )
    cat = thermal_catalog(board)
    by_ref = {c["ref"]: c for c in cat["components"]}

    # Classification corrections
    assert by_ref["J1"]["role"] == "connector"
    assert by_ref["H1"]["role"] == "non_heat_source"
    assert by_ref["TP1"]["role"] == "non_heat_source"
    assert by_ref["Q1"]["role"] == "bjt"
    assert by_ref["D1"]["role"] == "power_diode"
    assert by_ref["U1"]["role"] == "dcdc"
    assert by_ref["U2"]["role"] == "dcdc"
    assert by_ref["U3"]["role"] == "dcdc"

    # V3: passives / connectors / non-heat-sources never have tj_max_c
    for ref in ("J1", "H1", "TP1"):
        assert by_ref[ref]["tj_max_c"] is None
        assert by_ref[ref]["temp_type"] != "junction"
        assert by_ref[ref]["pad_heat_only"] is True

    # V5: unknown MPN never labeled manufacturer_verified or exact_mpn_verified
    assert by_ref["U4"]["status"]["identity_status"] == "footprint_only_unknown_mpn"
    assert by_ref["U4"]["status"]["thermal_model_status"] != "manufacturer_verified"

    # Five-dimensional status keys present on all entries
    required_dims = {
        "identity_status",
        "power_status",
        "thermal_model_status",
        "temp_limit_status",
        "verification_status",
    }
    for c in cat["components"]:
        assert required_dims.issubset(c["status"].keys())


def test_v1_v2_and_user_manual_preservation_in_trial():
    board = BoardGeometry(
        name="v1_v2_test",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("Diel", 1, "dielectric", 1.5e-3),
            StackupLayer("Bot", 2, "copper", 35e-6),
        ],
        nets={"GND": NetInfo("GND", is_ground=True), "5V": NetInfo("5V"), "3V3": NetInfo("3V3")},
        components=[
            Component(
                "U1",
                "ME6211C33M5G-N",
                "Top",
                10,
                10,
                attributes={"Manufacturer Part": "ME6211C33M5G-N"},
                footprint_name="SOT-23-5_L3.0-W1.7-P0.95-LS2.8-BR",
            ),
        ],
        pads=[
            Pad("U1", "1", "5V", "Top", 9.0, 9.5, 0.7, 1.0),
            Pad("U1", "2", "GND", "Top", 10.0, 9.5, 0.7, 1.0),
            Pad("U1", "3", "5V", "Top", 11.0, 9.5, 0.7, 1.0),
            Pad("U1", "4", "", "Top", 9.0, 10.5, 0.7, 1.0),
            Pad("U1", "5", "3V3", "Top", 11.0, 10.5, 0.7, 1.0),
        ],
    )
    # A reference theta_JA does not convert the default heated area into a 2R model.
    res = thermal_trial(
        board,
        {
            "dx_mm": 1.0,
            "mesh_check": False,
            "devices": [{"refdes": "U1", "dissipation_w": 0.1}],
        },
        lambda pitch: _make_grid(board, pitch),
    )
    (row,) = res["devices"]
    assert row["pad_heat_only"] is False
    assert row["heat_source_kind"] == "component_area"
    assert row["temperature_kind"] == "board_only"
    assert row["junction_temp_c"] is None
    assert row["margin_c"] is None
    assert row["status"]["thermal_model_status"] == "theta_ja_only_no_2r"
    assert row["status"]["power_status"] == "user_manual"
    assert "dissipation_w" in row["user_manual_fields"]

    # User manual 2R override is preserved and never overwritten
    res_manual = thermal_trial(
        board,
        {
            "dx_mm": 1.0,
            "mesh_check": False,
            "devices": [
                {
                    "refdes": "U1",
                    "dissipation_w": 0.1,
                    "theta_jb_c_per_w": 35.0,
                    "theta_jc_c_per_w": 80.0,
                    "thermal_model_source": "Lab measurement #42",
                }
            ],
        },
        lambda pitch: _make_grid(board, pitch),
    )
    (row_m,) = res_manual["devices"]
    assert row_m["pad_heat_only"] is False
    assert row_m["theta_jb"] == 35.0
    assert row_m["theta_jc"] == 80.0
    assert row_m["status"]["thermal_model_status"] == "user_manual"
    assert "theta_jb_c_per_w" in row_m["user_manual_fields"]
    assert "theta_jc_c_per_w" in row_m["user_manual_fields"]


def test_epad_3_4_pin_power_tab_and_2pin_sma_exclusion():
    # SOT-223 (4 pads: 3 leads + 1 large VOUT tab) MUST detect the tab
    sot223_pads = [
        Pad("U1", "1", "GND", "Top", 0.0, 0.0, 0.9, 1.5),
        Pad("U1", "2", "VOUT", "Top", 2.3, 0.0, 0.9, 1.5),
        Pad("U1", "3", "VIN", "Top", 4.6, 0.0, 0.9, 1.5),
        Pad("U1", "4", "VOUT", "Top", 2.3, 6.0, 3.2, 1.8),
    ]
    tab = _detect_epad_pad(sot223_pads)
    assert tab is not None
    assert tab.pin == "4"
    assert tab.net == "VOUT"

    # 2-pin SMA diode MUST NOT detect an EPAD
    sma_pads = [
        Pad("D1", "1", "SW", "Top", 0.0, 0.0, 1.8, 1.5),
        Pad("D1", "2", "VOUT", "Top", 4.0, 0.0, 1.8, 1.5),
    ]
    assert _detect_epad_pad(sma_pads) is None


def test_thermal_escape_supports_non_gnd_power_tab():
    vout_tab = Pad("U1", "4", "VOUT", "front", 0, 0, 3.5, 2.5)
    plane = sh.box(-5, -5, 5, 5)
    vias = [Via("VOUT", x, 0, 0.3, 0.6, "front", "rear") for x in (-0.6, 0.6)]
    atlas = SimpleNamespace(
        layers=["front", "rear"],
        spans={"VOUT": [(v, ["front", "rear"]) for v in vias]},
        z={"front": 0.0, "rear": 1.6},
        solid=lambda *_: plane,
        plane=lambda *_: plane,
    )
    ctx = SimpleNamespace(
        board=SimpleNamespace(stackup=[], pads=[vout_tab]),
        parts={"U1": SimpleNamespace(kind="power_converter")},
        copper=atlas,
        grounds_for=lambda ref: [],
        function=lambda p: "EP",
    )
    rows = evaluate_escape(ctx)
    assert len(rows) == 1
    assert rows[0]["net"] == "VOUT"
    assert rows[0]["is_ground_net"] is False
    assert rows[0]["connected_count"] == 2
    assert rows[0]["status"] == "pass"


def test_f3_regressions_v5_suffix_bjt_and_power_prior():
    # 1. Family-matched part without exact MPN/suffix must NOT claim suffix_verified_operating
    c_fam = Component("Q1", "DFN-5x6", "Top", 0, 0, value="BSC059N04", footprint_name="DFN-5x6")
    spec = match_component_spec(component=c_fam)
    resolved = resolve_component_thermal_spec(
        c_fam.footprint_name, spec_match=spec, component=c_fam
    )
    assert resolved is not None
    assert resolved.identity_status != "exact_mpn_verified"
    assert resolved.temp_limit_status != "suffix_verified_operating"

    # 2. SS8550W (with suffix W) classified as bjt, NOT mosfet
    board = BoardGeometry(
        name="f3_reg",
        stackup=[StackupLayer("Top", 0, "copper", 35e-6)],
        nets={"GND": NetInfo("GND", is_ground=True), "3V3": NetInfo("3V3")},
        components=[
            Component("Q1", "SOT-323", "Top", 2, 2, value="SS8550W", footprint_name="SOT-323"),
            Component("U1", "LQFP-48", "Top", 10, 10, value="STM32F405", footprint_name="LQFP-48"),
        ],
        pads=[
            Pad("U1", "1", "3V3", "Top", 9, 10, 0.5, 0.5),
            Pad("U1", "2", "GND", "Top", 11, 10, 0.5, 0.5),
        ],
    )
    cat = thermal_catalog(board)
    by_ref = {c["ref"]: c for c in cat["components"]}
    assert by_ref["Q1"]["role"] == "bjt"
    # 3. Non-exact MPN IC must NOT have datasheet_catalog/high power
    assert not (
        by_ref["U1"]["power_source"] == "datasheet_catalog"
        and by_ref["U1"]["power_confidence"] == "high"
    )


def test_frozen_physics_boundary_constants_unchanged():
    props = ThermalMaterialProps()
    assert props.k_cu_w_per_mk == pytest.approx(385.0)
    assert props.k_fr4_xy_w_per_mk == pytest.approx(0.8)
    assert props.k_fr4_z_w_per_mk == pytest.approx(0.3)
    assert props.emissivity == pytest.approx(0.85)
    assert pytest.approx(5.670374419e-8) == STEFAN_BOLTZMANN
    assert pytest.approx(1.589e-5) == _AIR_NU_300K
    assert pytest.approx(0.0263) == _AIR_K_300K
    assert pytest.approx(0.707) == _AIR_PR


def test_coupled_25d_peak_map_island_and_heat_balance_guards(monkeypatch) -> None:
    from dataclasses import replace

    from eprjphys.solvers import thermal_25d as t25d

    layers = [
        LayerCopperSpec(
            name="TopLayer",
            thickness_m=oz_to_m(1.0),
            polygons=[box(0.0, 0.0, 10.0, 2.0)],
            z_mm=0.0,
        )
    ]
    src = [TerminalSpec("SRC", "TopLayer", LineString([(0.0, 0.0), (0.0, 2.0)]), voltage_v=3.3)]
    snk = [TerminalSpec("SNK", "TopLayer", LineString([(10.0, 0.0), (10.0, 2.0)]), current_a=1.0)]

    # 1. Secondary island in peak_map_c shifting while primary temperature_c is flat
    # must prevent false single-step convergence (step 1 compares against initial temp_field).
    orig_solve_joule = t25d.CachedThermalModel.solve_with_joule
    island_temps = [40.0, 42.0, 42.0]
    step_idx = 0

    def _island_solve(self, *args, **kwargs):
        nonlocal step_idx
        res = orig_solve_joule(self, *args, **kwargs)
        flat_primary = np.full_like(res.temperature_c, 25.0)
        peak_map = flat_primary.copy()
        peak_map[0, 0, 0] = island_temps[min(step_idx, len(island_temps) - 1)]
        step_idx += 1
        return replace(
            res,
            temperature_c=flat_primary,
            peak_map_c=peak_map,
            peak_temp_c=float(peak_map.max()),
            boundary_converged=True,
            heat_balance_error_w=0.0,
        )

    monkeypatch.setattr(t25d.CachedThermalModel, "solve_with_joule", _island_solve)
    res_island = solve_coupled_electro_thermal_25d(
        layers=layers,
        sources=src,
        sinks=snk,
        dx_mm=1.0,
        dy_mm=1.0,
        ambient_temp_c=25.0,
        damping=1.0,
        tol_c=1e-2,
        max_iter=5,
    )
    assert res_island.converged is True
    assert res_island.iterations == 3
    assert res_island.trace[0].max_delta_t_c == pytest.approx(15.0)
    assert res_island.trace[1].max_delta_t_c == pytest.approx(2.0)
    assert res_island.trace[2].max_delta_t_c == pytest.approx(0.0)

    # 2. Heat balance error exceeding tolerance must block convergence.
    def _bad_hb_solve(self, *args, **kwargs):
        res = orig_solve_joule(self, *args, **kwargs)
        return replace(
            res,
            boundary_converged=True,
            heat_balance_error_w=max(1e-3, 0.1 * res.total_power_w),
        )

    monkeypatch.setattr(t25d.CachedThermalModel, "solve_with_joule", _bad_hb_solve)
    res_hb = solve_coupled_electro_thermal_25d(
        layers=layers,
        sources=src,
        sinks=snk,
        dx_mm=1.0,
        dy_mm=1.0,
        ambient_temp_c=25.0,
        tol_c=1e-2,
        max_iter=4,
    )
    assert res_hb.converged is False
    assert res_hb.iterations == 4


def test_scalar_coupled_electro_thermal_divergence_and_ir_sync(monkeypatch) -> None:
    from dataclasses import replace

    from eprjphys.solvers import electro_thermal as et
    from eprjphys.solvers.dc_ir import solve_dc_ir_grid

    copper = np.ones((4, 16), dtype=bool)
    src = np.zeros_like(copper)
    snk = np.zeros_like(copper)
    src[:, 0] = True
    snk[:, -1] = True

    # 1. Converged scalar coupled solve synchronizes final_ir_result with steady_temp_c.
    res = et.solve_coupled_electro_thermal(
        copper_mask=copper,
        dx_m=1e-3,
        dy_m=1e-3,
        thickness_m=oz_to_m(1.0),
        source_mask=src,
        sink_mask=snk,
        current_a=5.0,
        r_theta_c_per_w=40.0,
        device_power_w=0.5,
        ambient_temp_c=25.0,
        tol_c=1e-1,
    )
    assert res.converged is True
    assert res.thermal_runaway_risk is False
    direct_ir = solve_dc_ir_grid(
        copper_mask=copper,
        dx_m=1e-3,
        dy_m=1e-3,
        thickness_m=oz_to_m(1.0),
        source_mask=src,
        sink_mask=snk,
        current_a=5.0,
        temp_c=res.steady_temp_c,
    )
    assert res.final_ir_result.joule_power_w == pytest.approx(direct_ir.joule_power_w, rel=1e-12)
    assert res.joule_power_w == pytest.approx(direct_ir.joule_power_w, rel=1e-12)
    assert res.total_power_w == pytest.approx(direct_ir.joule_power_w + 0.5, rel=1e-12)
    assert res.final_ir_result.max_ir_drop_v == pytest.approx(direct_ir.max_ir_drop_v, rel=1e-12)

    # 2. Three-step diverging residuals and rising temperatures stop early at iteration 4
    # well below max_safe_temp_c.
    orig_dc = et.solve_dc_ir_grid
    powers = [0.2, 0.35, 0.65, 1.25, 2.5]
    idx = 0

    def _diverging_dc(*args, **kwargs):
        nonlocal idx
        base = orig_dc(*args, **kwargs)
        p = powers[min(idx, len(powers) - 1)]
        idx += 1
        return replace(base, joule_power_w=p)

    monkeypatch.setattr(et, "solve_dc_ir_grid", _diverging_dc)
    div_res = et.solve_coupled_electro_thermal(
        copper_mask=copper,
        dx_m=1e-3,
        dy_m=1e-3,
        thickness_m=oz_to_m(1.0),
        source_mask=src,
        sink_mask=snk,
        current_a=1.0,
        r_theta_c_per_w=50.0,
        ambient_temp_c=25.0,
        damping=0.7,
        max_iter=20,
        max_safe_temp_c=250.0,
    )
    assert div_res.converged is False
    assert div_res.thermal_runaway_risk is True
    assert div_res.iterations == 4
    assert div_res.steady_temp_c < 250.0
