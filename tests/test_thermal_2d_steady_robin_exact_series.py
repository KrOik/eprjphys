"""Tests for 2D FVM steady heat spreading with bottom Robin convection."""

from __future__ import annotations

from eprjphys.solvers.thermal_2d_steady_robin_exact_series import (
    Spreading2DRobinSpec,
    solve_spreading_2d_robin,
)


def test_spreading_2d_robin_exact_1d_limit_and_balance() -> None:
    res = solve_spreading_2d_robin(Spreading2DRobinSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["err_1d_k"] < 1e-11
    assert res["bal_err_rel"] < 1e-12
    assert res["t_localized_c"] > res["t_uniform_c"]
    assert res["provenance"]["conservation"]["passed"] is True


def test_spreading_2d_robin_scales_with_power() -> None:
    r1 = solve_spreading_2d_robin(Spreading2DRobinSpec(power_per_m_w_m=20.0, t_amb_c=25.0))
    r2 = solve_spreading_2d_robin(Spreading2DRobinSpec(power_per_m_w_m=40.0, t_amb_c=25.0))
    dt1 = r1["t_localized_c"] - 25.0
    dt2 = r2["t_localized_c"] - 25.0
    assert abs(dt2 - 2.0 * dt1) < 1e-10
