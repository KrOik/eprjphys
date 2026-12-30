"""Tests for 3-phase PMSM/BLDC inverter SVPWM loss & thermal solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.motor_inverter_loss_thermal import (
    Inverter3PhSpec,
    analyze_motor_inverter_3ph,
)


def test_inverter_conduction_identity_and_thermal_closure() -> None:
    res = analyze_motor_inverter_3ph(Inverter3PhSpec())
    assert res["conduction_confidence"] == "verified"
    assert res["confidence_level"] == "screen_only"
    assert res["cond_id_rel"] < 1e-12
    assert res["temp_balance_err_k"] < 1e-11
    assert 85.0 < res["efficiency_pct"] < 100.0
    assert res["t_j_c"] > 40.0


def test_inverter_invalid_inputs_raise() -> None:
    with pytest.raises(ValueError):
        analyze_motor_inverter_3ph(Inverter3PhSpec(power_factor=1.5))
    with pytest.raises(ValueError):
        analyze_motor_inverter_3ph(Inverter3PhSpec(f_pwm_khz=0.0))
