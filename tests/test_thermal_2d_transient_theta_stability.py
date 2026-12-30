"""Tests for 2D thermal eigenmode theta-method stability comparison."""

from __future__ import annotations

from eprjphys.solvers.thermal_2d_transient_theta_stability import (
    ThetaStabilitySpec,
    solve_theta_stability_2d,
)


def test_theta_stability_2d_fe_cn_be() -> None:
    res = solve_theta_stability_2d(ThetaStabilitySpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["fe_unstable"] is True
    assert res["cn_oscillates_stable"] is True
    assert res["be_monotone"] is True
    assert res["cn_wins"] is True
    assert res["provenance"]["conservation"]["passed"] is True
