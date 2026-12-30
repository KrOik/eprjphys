"""Tests for solar_mppt_string_thermal solver (Wave 138)."""

import pytest

from eprjphys.solvers.solar_mppt_string_thermal import (
    SolarStringSpec,
    analyze_solar_string_thermal,
)


def test_kcl_closure_mppt_and_bypass_hotspot() -> None:
    res = analyze_solar_string_thermal(SolarStringSpec())
    assert res["max_kcl_res_a"] < 1e-12
    assert res["power_id_err_w"] < 1e-12
    assert 0.6 < res["fill_factor"] < 0.9
    assert res["p_unbypassed_hotspot_w"] > res["p_bypass_w"] * 5.0
    assert res["diode_confidence"] == "verified"
    assert res["confidence_level"] == "screen_only"

    hot = analyze_solar_string_thermal(SolarStringSpec(t_cell_c=65.0))
    assert hot["v_oc_op_v"] < res["v_oc_op_v"]


def test_invalid_solar_spec_rejected() -> None:
    with pytest.raises(ValueError):
        analyze_solar_string_thermal(SolarStringSpec(shaded_fraction=1.5))
