"""Tests for rtd_pt100_compensation solver (Wave 143)."""

import pytest

from eprjphys.solvers.rtd_pt100_compensation import RtdPt100Spec, analyze_rtd_pt100


def test_cvd_roundtrip_and_wiring_hierarchy() -> None:
    r_pos = analyze_rtd_pt100(RtdPt100Spec(temp_c=150.0, wiring="3wire"))
    assert r_pos["roundtrip_err_k"] < 1e-10
    assert r_pos["err_2wire_c"] > r_pos["err_3wire_c"] > r_pos["err_4wire_c"] == 0.0
    assert r_pos["cvd_confidence"] == "verified"
    assert r_pos["confidence_level"] == "screen_only"

    r_neg = analyze_rtd_pt100(RtdPt100Spec(temp_c=-100.0, wiring="4wire"))
    assert r_neg["roundtrip_err_k"] < 1e-10
    assert r_neg["r_exact_ohm"] < 100.0


def test_invalid_rtd_spec_rejected() -> None:
    with pytest.raises(ValueError):
        analyze_rtd_pt100(RtdPt100Spec(wiring="5wire"))
