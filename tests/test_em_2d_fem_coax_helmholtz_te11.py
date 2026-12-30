"""Tests for coaxial waveguide TE_11 cutoff eigenvalue solver."""

from __future__ import annotations

from eprjphys.solvers.em_2d_fem_coax_helmholtz_te11 import (
    CoaxTe11Spec,
    solve_coax_te11_cutoff,
)


def test_coax_te11_matches_bessel_root() -> None:
    res = solve_coax_te11_cutoff(CoaxTe11Spec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["rel_err"] < 0.005
    assert res["orth_err"] < 1e-13
    assert res["fc_te11_ghz"] > 0.0
    assert res["provenance"]["conservation"]["passed"] is True
