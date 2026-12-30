"""Tests for BMS parallel cell-bank electro-thermal current-sharing solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.bms_cell_thermal import BmsPackSpec, solve_bms_cell_thermal


def test_zero_bus_equal_sharing_and_conservation() -> None:
    res = solve_bms_cell_thermal(
        BmsPackSpec(
            n_parallel=4,
            total_current_a=40.0,
            topology="c_config",
            r_cell_mohm=15.0,
            r_bus_mohm=0.0,
        )
    )
    assert res["converged"] is True
    assert res["confidence_level"] == "screen_only"
    assert res["kcl_rel"] < 1e-12
    assert res["power_balance_rel"] < 1e-11
    assert res["thermal_balance_rel"] < 1e-10
    for c in res["cells"]:
        assert c["current_a"] == pytest.approx(10.0, rel=1e-9)


def test_z_config_beats_c_config_sharing() -> None:
    c_res = solve_bms_cell_thermal(
        BmsPackSpec(n_parallel=6, total_current_a=90.0, topology="c_config", r_bus_mohm=0.8)
    )
    z_res = solve_bms_cell_thermal(
        BmsPackSpec(n_parallel=6, total_current_a=90.0, topology="z_config", r_bus_mohm=0.8)
    )
    assert c_res["converged"] is True
    assert z_res["converged"] is True
    assert c_res["kcl_rel"] < 1e-12
    assert z_res["kcl_rel"] < 1e-12
    assert c_res["thermal_balance_rel"] < 1e-10
    assert z_res["thermal_balance_rel"] < 1e-10
    assert z_res["i_imbalance_pct"] < c_res["i_imbalance_pct"]
    assert z_res["delta_t_spread_k"] < c_res["delta_t_spread_k"]


def test_invalid_inputs_raise() -> None:
    with pytest.raises(ValueError):
        solve_bms_cell_thermal(BmsPackSpec(n_parallel=1))
    with pytest.raises(ValueError):
        solve_bms_cell_thermal(BmsPackSpec(r_cell_mohm=0.0))
