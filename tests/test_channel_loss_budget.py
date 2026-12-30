"""Tests for high-speed channel insertion-loss budget & laminate tier selector."""

from __future__ import annotations

import math

from eprjphys.solvers.channel_loss_budget import evaluate_channel_loss_budget


def test_loss_budget_exact_decomposition_and_smooth_limit() -> None:
    res = evaluate_channel_loss_budget(
        length_mm=150.0, f_nyq_ghz=5.0, laminate_tier="standard_fr4", roughness_model="smooth"
    )
    assert res["roughness_penalty_db"] == 0.0
    comp_sum = (
        res["conductor_smooth_db"]
        + res["roughness_penalty_db"]
        + res["dielectric_db"]
        + res["via_and_connector_db"]
        + res["mismatch_return_db"]
    )
    assert math.isclose(comp_sum, res["total_loss_db"], rel_tol=1e-12, abs_tol=1e-12)


def test_laminate_tier_ordering_and_mismatch_penalty() -> None:
    matched = evaluate_channel_loss_budget(
        length_mm=200.0, f_nyq_ghz=8.0, z0_ohm=50.0, z_actual_ohm=50.0, roughness_model="huray"
    )
    mismatched = evaluate_channel_loss_budget(
        length_mm=200.0, f_nyq_ghz=8.0, z0_ohm=50.0, z_actual_ohm=65.0, roughness_model="huray"
    )
    assert matched["mismatch_return_db"] == 0.0
    assert mismatched["mismatch_return_db"] > 0.0
    totals = [row["total_loss_db"] for row in matched["tier_comparisons"]]
    assert totals[0] > totals[1] > totals[2] > totals[3]
    assert matched["roughness_penalty_db"] > 0.0
    assert matched["confidence_level"] == "screen_only"
