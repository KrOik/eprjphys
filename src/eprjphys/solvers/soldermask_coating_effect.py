"""Solder-mask and conformal-coating impedance & thermal blanket shift solver.

Reuses ``impedance.microstrip_z0_ohm`` and ``impedance.propagation_delay_ps`` to
compare bare, solder-mask-only, and solder-mask + conformal-coating microstrips,
and outputs the exact series thermal blanket resistance ``coating_top_m2k_per_w``
directly compatible with ``thermal_25d.ThermalMaterialProps``.
"""

from __future__ import annotations

import math
from typing import Any

from eprjphys.solvers.impedance import microstrip_z0_ohm, propagation_delay_ps
from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite

CONFORMAL_COATING_PRESETS: dict[str, dict[str, float]] = {
    "none": {"er": 1.0, "tan_d": 0.0, "k_w_mk": 1.0e9},
    "acrylic": {"er": 3.0, "tan_d": 0.02, "k_w_mk": 0.19},
    "silicone": {"er": 2.9, "tan_d": 0.005, "k_w_mk": 0.22},
    "urethane": {"er": 3.3, "tan_d": 0.03, "k_w_mk": 0.20},
    "parylene": {"er": 3.1, "tan_d": 0.001, "k_w_mk": 0.084},
    "epoxy": {"er": 3.8, "tan_d": 0.025, "k_w_mk": 0.25},
}


def evaluate_soldermask_coating_effect(
    *,
    width_mm: float = 0.20,
    height_mm: float = 0.12,
    thickness_mm: float = 0.035,
    er_sub: float = 4.3,
    soldermask_thickness_um: float = 20.0,
    soldermask_er: float = 3.8,
    soldermask_k_w_mk: float = 0.22,
    coating_type: str = "acrylic",
    coating_thickness_um: float = 50.0,
    h_conv_w_m2k: float = 10.0,
) -> dict[str, Any]:
    """Evaluate bare vs solder-mask vs conformal-coating impedance & thermal shift."""
    w_mm = validate_positive_finite(width_mm, "width_mm")
    h_mm = validate_positive_finite(height_mm, "height_mm")
    t_mm = validate_positive_finite(thickness_mm, "thickness_mm")
    er_s = validate_positive_finite(er_sub, "er_sub")
    if er_s < 1.0:
        raise ValueError("er_sub must be >= 1.0")
    if not (math.isfinite(soldermask_thickness_um) and soldermask_thickness_um >= 0.0):
        raise ValueError("soldermask_thickness_um must be finite and >= 0")
    validate_positive_finite(soldermask_er, "soldermask_er")
    validate_positive_finite(soldermask_k_w_mk, "soldermask_k_w_mk")
    if not (math.isfinite(coating_thickness_um) and coating_thickness_um >= 0.0):
        raise ValueError("coating_thickness_um must be finite and >= 0")
    h_conv = validate_positive_finite(h_conv_w_m2k, "h_conv_w_m2k")

    preset_key = str(coating_type or "none").strip().lower()
    if preset_key not in CONFORMAL_COATING_PRESETS:
        raise ValueError(
            f"Unknown coating_type {coating_type!r}; "
            f"choose from {sorted(CONFORMAL_COATING_PRESETS)}"
        )
    cc_props = CONFORMAL_COATING_PRESETS[preset_key]

    z0_bare, er_bare = microstrip_z0_ohm(
        w_mm, h_mm, t_mm, er_s, include_soldermask=False, etch_factor=None
    )
    delay_bare_ps_cm = propagation_delay_ps(10.0, er_bare)

    t_sm_mm = float(soldermask_thickness_um) * 1.0e-3
    if t_sm_mm > 0.0:
        z0_sm, er_sm = microstrip_z0_ohm(
            w_mm,
            h_mm,
            t_mm,
            er_s,
            include_soldermask=True,
            soldermask_er=float(soldermask_er),
            soldermask_c1_mm=t_sm_mm,
            soldermask_c2_mm=t_sm_mm + t_mm * 0.5,
            etch_factor=None,
        )
    else:
        z0_sm, er_sm = z0_bare, er_bare
    delay_sm_ps_cm = propagation_delay_ps(10.0, er_sm)

    t_cc_mm = float(coating_thickness_um) * 1.0e-3 if preset_key != "none" else 0.0
    tot_coat_mm = t_sm_mm + t_cc_mm
    if tot_coat_mm > 0.0:
        # Thickness-weighted effective permittivity across mask + conformal coating.
        er_coat_eff = (t_sm_mm * float(soldermask_er) + t_cc_mm * cc_props["er"]) / tot_coat_mm
        z0_coated, er_coated = microstrip_z0_ohm(
            w_mm,
            h_mm,
            t_mm,
            er_s,
            include_soldermask=True,
            soldermask_er=er_coat_eff,
            soldermask_c1_mm=tot_coat_mm,
            soldermask_c2_mm=tot_coat_mm + t_mm * 0.5,
            etch_factor=None,
        )
    else:
        er_coat_eff = 1.0
        z0_coated, er_coated = z0_bare, er_bare
    delay_coated_ps_cm = propagation_delay_ps(10.0, er_coated)

    # Series thermal blanket resistance (m^2*K/W) directly usable in ThermalMaterialProps.
    r_sm_m2k_w = (float(soldermask_thickness_um) * 1.0e-6) / float(soldermask_k_w_mk)
    r_cc_m2k_w = (
        (float(coating_thickness_um) * 1.0e-6) / cc_props["k_w_mk"]
        if (t_cc_mm > 0.0 and preset_key != "none")
        else 0.0
    )
    r_coat_total = r_sm_m2k_w + r_cc_m2k_w
    h_eff = 1.0 / (1.0 / h_conv + r_coat_total)
    cooling_penalty_pct = 100.0 * (1.0 - h_eff / h_conv)

    delta_z0_ohm = z0_coated - z0_bare
    delta_z0_pct = 100.0 * delta_z0_ohm / z0_bare
    delta_delay_ps_cm = delay_coated_ps_cm - delay_bare_ps_cm

    provenance = PhysicsProvenance(
        model_basis="analytical",
        governing_equation=(
            "Hammerstad_Jensen_Coated_Microstrip_plus_1D_Series_Thermal_Blanket"
        ),
        material_basis="typical_coating_preset_plus_user_override",
        validity_bounds=(
            f"coating_type={preset_key}, t_sm_um={soldermask_thickness_um}, "
            f"t_cc_um={coating_thickness_um}",
            "Thickness-weighted coating permittivity approximation for thick overcoats",
        ),
        failure_conditions=(
            "Irregular meniscus/fillet thickness around fine-pitch leads alters local loading",
            "Material batch variations shift actual er and thermal conductivity",
        ),
        confidence_level="screen_only",
    ).to_dict()

    return {
        "model_basis": "analytical",
        "confidence_level": "screen_only",
        "coating_type": preset_key,
        "coating_er_eff": float(er_coat_eff),
        "z0_bare_ohm": float(z0_bare),
        "z0_soldermask_ohm": float(z0_sm),
        "z0_coated_ohm": float(z0_coated),
        "delta_z0_ohm": float(delta_z0_ohm),
        "delta_z0_pct": float(delta_z0_pct),
        "er_eff_bare": float(er_bare),
        "er_eff_soldermask": float(er_sm),
        "er_eff_coated": float(er_coated),
        "delay_bare_ps_cm": float(delay_bare_ps_cm),
        "delay_soldermask_ps_cm": float(delay_sm_ps_cm),
        "delay_coated_ps_cm": float(delay_coated_ps_cm),
        "delta_delay_ps_cm": float(delta_delay_ps_cm),
        "r_soldermask_m2k_per_w": float(r_sm_m2k_w),
        "r_coating_m2k_per_w": float(r_cc_m2k_w),
        "coating_top_m2k_per_w": float(r_coat_total),
        "h_conv_w_m2k": float(h_conv),
        "h_eff_w_m2k": float(h_eff),
        "cooling_penalty_pct": float(cooling_penalty_pct),
        "provenance": provenance,
    }


__all__ = ["CONFORMAL_COATING_PRESETS", "evaluate_soldermask_coating_effect"]
