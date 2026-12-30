"""Tests for hybrid solid-spot CMY + interstitial gas/TIM gap conductance."""

from __future__ import annotations

from eprjphys.solvers.step_contact_roughness_gas_gap_hybrid import (
    HybridGapContactSpec,
    solve_hybrid_gap_contact,
)


def test_hybrid_gap_contact_identity_and_monotonicity() -> None:
    res = solve_hybrid_gap_contact(HybridGapContactSpec())
    assert res["model_basis"] == "empirical"
    assert res["confidence_level"] == "screen_only"
    assert res["id_err"] < 1e-14
    assert res["mono_p"] is True
    assert res["mono_k"] is True
    assert res["r_grease_lo_k_w"] < res["r_air_lo_k_w"]
    assert res["provenance"]["conservation"]["passed"] is True
