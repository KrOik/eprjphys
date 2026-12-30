"""Tests for 2-RC Thevenin battery ECM coupled to lumped thermal ODE."""

from __future__ import annotations

from eprjphys.solvers.power_battery_ccm_ecm_thevenin import (
    BatteryEcmThermalSpec,
    solve_battery_ecm_thermal,
)


def test_battery_ecm_soc_and_thermal_conservation() -> None:
    res = solve_battery_ecm_thermal(BatteryEcmThermalSpec())
    assert res["soc_err"] < 1e-14
    assert res["thermal_err_rel"] < 1e-12
    assert res["t_end_c"] > 25.0
    assert res["confidence_level"] == "screen_only"
    assert res["provenance"]["conservation"]["passed"] is True
