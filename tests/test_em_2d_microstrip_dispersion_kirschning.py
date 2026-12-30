"""Tests for Kirschning-Jansen microstrip dispersion."""

from __future__ import annotations

from eprjphys.solvers.em_2d_microstrip_dispersion_kirschning import (
    KirschningDispersionSpec,
    solve_kirschning_dispersion,
)


def test_kirschning_dispersion_dc_limit_and_monotonic() -> None:
    res = solve_kirschning_dispersion(KirschningDispersionSpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["dc_err"] < 1e-15
    assert res["monotone"] is True
    assert res["bounded"] is True
    assert res["eps_eff_fmax"] > res["eps_eff_dc"]
    assert res["provenance"]["conservation"]["passed"] is True
