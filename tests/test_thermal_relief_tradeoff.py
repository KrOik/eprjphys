"""Tests for thermal-relief spoke vs solid-flood electro-thermal tradeoff solver."""

from __future__ import annotations

import math

from eprjphys.solvers.thermal_relief_tradeoff import evaluate_thermal_relief_tradeoff


def test_ordering_and_spoke_scaling_ratios() -> None:
    res = evaluate_thermal_relief_tradeoff(
        pad_diameter_mm=1.2,
        antipad_gap_mm=0.35,
        spoke_width_mm=0.30,
        copper_thickness_mm=0.035,
        current_a=2.0,
    )
    by_opt = {r["option"]: r for r in res["options"]}
    solid, s4, s3, s2 = by_opt["solid"], by_opt["4-spoke"], by_opt["3-spoke"], by_opt["2-spoke"]

    assert solid["r_elec_mohm"] < s4["r_elec_mohm"] < s3["r_elec_mohm"] < s2["r_elec_mohm"]
    assert (
        solid["g_thermal_gap_w_k"]
        > s4["g_thermal_gap_w_k"]
        > s3["g_thermal_gap_w_k"]
        > s2["g_thermal_gap_w_k"]
    )
    assert math.isclose(
        s2["current_density_a_mm2"], 2.0 * s4["current_density_a_mm2"], rel_tol=1e-9
    )
    assert math.isclose(s4["i2t_withstand_a2s"], 4.0 * s2["i2t_withstand_a2s"], rel_tol=1e-9)
    assert s2["solderability_ratio"] < s4["solderability_ratio"] < 1.0
    assert res["confidence_level"] == "screen_only"
