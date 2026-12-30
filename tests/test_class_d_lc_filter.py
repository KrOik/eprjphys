"""Tests for class_d_lc_filter solver (Wave 137)."""

import pytest

from eprjphys.solvers.class_d_lc_filter import ClassDFilterSpec, analyze_class_d_lc_filter


def test_dc_gain_lossless_conservation_and_butterworth() -> None:
    res = analyze_class_d_lc_filter(ClassDFilterSpec())
    assert res["dc_err"] < 1e-12
    assert res["lossless_pass_err"] < 1e-12
    assert res["pwm_atten_db"] > 30.0
    assert res["filter_confidence"] == "verified"
    assert res["confidence_level"] == "screen_only"

    # Butterworth capacitance yields Q = 1 / sqrt(2) and minimal peaking.
    but = analyze_class_d_lc_filter(ClassDFilterSpec(capacitance_uf=res["c_butterworth_uf"]))
    assert abs(but["q_factor"] - 2.0**-0.5) < 1e-12
    assert but["peak_db"] < 0.05


def test_invalid_class_d_spec_rejected() -> None:
    with pytest.raises(ValueError):
        analyze_class_d_lc_filter(ClassDFilterSpec(mod_scheme="invalid"))
