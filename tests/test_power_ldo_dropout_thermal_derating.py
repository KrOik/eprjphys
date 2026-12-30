"""Tests for LDO linear regulator dropout & thermal SOA derating."""

from __future__ import annotations

from eprjphys.solvers.power_ldo_dropout_thermal_derating import (
    LdoDeratingSpec,
    solve_ldo_thermal_derating,
)


def test_ldo_thermal_derating_power_and_thermal_closure() -> None:
    res = solve_ldo_thermal_derating(LdoDeratingSpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["power_err_rel"] < 1e-14
    assert res["thermal_err_rel"] < 1e-14
    assert res["in_regulation"] is True
    assert res["thermal_ok"] is True
    assert res["i_max_thermal_a"] > 0.65
    assert res["provenance"]["conservation"]["passed"] is True
