"""Tests for exact copper adiabatic I^2 t integral verifier."""

from __future__ import annotations

from eprjphys.solvers.copper_pulse_adiabatic_i2t_limit import (
    CopperAdiabaticI2tSpec,
    solve_copper_adiabatic_i2t,
)


def test_copper_adiabatic_i2t_quadrature_exact() -> None:
    res = solve_copper_adiabatic_i2t(CopperAdiabaticI2tSpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["rel_err"] < 1e-14
    assert res["monotone"] is True
    assert res["i2t_melt_a2s"] > res["i2t_mid_a2s"] > 0.0
    assert res["provenance"]["conservation"]["passed"] is True
