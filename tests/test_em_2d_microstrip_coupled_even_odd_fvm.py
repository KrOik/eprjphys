"""Tests for 2D FVM coupled pair even/odd symmetry-wall electrostatic solver."""

from __future__ import annotations

from eprjphys.solvers.em_2d_microstrip_coupled_even_odd_fvm import (
    EvenOddPairFvmSpec,
    solve_coupled_even_odd_fvm,
)


def test_coupled_even_odd_fvm_gauss_and_ordering() -> None:
    res = solve_coupled_even_odd_fvm(EvenOddPairFvmSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["max_gauss_err"] < 1e-11
    assert 0.0 < res["z_odd_ohm"] < res["z_even_ohm"]
    assert res["provenance"]["conservation"]["passed"] is True
