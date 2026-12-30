"""Tests for multi-layer TIM + spreader thermal contact stack."""

from __future__ import annotations

from eprjphys.solvers.step_contact_two_layer_tim_stack import (
    TwoLayerTimStackSpec,
    solve_two_layer_tim_stack,
)


def test_two_layer_tim_stack_flux_and_void_monotonicity() -> None:
    res = solve_two_layer_tim_stack(TwoLayerTimStackSpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["max_err_rel"] < 1e-13
    assert res["monotone"] is True
    assert res["t_j_void_c"] > res["t_j_clean_c"]
    assert res["provenance"]["conservation"]["passed"] is True
