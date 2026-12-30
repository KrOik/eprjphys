"""Tests for SAC305 solder Garofalo hyperbolic-sine creep rate model."""

from __future__ import annotations

from eprjphys.solvers.mechanics_pcb_solder_creep_garofalo_rate import (
    Sac305CreepSpec,
    solve_sac305_garofalo_creep,
)


def test_sac305_garofalo_creep_limits_and_monotonicity() -> None:
    res = solve_sac305_garofalo_creep(Sac305CreepSpec())
    assert res["model_basis"] == "empirical"
    assert res["confidence_level"] == "screen_only"
    assert res["rate_zero_s_inv"] == 0.0
    assert res["stress_accel"] > 1.0
    assert res["temp_accel"] > 1.0
    assert res["provenance"]["conservation"]["passed"] is True
