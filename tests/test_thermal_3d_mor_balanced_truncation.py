"""Tests for Lyapunov balanced truncation MOR on Cauer thermal RC ladder."""

from __future__ import annotations

from eprjphys.solvers.thermal_3d_mor_balanced_truncation import (
    BalancedMorSpec,
    solve_thermal_balanced_truncation,
)


def test_balanced_truncation_hsv_bound_and_symmetry() -> None:
    res = solve_thermal_balanced_truncation(BalancedMorSpec())
    assert res["sym_err"] < 1e-12
    assert res["bound_ok"] is True
    assert res["max_hinf_err"] <= res["hsv_bound"] * (1.0 + 1e-10)
    assert res["provenance"]["conservation"]["passed"] is True
