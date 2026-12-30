"""Tests for LDO thermal dropout, PSRR ripple & output-capacitor ESR solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.ldo_thermal_psrr import LdoThermalPsrrSpec, analyze_ldo_thermal_psrr


def test_ldo_nominal_thermal_and_psrr() -> None:
    res = analyze_ldo_thermal_psrr(LdoThermalPsrrSpec())
    assert res["confidence_level"] == "screen_only"
    assert res["in_dropout"] is False
    assert res["temp_balance_err_k"] < 1e-12
    assert res["p_diss_w"] == pytest.approx((5.0 - 3.3) * 0.5 + 5.0 * 0.0015, rel=1e-12)
    assert res["psrr_at_ripple_db"] > 20.0
    assert res["v_ripple_out_mv_pp"] < 10.0


def test_ldo_dropout_collapses_active_psrr() -> None:
    nom = analyze_ldo_thermal_psrr(LdoThermalPsrrSpec(v_in_v=5.0, v_out_v=3.3, f_ripple_hz=1e3))
    drop = analyze_ldo_thermal_psrr(LdoThermalPsrrSpec(v_in_v=3.5, v_out_v=3.3, f_ripple_hz=1e3))
    assert drop["in_dropout"] is True
    assert drop["status"] == "dropout"
    assert drop["psrr_at_ripple_db"] < nom["psrr_at_ripple_db"] - 40.0


def test_ldo_invalid_inputs_raise() -> None:
    with pytest.raises(ValueError):
        analyze_ldo_thermal_psrr(LdoThermalPsrrSpec(v_in_v=3.0, v_out_v=3.3))
    with pytest.raises(ValueError):
        analyze_ldo_thermal_psrr(LdoThermalPsrrSpec(c_out_uf=0.0))
