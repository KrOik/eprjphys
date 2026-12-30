"""Tests for rf_rat_race_coupler solver (Wave 139)."""

import math

import pytest

from eprjphys.solvers.rf_rat_race_coupler import RatRaceSpec, analyze_rat_race_coupler


def test_lossless_rat_race_exact_s_matrix_and_symmetry() -> None:
    res = analyze_rat_race_coupler(RatRaceSpec(alpha_db_per_m=0.0))
    assert res["confidence_level"] == "verified"
    assert res["s11_f0_mag"] < 1e-12
    assert res["iso_f0_mag"] < 1e-12
    assert abs(res["s_sum_a_mag"] - 1.0 / math.sqrt(2.0)) < 1e-12
    assert abs(res["s_sum_b_mag"] - 1.0 / math.sqrt(2.0)) < 1e-12
    assert res["phase_sum_f0_deg"] < 1e-10
    assert abs(res["phase_diff_f0_deg"] - 180.0) < 1e-10
    assert res["max_unitarity_err"] < 1e-12
    assert res["max_recip"] < 1e-12
    assert res["max_sv"] <= 1.0 + 1e-12


def test_lossy_rat_race_passive_and_screen_only() -> None:
    res = analyze_rat_race_coupler(RatRaceSpec(alpha_db_per_m=5.0))
    assert res["confidence_level"] == "screen_only"
    assert res["max_sv"] <= 1.0 + 1e-12
    assert res["max_recip"] < 1e-12


def test_invalid_rat_race_spec_rejected() -> None:
    with pytest.raises(ValueError):
        analyze_rat_race_coupler(RatRaceSpec(freq_ghz=-1.0))
