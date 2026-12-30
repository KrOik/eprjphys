"""Tests for 2D complex MQS eddy-current solver on two-trace pair."""

from __future__ import annotations

from eprjphys.solvers.em_2d_mqs_eddy_copper_bundle import (
    MqsEddyPairSpec,
    solve_mqs_eddy_copper_pair,
)


def test_mqs_eddy_power_balance_and_skin_effect() -> None:
    res = solve_mqs_eddy_copper_pair(MqsEddyPairSpec())
    assert res["power_bal_err"] < 1e-12
    assert res["r_ac_over_r_dc"] > 1.0
    assert res["crowding_factor"] > 1.05
    assert res["confidence_level"] == "verified"
    assert res["provenance"]["conservation"]["passed"] is True
