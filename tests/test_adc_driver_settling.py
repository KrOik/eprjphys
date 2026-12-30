"""Tests for SAR ADC front-end kickback settling & ENOB budget solver."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.adc_driver_settling import (
    AdcSettlingSpec,
    analyze_adc_driver_settling,
)


def test_adc_single_pole_analytical_limit() -> None:
    spec = AdcSettlingSpec(
        r_filt_ohm=0.0, c_filt_pf=0.0, r_sw_ohm=40.0, c_sh_pf=30.0, t_acq_ns=12.0
    )
    res = analyze_adc_driver_settling(spec)
    expected_uv = spec.v_ref_v * math.exp(-12.0e-9 / (40.0 * 30.0e-12)) * 1e6
    assert res["settling_err_uv"] == pytest.approx(expected_uv, rel=1e-12)
    assert res["ode_confidence"] == "verified"


def test_adc_bucket_cap_pass_and_invalid_raises() -> None:
    res = analyze_adc_driver_settling(AdcSettlingSpec())
    assert res["confidence_level"] == "screen_only"
    assert 10.0 < res["enob_bits"] < 18.0
    assert res["kickback_peak_mv"] > 0.0

    with pytest.raises(ValueError):
        analyze_adc_driver_settling(AdcSettlingSpec(adc_bits=3))
    with pytest.raises(ValueError):
        analyze_adc_driver_settling(AdcSettlingSpec(t_acq_ns=0.0))
