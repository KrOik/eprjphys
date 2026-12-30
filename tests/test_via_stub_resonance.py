"""Tests for high-speed via stub quarter-wave resonance & backdrill solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.via_stub_resonance import ViaStubSpec, analyze_via_stub_resonance


def test_lossless_via_stub_notch_and_passivity() -> None:
    res = analyze_via_stub_resonance(ViaStubSpec(tan_d=0.0))
    assert res["abcd_confidence"] == "verified"
    assert res["lossless_notch_mag"] < 1e-12
    assert res["max_passivity"] <= 1.0 + 1e-12
    assert res["f_notch_backdrill_ghz"] > res["f_notch_ghz"]
    assert res["backdrill_improvement_db"] > 0.0


def test_backdrill_invalid_depth_raises() -> None:
    with pytest.raises(ValueError):
        analyze_via_stub_resonance(ViaStubSpec(board_thickness_mm=1.6, active_depth_mm=1.6))
    with pytest.raises(ValueError):
        analyze_via_stub_resonance(
            ViaStubSpec(board_thickness_mm=1.6, active_depth_mm=1.0, backdrill_remaining_mm=0.8)
        )
