"""Tests for self-consistent Buck MOSFET R_ds_on(T_j) fixed point & runaway."""

from __future__ import annotations

from eprjphys.solvers.power_buck_thermal_runaway_check import (
    BuckRunawaySpec,
    solve_buck_thermal_runaway,
)


def test_buck_thermal_runaway_exact_equilibrium() -> None:
    res = solve_buck_thermal_runaway(BuckRunawaySpec())
    assert res["runaway_predicted"] is False
    assert res["eq_err_rel"] < 1e-11
    assert res["provenance"]["conservation"]["passed"] is True
