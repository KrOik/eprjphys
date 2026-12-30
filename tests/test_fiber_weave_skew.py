"""Tests for PCB fiber-weave skew & glass-style mode-conversion solver."""

from __future__ import annotations

import math

from eprjphys.solvers.fiber_weave_skew import evaluate_fiber_weave_skew


def test_spread_glass_and_angle_rotation_reduce_skew_and_scd21() -> None:
    coarse = evaluate_fiber_weave_skew(
        glass_style="1080", length_mm=150.0, routing_angle_deg=0.0, data_rate_gbps=10.0
    )
    spread = evaluate_fiber_weave_skew(
        glass_style="1067", length_mm=150.0, routing_angle_deg=0.0, data_rate_gbps=10.0
    )
    rotated = evaluate_fiber_weave_skew(
        glass_style="1080", length_mm=150.0, routing_angle_deg=10.0, data_rate_gbps=10.0
    )
    assert spread["effective_skew_ps"] < coarse["effective_skew_ps"]
    assert spread["max_s_cd21_db"] < coarse["max_s_cd21_db"]
    assert rotated["effective_skew_ps"] < coarse["effective_skew_ps"]
    assert rotated["max_s_cd21_db"] < coarse["max_s_cd21_db"]
    assert coarse["confidence_level"] == "screen_only"


def test_length_linearity_at_zero_degree_angle() -> None:
    r1 = evaluate_fiber_weave_skew(glass_style="106", length_mm=100.0, routing_angle_deg=0.0)
    r2 = evaluate_fiber_weave_skew(glass_style="106", length_mm=200.0, routing_angle_deg=0.0)
    assert math.isclose(r2["effective_skew_ps"], 2.0 * r1["effective_skew_ps"], rel_tol=1e-12)
