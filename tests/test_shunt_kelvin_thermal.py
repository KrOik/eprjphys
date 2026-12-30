"""Tests for current-sense shunt Kelvin routing, self-heating & thermal-EMF solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.shunt_kelvin_thermal import (
    ShuntKelvinSpec,
    analyze_shunt_kelvin_thermal,
)


def test_shunt_closure_and_kelvin_beats_2wire() -> None:
    res = analyze_shunt_kelvin_thermal(ShuntKelvinSpec())
    assert res["thermal_confidence"] == "verified"
    assert res["confidence_level"] == "screen_only"
    assert res["temp_balance_err_k"] < 1e-11
    assert res["t_shunt_c"] > 25.0
    assert res["err_kelvin_full_pct"] < res["err_2wire_full_pct"]
    assert res["err_kelvin_low_pct"] < res["err_2wire_low_pct"]


def test_zero_current_and_alloy_seebeck_ordering() -> None:
    z = analyze_shunt_kelvin_thermal(ShuntKelvinSpec(i_nom_a=0.0))
    assert z["t_shunt_c"] == pytest.approx(25.0, abs=1e-12)
    assert z["p_shunt_w"] == 0.0

    mg = analyze_shunt_kelvin_thermal(ShuntKelvinSpec(alloy="manganin"))
    nc = analyze_shunt_kelvin_thermal(ShuntKelvinSpec(alloy="nichrome"))
    cp = analyze_shunt_kelvin_thermal(ShuntKelvinSpec(alloy="cuprothal"))
    assert mg["v_emf_uv"] < nc["v_emf_uv"] < cp["v_emf_uv"]


def test_shunt_invalid_inputs_raise() -> None:
    with pytest.raises(ValueError):
        analyze_shunt_kelvin_thermal(ShuntKelvinSpec(r_shunt_mohm=0.0))
    with pytest.raises(ValueError):
        analyze_shunt_kelvin_thermal(ShuntKelvinSpec(alloy="unknown"))  # type: ignore[arg-type]
