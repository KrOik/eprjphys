"""Tests for serdes_pulse_eq_ber statistical eye solver (Wave 172)."""

import pytest

from eprjphys.solvers.serdes_pulse_eq_ber import SerdesEqSpec, analyze_serdes_pulse_eq_ber


def test_lossless_identity_and_equalization_gain() -> None:
    ident = analyze_serdes_pulse_eq_ber(
        SerdesEqSpec(il_nyq_db=0.0, ctle_boost_db=0.0, ffe_pre=0.0, ffe_post1=0.0, dfe_taps=0)
    )
    assert ident["confidence_level"] == "verified"
    assert ident["identity_err_mv"] is not None and ident["identity_err_mv"] < 1e-6

    lossy = analyze_serdes_pulse_eq_ber(SerdesEqSpec(il_nyq_db=14.0))
    assert lossy["eq_eye_mv"] > lossy["raw_eye_mv"]


def test_invalid_serdes_spec_rejected() -> None:
    with pytest.raises(ValueError):
        analyze_serdes_pulse_eq_ber(SerdesEqSpec(ffe_pre=-0.6, ffe_post1=-0.6))
