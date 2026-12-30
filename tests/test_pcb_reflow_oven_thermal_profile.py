"""Tests for nonlinear convective + radiative SMT reflow oven profile."""

from __future__ import annotations

from eprjphys.solvers.pcb_reflow_oven_thermal_profile import (
    ReflowProfileSpec,
    solve_reflow_oven_profile,
)


def test_reflow_profile_energy_balance_and_lag() -> None:
    res = solve_reflow_oven_profile(ReflowProfileSpec())
    assert res["max_energy_err_rel"] < 1e-10
    assert res["r0402_peak_c"] > res["bga_peak_c"]
    assert res["max_delta_t_lag_k"] > 0.0
    assert res["r0402_tal_s"] > 0.0
    assert res["confidence_level"] == "screen_only"
    assert res["provenance"]["conservation"]["passed"] is True
