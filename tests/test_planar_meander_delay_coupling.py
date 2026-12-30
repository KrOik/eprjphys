"""Unit tests for coupled-line hairpin ABCD meander delay solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.planar_meander_delay_coupling import (
    MeanderDelaySpec,
    analyze_meander_self_coupling,
)


def test_meander_abcd_reciprocity_and_bounds() -> None:
    res = analyze_meander_self_coupling(MeanderDelaySpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "screen_only"
    assert res["abcd_det_err"] < 1e-12
    assert 0.0 <= res["delay_eff_ps"] <= res["delay_geom_ps"]
    assert res["s21_mag"] <= 1.0 + 1e-12
    assert res["z_even_ohm"] > res["z_odd_ohm"]
    assert res["provenance"]["conservation"]["passed"] is True


def test_meander_wide_spacing_uncoupled_limit() -> None:
    res = analyze_meander_self_coupling(
        MeanderDelaySpec(spacing_mm=2000.0, dielectric_h_mm=0.2)
    )
    assert res["k_b_coupling"] < 1e-8
    assert res["delay_loss_pct"] == pytest.approx(0.0, abs=1e-12)
    assert res["delay_eff_ps"] == pytest.approx(res["delay_geom_ps"], rel=1e-12)
    assert res["status"] == "pass"


def test_meander_spacing_monotonicity() -> None:
    tight = analyze_meander_self_coupling(MeanderDelaySpec(spacing_mm=0.15))
    wide = analyze_meander_self_coupling(MeanderDelaySpec(spacing_mm=1.20))
    assert tight["k_b_coupling"] > wide["k_b_coupling"]
    assert tight["delay_loss_pct"] >= wide["delay_loss_pct"]


def test_meander_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        analyze_meander_self_coupling(MeanderDelaySpec(n_legs=1))
    with pytest.raises(ValueError):
        analyze_meander_self_coupling(MeanderDelaySpec(z0_ohm=0.0))
