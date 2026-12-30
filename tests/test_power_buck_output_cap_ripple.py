"""Tests for Buck output capacitor C + ESR + ESL ripple budget."""

from __future__ import annotations

from eprjphys.solvers.power_buck_output_cap_ripple import (
    BuckOutputRippleSpec,
    solve_buck_output_ripple,
)


def test_buck_output_ripple_charge_and_superposition() -> None:
    res = solve_buck_output_ripple(BuckOutputRippleSpec())
    assert res["q_err_rel"] < 1e-14
    assert res["sup_err_rel"] < 1e-15
    assert res["dv_total_mv"] > 0.0
    assert res["provenance"]["conservation"]["passed"] is True
