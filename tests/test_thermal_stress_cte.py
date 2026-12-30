"""Tests for CLPT stackup warpage, PTH via Z-CTE fatigue, and solder-joint fatigue screening."""

from __future__ import annotations

import math

import pytest

from eprjphys.adapters import load_board
from eprjphys.demo import demo_board_path
from eprjphys.solvers.thermal_stress_cte import (
    LaminateLayer,
    board_thermal_mechanical_screening,
    estimate_solder_joint_fatigue,
    estimate_via_barrel_cte_fatigue,
    solve_stackup_warpage_clpt,
)


def test_symmetric_stackup_zero_curvature() -> None:
    layers = [
        LaminateLayer("L4_Cu", 0.035, 117.0, 0.34, 17.0, kind="copper"),
        LaminateLayer("Prepreg_B", 0.15, 22.0, 0.14, 15.0, kind="dielectric"),
        LaminateLayer("L3_Cu", 0.035, 117.0, 0.34, 17.0, kind="copper"),
        LaminateLayer("Core", 1.0, 22.0, 0.14, 15.0, kind="dielectric"),
        LaminateLayer("L2_Cu", 0.035, 117.0, 0.34, 17.0, kind="copper"),
        LaminateLayer("Prepreg_T", 0.15, 22.0, 0.14, 15.0, kind="dielectric"),
        LaminateLayer("L1_Cu", 0.035, 117.0, 0.34, 17.0, kind="copper"),
    ]
    res = solve_stackup_warpage_clpt(layers, delta_t_k=100.0, span_x_mm=120.0, span_y_mm=80.0)
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert abs(res["curvatures_per_m"]["kx"]) < 1.0e-14
    assert abs(res["curvatures_per_m"]["ky"]) < 1.0e-14
    assert abs(res["curvatures_per_m"]["kxy"]) < 1.0e-14
    assert res["equilibrium_rel_residual"] < 1.0e-12
    assert res["force_balance_rel_error"] < 1.0e-12
    assert res["moment_balance_rel_error"] < 1.0e-12
    assert res["within_ipc_limit"] is True


def test_timoshenko_bimetallic_strip_exact_curvature() -> None:
    """Biaxial isotropic CLPT matches closed-form Timoshenko strip curvature to < 1e-12."""
    t1_mm = 0.25
    t2_mm = 0.75
    e1_gpa = 120.0
    e2_gpa = 30.0
    nu = 0.25
    alpha1_ppm = 17.0
    alpha2_ppm = 11.0
    dt_k = 80.0

    layers = [
        LaminateLayer("Bottom", t1_mm, e1_gpa, nu, alpha1_ppm, kind="metal"),
        LaminateLayer("Top", t2_mm, e2_gpa, nu, alpha2_ppm, kind="dielectric"),
    ]
    res = solve_stackup_warpage_clpt(layers, delta_t_k=dt_k, span_x_mm=100.0, span_y_mm=100.0)

    t1 = t1_mm * 1.0e-3
    t2 = t2_mm * 1.0e-3
    h = t1 + t2
    m = t1 / t2
    # Biaxial effective modulus E' = E / (1 - nu) cancels identically with nu1 == nu2.
    n = (e1_gpa / (1.0 - nu)) / (e2_gpa / (1.0 - nu))
    d_alpha = (alpha2_ppm - alpha1_ppm) * 1.0e-6
    denom = h * (3.0 * (1.0 + m) ** 2 + (1.0 + m * n) * (m * m + 1.0 / (m * n)))
    kappa_timoshenko = 6.0 * d_alpha * dt_k * (1.0 + m) ** 2 / denom

    kx = res["curvatures_per_m"]["kx"]
    ky = res["curvatures_per_m"]["ky"]
    # Bottom expands more than top -> bows downward at center? Sign check: |kappa| exact match.
    assert math.isclose(abs(kx), abs(kappa_timoshenko), rel_tol=1.0e-12, abs_tol=1.0e-12)
    assert math.isclose(kx, ky, rel_tol=1.0e-12, abs_tol=1.0e-12)
    assert res["equilibrium_rel_residual"] < 1.0e-12
    assert res["force_balance_rel_error"] < 1.0e-12
    assert res["moment_balance_rel_error"] < 1.0e-12


def test_asymmetric_copper_coverage_bow_scales_with_span_and_dt() -> None:
    layers = [
        LaminateLayer("BottomCu", 0.070, 117.0, 0.34, 17.0, coverage=0.9, kind="copper"),
        LaminateLayer("Core", 1.0, 22.0, 0.14, 15.0, kind="dielectric"),
        LaminateLayer("TopCu", 0.035, 117.0, 0.34, 17.0, coverage=0.25, kind="copper"),
    ]
    r1 = solve_stackup_warpage_clpt(layers, delta_t_k=50.0, span_x_mm=100.0, span_y_mm=100.0)
    r2 = solve_stackup_warpage_clpt(layers, delta_t_k=100.0, span_x_mm=100.0, span_y_mm=100.0)
    r3 = solve_stackup_warpage_clpt(layers, delta_t_k=50.0, span_x_mm=200.0, span_y_mm=100.0)
    assert r1["max_bow_mm"] > 0.0
    assert math.isclose(r2["max_bow_mm"], 2.0 * r1["max_bow_mm"], rel_tol=1.0e-11)
    assert math.isclose(r3["bow_x_mm"], 4.0 * r1["bow_x_mm"], rel_tol=1.0e-11)


def test_via_barrel_cte_tg_jump_and_solder_dnp_monotonicity() -> None:
    below_tg = estimate_via_barrel_cte_fatigue(
        board_thickness_mm=1.6,
        drill_mm=0.25,
        plating_mm=0.025,
        t_low_c=25.0,
        t_high_c=125.0,
        delta_t_k=100.0,
        tg_c=140.0,
    )
    above_tg = estimate_via_barrel_cte_fatigue(
        board_thickness_mm=1.6,
        drill_mm=0.25,
        plating_mm=0.025,
        t_low_c=25.0,
        t_high_c=225.0,
        delta_t_k=200.0,
        tg_c=140.0,
    )
    assert below_tg["model_basis"] == "empirical"
    assert below_tg["confidence_level"] == "screen_only"
    assert below_tg["straddles_tg"] is False
    assert above_tg["straddles_tg"] is True
    assert above_tg["effective_cte_z_ppm_per_k"] > below_tg["effective_cte_z_ppm_per_k"]
    assert above_tg["peak_effective_strain"] > 2.0 * below_tg["peak_effective_strain"]
    assert above_tg["n50_cycles"] < below_tg["n50_cycles"]

    s_small = estimate_solder_joint_fatigue(dnp_mm=2.0, standoff_mm=0.35, delta_t_k=80.0)
    s_large = estimate_solder_joint_fatigue(dnp_mm=8.0, standoff_mm=0.35, delta_t_k=80.0)
    assert s_small["model_basis"] == "empirical"
    assert s_small["confidence_level"] == "screen_only"
    assert math.isclose(
        s_large["shear_strain_range"], 4.0 * s_small["shear_strain_range"], rel_tol=1.0e-12
    )
    assert s_large["n50_cycles"] < s_small["n50_cycles"]

    s_zero = estimate_solder_joint_fatigue(dnp_mm=0.0, standoff_mm=0.35, delta_t_k=80.0)
    assert s_zero["n50_cycles"] is None
    assert s_zero["within_target_cycles"] is True


def test_board_thermal_mechanical_screening_real_demo_board() -> None:
    board = load_board(demo_board_path())
    res = board_thermal_mechanical_screening(board, delta_t_k=75.0)
    assert res["confidence_level"] == "screen_only"
    assert res["warpage"]["model_basis"] == "analytical"
    assert res["warpage"]["equilibrium_rel_residual"] < 1.0e-9
    assert res["warpage"]["total_thickness_mm"] > 1.0
    assert res["worst_via_fatigue"] is not None
    assert res["worst_solder_fatigue"] is not None
    assert len(res["component_solder_ranking"]) >= 1
    assert "note" in res["assumptions"]


def test_invalid_inputs_raise() -> None:
    with pytest.raises(ValueError):
        LaminateLayer("Bad", -0.1, 22.0, 0.2, 15.0)
    with pytest.raises(ValueError):
        estimate_via_barrel_cte_fatigue(
            board_thickness_mm=1.6, drill_mm=0.2, plating_mm=0.1, delta_t_k=50.0
        )
    with pytest.raises(ValueError):
        estimate_solder_joint_fatigue(dnp_mm=5.0, standoff_mm=0.0, delta_t_k=50.0)
