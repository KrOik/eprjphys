"""Tests for 4-port 90-degree branch-line hybrid coupler even-odd S-parameters."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.branchline_coupler_90 import (
    BranchlineSpec,
    analyze_branchline_coupler,
)


def test_lossless_branchline_exact_identities() -> None:
    res = analyze_branchline_coupler(BranchlineSpec(freq_ghz=2.45, z0_ohm=50.0))
    assert res["confidence_level"] == "verified"
    assert res["s11_f0_mag"] < 1e-12
    assert res["s41_f0_mag"] < 1e-12
    assert res["s21_f0_mag"] == pytest.approx(1.0 / math.sqrt(2.0), rel=1e-12)
    assert res["s31_f0_mag"] == pytest.approx(1.0 / math.sqrt(2.0), rel=1e-12)
    assert res["phase_diff_f0_deg"] == pytest.approx(90.0, abs=1e-10)
    assert res["max_unitarity_err"] < 1e-12
    assert res["max_recip"] < 1e-12
    assert res["max_sv"] <= 1.0 + 1e-12


def test_lossy_branchline_and_invalid_inputs() -> None:
    lossy = analyze_branchline_coupler(BranchlineSpec(alpha_db_per_m=4.0))
    assert lossy["confidence_level"] == "screen_only"
    assert lossy["s21_f0_db"] < -3.01
    with pytest.raises(ValueError):
        analyze_branchline_coupler(BranchlineSpec(freq_ghz=0.0))
    with pytest.raises(ValueError):
        analyze_branchline_coupler(BranchlineSpec(z0_ohm=-10.0))
