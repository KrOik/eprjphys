"""Tests for DC-DC closed-loop Type II/III compensator & Bode stability solver."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.dcdc_loop_bode import DcdcLoopSpec, analyze_dcdc_loop_bode


def test_voltage_mode_dc_gain_and_type3_kfactor_synthesis() -> None:
    spec = DcdcLoopSpec(
        v_in_v=12.0,
        v_out_v=3.3,
        i_load_a=3.0,
        f_sw_khz=500.0,
        l_uh=4.7,
        dcr_mohm=20.0,
        c_out_uf=100.0,
        esr_mohm=10.0,
        control_mode="voltage_mode",
        compensator_type="type3",
        target_crossover_khz=50.0,
        target_phase_margin_deg=55.0,
    )
    res = analyze_dcdc_loop_bode(spec)
    r_load = 3.3 / 3.0
    dc_ref = 12.0 * r_load / (r_load + 0.020)
    assert math.isclose(res["plant_dc_gain"], dc_ref, rel_tol=1e-4)
    assert abs(res["f_crossover_khz"] - 50.0) / 50.0 < 0.05
    assert res["phase_margin_deg"] >= 45.0
    assert res["gain_margin_db"] is None or res["gain_margin_db"] >= 10.0
    assert res["z_out_cl_max_mohm"] < res["z_out_ol_max_mohm"]
    assert res["stable"] is True
    assert res["confidence_level"] == "verified"


def test_current_mode_subharmonic_detection_and_stabilization() -> None:
    unstable = analyze_dcdc_loop_bode(
        DcdcLoopSpec(
            v_in_v=12.0,
            v_out_v=8.0,  # D = 0.667 > 0.5
            control_mode="current_mode",
            compensator_type="type2",
            slope_comp_factor=1.0,
            target_crossover_khz=40.0,
        )
    )
    assert unstable["subharmonic_instability"] is True
    assert unstable["stable"] is False

    stable = analyze_dcdc_loop_bode(
        DcdcLoopSpec(
            v_in_v=12.0,
            v_out_v=8.0,
            control_mode="current_mode",
            compensator_type="type2",
            slope_comp_factor=2.5,
            target_crossover_khz=40.0,
        )
    )
    assert stable["subharmonic_instability"] is False
    assert stable["phase_margin_deg"] >= 45.0

    with pytest.raises(ValueError):
        analyze_dcdc_loop_bode(DcdcLoopSpec(v_in_v=5.0, v_out_v=6.0))
