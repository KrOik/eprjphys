"""Tests for differential-pair intra-pair skew phase budget."""

from __future__ import annotations

from eprjphys.solvers.em_2d_diff_pair_skew_phase_budget import (
    DiffSkewPhaseSpec,
    solve_diff_skew_phase_budget,
)


def test_diff_skew_phase_unitary_and_analytical() -> None:
    res = solve_diff_skew_phase_budget(DiffSkewPhaseSpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["power_sum_err"] < 1e-14
    assert res["ana_err"] < 1e-14
    assert res["zero_skew_scd21"] < 1e-14
    assert res["s_cd21_mag"] > 0.1
    assert res["provenance"]["conservation"]["passed"] is True
