"""Tests for exact Onderdonk copper fusing equation vs RK4 adiabatic ODE."""

from __future__ import annotations

from eprjphys.solvers.copper_pulse_fusing_onderdonk_exact import (
    OnderdonkExactSpec,
    solve_onderdonk_exact_vs_rk4,
)


def test_onderdonk_exact_matches_rk4_and_conserves() -> None:
    res = solve_onderdonk_exact_vs_rk4(OnderdonkExactSpec())
    assert res["t_err_rel"] < 1e-8
    assert res["energy_err_rel"] < 1e-13
    assert res["provenance"]["conservation"]["passed"] is True
