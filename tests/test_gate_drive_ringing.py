"""Tests for gate-drive loop RLC ringing, damping & Miller turn-on solver."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.gate_drive_ringing import (
    GateRingingSpec,
    analyze_gate_drive_ringing,
)


def test_critical_damping_zero_overshoot() -> None:
    # r_tot = 2 * sqrt(L/C)
    r_crit = 2.0 * math.sqrt(15.0e-9 / 2.5e-9)
    res = analyze_gate_drive_ringing(
        GateRingingSpec(r_g_ext_ohm=r_crit - 1.5, r_g_int_ohm=1.5, dv_dt_v_ns=0.0)
    )
    assert res["rlc_confidence"] == "verified"
    assert res["regime"] == "critical"
    assert res["overshoot_pct"] == pytest.approx(0.0, abs=1e-9)
    assert res["v_miller_peak_v"] == 0.0


def test_underdamped_matches_waveform_and_miller_scaling() -> None:
    res = analyze_gate_drive_ringing(GateRingingSpec(r_g_ext_ohm=0.5, r_g_int_ohm=0.5))
    assert res["regime"] == "underdamped"
    assert res["overshoot_pct"] > 30.0
    assert res["peak_match_rel"] < 0.01

    low_rg = analyze_gate_drive_ringing(GateRingingSpec(r_g_off_ohm=2.0))
    high_rg = analyze_gate_drive_ringing(GateRingingSpec(r_g_off_ohm=15.0))
    assert high_rg["v_miller_peak_v"] > low_rg["v_miller_peak_v"]


def test_gate_invalid_inputs_raise() -> None:
    with pytest.raises(ValueError):
        analyze_gate_drive_ringing(GateRingingSpec(l_gate_nh=0.0))
    with pytest.raises(ValueError):
        analyze_gate_drive_ringing(GateRingingSpec(r_g_ext_ohm=0.0, r_g_int_ohm=0.0))
