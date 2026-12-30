"""Tests for serpentine / trombone delay speed-up & crosstalk solver."""

from __future__ import annotations

from eprjphys.solvers.serpentine_skew_tuning import analyze_serpentine_delay


def test_serpentine_passivity_reciprocity_even_and_odd() -> None:
    for n_legs in (3, 4):
        res = analyze_serpentine_delay(
            n_legs=n_legs, leg_length_mm=10.0, width_mm=0.15, spacing_mm=0.20, height_mm=0.12
        )
        assert res["passive"] is True
        assert res["reciprocal"] is True
        assert res["max_singular_value"] <= 1.0 + 1e-9
        assert res["max_reciprocity_error"] <= 1e-9
        assert res["confidence_level"] == "screen_only"


def test_serpentine_tight_spacing_speeds_up_delay_and_wide_converges() -> None:
    tight = analyze_serpentine_delay(
        n_legs=4, leg_length_mm=12.0, width_mm=0.15, spacing_mm=0.15, height_mm=0.15
    )
    wide = analyze_serpentine_delay(
        n_legs=4, leg_length_mm=12.0, width_mm=0.15, spacing_mm=3.00, height_mm=0.15
    )
    assert tight["delay_speedup_ps"] > wide["delay_speedup_ps"]
    assert abs(wide["delay_efficiency_pct"] - 100.0) < 3.0
    assert tight["effective_group_delay_ps"] < tight["geometric_delay_ps"]
