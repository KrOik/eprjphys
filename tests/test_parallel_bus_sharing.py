"""Tests for coupled electro-thermal parallel busbar current-sharing solver."""

from __future__ import annotations

import math

from eprjphys.solvers.parallel_bus_sharing import (
    ParallelPathSpec,
    solve_parallel_bus_sharing,
)


def test_equal_paths_share_equally_and_conserve_exact() -> None:
    paths = [
        ParallelPathSpec("P1", length_mm=30.0, width_mm=1.0, thickness_mm=0.035, r_th_k_w=40.0),
        ParallelPathSpec("P2", length_mm=30.0, width_mm=1.0, thickness_mm=0.035, r_th_k_w=40.0),
    ]
    res = solve_parallel_bus_sharing(paths, total_current_a=4.0, ambient_c=25.0)
    assert res["converged"] is True
    assert res["confidence_level"] == "verified"
    assert res["kcl_rel_err"] < 1e-12
    assert res["voltage_eq_rel_err"] < 1e-12
    assert res["power_rel_err"] < 1e-12
    assert math.isclose(res["branches"][0]["i_hot_a"], 2.0, rel_tol=1e-12)
    assert math.isclose(res["branches"][1]["i_hot_a"], 2.0, rel_tol=1e-12)
    assert res["n_minus_1_contingency"] is not None
    assert res["n_minus_1_contingency"]["peak_temp_c"] > res["peak_temp_c"]


def test_hot_path_sheds_current_due_to_positive_tcr() -> None:
    paths = [
        ParallelPathSpec("HOT", length_mm=30.0, width_mm=1.0, thickness_mm=0.035, r_th_k_w=120.0),
        ParallelPathSpec("COOL", length_mm=30.0, width_mm=1.0, thickness_mm=0.035, r_th_k_w=20.0),
    ]
    res = solve_parallel_bus_sharing(paths, total_current_a=4.0, ambient_c=25.0)
    hot_b, cool_b = res["branches"][0], res["branches"][1]
    assert hot_b["temp_c"] > cool_b["temp_c"]
    assert hot_b["i_hot_a"] < hot_b["i_cold_a"]
    assert cool_b["i_hot_a"] > cool_b["i_cold_a"]
    assert res["kcl_rel_err"] < 1e-12
    assert res["power_rel_err"] < 1e-12
