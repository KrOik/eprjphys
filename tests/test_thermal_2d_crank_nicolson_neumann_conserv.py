"""Tests for 2D Crank-Nicolson adiabatic Neumann energy conservation."""

from __future__ import annotations

from eprjphys.solvers.thermal_2d_crank_nicolson_neumann_conserv import (
    NeumannCn2DSpec,
    solve_neumann_cn_2d,
)


def test_neumann_cn_2d_energy_exact_and_variance_decay() -> None:
    res = solve_neumann_cn_2d(NeumannCn2DSpec())
    assert res["max_energy_err_rel"] < 1e-13
    assert res["monotone_variance"] is True
    assert res["provenance"]["conservation"]["passed"] is True
