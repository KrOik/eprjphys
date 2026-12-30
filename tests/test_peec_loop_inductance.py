"""Analytical Grover/Rosa/Wheeler verification tests for 3D PEEC loop inductance solver."""

from __future__ import annotations

import math

import pytest

from eprjphys.adapters import load_board
from eprjphys.demo import demo_board_path
from eprjphys.solvers.peec_loop_inductance import (
    MU0_H_M,
    Filament3D,
    board_hot_loop_inductance,
    compute_loop_inductance,
    compute_partial_inductance_matrix,
    make_planar_spiral_filaments,
    make_rectangular_loop_filaments,
    mutual_partial_inductance_h,
    self_partial_inductance_h,
)


def test_rosa_self_and_grover_parallel_and_orthogonal_mutual() -> None:
    l_m, w_m, t_m = 0.02, 0.001, 3.5e-5
    exp_self = (MU0_H_M * l_m / (2.0 * math.pi)) * (
        math.log(2.0 * l_m / (w_m + t_m)) + 0.5 + 0.2235 * (w_m + t_m) / l_m
    )
    assert math.isclose(self_partial_inductance_h(l_m, w_m, t_m), exp_self, rel_tol=1.0e-12)

    fa = Filament3D("a", (0.0, 0.0, 0.0), (20.0, 0.0, 0.0), 1.0, 0.035, 1.0)
    fb_ortho = Filament3D("b", (10.0, 2.0, 0.0), (10.0, 12.0, 0.0), 1.0, 0.035, 1.0)
    assert abs(mutual_partial_inductance_h(fa, fb_ortho)) < 1.0e-15

    d_mm = 5.0
    d_m = d_mm * 1.0e-3
    fb_par = Filament3D("p", (0.0, d_mm, 0.0), (20.0, d_mm, 0.0), 1.0, 0.035, -1.0)
    m_num = mutual_partial_inductance_h(fa, fb_par)
    m_grover = (MU0_H_M * l_m / (2.0 * math.pi)) * (
        math.log((l_m / d_m) + math.sqrt(1.0 + (l_m / d_m) ** 2))
        - math.sqrt(1.0 + (d_m / l_m) ** 2)
        + (d_m / l_m)
    )
    assert math.isclose(m_num, m_grover, rel_tol=0.002)


def test_stacked_return_cancellation_and_spd_matrix() -> None:
    close = make_rectangular_loop_filaments(20.0, 1.0, trace_w_mm=1.0, z_return_mm=0.2)
    far = make_rectangular_loop_filaments(20.0, 1.0, trace_w_mm=1.0, z_return_mm=2.0)

    r_close = compute_loop_inductance(close, di_dt_a_per_ns=2.0, c_oss_pf=100.0, v_bus_v=12.0)
    r_far = compute_loop_inductance(far, di_dt_a_per_ns=2.0, c_oss_pf=100.0, v_bus_v=12.0)
    assert r_close["is_spd"] is True and r_far["is_spd"] is True
    assert r_close["symmetry_rel_error"] < 1.0e-13
    assert r_close["l_loop_nh"] < r_far["l_loop_nh"]
    assert r_close["mutual_cancellation_pct"] > r_far["mutual_cancellation_pct"]
    assert r_close["overshoot_v"] > 0.0
    assert r_close["v_peak_v"] > 12.0
    assert r_close["f_ring_mhz"] > 0.0


def test_coplanar_rectangular_loop_and_planar_spiral_formulas() -> None:
    rect = make_rectangular_loop_filaments(20.0, 10.0, trace_w_mm=0.5, trace_t_mm=0.035)
    mat = compute_partial_inductance_matrix(rect)
    assert mat["is_spd"] is True
    res = compute_loop_inductance(rect)
    # Grover closed-form loop inductance for thin rectangular loop (a=20 mm, b=10 mm, r=0.25 mm)
    a, b = 0.02, 0.01
    r_eq = 0.2235 * (0.0005 + 3.5e-5)
    d = math.hypot(a, b)
    l_grover = (MU0_H_M / math.pi) * (
        a * math.log(2.0 * a * b / (r_eq * (a + d)))
        + b * math.log(2.0 * a * b / (r_eq * (b + d)))
        + 2.0 * d
        - 2.0 * (a + b)
        + 0.25 * (a + b)
    )
    assert math.isclose(res["l_loop_h"], l_grover, rel_tol=0.08)

    sp2 = make_planar_spiral_filaments(2, outer_mm=10.0, trace_w_mm=0.3, spacing_mm=0.2)
    sp4 = make_planar_spiral_filaments(4, outer_mm=10.0, trace_w_mm=0.3, spacing_mm=0.2)
    l2 = compute_loop_inductance(sp2)["l_loop_nh"]
    l4 = compute_loop_inductance(sp4)["l_loop_nh"]
    assert l4 > l2 > 0.0


def test_board_hot_loop_inductance_real_demo_board() -> None:
    board = load_board(demo_board_path())
    res = board_hot_loop_inductance(
        board,
        power_net="+5V",
        return_net="GND",
        max_segments=24,
        di_dt_a_per_ns=1.0,
        c_oss_pf=100.0,
        v_bus_v=5.0,
    )
    assert res["board_name"] == board.name
    assert res["confidence_level"] == "screen_only"
    assert res["is_spd"] is True
    assert res["l_loop_nh"] > 0.0
    assert res["overshoot_v"] > 0.0
    assert res["f_ring_mhz"] > 0.0


def test_peec_validation_guards() -> None:
    with pytest.raises(ValueError):
        Filament3D("zero", (1.0, 2.0, 0.0), (1.0, 2.0, 0.0), 0.5)
    with pytest.raises(ValueError):
        compute_partial_inductance_matrix([])
