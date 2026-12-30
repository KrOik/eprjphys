"""Tests for pcb_moisture_caf_life Fickian diffusion solver (Wave 178)."""

import pytest

from eprjphys.solvers.pcb_moisture_caf_life import MoistureCafSpec, solve_pcb_moisture_caf


def test_fickian_analytical_match_and_caf_scaling() -> None:
    res = solve_pcb_moisture_caf(MoistureCafSpec())
    assert res["diffusion_confidence"] == "verified"
    assert res["uptake_err_pct"] < 1.0

    hv = solve_pcb_moisture_caf(MoistureCafSpec(bias_v=48.0))
    assert hv["caf_mttf_hours"] < res["caf_mttf_hours"]


def test_invalid_moisture_spec_rejected() -> None:
    with pytest.raises(ValueError):
        solve_pcb_moisture_caf(MoistureCafSpec(rh_pct=150.0))
