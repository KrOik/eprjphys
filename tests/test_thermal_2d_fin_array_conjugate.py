"""Tests for 1D FVM heatsink fin equation efficiency verification."""

from __future__ import annotations

from eprjphys.solvers.thermal_2d_fin_array_conjugate import (
    HeatsinkFinSpec,
    solve_heatsink_fin_fvm,
)


def test_heatsink_fin_fvm_matches_analytical_tanh() -> None:
    res = solve_heatsink_fin_fvm(HeatsinkFinSpec())
    assert res["bal_err_rel"] < 1e-12
    assert res["eta_err_rel"] < 0.002
    assert res["q_fin_w"] > 0.0
    assert res["provenance"]["conservation"]["passed"] is True
