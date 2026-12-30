"""Tests for llc_resonant_fha solver (Wave 141)."""

import pytest

from eprjphys.solvers.llc_resonant_fha import LlcResonantSpec, analyze_llc_resonant_fha


def test_unity_gain_at_resonance_and_zvs() -> None:
    res = analyze_llc_resonant_fha(LlcResonantSpec())
    assert res["unity_gain_err"] < 1e-12
    assert res["fha_confidence"] == "verified"
    assert res["confidence_level"] == "screen_only"
    assert res["gain_max"] >= 1.0

    above = analyze_llc_resonant_fha(LlcResonantSpec(f_sw_khz=120.0))
    assert above["zvs_region"] is True
    assert above["phi_in_deg"] > 0.0


def test_invalid_llc_spec_rejected() -> None:
    with pytest.raises(ValueError):
        analyze_llc_resonant_fha(LlcResonantSpec(l_r_uh=0.0))
