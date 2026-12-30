"""Tests for real 3D FEM via-fill electro-thermal comparison."""

from __future__ import annotations

from eprjphys.solvers.via_fill_thermal import compare_via_fill_3d


def test_via_fill_3d_conservation_and_ordering() -> None:
    res = compare_via_fill_3d(
        drill_mm=0.30, plating_mm=0.025, board_thickness_mm=1.6, current_a=4.0, refinement=1
    )
    assert res["confidence_level"] == "verified"
    by_name = {r["fill"]: r for r in res["fills"]}
    assert len(by_name) == 5
    for row in by_name.values():
        assert row["conservation_passed"] is True
        assert row["kcl_rel"] < 1e-6
        assert row["energy_rel"] < 1e-6
        assert row["thermal_balance_rel"] < 1e-6

    cu = by_name["solid_cu_vippo"]
    solder = by_name["solder_fill"]
    air = by_name["open_air"]
    assert cu["hot_resistance_mohm"] < solder["hot_resistance_mohm"] < air["hot_resistance_mohm"]
    assert cu["peak_via_temp_c"] < solder["peak_via_temp_c"] < air["peak_via_temp_c"]
    assert (
        cu["axial_conductance_w_k"]
        > solder["axial_conductance_w_k"]
        > air["axial_conductance_w_k"]
    )
    assert res["recommended_fill"] == "solid_cu_vippo"
