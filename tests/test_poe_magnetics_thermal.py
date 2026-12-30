"""Tests for PoE cable power delivery, DC-bias OCL & thermal solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.poe_magnetics_thermal import (
    PoeMagneticsSpec,
    analyze_poe_magnetics,
)


def test_poe_power_conservation_and_mosfet_beats_diode() -> None:
    diode = analyze_poe_magnetics(PoeMagneticsSpec(poe_class="at_30w", bridge_type="diode"))
    mos = analyze_poe_magnetics(PoeMagneticsSpec(poe_class="at_30w", bridge_type="ideal_mosfet"))
    assert diode["power_confidence"] == "verified"
    assert diode["confidence_level"] == "screen_only"
    assert diode["power_balance_rel"] < 1e-12
    assert mos["power_balance_rel"] < 1e-12
    assert mos["p_bridge_w"] < diode["p_bridge_w"]


def test_poe_unbalance_drops_ocl_and_excess_loop_raises() -> None:
    low_u = analyze_poe_magnetics(PoeMagneticsSpec(unbalance_pct=1.0))
    high_u = analyze_poe_magnetics(PoeMagneticsSpec(unbalance_pct=20.0))
    assert high_u["l_oc_eff_uh"] < low_u["l_oc_eff_uh"]
    with pytest.raises(ValueError):
        analyze_poe_magnetics(PoeMagneticsSpec(poe_class="at_30w", cable_loop_ohm=50.0))
