"""Tests for Timoshenko bimetallic strip PCB thermal bow."""

from __future__ import annotations

from eprjphys.solvers.mechanics_pcb_thermal_bow_bimetallic import (
    TimoshenkoBowSpec,
    solve_timoshenko_pcb_bow,
)


def test_timoshenko_pcb_bow_zero_mismatch_and_linearity() -> None:
    res = solve_timoshenko_pcb_bow(TimoshenkoBowSpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["zero_mismatch_mm"] < 1e-15
    assert res["linear_scale_err"] < 1e-14
    assert res["bow_mm"] > 0.0
    assert res["provenance"]["conservation"]["passed"] is True
