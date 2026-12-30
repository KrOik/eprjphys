"""Tests for spwm_emi_spectrum trapezoidal PWM solver (Wave 176)."""

import pytest

from eprjphys.solvers.spwm_emi_spectrum import PwmEmiSpectrumSpec, analyze_pwm_emi_spectrum


def test_parseval_and_edge_rate_corner() -> None:
    fast = analyze_pwm_emi_spectrum(PwmEmiSpectrumSpec(t_rise_ns=5.0))
    slow = analyze_pwm_emi_spectrum(PwmEmiSpectrumSpec(t_rise_ns=20.0))
    assert fast["confidence_level"] == "verified"
    assert fast["parseval_rel"] < 1e-6
    assert slow["f_corner_mhz"] < fast["f_corner_mhz"]
    assert slow["p_sw_overlap_w"] > fast["p_sw_overlap_w"]


def test_invalid_pwm_spec_rejected() -> None:
    with pytest.raises(ValueError):
        analyze_pwm_emi_spectrum(PwmEmiSpectrumSpec(duty=0.99))
