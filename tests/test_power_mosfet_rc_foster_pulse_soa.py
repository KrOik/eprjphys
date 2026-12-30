"""Unit tests for closed-form Foster RC repetitive pulse thermal impedance & SOA."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.power_mosfet_rc_foster_pulse_soa import (
    FosterPulseSoaSpec,
    solve_foster_pulse_soa,
)


def test_foster_pulse_dc_limit_and_bounds() -> None:
    dc = solve_foster_pulse_soa(FosterPulseSoaSpec(pulse_width_s=1e-2, period_s=1e-2))
    assert math.isclose(dc["z_periodic_k_w"], dc["r_th_dc_k_w"], rel_tol=1e-12)
    assert dc["provenance"]["conservation"]["passed"] is True

    pwm = solve_foster_pulse_soa(FosterPulseSoaSpec())
    assert pwm["z_single_k_w"] <= pwm["z_periodic_k_w"] <= pwm["r_th_dc_k_w"]
    assert pwm["within_soa"] is True
    assert pwm["provenance"]["conservation"]["passed"] is True


def test_foster_pulse_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="equal length"):
        solve_foster_pulse_soa(FosterPulseSoaSpec(r_stages_k_w=(1.0,)))
    with pytest.raises(ValueError, match="pulse_width <= period"):
        solve_foster_pulse_soa(FosterPulseSoaSpec(pulse_width_s=0.02, period_s=0.01))
