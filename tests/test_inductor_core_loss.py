"""Tests for power inductor Steinmetz core loss, saturation & self-heating solver."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.inductor_core_loss import InductorSpec, evaluate_inductor_loss_and_thermal


def test_saturation_calibrated_at_30pct_drop_and_loss_conservation() -> None:
    for mat in ("ferrite_power", "metal_powder", "nanocrystalline"):
        res = evaluate_inductor_loss_and_thermal(
            InductorSpec(
                inductance_uh=10.0,
                i_dc_a=8.0,
                delta_i_a=4.0,  # i_peak == 10.0 == i_sat_a
                i_sat_a=10.0,
                core_material=mat,
            )
        )
        assert math.isclose(res["l_eff_uh"], 7.0, rel_tol=1e-12)
        assert math.isclose(res["l_drop_pct"], 30.0, rel_tol=1e-12)
        assert res["loss_decomp_err_w"] < 1e-12
        assert res["temp_balance_err_k"] < 1e-7
        assert res["converged"] is True
        assert res["confidence_level"] == "screen_only"
        assert math.isclose(
            res["total_loss_w"],
            res["p_dc_w"] + res["p_ac_w"] + res["p_core_w"],
            rel_tol=1e-12,
        )


def test_frequency_ripple_duty_and_runaway_behavior() -> None:
    base = evaluate_inductor_loss_and_thermal(
        InductorSpec(f_sw_khz=300.0, delta_i_a=1.5, duty_cycle=0.5)
    )
    hi_f = evaluate_inductor_loss_and_thermal(
        InductorSpec(f_sw_khz=900.0, delta_i_a=1.5, duty_cycle=0.5)
    )
    asym = evaluate_inductor_loss_and_thermal(
        InductorSpec(f_sw_khz=300.0, delta_i_a=1.5, duty_cycle=0.2)
    )
    assert math.isclose(base["duty_igse_factor"], 1.0, rel_tol=1e-12)
    assert asym["duty_igse_factor"] > 1.0
    assert hi_f["p_core_w"] > base["p_core_w"]
    assert asym["p_core_w"] > base["p_core_w"]

    runaway = evaluate_inductor_loss_and_thermal(
        InductorSpec(i_dc_a=18.0, dcr_25c_mohm=60.0, r_th_k_w=40.0)
    )
    assert runaway["thermal_runaway"] is True
    assert runaway["over_temp"] is True

    with pytest.raises(ValueError):
        evaluate_inductor_loss_and_thermal(InductorSpec(duty_cycle=0.99))
