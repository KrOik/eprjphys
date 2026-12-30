"""Tests for pulsed copper thermal shock & thermoelastic plane-stress solver."""

from __future__ import annotations

from eprjphys.solvers.copper_pulse_thermal_shock_stress import (
    CopperPulseShockSpec,
    solve_copper_pulse_thermal_shock,
)


def test_copper_pulse_thermal_shock_identities() -> None:
    res = solve_copper_pulse_thermal_shock(CopperPulseShockSpec())
    assert res["energy_err_rel"] < 1e-13
    assert res["ana_err_rel"] < 1e-5
    assert res["vm_identity_err"] < 1e-14
    assert res["sigma_biax_mpa"] < 0.0
    assert res["confidence_level"] == "screen_only"
    assert res["provenance"]["conservation"]["passed"] is True
