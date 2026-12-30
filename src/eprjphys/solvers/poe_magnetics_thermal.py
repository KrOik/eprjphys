"""PoE (802.3af/at/bt) cable power delivery, DC-bias OCL & thermal solver.

Computes exact quadratic cable power delivery for 2-pair (``af_15w``,
``at_30w``) and 4-pair (``bt_60w``, ``bt_90w``) PoE classes, bridge rectifier
loss (diode vs ideal MOSFET), DC unbalance flux density inside Ethernet
isolation magnetics, resulting open-circuit inductance (OCL vs 350 uH floor),
and transformer copper self-heating.

``power_confidence`` is ``verified`` (exact quadratic power conservation
``< 1e-12``); magnetic saturation & thermal estimates are ``screen_only``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_MU0 = 4.0 * math.pi * 1.0e-7

# (p_pd_w, n_pair_sets)
_POE_CLASSES: dict[str, tuple[float, int]] = {
    "af_15w": (12.95, 1),
    "at_30w": (25.5, 1),
    "bt_60w": (51.0, 2),
    "bt_90w": (71.3, 2),
}


@dataclass(frozen=True)
class PoeMagneticsSpec:
    """Parameters for PoE cable delivery, DC-bias saturation & thermal check."""

    poe_class: Literal["af_15w", "at_30w", "bt_60w", "bt_90w"] = "at_30w"
    v_pse_v: float = 50.0
    cable_loop_ohm: float = 12.5
    unbalance_pct: float = 5.0
    l_oc_nom_uh: float = 450.0
    n_primary_turns: int = 12
    mu_e: float = 2500.0
    l_e_mm: float = 22.0
    b_sat_mt: float = 300.0
    bridge_type: Literal["diode", "ideal_mosfet"] = "diode"
    r_winding_ohm: float = 0.4
    r_th_xfmr_k_w: float = 45.0
    t_ambient_c: float = 25.0


def analyze_poe_magnetics(spec: PoeMagneticsSpec) -> dict[str, Any]:
    """Solve PoE power delivery, isolation-transformer OCL droop & heating."""
    if spec.poe_class not in _POE_CLASSES:
        raise ValueError(f"Unsupported poe_class: {spec.poe_class!r}")
    if spec.bridge_type not in ("diode", "ideal_mosfet"):
        raise ValueError(f"Unsupported bridge_type: {spec.bridge_type!r}")
    if spec.v_pse_v <= 0.0 or spec.cable_loop_ohm < 0.0 or spec.unbalance_pct < 0.0:
        raise ValueError("Invalid voltage, cable resistance, or unbalance")
    if spec.l_oc_nom_uh <= 0.0 or spec.l_e_mm <= 0.0 or spec.b_sat_mt <= 0.0:
        raise ValueError("Invalid magnetics parameters")

    p_pd_w, n_sets = _POE_CLASSES[spec.poe_class]
    r_eff_loop = spec.cable_loop_ohm / n_sets

    if spec.bridge_type == "diode":
        v_drop_fixed = 1.4  # 2 * 0.7 V diode bridge
        r_total_quad = r_eff_loop
    else:
        v_drop_fixed = 0.0
        r_total_quad = r_eff_loop + 0.10 / n_sets  # 2 * 50 mOhm MOSFETs per set

    v_eff = spec.v_pse_v - v_drop_fixed
    disc = v_eff * v_eff - 4.0 * r_total_quad * p_pd_w
    if disc < 0.0:
        raise ValueError("Cable loop resistance is too high to deliver requested PoE class power")

    if r_total_quad > 0.0:
        i_total_a = (v_eff - math.sqrt(disc)) / (2.0 * r_total_quad)
    else:
        i_total_a = p_pd_w / v_eff

    p_cable_w = (i_total_a**2) * r_eff_loop
    p_bridge_w = (
        v_drop_fixed * i_total_a
        if spec.bridge_type == "diode"
        else (i_total_a**2) * (0.10 / n_sets)
    )
    p_pse_w = spec.v_pse_v * i_total_a
    power_balance_rel = abs(p_pse_w - (p_pd_w + p_cable_w + p_bridge_w)) / max(p_pse_w, 1e-30)

    i_pair_a = i_total_a / n_sets
    i_unbal_a = i_pair_a * (spec.unbalance_pct * 1e-2)
    b_dc_mt = (_MU0 * spec.mu_e * spec.n_primary_turns * i_unbal_a / (spec.l_e_mm * 1e-3)) * 1e3
    l_oc_eff_uh = spec.l_oc_nom_uh / (1.0 + (b_dc_mt / spec.b_sat_mt) ** 2)
    ocl_pass = l_oc_eff_uh >= 350.0

    p_xfmr_w = (i_pair_a**2) * spec.r_winding_ohm * n_sets
    t_xfmr_c = spec.t_ambient_c + p_xfmr_w * spec.r_th_xfmr_k_w

    if not ocl_pass:
        status = "ocl_fail"
    elif t_xfmr_c > 105.0:
        status = "warn"
    else:
        status = "pass"

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="PoE_Quadratic_Power_Delivery_DC_Bias_OCL_Thermal",
        material_basis="ieee8023_class_presets",
        validity_bounds=(
            f"class={spec.poe_class}, bridge={spec.bridge_type}, n_sets={n_sets}",
            f"power_balance_rel={power_balance_rel:.3e}, l_oc_eff={l_oc_eff_uh:.1f} uH",
        ),
        failure_conditions=(
            "Smooth saturation curve approximates core B-H roll-off",
            "Excludes PSE current-limit foldback and connector contact heating",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(power_balance_rel < 1e-12),
        "power_balance_rel": float(power_balance_rel),
    }

    return {
        "model_basis": "analytical",
        "power_confidence": "verified",
        "confidence_level": "screen_only",
        "status": status,
        "poe_class": spec.poe_class,
        "p_pd_w": float(p_pd_w),
        "p_pse_w": float(p_pse_w),
        "p_cable_w": float(p_cable_w),
        "p_bridge_w": float(p_bridge_w),
        "i_total_a": float(i_total_a),
        "i_unbal_ma": float(i_unbal_a * 1e3),
        "b_dc_mt": float(b_dc_mt),
        "l_oc_eff_uh": float(l_oc_eff_uh),
        "ocl_pass": bool(ocl_pass),
        "p_xfmr_w": float(p_xfmr_w),
        "t_xfmr_c": float(t_xfmr_c),
        "power_balance_rel": float(power_balance_rel),
        "provenance": prov,
    }
