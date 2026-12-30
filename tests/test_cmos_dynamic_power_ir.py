"""Unit tests for CMOS dynamic + exponential leakage thermal-runaway solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.cmos_dynamic_power_ir import (
    CmosRunawaySpec,
    analyze_cmos_thermal_runaway,
)


def test_cmos_runaway_stable_branch_closure() -> None:
    res = analyze_cmos_thermal_runaway(CmosRunawaySpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["runaway"] is False
    assert res["t_j_c"] is not None and res["t_j_c"] > 45.0
    assert res["p_total_w"] == pytest.approx(res["p_dyn_w"] + res["p_leak_w"], rel=1e-14)
    assert res["balance_err_k"] < 1e-11
    assert res["jac_crit_err"] < 1e-11
    assert res["provenance"]["conservation"]["passed"] is True


def test_cmos_runaway_bifurcation_triggers() -> None:
    base = analyze_cmos_thermal_runaway(CmosRunawaySpec())
    r_crit = base["r_th_crit_k_w"]
    over = analyze_cmos_thermal_runaway(CmosRunawaySpec(r_th_ja_k_w=r_crit * 1.05))
    assert over["runaway"] is True
    assert over["status"] == "thermal_runaway"
    assert over["t_j_c"] is None
    assert over["jac_crit_err"] < 1e-11


def test_cmos_runaway_voltage_monotonicity() -> None:
    low = analyze_cmos_thermal_runaway(CmosRunawaySpec(v_dd_v=0.8))
    high = analyze_cmos_thermal_runaway(CmosRunawaySpec(v_dd_v=1.0))
    assert high["p_dyn_w"] > low["p_dyn_w"]
    assert high["r_th_crit_k_w"] < low["r_th_crit_k_w"]


def test_cmos_runaway_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        analyze_cmos_thermal_runaway(CmosRunawaySpec(v_dd_v=0.0))
    with pytest.raises(ValueError):
        analyze_cmos_thermal_runaway(CmosRunawaySpec(r_th_ja_k_w=-1.0))
