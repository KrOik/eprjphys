"""Analytical verification tests for far-field radiated EMI dipole/loop screening."""

from __future__ import annotations

import math

import numpy as np
import pytest

from eprjphys.adapters import load_board
from eprjphys.demo import demo_board_path
from eprjphys.solvers.emi_radiated import (
    board_emi_radiated_screening,
    cispr32_limit_dbuv_m,
    compute_cm_dipole_field_dbuv_m,
    compute_dm_loop_field_dbuv_m,
    screen_diff_pair_radiated_emi,
)


def test_exact_dm_loop_and_cm_dipole_formulas_and_ground_reflection() -> None:
    f = np.array([100.0e6])
    i_a = 1.0e-3
    area_mm2 = 100.0
    len_mm = 100.0

    e_dm_free = compute_dm_loop_field_dbuv_m(
        f, i_a, area_mm2, distance_m=3.0, ground_reflection=False
    )[0]
    e_dm_gnd = compute_dm_loop_field_dbuv_m(
        f, i_a, area_mm2, distance_m=3.0, ground_reflection=True
    )[0]
    exp_dm = 20.0 * math.log10((1.316e-14 * i_a * (100.0e6**2) * 1.0e-4 / 3.0) * 1.0e6)
    assert math.isclose(e_dm_free, exp_dm, rel_tol=1.0e-10, abs_tol=1.0e-10)
    assert math.isclose(e_dm_gnd - e_dm_free, 20.0 * math.log10(2.0), abs_tol=1.0e-10)

    e_cm_free = compute_cm_dipole_field_dbuv_m(
        f, i_a, len_mm, distance_m=3.0, ground_reflection=False
    )[0]
    e_cm_gnd = compute_cm_dipole_field_dbuv_m(
        f, i_a, len_mm, distance_m=3.0, ground_reflection=True
    )[0]
    exp_cm = 20.0 * math.log10((1.257e-6 * i_a * 100.0e6 * 0.1 / 3.0) * 1.0e6)
    assert math.isclose(e_cm_free, exp_cm, rel_tol=1.0e-10, abs_tol=1.0e-10)
    assert math.isclose(e_cm_gnd - e_cm_free, 20.0 * math.log10(2.0), abs_tol=1.0e-10)


def test_regulatory_limits_piecewise_values() -> None:
    f = np.array([50.0e6, 500.0e6, 2.0e9])
    assert np.allclose(cispr32_limit_dbuv_m(f, standard="cispr32_class_b_3m"), [40.0, 47.0, 54.0])
    assert np.allclose(cispr32_limit_dbuv_m(f, standard="cispr32_class_a_3m"), [50.0, 57.0, 60.0])
    assert np.allclose(cispr32_limit_dbuv_m(f, standard="cispr32_class_b_10m"), [30.0, 37.0, 44.0])
    assert np.allclose(
        cispr32_limit_dbuv_m(f, standard="fcc_part15_class_b_3m"), [40.0, 46.0, 54.0]
    )


def test_skew_increases_cm_radiation_and_lowers_margin() -> None:
    f_hz = np.geomspace(30.0e6, 1.0e9, 40)
    r0 = screen_diff_pair_radiated_emi(f_hz, skew_ps=0.0)
    r5 = screen_diff_pair_radiated_emi(f_hz, skew_ps=5.0)
    r20 = screen_diff_pair_radiated_emi(f_hz, skew_ps=20.0)
    assert r0["model_basis"] == "analytical"
    assert r0["confidence_level"] == "screen_only"
    assert r0["worst_e_cm_dbuv_m"] < r5["worst_e_cm_dbuv_m"] < r20["worst_e_cm_dbuv_m"]
    assert r20["worst_margin_db"] < r5["worst_margin_db"]
    assert r5["max_compliant_skew_ps"] is not None and r5["max_compliant_skew_ps"] > 0.0


def test_board_emi_radiated_screening_real_demo_board() -> None:
    board = load_board(demo_board_path())
    res = board_emi_radiated_screening(
        board, pos_net="USB_D+_PA12", neg_net="USB_D-_PA11", n_points=32
    )
    assert res["board_name"] == board.name
    assert res["confidence_level"] == "screen_only"
    assert math.isfinite(res["worst_margin_db"])
    assert len(res["e_total_dbuv_m"]) == 32


def test_emi_validation_guards() -> None:
    with pytest.raises(ValueError):
        cispr32_limit_dbuv_m([100.0e6], standard="invalid")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        compute_dm_loop_field_dbuv_m([100.0e6], 1.0e-3, -5.0)
