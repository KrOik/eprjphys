"""Tests for 2.5D thermal mutual-coupling matrix & placement relocation advisor."""

from __future__ import annotations

import math

import numpy as np

from eprjphys.adapters import load_board
from eprjphys.demo import demo_board_path
from eprjphys.solvers.thermal_placement_advisor import (
    ThermalDevicePlacement,
    board_extract_thermal_coupling_matrix,
    compute_thermal_coupling_matrix_2d,
    optimize_thermal_placement,
)


def test_coupling_matrix_symmetry_and_decomposition() -> None:
    devs = [
        ThermalDevicePlacement("U1", 10.0, 10.0, power_w=1.5, radius_mm=2.0),
        ThermalDevicePlacement("U2", 14.0, 10.0, power_w=1.0, radius_mm=2.0),
        ThermalDevicePlacement("U3", 25.0, 20.0, power_w=0.8, radius_mm=2.0),
    ]
    res = compute_thermal_coupling_matrix_2d(devs, ambient_c=25.0)
    r_mat = np.asarray(res["r_matrix_k_w"])
    assert np.allclose(r_mat, r_mat.T, atol=1e-12)
    assert res["matrix_symmetry_err"] < 1e-12

    p = np.array([1.5, 1.0, 0.8])
    dt_ref = r_mat @ p
    for i, d in enumerate(res["devices"]):
        assert math.isclose(d["temp_c"] - 25.0, float(dt_ref[i]), rel_tol=1e-12)
        assert math.isclose(
            d["self_delta_t_k"] + d["mutual_delta_t_k"], float(dt_ref[i]), rel_tol=1e-12
        )


def test_optimize_thermal_placement_reduces_peak_temp_and_keeps_bounds() -> None:
    bounds = (0.0, 0.0, 40.0, 40.0)
    clustered = [
        ThermalDevicePlacement("Q1", 18.0, 18.0, power_w=2.0, radius_mm=2.0),
        ThermalDevicePlacement("Q2", 21.0, 18.0, power_w=2.0, radius_mm=2.0),
        ThermalDevicePlacement("Q3", 19.5, 21.0, power_w=1.5, radius_mm=2.0),
    ]
    opt = optimize_thermal_placement(
        clustered, board_bounds_mm=bounds, min_clearance_mm=2.0, max_iters=60
    )
    assert opt["after_peak_c"] < opt["before_peak_c"]
    assert opt["temp_reduction_k"] > 0.0
    for m in opt["moves"]:
        assert bounds[0] + 2.0 - 1e-9 <= m["x_after_mm"] <= bounds[2] - 2.0 + 1e-9
        assert bounds[1] + 2.0 - 1e-9 <= m["y_after_mm"] <= bounds[3] - 2.0 + 1e-9
    # Pairwise clearance check
    for i in range(len(opt["moves"])):
        for j in range(i + 1, len(opt["moves"])):
            mi, mj = opt["moves"][i], opt["moves"][j]
            d = math.hypot(mi["x_after_mm"] - mj["x_after_mm"], mi["y_after_mm"] - mj["y_after_mm"])
            assert d >= 6.0 - 1e-6


def test_board_extract_thermal_coupling_matrix_superposition() -> None:
    board = load_board(demo_board_path())
    res = board_extract_thermal_coupling_matrix(
        board, {"U1": 0.4, "LDO1": 0.3}, dx_mm=1.5, ambient_c=25.0
    )
    assert res["max_superposition_err_k"] < 0.05
    assert res["confidence_level"] == "verified"
    r_mat = np.asarray(res["r_matrix_k_w"])
    assert r_mat[0, 0] > 0.0 and r_mat[1, 1] > 0.0
    assert r_mat[0, 1] >= 0.0 and r_mat[1, 0] >= 0.0
