"""Tests for conducted EMI CMC & pi-filter insertion-loss + earth-leakage solver."""

from __future__ import annotations

import math

from eprjphys.solvers.emi_filter_cmc import EmiFilterSpec, analyze_emi_cmc_filter


def test_emi_filter_passivity_reciprocity_and_leakage_identity() -> None:
    spec = EmiFilterSpec(
        l_cm_mh=2.0, c_y_nf=2.2, c_x1_uf=0.22, c_x2_uf=0.22, v_mains_rms=230.0, f_mains_hz=50.0
    )
    res = analyze_emi_cmc_filter(spec)
    assert res["passive"] is True and res["reciprocal"] is True
    assert res["confidence_level"] == "verified"
    assert res["max_singular_value"] <= 1.0 + 1e-9
    assert res["max_reciprocity_error"] <= 1e-9
    expected_leak_ma = 2.0 * math.pi * 50.0 * 230.0 * 2.2e-9 * 1.0e3
    assert math.isclose(res["i_leak_ma"], expected_leak_ma, rel_tol=1e-12)


def test_emi_filter_component_scaling() -> None:
    base = analyze_emi_cmc_filter(EmiFilterSpec(l_cm_mh=1.0, c_x1_uf=0.1, c_x2_uf=0.1))
    big_cm = analyze_emi_cmc_filter(EmiFilterSpec(l_cm_mh=4.0, c_x1_uf=0.1, c_x2_uf=0.1))
    big_dm = analyze_emi_cmc_filter(EmiFilterSpec(l_cm_mh=1.0, c_x1_uf=0.47, c_x2_uf=0.47))
    assert big_cm["il_cm_1mhz_db"] > base["il_cm_1mhz_db"]
    assert big_dm["il_dm_1mhz_db"] > base["il_dm_1mhz_db"]
