"""Tests for 3-level 2D P1 triangular FEM Poisson convergence & GCI."""

from __future__ import annotations

from eprjphys.solvers.fem_2d_p1_poisson_h_convergence_gci import (
    FemP1PoissonGciSpec,
    solve_fem_p1_poisson_gci,
)


def test_fem_p1_poisson_gci_second_order() -> None:
    res = solve_fem_p1_poisson_gci(FemP1PoissonGciSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["monotone"] is True
    assert 1.85 <= res["orders"][1] <= 2.15
    assert res["gci_pct"] < 2.0
    assert res["provenance"]["conservation"]["passed"] is True
