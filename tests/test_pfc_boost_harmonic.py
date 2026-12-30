"""Tests for AC-DC PFC boost bulk capacitor holdup, ripple & lifetime solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.pfc_boost_harmonic import PfcBoostSpec, analyze_pfc_boost_bulk


def test_pfc_holdup_energy_balance_and_rms_ordering() -> None:
    res = analyze_pfc_boost_bulk(PfcBoostSpec())
    assert res["energy_confidence"] == "verified"
    assert res["confidence_level"] == "screen_only"
    assert res["energy_balance_rel"] < 1e-12
    assert res["i_cap_rms_a"] >= res["i_cap_lf_rms_a"]
    assert res["t_holdup_ms"] > 10.0
    assert res["life_hours"] > 0.0


def test_pfc_invalid_bus_raises() -> None:
    with pytest.raises(ValueError):
        analyze_pfc_boost_bulk(PfcBoostSpec(v_ac_rms_v=230.0, v_bus_v=300.0))
    with pytest.raises(ValueError):
        analyze_pfc_boost_bulk(PfcBoostSpec(v_bus_v=400.0, v_bus_min_v=410.0))
