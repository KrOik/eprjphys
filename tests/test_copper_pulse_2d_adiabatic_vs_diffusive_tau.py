"""Tests for transient Cu/FR-4 pulse heating adiabatic vs diffusive limit."""

from __future__ import annotations

from eprjphys.solvers.copper_pulse_2d_adiabatic_vs_diffusive_tau import (
    PulseAdiabaticDiffSpec,
    solve_pulse_adiabatic_vs_diffusive,
)


def test_pulse_adiabatic_vs_diffusive_conservation() -> None:
    res = solve_pulse_adiabatic_vs_diffusive(PulseAdiabaticDiffSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["max_energy_err_rel"] < 1e-12
    assert res["short_adiab_rel"] < 0.05
    assert res["long_dt_k"] < res["long_adiab_k"]
    assert res["provenance"]["conservation"]["passed"] is True
