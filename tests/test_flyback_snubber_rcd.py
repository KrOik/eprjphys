"""Tests for flyback RCD clamp snubber sizing & exact energy-ledger solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.flyback_snubber_rcd import (
    FlybackSnubberSpec,
    analyze_flyback_snubber_rcd,
)


def test_flyback_energy_ledger_exact() -> None:
    res = analyze_flyback_snubber_rcd(FlybackSnubberSpec())
    assert res["energy_confidence"] == "verified"
    assert res["confidence_level"] == "screen_only"
    assert res["energy_balance_rel"] < 1e-12
    assert res["e_clamp_uj"] == pytest.approx(
        res["e_lk_uj"] + res["e_reflected_uj"], rel=1e-12
    )
    assert res["p_clamp_w"] > 0.0
    assert res["v_ds_peak_v"] > 375.0 + 150.0


def test_higher_clamp_voltage_lowers_power_raises_vds() -> None:
    low = analyze_flyback_snubber_rcd(FlybackSnubberSpec(v_clamp_v=140.0))
    high = analyze_flyback_snubber_rcd(FlybackSnubberSpec(v_clamp_v=220.0))
    assert high["p_clamp_w"] < low["p_clamp_w"]
    assert high["t_reset_ns"] < low["t_reset_ns"]
    assert high["v_ds_peak_v"] > low["v_ds_peak_v"]


def test_v_clamp_below_reflected_raises() -> None:
    # v_or = 8 * (12 + 0.6) = 100.8 V
    with pytest.raises(ValueError):
        analyze_flyback_snubber_rcd(FlybackSnubberSpec(v_clamp_v=100.0))
