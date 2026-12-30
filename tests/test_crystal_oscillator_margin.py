"""Tests for Pierce crystal oscillator margin, pullability & drive solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.crystal_oscillator_margin import (
    CrystalOscSpec,
    analyze_crystal_oscillator_margin,
)


def test_bvd_series_resonance_and_zero_pull() -> None:
    # c_1 = c_2 = 18 pF -> series 9 pF + 3 pF stray = 12 pF == c_load_pf.
    res = analyze_crystal_oscillator_margin(CrystalOscSpec(v_osc_pp_v=1.2))
    assert res["bvd_confidence"] == "verified"
    assert res["confidence_level"] == "screen_only"
    assert res["bvd_res_err_ohm"] < 1e-9
    assert res["pull_ppm"] == pytest.approx(0.0, abs=1e-9)
    assert res["safety_factor"] > 5.0
    assert res["p_drive_uw"] < 100.0
    assert res["status"] == "pass"

    hot_drive = analyze_crystal_oscillator_margin(CrystalOscSpec(v_osc_pp_v=1.8))
    assert hot_drive["p_drive_uw"] > 100.0
    assert hot_drive["status"] == "warn"


def test_r_ext_reduces_negative_resistance_margin() -> None:
    bare = analyze_crystal_oscillator_margin(CrystalOscSpec(r_ext_ohm=0.0))
    damped = analyze_crystal_oscillator_margin(CrystalOscSpec(r_ext_ohm=500.0))
    assert damped["r_neg_net_ohm"] == pytest.approx(bare["r_neg_raw_ohm"] - 500.0, rel=1e-12)
    assert damped["safety_factor"] < bare["safety_factor"]


def test_invalid_inputs_raise() -> None:
    with pytest.raises(ValueError):
        analyze_crystal_oscillator_margin(CrystalOscSpec(freq_mhz=0.0))
    with pytest.raises(ValueError):
        analyze_crystal_oscillator_margin(CrystalOscSpec(gm_ms=-1.0))
