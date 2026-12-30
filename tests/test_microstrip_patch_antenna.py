"""Tests for microstrip patch antenna cavity-model synthesis & thermal drift."""

from __future__ import annotations

import pytest

from eprjphys.solvers.microstrip_patch_antenna import (
    PatchAntennaSpec,
    analyze_microstrip_patch_antenna,
)


def test_patch_synthesis_roundtrip_and_inset_match() -> None:
    res = analyze_microstrip_patch_antenna(PatchAntennaSpec(freq_ghz=2.45, er=4.4, h_mm=1.6))
    assert res["cavity_confidence"] == "verified"
    assert res["confidence_level"] == "screen_only"
    assert res["synthesis_rel_err"] < 1e-12
    assert res["s11_inset_match"] < 1e-12
    assert 25.0 < res["length_mm"] < 35.0
    assert 32.0 < res["width_mm"] < 42.0
    assert 0.0 < res["eta_rad_pct"] < 100.0
    assert res["bw_vswr2_pct"] > 0.0


def test_higher_er_shrinks_patch_and_invalid_raises() -> None:
    fr4 = analyze_microstrip_patch_antenna(PatchAntennaSpec(er=4.4))
    ro = analyze_microstrip_patch_antenna(PatchAntennaSpec(er=3.0))
    assert fr4["length_mm"] < ro["length_mm"]
    with pytest.raises(ValueError):
        analyze_microstrip_patch_antenna(PatchAntennaSpec(er=0.8))
    with pytest.raises(ValueError):
        analyze_microstrip_patch_antenna(PatchAntennaSpec(freq_ghz=0.0))
