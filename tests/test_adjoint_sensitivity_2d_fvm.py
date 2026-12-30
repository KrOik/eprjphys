"""Unit tests for 2D FVM discrete adjoint thermal sensitivity engine."""

from __future__ import annotations

import pytest

from eprjphys.solvers.adjoint_sensitivity_2d_fvm import (
    AdjointThermal2DSpec,
    solve_adjoint_thermal_2d,
)


def test_adjoint_matches_finite_differences_and_improves_hotspot() -> None:
    res = solve_adjoint_thermal_2d(AdjointThermal2DSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["max_fd_rel_err"] < 1e-6
    assert res["heat_err_rel"] < 1e-12
    assert res["drop_adjoint_k"] > res["drop_low_sens_k"] * 2.0
    assert res["t_adjoint_opt_c"] < res["t_base_c"]
    assert res["provenance"]["conservation"]["passed"] is True


def test_adjoint_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        solve_adjoint_thermal_2d(AdjointThermal2DSpec(k_boost_w_mk=4.0, k_base_w_mk=8.0))
    with pytest.raises(ValueError):
        solve_adjoint_thermal_2d(AdjointThermal2DSpec(budget_cells=0))
