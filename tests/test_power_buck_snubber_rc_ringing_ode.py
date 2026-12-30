"""Tests for switch-node L_loop-C_oss ringing ODE with RC snubber."""

from __future__ import annotations

from eprjphys.solvers.power_buck_snubber_rc_ringing_ode import (
    SwitchSnubberSpec,
    solve_switch_snubber_ringing,
)


def test_switch_snubber_energy_and_overshoot_reduction() -> None:
    res = solve_switch_snubber_ringing(SwitchSnubberSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["max_energy_err_rel"] < 1e-11
    assert res["v_pk_snub_v"] < res["v_pk_raw_v"]
    assert res["provenance"]["conservation"]["passed"] is True
