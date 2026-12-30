"""Tests for harmonic_balance_diode periodic rectifier solver (Wave 163)."""

import pytest

from eprjphys.solvers.harmonic_balance_diode import (
    RectifierPeriodicSpec,
    solve_harmonic_balance_rectifier,
)


def test_bridge_and_halfwave_power_conservation() -> None:
    br = solve_harmonic_balance_rectifier(RectifierPeriodicSpec(topology="bridge"))
    hw = solve_harmonic_balance_rectifier(RectifierPeriodicSpec(topology="half_wave"))
    assert br["confidence_level"] == "verified"
    assert br["power_err_rel"] < 1e-10
    assert hw["power_err_rel"] < 1e-10
    assert br["v_ripple_pp_v"] < hw["v_ripple_pp_v"]
    assert 0.3 < br["power_factor"] < 0.95


def test_invalid_rectifier_spec_rejected() -> None:
    with pytest.raises(ValueError):
        solve_harmonic_balance_rectifier(RectifierPeriodicSpec(topology="full_bad"))  # type: ignore[arg-type]
