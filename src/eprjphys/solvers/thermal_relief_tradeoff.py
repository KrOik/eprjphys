"""Thermal-relief spoke vs solid-flood electro-thermal & solderability tradeoff solver.

Compares ``solid`` annular connection against ``4-spoke``, ``3-spoke``, and ``2-spoke``
thermal-relief bridges connecting a pad to a copper plane:
- Solid annular-ring resistance: ``R = (rho(T) / (2*pi*t)) * ln(r_out / r_in)``
- Spoke-bridge resistance: ``R = rho(T) * g / (n_spokes * w_spoke * t)``
- Self-heating fixed-point solve using IEC 60028 copper resistivity ``rho(T)``
- Adiabatic spoke fusing withstand via ``copper_fusing.i2t_withstand_a2s``
- Soldering thermal-relief conductance ratio ``G_spokes / G_solid``
"""

from __future__ import annotations

import math
from typing import Any

from eprjphys.solvers.analytical import copper_resistivity
from eprjphys.solvers.copper_fusing import i2t_withstand_a2s
from eprjphys.solvers.multiphysics_core import (
    CU_MAX_TEMP_C,
    PhysicsProvenance,
    copper_thermal_conductivity,
    validate_positive_finite,
)


def _solve_option(
    *,
    label: str,
    spoke_count: int | None,
    r_in_mm: float,
    r_out_mm: float,
    gap_mm: float,
    spoke_width_mm: float,
    thickness_mm: float,
    current_a: float,
    ambient_c: float,
    r_th_plane_k_w: float,
    max_temp_c: float,
) -> dict[str, Any]:
    t_m = thickness_mm * 1.0e-3
    if spoke_count is None:
        geom_factor = math.log(r_out_mm / r_in_mm) / (2.0 * math.pi * t_m)
        area_mm2 = math.pi * (r_out_mm + r_in_mm) * thickness_mm
        cross_area_m2 = area_mm2 * 1.0e-6
        k_geom = (2.0 * math.pi * t_m) / math.log(r_out_mm / r_in_mm)
    else:
        geom_factor = (gap_mm * 1.0e-3) / (float(spoke_count) * spoke_width_mm * 1.0e-3 * t_m)
        area_mm2 = float(spoke_count) * spoke_width_mm * thickness_mm
        cross_area_m2 = area_mm2 * 1.0e-6
        k_geom = cross_area_m2 / (gap_mm * 1.0e-3)

    temp_c = ambient_c
    converged = False
    for _ in range(40):
        rho = float(copper_resistivity(min(max(temp_c, -55.0), CU_MAX_TEMP_C)))
        r_elec = rho * geom_factor
        loss_w = current_a * current_a * r_elec
        k_cu = float(copper_thermal_conductivity(min(max(temp_c, -55.0), CU_MAX_TEMP_C)))
        g_gap_w_k = k_cu * k_geom
        r_th_eff = r_th_plane_k_w + 1.0 / max(g_gap_w_k, 1.0e-12)
        t_next = ambient_c + loss_w * r_th_eff
        if t_next > CU_MAX_TEMP_C:
            temp_c = CU_MAX_TEMP_C
            break
        if abs(t_next - temp_c) < 1.0e-5:
            temp_c = t_next
            converged = True
            break
        temp_c = 0.5 * (temp_c + t_next)

    rho_f = float(copper_resistivity(min(max(temp_c, -55.0), CU_MAX_TEMP_C)))
    r_elec = rho_f * geom_factor
    v_drop_mv = current_a * r_elec * 1.0e3
    loss_mw = current_a * current_a * r_elec * 1.0e3
    j_a_mm2 = current_a / area_mm2
    k_cu_f = float(copper_thermal_conductivity(min(max(temp_c, -55.0), CU_MAX_TEMP_C)))
    g_gap_w_k = k_cu_f * k_geom
    i2t_limit = i2t_withstand_a2s(area_mm2, ambient_c=ambient_c)
    passed = bool(converged and temp_c <= max_temp_c)

    return {
        "option": label,
        "spoke_count": spoke_count,
        "effective_copper_area_mm2": float(area_mm2),
        "r_elec_mohm": float(r_elec * 1.0e3),
        "ir_drop_mv": float(v_drop_mv),
        "loss_mw": float(loss_mw),
        "current_density_a_mm2": float(j_a_mm2),
        "temp_c": float(temp_c),
        "g_thermal_gap_w_k": float(g_gap_w_k),
        "i2t_withstand_a2s": float(i2t_limit),
        "converged": converged,
        "passed": passed,
    }


def evaluate_thermal_relief_tradeoff(
    *,
    pad_diameter_mm: float = 1.2,
    antipad_gap_mm: float = 0.35,
    spoke_width_mm: float = 0.30,
    copper_thickness_mm: float = 0.035,
    current_a: float = 3.0,
    ambient_c: float = 25.0,
    r_th_plane_k_w: float = 25.0,
    max_temp_c: float = 105.0,
) -> dict[str, Any]:
    """Compare solid flood vs 4/3/2-spoke thermal relief bridges."""
    d_pad = validate_positive_finite(pad_diameter_mm, "pad_diameter_mm")
    gap = validate_positive_finite(antipad_gap_mm, "antipad_gap_mm")
    w_sp = validate_positive_finite(spoke_width_mm, "spoke_width_mm")
    t_cu = validate_positive_finite(copper_thickness_mm, "copper_thickness_mm")
    i_a = validate_positive_finite(current_a, "current_a")
    r_th_p = validate_positive_finite(r_th_plane_k_w, "r_th_plane_k_w")
    if not (math.isfinite(ambient_c) and -55.0 <= ambient_c < max_temp_c <= CU_MAX_TEMP_C):
        raise ValueError("Require -55 <= ambient_c < max_temp_c <= 250")

    r_in = 0.5 * d_pad
    r_out = r_in + gap

    options: list[dict[str, Any]] = []
    for label, cnt in (("solid", None), ("4-spoke", 4), ("3-spoke", 3), ("2-spoke", 2)):
        options.append(
            _solve_option(
                label=label,
                spoke_count=cnt,
                r_in_mm=r_in,
                r_out_mm=r_out,
                gap_mm=gap,
                spoke_width_mm=w_sp,
                thickness_mm=t_cu,
                current_a=i_a,
                ambient_c=ambient_c,
                r_th_plane_k_w=r_th_p,
                max_temp_c=max_temp_c,
            )
        )

    g_solid = options[0]["g_thermal_gap_w_k"]
    for row in options:
        row["solderability_ratio"] = float(row["g_thermal_gap_w_k"] / max(g_solid, 1.0e-12))

    # Prefer lightest thermal-relief spoke count that still passes temp limit.
    passing_spokes = [r for r in options[1:] if r["passed"]]
    if passing_spokes:
        recommended = min(passing_spokes, key=lambda r: r["solderability_ratio"])["option"]
    elif options[0]["passed"]:
        recommended = "solid"
    else:
        recommended = "increase_copper_or_pad"

    provenance = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Annular_Ring_vs_Parallel_Spoke_ElectroThermal_Bridge",
        material_basis="iec_60028_copper_plus_user_rth",
        validity_bounds=(
            f"pad_d={d_pad} mm, gap={gap} mm, spoke_w={w_sp} mm, I={i_a} A",
            "Ignores current-crowding corner peaks at spoke-to-pad junctions",
        ),
        failure_conditions=(
            "Severe spoke crowding or solder-voiding degrades actual current capacity",
        ),
        confidence_level="screen_only",
    ).to_dict()

    return {
        "model_basis": "analytical",
        "confidence_level": "screen_only",
        "recommended_option": recommended,
        "pad_diameter_mm": d_pad,
        "antipad_gap_mm": gap,
        "spoke_width_mm": w_sp,
        "current_a": i_a,
        "options": options,
        "provenance": provenance,
    }


__all__ = ["evaluate_thermal_relief_tradeoff"]
