"""Tests for solder-mask & conformal-coating impedance/thermal shift solver."""

from __future__ import annotations

import math

from eprjphys.solvers.soldermask_coating_effect import (
    evaluate_soldermask_coating_effect,
)


def test_zero_mask_and_coating_identity() -> None:
    res = evaluate_soldermask_coating_effect(
        soldermask_thickness_um=0.0,
        coating_type="none",
        coating_thickness_um=0.0,
        h_conv_w_m2k=12.0,
    )
    assert math.isclose(res["delta_z0_ohm"], 0.0, abs_tol=1e-12)
    assert math.isclose(res["delta_delay_ps_cm"], 0.0, abs_tol=1e-12)
    assert math.isclose(res["h_eff_w_m2k"], 12.0, rel_tol=1e-12)
    assert math.isclose(res["cooling_penalty_pct"], 0.0, abs_tol=1e-12)


def test_coating_lowers_impedance_and_convection_monotonically() -> None:
    bare = evaluate_soldermask_coating_effect(
        soldermask_thickness_um=0.0, coating_type="none", coating_thickness_um=0.0
    )
    sm = evaluate_soldermask_coating_effect(
        soldermask_thickness_um=20.0, coating_type="none", coating_thickness_um=0.0
    )
    cc_thin = evaluate_soldermask_coating_effect(
        soldermask_thickness_um=20.0, coating_type="parylene", coating_thickness_um=25.0
    )
    cc_thick = evaluate_soldermask_coating_effect(
        soldermask_thickness_um=20.0, coating_type="parylene", coating_thickness_um=200.0
    )
    assert bare["z0_coated_ohm"] > sm["z0_coated_ohm"] > cc_thin["z0_coated_ohm"]
    assert cc_thick["er_eff_coated"] > sm["er_eff_coated"] > bare["er_eff_bare"]
    assert (
        bare["h_eff_w_m2k"]
        > sm["h_eff_w_m2k"]
        > cc_thin["h_eff_w_m2k"]
        > cc_thick["h_eff_w_m2k"]
    )
    assert cc_thick["confidence_level"] == "screen_only"
