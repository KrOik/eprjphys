"""Tests for 3-port Wilkinson power divider exact even-odd S-parameters."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.wilkinson_power_divider import (
    WilkinsonSpec,
    analyze_wilkinson_divider,
)


def test_ideal_lossless_wilkinson_exact_identities() -> None:
    res = analyze_wilkinson_divider(WilkinsonSpec(freq_ghz=2.45, z0_ohm=50.0, alpha_db_per_m=0.0))
    assert res["confidence_level"] == "verified"
    assert res["s11_f0_mag"] < 1e-12
    assert res["s23_f0_mag"] < 1e-12
    assert res["s21_f0_mag"] == pytest.approx(1.0 / math.sqrt(2.0), rel=1e-12)
    assert res["max_recip"] < 1e-12
    assert res["max_sv"] <= 1.0 + 1e-12
    assert res["p_iso_fault_w"] == pytest.approx(2.5, rel=1e-12)
    assert res["p_iso_antiphase_w"] == pytest.approx(10.0, rel=1e-12)


def test_lossy_wilkinson_screen_only_and_invalid_raises() -> None:
    lossy = analyze_wilkinson_divider(WilkinsonSpec(alpha_db_per_m=3.0))
    assert lossy["confidence_level"] == "screen_only"
    assert lossy["s21_f0_db"] < -3.01
    with pytest.raises(ValueError):
        analyze_wilkinson_divider(WilkinsonSpec(freq_ghz=0.0))
    with pytest.raises(ValueError):
        analyze_wilkinson_divider(WilkinsonSpec(z0_ohm=-50.0))
