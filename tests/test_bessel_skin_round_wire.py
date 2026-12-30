"""Tests for bessel_skin_round_wire exact analytical solver (Wave 164)."""

import pytest

from eprjphys.solvers.bessel_skin_round_wire import (
    BesselSkinWireSpec,
    analyze_bessel_skin_round_wire,
)


def test_exact_dc_limits_and_hf_asymptote() -> None:
    res = analyze_bessel_skin_round_wire(BesselSkinWireSpec(freq_mhz=500.0))
    assert res["confidence_level"] == "verified"
    assert res["dc_r_err"] < 1e-12
    assert res["dc_l_err"] < 1e-10
    assert abs(res["l_dc_nh_m"] - 50.0) < 1e-9
    assert res["asymp_err_pct"] < 1.0
    assert res["l_int_nh_m"] < res["l_dc_nh_m"]


def test_invalid_bessel_spec_rejected() -> None:
    with pytest.raises(ValueError):
        analyze_bessel_skin_round_wire(BesselSkinWireSpec(radius_mm=0.0))
