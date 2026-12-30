"""Tests for 3-tier PDN time-domain load-step droop & recovery solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.power_integrity_droop import PdnDroopSpec, simulate_pdn_load_step


def test_more_mlcc_reduces_droop_and_kcl_exact() -> None:
    small = simulate_pdn_load_step(
        PdnDroopSpec(c_cer_f=10.0e-6, esl_cer_h=0.5e-9, i_step_a=6.0)
    )
    large = simulate_pdn_load_step(
        PdnDroopSpec(c_cer_f=100.0e-6, esl_cer_h=0.05e-9, i_step_a=6.0)
    )
    assert small["max_kcl_residual_a"] < 1.0e-12
    assert large["max_kcl_residual_a"] < 1.0e-12
    assert large["max_droop_v"] < small["max_droop_v"]


def test_zero_step_stays_exact_dc_equilibrium() -> None:
    res = simulate_pdn_load_step(PdnDroopSpec(i_base_a=1.0, i_step_a=0.0))
    assert res["max_droop_v"] < 1.0e-12
    assert res["max_overshoot_v"] < 1.0e-12
    assert res["passed"] is True


def test_validation_guards() -> None:
    with pytest.raises(ValueError, match="v_nom_v"):
        PdnDroopSpec(v_nom_v=-1.0)
    with pytest.raises(ValueError, match="esr_cer_ohm"):
        PdnDroopSpec(esr_cer_ohm=-0.01)
