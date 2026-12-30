"""Tests for N-phase interleaved buck VRM ripple cancellation & thermal balance."""

from __future__ import annotations

from eprjphys.solvers.power_multiphase_vrm_thermal_balance import (
    MultiphaseVrmSpec,
    solve_multiphase_vrm_balance,
)


def test_multiphase_vrm_kcl_zero_ripple_and_ballasting() -> None:
    res = solve_multiphase_vrm_balance(MultiphaseVrmSpec())
    assert res["kcl_err_rel"] < 1e-14
    assert res["zero_ripple_err"] < 1e-13
    assert res["imbalance_hot_pct"] <= res["imbalance_cold_pct"]
    assert res["confidence_level"] == "verified"
    assert res["provenance"]["conservation"]["passed"] is True
