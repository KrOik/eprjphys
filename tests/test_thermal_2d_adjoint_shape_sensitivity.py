"""Tests for exact discrete adjoint sensitivity solver on 2D thermal FVM."""

from __future__ import annotations

from eprjphys.solvers.thermal_2d_adjoint_shape_sensitivity import (
    AdjointThermal2DSpec,
    solve_thermal_2d_adjoint_sens,
)


def test_thermal_2d_adjoint_matches_finite_diff() -> None:
    res = solve_thermal_2d_adjoint_sens(AdjointThermal2DSpec())
    assert res["max_fd_err_rel"] < 1e-6
    assert res["all_nonpositive"] is True
    assert res["confidence_level"] == "verified"
    assert res["provenance"]["conservation"]["passed"] is True
