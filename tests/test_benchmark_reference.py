"""Unit tests for closed-form 2R thermal analytical solver and benchmark reference suite."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from eprjphys.solvers.analytical import (
    TwoResistorThermalResult,
    copper_resistivity,
    ipc2152_approx_current_a,
    trace_dc_resistance_ohm,
    trace_ir_drop_and_power,
    two_resistor_junction_analytical,
    via_barrel_resistance_ohm,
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

# ---------------------------------------------------------------------------
# 1. Closed-form 2R thermal analytical solver
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# 2. Tolerance bands, case evaluation, and suite reporting
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# 3. Built-in zero-file self-calibration runners
# ---------------------------------------------------------------------------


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


