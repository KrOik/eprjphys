"""Tests for battery_pack_rc_ecm 2-RC Thevenin solver (Wave 179)."""

import pytest

from eprjphys.solvers.battery_pack_rc_ecm import BatteryEcmSpec, analyze_battery_2rc_ecm


def test_coulomb_conservation_and_thermal_rise() -> None:
    res = analyze_battery_2rc_ecm(BatteryEcmSpec())
    assert res["coulomb_confidence"] == "verified"
    assert res["confidence_level"] == "screen_only"
    assert res["soc_err"] < 1e-14
    assert res["ss_power_err_rel"] < 1e-12
    assert res["dt_rise_k"] > 0.0


def test_invalid_battery_spec_rejected() -> None:
    with pytest.raises(ValueError):
        analyze_battery_2rc_ecm(BatteryEcmSpec(soc_init=1.5))
