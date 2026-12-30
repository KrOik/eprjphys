"""Analytical verification tests for rectangular PDN cavity EM resonance solver."""

from __future__ import annotations

import math

import numpy as np
import pytest

from eprjphys.adapters import load_board
from eprjphys.demo import demo_board_path
from eprjphys.solvers.pdn_cavity import (
    C0_M_S,
    EPS0_F_M,
    CavityPort,
    CavitySpec,
    board_pdn_cavity_screening,
    couple_cavity_with_decaps,
    optimize_cavity_decap_placement,
    solve_cavity_impedance,
    solve_cavity_modes,
)


def test_static_capacitance_and_exact_resonance_frequencies() -> None:
    spec = CavitySpec(length_a_mm=100.0, width_b_mm=60.0, thickness_d_mm=0.2, er=4.0)
    modes = solve_cavity_modes(spec)
    c_expected = EPS0_F_M * 4.0 * 0.1 * 0.06 / 0.0002
    assert math.isclose(modes["static_capacitance_f"], c_expected, rel_tol=1.0e-12)

    f10_expected = C0_M_S / (2.0 * 0.1 * math.sqrt(4.0))
    assert math.isclose(modes["modes"][0]["f_res_hz"], f10_expected, rel_tol=1.0e-12)
    assert (modes["modes"][0]["m"], modes["modes"][0]["n"]) == (1, 0)

    # Low-frequency admittance Im(1 / Z_00) / (2*pi*f) matches exact parallel-plate C0
    # independent of dielectric and skin-depth loss factor L.
    p = CavityPort("P1", x_mm=10.0, y_mm=10.0, wx_mm=1.0, wy_mm=1.0)
    f_low = np.array([1.0e7, 2.0e7])
    res = solve_cavity_impedance(f_low, spec, [p])
    assert res["passivity_ok"] is True
    assert res["reciprocity_rel_error"] < 1.0e-13
    c_est = (1.0 / res["z_matrix"][0, 0, 0]).imag / (2.0 * math.pi * f_low[0])
    assert math.isclose(c_est, c_expected, rel_tol=0.005)


def test_modal_node_null_and_reciprocity_and_passivity() -> None:
    spec = CavitySpec(length_a_mm=100.0, width_b_mm=40.0, thickness_d_mm=0.2, er=4.0)
    f10 = C0_M_S / (2.0 * 0.1 * math.sqrt(4.0))
    p_corner = CavityPort("corner", x_mm=2.0, y_mm=2.0, wx_mm=1.0, wy_mm=1.0)
    p_node = CavityPort("node_x_mid", x_mm=50.0, y_mm=2.0, wx_mm=1.0, wy_mm=1.0)
    f_hz = np.linspace(0.8 * f10, 1.2 * f10, 81)
    res = solve_cavity_impedance(f_hz, spec, [p_corner, p_node])
    assert res["passivity_ok"] is True
    assert res["reciprocity_rel_error"] < 1.0e-13
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"

    z_mat = res["z_matrix"]
    i_peak = int(np.argmax(np.abs(z_mat[:, 0, 0])))
    assert abs(f_hz[i_peak] - f10) / f10 < 0.02
    # Port at x = a/2 lies on the TM_100 null line -> far smaller |Z| at f_10.
    assert abs(z_mat[i_peak, 1, 1]) < 0.1 * abs(z_mat[i_peak, 0, 0])


def test_decap_at_antinode_beats_modal_node() -> None:
    spec = CavitySpec(length_a_mm=100.0, width_b_mm=40.0, thickness_d_mm=0.2, er=4.0)
    f10 = C0_M_S / (2.0 * 0.1 * math.sqrt(4.0))
    f_hz = np.linspace(0.85 * f10, 1.15 * f10, 61)
    p_target = CavityPort("ic", x_mm=5.0, y_mm=5.0)
    p_anti = CavityPort("antinode", x_mm=95.0, y_mm=5.0)
    p_node = CavityPort("node", x_mm=50.0, y_mm=5.0)

    cav = solve_cavity_impedance(f_hz, spec, [p_target, p_anti, p_node])
    d_anti = couple_cavity_with_decaps(
        f_hz,
        cav["z_matrix"],
        [{"port_index": 1, "c_f": 10.0e-9, "esr_ohm": 0.2, "esl_h": 0.4e-9}],
    )
    d_node = couple_cavity_with_decaps(
        f_hz,
        cav["z_matrix"],
        [{"port_index": 2, "c_f": 10.0e-9, "esr_ohm": 0.2, "esl_h": 0.4e-9}],
    )
    assert d_anti["passivity_ok"] and d_node["passivity_ok"]
    assert d_anti["suppression_db"] > d_node["suppression_db"] + 3.0

    opt = optimize_cavity_decap_placement(
        f_hz,
        spec,
        p_target,
        [p_node, p_anti],
        c_f=10.0e-9,
        esr_ohm=0.2,
        esl_h=0.4e-9,
        max_decaps=1,
    )
    assert opt["selected_ports"][0]["port_name"] == "antinode"
    assert opt["total_suppression_db"] > 3.0


def test_board_pdn_cavity_screening_real_demo_board() -> None:
    board = load_board(demo_board_path())
    res = board_pdn_cavity_screening(board, n_points=64)
    assert res["board_name"] == board.name
    assert res["passivity_ok"] is True
    assert res["reciprocity_rel_error"] < 1.0e-13
    assert len(res["modes"]) >= 1
    assert res["first_resonance_hz"] > 1.0e8
    assert len(res["z00_mag_ohm"]) == 64


def test_cavity_validation_guards() -> None:
    with pytest.raises(ValueError):
        CavitySpec(length_a_mm=0.0, width_b_mm=50.0, thickness_d_mm=0.2)
    spec = CavitySpec(length_a_mm=50.0, width_b_mm=50.0, thickness_d_mm=0.2)
    with pytest.raises(ValueError):
        solve_cavity_impedance([1.0e8], spec, [CavityPort("out", x_mm=60.0, y_mm=10.0)])
