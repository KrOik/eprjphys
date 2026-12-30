"""Unit tests for cycle-by-cycle switching Buck state-space ODE solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.spicelike_buck_avg_switch_ode import (
    BuckSwitchOdeSpec,
    solve_buck_switch_ode,
)


def test_buck_ode_power_conservation_and_ccm() -> None:
    res = solve_buck_switch_ode(BuckSwitchOdeSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["mode"] == "CCM"
    assert 85.0 < res["efficiency_pct"] < 100.0
    assert res["power_err_rel"] < 5e-3
    assert res["v_out_avg_v"] == pytest.approx(res["v_ideal_v"], rel=0.08)
    assert res["provenance"]["conservation"]["passed"] is True


def test_buck_ode_light_load_enters_dcm() -> None:
    res = solve_buck_switch_ode(BuckSwitchOdeSpec(r_load_ohm=40.0, n_cycles=400))
    assert res["mode"] == "DCM"
    assert res["power_err_rel"] < 5e-3


def test_buck_ode_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        solve_buck_switch_ode(BuckSwitchOdeSpec(duty=1.5))
    with pytest.raises(ValueError):
        solve_buck_switch_ode(BuckSwitchOdeSpec(inductance_uh=0.0))
