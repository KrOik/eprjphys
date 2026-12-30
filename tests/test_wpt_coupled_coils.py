"""Tests for wpt_coupled_coils solver (Wave 142)."""

import pytest

from eprjphys.solvers.wpt_coupled_coils import WptCoilSpec, analyze_wpt_coupled_coils


def test_exact_kvl_and_power_conservation() -> None:
    res = analyze_wpt_coupled_coils(WptCoilSpec())
    assert res["kvl_res"] < 1e-12
    assert res["power_err_rel"] < 1e-12
    assert res["link_confidence"] == "verified"
    assert res["confidence_level"] == "screen_only"
    assert 0.0 < res["efficiency_pct"] <= res["eta_max_pct"] + 1e-9

    opt = analyze_wpt_coupled_coils(WptCoilSpec(r_load_ohm=res["r_load_opt_ohm"]))
    assert abs(opt["efficiency_pct"] - res["eta_max_pct"]) < 1e-9


def test_invalid_wpt_spec_rejected() -> None:
    with pytest.raises(ValueError):
        analyze_wpt_coupled_coils(WptCoilSpec(coupling_k=1.2))
