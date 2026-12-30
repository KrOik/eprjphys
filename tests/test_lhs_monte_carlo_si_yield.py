"""Tests for lhs_monte_carlo_si_yield stratified LHS solver (Wave 168)."""

import pytest

from eprjphys.solvers.lhs_monte_carlo_si_yield import (
    LhsSiYieldSpec,
    analyze_lhs_si_yield,
)


def test_lhs_stratification_reproducibility_and_sensitivity() -> None:
    r1 = analyze_lhs_si_yield(LhsSiYieldSpec(seed=123))
    r2 = analyze_lhs_si_yield(LhsSiYieldSpec(seed=123))
    assert r1["confidence_level"] == "verified"
    assert r1["stratification_ok"] is True
    assert abs(r1["z_mean_ohm"] - r2["z_mean_ohm"]) < 1e-14
    assert r1["sensitivity"]["width_mm"] < 0.0
    assert r1["sensitivity"]["er"] < 0.0
    assert r1["sensitivity"]["height_mm"] > 0.0


def test_invalid_lhs_spec_rejected() -> None:
    with pytest.raises(ValueError):
        analyze_lhs_si_yield(LhsSiYieldSpec(n_samples=10))
