"""Tests for op-amp capacitive-load stability, phase margin & R_iso solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.opamp_stability_cload import (
    OpampStabilitySpec,
    analyze_opamp_cload_stability,
)


def test_unloaded_pm_matches_spec_and_riso_restores_stability() -> None:
    unloaded = analyze_opamp_cload_stability(
        OpampStabilitySpec(c_load_pf=0.0, open_loop_pm_deg=65.0)
    )
    assert unloaded["bode_confidence"] == "verified"
    assert unloaded["phase_margin_deg"] == pytest.approx(65.0, abs=0.5)

    loaded = analyze_opamp_cload_stability(OpampStabilitySpec(c_load_pf=2000.0, r_iso_ohm=0.0))
    assert loaded["phase_margin_deg"] < unloaded["phase_margin_deg"]
    assert loaded["r_iso_rec_ohm"] > 0.0

    fixed = analyze_opamp_cload_stability(
        OpampStabilitySpec(c_load_pf=2000.0, r_iso_ohm=loaded["r_iso_rec_ohm"])
    )
    assert fixed["phase_margin_deg"] >= 44.8


def test_opamp_invalid_inputs_raise() -> None:
    with pytest.raises(ValueError):
        analyze_opamp_cload_stability(OpampStabilitySpec(gbw_mhz=0.0))
    with pytest.raises(ValueError):
        analyze_opamp_cload_stability(OpampStabilitySpec(noise_gain=0.5))
