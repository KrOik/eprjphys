"""Real 3D FEM comparison of PCB via-fill materials (air, epoxy, Ag-epoxy, solder, Cu).

Calls ``via_fem_3d.solve_multilayer_via(..., coupled_thermal=True)`` directly across
five physical fill presets spanning open PTH air-fill to solid copper VIPPO, reporting
cold/hot resistance, self-heated peak barrel temperature, and full 3D conservation audits.
"""

from __future__ import annotations

import math
from typing import Any

from eprjphys.solvers.analytical import copper_resistivity
from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite
from eprjphys.solvers.via_fem_3d import (
    MultilayerViaSection,
    ViaLayerConfig,
    solve_multilayer_via,
)

# Validated within via_fem_3d bounds: fill_sigma == 0 or [1e2, 1e8] S/m;
# fill_k == 0 or [0.05, 500.0] W/(m*K).
VIA_FILL_PRESETS: dict[str, dict[str, float]] = {
    "open_air": {"fill_sigma_s_per_m": 0.0, "fill_k_w_per_mk": 0.0},
    "resin_epoxy_plug": {"fill_sigma_s_per_m": 0.0, "fill_k_w_per_mk": 0.25},
    "conductive_ag_epoxy": {"fill_sigma_s_per_m": 5.0e5, "fill_k_w_per_mk": 10.0},
    "solder_fill": {"fill_sigma_s_per_m": 7.0e6, "fill_k_w_per_mk": 50.0},
    "solid_cu_vippo": {"fill_sigma_s_per_m": 5.8e7, "fill_k_w_per_mk": 385.0},
}


def compare_via_fill_3d(
    *,
    drill_mm: float = 0.30,
    plating_mm: float = 0.025,
    pad_mm: float = 0.60,
    board_thickness_mm: float = 1.60,
    copper_thickness_mm: float = 0.035,
    current_a: float = 3.0,
    ambient_c: float = 25.0,
    h_conv_w_per_m2k: float = 15.0,
    refinement: int = 1,
) -> dict[str, Any]:
    """Compare five PTH/VIPPO fill materials using coupled 3D cylindrical Q1 FEM."""
    d_mm = validate_positive_finite(drill_mm, "drill_mm")
    p_mm = validate_positive_finite(plating_mm, "plating_mm")
    pd_mm = validate_positive_finite(pad_mm, "pad_mm")
    h_mm = validate_positive_finite(board_thickness_mm, "board_thickness_mm")
    t_cu = validate_positive_finite(copper_thickness_mm, "copper_thickness_mm")
    i_a = validate_positive_finite(current_a, "current_a")
    if 2.0 * p_mm >= d_mm:
        raise ValueError("2 * plating_mm must be smaller than drill_mm")
    if h_mm <= 2.0 * t_cu:
        raise ValueError("board_thickness_mm must exceed 2 * copper_thickness_mm")

    sigma_cu = 1.0 / float(copper_resistivity(ambient_c))
    gap_mm = h_mm - 2.0 * t_cu
    layers = (
        ViaLayerConfig("L1", t_cu, sigma_cu, has_pad=True, full_plane=True),
        ViaLayerConfig("L2", t_cu, sigma_cu, has_pad=True, full_plane=True),
    )

    rows: list[dict[str, Any]] = []
    all_verified = True
    for fill_name, props in VIA_FILL_PRESETS.items():
        sec = MultilayerViaSection(
            drill_mm=d_mm,
            plating_mm=p_mm,
            pad_mm=pd_mm,
            barrel_s_m=sigma_cu,
            layers=layers,
            dielectric_gaps_mm=(gap_mm,),
            fill_sigma_s_per_m=props["fill_sigma_s_per_m"],
            fill_k_w_per_mk=props["fill_k_w_per_mk"],
        )
        res = solve_multilayer_via(
            sec,
            current_a=i_a,
            refinement=int(refinement),
            coupled_thermal=True,
            thermal_model="network",
            ambient_temp_c=float(ambient_c),
            h_conv_w_per_m2k=float(h_conv_w_per_m2k),
            thermal_outer_radius_mm=8.0,
            fields=False,
        )
        th_bal = float(res["thermal"]["thermal_balance_rel"])
        kcl_rel = float(res["kcl_rel"])
        en_rel = float(res["energy_rel"])
        ok = kcl_rel < 1.0e-6 and en_rel < 1.0e-6 and th_bal < 1.0e-6
        all_verified = all_verified and ok

        # Equivalent axial thermal conductance of filled barrel (W/K).
        r_out = 0.5 * d_mm * 1.0e-3
        r_in = r_out - p_mm * 1.0e-3
        a_shell = math.pi * (r_out * r_out - r_in * r_in)
        a_core = math.pi * r_in * r_in
        g_axial = (385.0 * a_shell + props["fill_k_w_per_mk"] * a_core) / (h_mm * 1.0e-3)

        rows.append(
            {
                "fill": fill_name,
                "fill_sigma_s_per_m": props["fill_sigma_s_per_m"],
                "fill_k_w_per_mk": props["fill_k_w_per_mk"],
                "cold_resistance_mohm": float(res["cold_resistance_ohm"] * 1.0e3),
                "hot_resistance_mohm": float(res["hot_resistance_ohm"] * 1.0e3),
                "peak_via_temp_c": float(res["peak_via_temp_c"]),
                "delta_t_via_k": float(res["delta_t_via_k"]),
                "axial_conductance_w_k": float(g_axial),
                "kcl_rel": kcl_rel,
                "energy_rel": en_rel,
                "thermal_balance_rel": th_bal,
                "conservation_passed": ok,
            }
        )

    best_fill = min(rows, key=lambda r: r["peak_via_temp_c"])["fill"]
    conf = "verified" if all_verified else "screen_only"
    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_Cylindrical_Q1_ElectroThermal_FEM_Via_Fill_Sweep",
        material_basis="user_override_plus_fill_presets",
        validity_bounds=(
            f"drill_mm={d_mm}, plating_mm={p_mm}, current_a={i_a}, refinement={refinement}",
            f"all_conservation_passed={all_verified}",
        ),
        failure_conditions=(
            "Voids inside resin/solder/Ag-epoxy fills reduce effective conductivity",
        ),
        confidence_level=conf,
    ).to_dict()

    return {
        "model_basis": "numerical",
        "confidence_level": conf,
        "recommended_fill": best_fill,
        "drill_mm": d_mm,
        "plating_mm": p_mm,
        "current_a": i_a,
        "ambient_c": float(ambient_c),
        "fills": rows,
        "provenance": provenance,
    }


__all__ = ["VIA_FILL_PRESETS", "compare_via_fill_3d"]
