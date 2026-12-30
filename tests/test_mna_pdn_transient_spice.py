"""Tests for mna_pdn_transient_spice solver (Wave 156)."""

import pytest

from eprjphys.solvers.mna_pdn_transient_spice import MnaPdnSpec, solve_mna_pdn_transient


def test_dc_match_kcl_residual_and_droop() -> None:
    res = solve_mna_pdn_transient(MnaPdnSpec())
    assert res["confidence_level"] == "verified"
    assert res["dc_err_v"] < 1e-12
    assert res["max_kcl_res"] < 1e-11
    assert res["droop_mv"] > 0.0
    assert res["overshoot_mv"] >= 0.0
    assert len(res["waveform"]) > 20


def test_invalid_mna_spec_rejected() -> None:
    with pytest.raises(ValueError):
        solve_mna_pdn_transient(MnaPdnSpec(c_bulk_uf=0.0))
