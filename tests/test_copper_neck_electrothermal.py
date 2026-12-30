"""Independent analytical benchmarks for 2D electro-thermal copper-neck FVM solver."""

from __future__ import annotations

import math

import numpy as np

from eprjphys.adapters import load_board
from eprjphys.demo import demo_board_path
from eprjphys.solvers.copper_neck_electrothermal import (
    board_copper_neck_study,
    evaluate_copper_neck_repair,
    make_l_bend_geometry,
    solve_copper_neck_pulse,
    solve_copper_neck_steady,
)
from eprjphys.solvers.copper_pulse import adiabatic_rise
from eprjphys.solvers.multiphysics_core import copper_resistivity


def test_kohlrausch_theorem_exact_match():
    """Uniform bar with clamped terminals and h=0 obeys exact Kohlrausch dT = V^2/(8*rho*k)."""
    nx, ny = 40, 6
    mask = np.ones((ny, nx), dtype=bool)
    src = np.zeros_like(mask)
    snk = np.zeros_like(mask)
    src[:, 0] = True
    snk[:, -1] = True
    rho = 1.724e-8
    k_th = 385.0
    v_app = 0.020
    res = solve_copper_neck_steady(
        mask,
        src,
        snk,
        dx_mm=0.25,
        dy_mm=0.25,
        thickness_mm=0.035,
        voltage_v=v_app,
        ambient_c=25.0,
        h_top_w_m2k=0.0,
        h_bot_w_m2k=0.0,
        clamp_terminals_to_ambient=True,
        constant_rho_ohm_m=rho,
        constant_k_w_mk=k_th,
    )
    expected_dt = (v_app * v_app) / (8.0 * rho * k_th)
    assert res["converged"] is True
    assert res["kcl_rel_error"] < 1e-10
    assert res["electrical_energy_rel"] < 1e-10
    assert res["thermal_balance_rel"] < 1e-8
    assert math.isclose(res["peak_delta_t_k"], expected_dt, rel_tol=0.005)


def test_1d_convection_bar_analytical():
    """Uniform convection-cooled copper bar matches exact self-consistent 1D formula."""
    nx, ny = 24, 8
    dx_mm = dy_mm = 0.5
    t_mm = 0.035
    w_m = ny * dy_mm * 1e-3
    t_m = t_mm * 1e-3
    h_top = h_bot = 15.0
    i_a = 8.0
    mask = np.ones((ny, nx), dtype=bool)
    src = np.zeros_like(mask)
    snk = np.zeros_like(mask)
    src[:, 0] = True
    snk[:, -1] = True
    res = solve_copper_neck_steady(
        mask,
        src,
        snk,
        dx_mm=dx_mm,
        dy_mm=dy_mm,
        thickness_mm=t_mm,
        current_a=i_a,
        ambient_c=25.0,
        h_top_w_m2k=h_top,
        h_bot_w_m2k=h_bot,
    )
    rho_hot = copper_resistivity(res["peak_temp_c"])
    # Active resistive span is (nx - 1)*dx between terminal centers; cooling spans nx*dx.
    expected_dt = (
        ((nx - 1) / nx) * (i_a * i_a * rho_hot / (w_m * t_m)) / ((h_top + h_bot) * w_m)
    )
    assert res["converged"] is True
    assert math.isclose(res["peak_delta_t_k"], expected_dt, rel_tol=0.005)


def test_l_bend_miter_reduces_crowding_and_hotspot():
    m_sharp, s_sharp, k_sharp, dx, dy = make_l_bend_geometry(
        arm_mm=4.0, width_mm=1.2, miter_fraction=0.0, dx_mm=0.1
    )
    m_mit, s_mit, k_mit, _, _ = make_l_bend_geometry(
        arm_mm=4.0, width_mm=1.2, miter_fraction=0.5, dx_mm=0.1
    )
    r_sharp = solve_copper_neck_steady(
        m_sharp, s_sharp, k_sharp, dx_mm=dx, dy_mm=dy, thickness_mm=0.035, current_a=2.0
    )
    r_mit = solve_copper_neck_steady(
        m_mit, s_mit, k_mit, dx_mm=dx, dy_mm=dy, thickness_mm=0.035, current_a=2.0
    )
    assert r_sharp["converged"] and r_mit["converged"]
    # Outer 45-degree miter removes dead outer-corner copper so crowding_ratio drops;
    # inner re-entrant corner still governs local peak |J|.
    assert r_sharp["crowding_ratio"] > r_mit["crowding_ratio"]
    assert r_sharp["peak_j_a_per_mm2"] > r_sharp["mean_j_a_per_mm2"] * 1.5
    assert r_sharp["kcl_rel_error"] < 1e-10
    assert r_sharp["thermal_balance_rel"] < 1e-6

    # Stepped copper neck heats strongly above uniform trace baseline.
    from eprjphys.solvers.copper_neck_electrothermal import make_neck_geometry

    m_nk, s_nk, k_nk, dx_n, dy_n = make_neck_geometry(
        length_mm=8.0, wide_mm=3.0, neck_length_mm=2.0, neck_width_mm=0.8, dx_mm=0.1
    )
    r_nk = solve_copper_neck_steady(
        m_nk, s_nk, k_nk, dx_mm=dx_n, dy_mm=dy_n, thickness_mm=0.035, current_a=2.0
    )
    assert r_nk["converged"] is True
    assert r_nk["crowding_ratio"] > 2.0
    assert r_nk["peak_temp_c"] > r_sharp["ambient_c"] + 5.0
    assert r_nk["thermal_balance_rel"] < 1e-6


def test_copper_neck_adiabatic_pulse_matches_analytical():
    nx, ny = 20, 6
    dx_mm = dy_mm = 0.25
    t_mm = 0.035
    mask = np.ones((ny, nx), dtype=bool)
    src = np.zeros_like(mask)
    snk = np.zeros_like(mask)
    src[:, 0] = True
    snk[:, -1] = True
    area_mm2 = ny * dy_mm * t_mm
    i_a = 10.0
    dur_s = 0.002
    j_a_mm2 = i_a / area_mm2
    res = solve_copper_neck_pulse(
        mask,
        src,
        snk,
        dx_mm=dx_mm,
        dy_mm=dy_mm,
        thickness_mm=t_mm,
        current_a=i_a,
        duration_s=dur_s,
        n_steps=40,
        ambient_c=25.0,
        h_top_w_m2k=0.0,
        h_bot_w_m2k=0.0,
        time_scheme="crank_nicolson",
    )
    expected_dt = adiabatic_rise(j_a_mm2, dur_s, 25.0)
    assert res["energy_rel"] < 1e-4
    assert math.isclose(res["peak_delta_t_k"], expected_dt, rel_tol=0.01)


def test_evaluate_copper_neck_repair_monotonic_and_recommends_width():
    res = evaluate_copper_neck_repair(
        0.3,
        1.5,
        neck_length_mm=2.0,
        total_length_mm=8.0,
        thickness_mm=0.035,
        current_a=2.0,
        max_temp_c=120.0,
        ambient_c=25.0,
        pulse_duration_s=0.002,
        pulse_current_a=6.0,
    )
    assert len(res["sweep"]) >= 5
    temps = [s["peak_temp_c"] for s in res["sweep"] if not s.get("over_iec_limit")]
    res_vals = [s["resistance_ohm"] for s in res["sweep"] if not s.get("over_iec_limit")]
    assert len(temps) >= 2
    assert temps[-1] < temps[0]
    assert res_vals[-1] < res_vals[0]
    assert res["recommended_neck_width_mm"] is not None
    assert 0.3 <= res["recommended_neck_width_mm"] <= 1.5
    assert res["compliant_after"] is True
    assert res["pulse_before"] is not None and res["pulse_after"] is not None
    if res["recommended_neck_width_mm"] > 0.3:
        assert res["pulse_after"]["peak_temp_c"] < res["pulse_before"]["peak_temp_c"]


def test_evaluate_copper_neck_repair_survives_iec_overflow():
    res = evaluate_copper_neck_repair(
        0.2,
        2.0,
        neck_length_mm=2.0,
        total_length_mm=8.0,
        thickness_mm=0.035,
        current_a=3.5,
        max_temp_c=150.0,
        ambient_c=25.0,
    )
    assert res["baseline_over_iec_limit"] is True
    assert res["compliant_before"] is False
    assert res["recommended_neck_width_mm"] is not None
    assert res["recommended_neck_width_mm"] > 0.2
    assert res["compliant_after"] is True


def test_board_copper_neck_study_real_demo_board():
    board = load_board(demo_board_path())
    res_auto = board_copper_neck_study(board, current_a=1.5, max_temp_c=125.0)
    assert res_auto["board_name"] == board.name
    assert res_auto["net"]
    assert res_auto["layer"]
    assert res_auto["segment_count"] >= 1
    assert res_auto["squeeze_ratio"] >= 1.0
    assert res_auto["thickness_assumed"] is False
    assert len(res_auto["sweep"]) >= 2

    res_5v = board_copper_neck_study(board, net="+5V", current_a=1.2, max_temp_c=125.0)
    assert res_5v["net"] == "+5V"
    assert res_5v["detected_max_width_mm"] >= res_5v["detected_min_width_mm"]
