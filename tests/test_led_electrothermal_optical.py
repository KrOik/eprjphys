"""Tests for LED / laser-diode electro-thermal-optical coupling solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.led_electrothermal_optical import (
    LedThermalSpec,
    solve_led_electrothermal_optical,
)


def test_three_field_energy_and_temp_closure() -> None:
    res = solve_led_electrothermal_optical(LedThermalSpec())
    assert res["converged"] is True
    assert res["confidence_level"] == "screen_only"
    assert res["energy_balance_err_w"] < 1e-12
    assert res["temp_balance_err_k"] < 1e-9
    assert res["p_elec_w"] == pytest.approx(res["p_opt_w"] + res["p_heat_w"], abs=1e-12)
    assert res["t_j_c"] > res["t_case_c"] > res["t_sink_c"] > 25.0


def test_higher_heatsink_resistance_reduces_efficiency() -> None:
    cool = solve_led_electrothermal_optical(LedThermalSpec(r_th_sa_k_w=2.0))
    hot = solve_led_electrothermal_optical(LedThermalSpec(r_th_sa_k_w=20.0))
    assert hot["t_j_c"] > cool["t_j_c"]
    assert hot["eta_wpe"] < cool["eta_wpe"]
    assert hot["p_opt_w"] < cool["p_opt_w"]
    assert hot["vf_v"] < cool["vf_v"]


def test_invalid_inputs_raise() -> None:
    with pytest.raises(ValueError):
        solve_led_electrothermal_optical(LedThermalSpec(eta_wpe_ref=1.2))
    with pytest.raises(ValueError):
        solve_led_electrothermal_optical(LedThermalSpec(i_drive_a=-0.1))
