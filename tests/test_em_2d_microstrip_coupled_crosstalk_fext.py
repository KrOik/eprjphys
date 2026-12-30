"""Tests for weak-coupling transmission-line NEXT/FEXT coefficients."""

from __future__ import annotations

from eprjphys.solvers.em_2d_microstrip_coupled_crosstalk_fext import (
    WeakCrosstalkSpec,
    solve_weak_crosstalk_coeffs,
)


def test_weak_crosstalk_stripline_cancellation_and_zero_limit() -> None:
    res = solve_weak_crosstalk_coeffs(WeakCrosstalkSpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["homog_fext_err"] < 1e-15
    assert res["zero_coup_err"] < 1e-15
    assert res["k_b_next"] > 0.0
    assert res["provenance"]["conservation"]["passed"] is True
