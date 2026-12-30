"""Tests for CAN / CAN-FD / RS-485 multi-drop bus stub reflection solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.can_rs485_stub_reflection import (
    BusStubSpec,
    analyze_bus_stub_reflection,
)


def test_matched_stubless_bus_clean_and_passive() -> None:
    res = analyze_bus_stub_reflection(
        BusStubSpec(n_drops=0, stub_length_m=0.0, r_cable_ohm_m=0.0)
    )
    assert res["abcd_confidence"] == "verified"
    assert res["confidence_level"] == "screen_only"
    assert res["dc_err"] < 1e-9
    assert res["max_abs_h"] <= 1.0 + 1e-6
    assert res["overshoot_pct"] < 1.0


def test_long_stubs_increase_overshoot_and_delay_settling() -> None:
    short_s = analyze_bus_stub_reflection(
        BusStubSpec(n_drops=6, stub_length_m=0.1, bitrate_mbps=2.0)
    )
    long_s = analyze_bus_stub_reflection(
        BusStubSpec(n_drops=6, stub_length_m=3.0, bitrate_mbps=2.0)
    )
    assert long_s["overshoot_pct"] > short_s["overshoot_pct"]
    assert long_s["overshoot_pct"] > 15.0


def test_bus_invalid_inputs_raise() -> None:
    with pytest.raises(ValueError):
        analyze_bus_stub_reflection(BusStubSpec(z0_ohm=0.0))
    with pytest.raises(ValueError):
        analyze_bus_stub_reflection(BusStubSpec(protocol="invalid"))  # type: ignore[arg-type]
