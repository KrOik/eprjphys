"""Tests for synchronous buck electro-thermal switching loss & thermal runaway solver."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.switching_loss import (
    MosfetSpec,
    SyncBuckSpec,
    evaluate_sync_buck_losses,
    sweep_switching_frequency,
)


def test_exact_fixed_point_energy_and_thermal_balance() -> None:
    stage = SyncBuckSpec(
        v_in_v=12.0,
        v_out_v=3.3,
        i_out_a=4.0,
        f_sw_hz=500.0e3,
        inductance_h=4.7e-6,
        dcr_25c_ohm=0.020,
        ambient_c=25.0,
        l_r_th_ja_k_w=35.0,
    )
    fet = MosfetSpec(
        name="Q1",
        rds_on_25c_ohm=0.015,
        qg_c=12.0e-9,
        c_oss_f=250.0e-12,
        t_rise_s=8.0e-9,
        t_fall_s=8.0e-9,
        r_th_ja_k_w=45.0,
    )
    res = evaluate_sync_buck_losses(stage, fet)
    assert res["converged"] is True
    assert res["thermal_runaway"] is False
    assert res["passed"] is True
    # Exact efficiency identity: eff = P_out / (P_out + P_loss)
    expected_eff = res["p_out_w"] / (res["p_out_w"] + res["p_total_loss_w"]) * 100.0
    assert math.isclose(res["efficiency_pct"], expected_eff, abs_tol=1e-12)
    # Exact thermal fixed-point self-consistency: T_j == T_amb + P_total * R_thJA
    assert math.isclose(
        res["hs_fet"]["tj_c"],
        stage.ambient_c + res["hs_fet"]["p_total_w"] * fet.r_th_ja_k_w,
        abs_tol=1e-3,
    )
    assert math.isclose(
        res["ls_fet"]["tj_c"],
        stage.ambient_c + res["ls_fet"]["p_total_w"] * fet.r_th_ja_k_w,
        abs_tol=1e-3,
    )
    assert 80.0 < res["efficiency_pct"] < 99.0


def test_thermal_runaway_detected_cleanly() -> None:
    # Excessive current and R_thJA causes positive-feedback runaway denominator <= 0.
    stage = SyncBuckSpec(
        v_in_v=12.0, v_out_v=6.0, i_out_a=25.0, f_sw_hz=300.0e3, inductance_h=4.7e-6
    )
    fet = MosfetSpec(
        name="Q_hot", rds_on_25c_ohm=0.05, r_th_ja_k_w=80.0, temp_coeff_per_k=0.006
    )
    res = evaluate_sync_buck_losses(stage, fet)
    assert res["thermal_runaway"] is True
    assert res["passed"] is False


def test_frequency_sweep_finds_peak_efficiency() -> None:
    stage = SyncBuckSpec(
        v_in_v=12.0, v_out_v=5.0, i_out_a=3.0, f_sw_hz=500.0e3, inductance_h=2.2e-6
    )
    fet = MosfetSpec(
        name="Q_sw",
        rds_on_25c_ohm=0.012,
        qg_c=15.0e-9,
        c_oss_f=300.0e-12,
        t_rise_s=12.0e-9,
        t_fall_s=12.0e-9,
        r_th_ja_k_w=35.0,
    )
    sw = sweep_switching_frequency(
        stage, fet, f_sw_candidates_hz=(100.0e3, 250.0e3, 500.0e3, 1.0e6, 2.0e6)
    )
    assert sw["optimal"] is not None
    assert len(sw["sweep"]) == 5
    # Higher switching frequency increases switching losses, so 2 MHz shouldn't beat lower midband.
    eff_2m = sw["sweep"][-1]["efficiency_pct"]
    assert sw["optimal"]["efficiency_pct"] >= eff_2m


def test_validation_guards() -> None:
    with pytest.raises(ValueError, match="v_out_v < v_in_v"):
        SyncBuckSpec(v_in_v=5.0, v_out_v=5.0, i_out_a=1.0, f_sw_hz=500e3, inductance_h=4.7e-6)
    with pytest.raises(ValueError, match="rds_on_25c_ohm"):
        MosfetSpec(name="Q_bad", rds_on_25c_ohm=-0.01)
