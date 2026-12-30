"""Tests for thermocouple_cjc_budget solver (Wave 144)."""

import pytest

from eprjphys.solvers.thermocouple_cjc_budget import (
    ThermocoupleSpec,
    analyze_thermocouple_cjc,
)


def test_its90_roundtrip_and_types() -> None:
    for tc, thot in (("K", 250.0), ("J", 200.0), ("T", 150.0)):
        res = analyze_thermocouple_cjc(ThermocoupleSpec(tc_type=tc, t_hot_c=thot))
        assert res["roundtrip_err_k"] < 1e-9
        assert res["its90_confidence"] == "verified"
        assert res["confidence_level"] == "screen_only"
        assert res["e_meas_mv"] > 0.0


def test_invalid_thermocouple_spec_rejected() -> None:
    with pytest.raises(ValueError):
        analyze_thermocouple_cjc(ThermocoupleSpec(tc_type="S"))
