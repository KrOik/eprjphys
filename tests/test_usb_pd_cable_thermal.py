"""Tests for USB-C PD pin sharing, trace self-heating & cable drop solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.usb_pd_cable_thermal import UsbPdThermalSpec, analyze_usb_pd_thermal


def test_usb_pd_conservation_and_degraded_pin() -> None:
    nom = analyze_usb_pd_thermal(UsbPdThermalSpec())
    assert nom["circuit_confidence"] == "verified"
    assert nom["kcl_rel"] < 1e-12
    assert nom["power_balance_rel"] < 1e-12
    assert nom["temp_balance_err_k"] < 1e-11
    assert nom["i_pin_max_a"] == pytest.approx(1.25, rel=1e-12)

    deg = analyze_usb_pd_thermal(UsbPdThermalSpec(degraded_pin_factor=5.0))
    assert deg["i_pin_max_a"] > nom["i_pin_max_a"]
    assert deg["dt_pin_max_k"] > nom["dt_pin_max_k"]


def test_usb_pd_invalid_inputs_raise() -> None:
    with pytest.raises(ValueError):
        analyze_usb_pd_thermal(UsbPdThermalSpec(n_vbus_pins=0))
    with pytest.raises(ValueError):
        analyze_usb_pd_thermal(UsbPdThermalSpec(v_source_v=0.0))
