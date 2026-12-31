"""Real-board closed-loop 3D thermal redesign advisor.

Loads a real ``.epro2`` / ``.eprj3`` / ``.kicad_pcb`` board or ``BoardGeometry``,
executes the baseline 3D anisotropic voxel FVM thermal solve
(``solve_board_voxel_3d_thermal``), identifies the peak hotspot voxel/location
and nearest component ``refdes``, then evaluates concrete engineering
modifications by **actually re-solving** the 3D voxel FVM:
1. Upgraded copper weight (``2 oz``: ``copper_thickness_scale=2.0`` at physical ``k_cu=385.0``).
2. Forced-air convection upgrade (``h_conv = 35 W/(m²·K)``).
3. Combined copper + forced-air upgrade.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from eprjphys.services.board_voxel_3d_case import resolve_board_input
from eprjphys.services.board_voxel_3d_mesh import solve_board_voxel_3d_thermal
from eprjphys.solvers.multiphysics_core import PhysicsProvenance


def run_board_thermal_redesign_advisor(
    board_path: str | Path | Any,
    *,
    nx: int = 16,
    ny: int = 16,
    power_w: float = 3.0,
    h_base_w_m2k: float = 18.0,
    h_top_w_m2k: float | None = None,
    h_bot_w_m2k: float | None = None,
    h_forced_w_m2k: float = 35.0,
    t_amb_c: float = 25.0,
    k_cu: float = 385.0,
    k_fr4_xy: float = 0.8,
    k_fr4_z: float = 0.35,
    component_powers_w: Mapping[str, float] | None = None,
    heat_sources: Sequence[Mapping[str, Any]] | None = None,
    demo_synthetic: bool | None = None,
    linear_tol: float = 1e-11,
    linear_max_iter: int = 1200,
    energy_rel_tol: float = 1e-10,
    memory_budget_mb: float = 2048.0,
    low_precision_opt_in: bool = False,
    board_sha256: str | None = None,
    board_filename: str | None = None,
    board_index: int = 0,
    material_basis: str = "nominal_assumed",
) -> dict[str, Any]:
    """Evaluate concrete 3D voxel redesign candidates and rank by peak ΔT reduction."""
    board, board_meta = resolve_board_input(
        board_path,
        board_sha256=board_sha256,
        board_filename=board_filename,
        board_index=board_index,
    )

    h_top_base = h_base_w_m2k if h_top_w_m2k is None else h_top_w_m2k
    h_bot_base = h_base_w_m2k if h_bot_w_m2k is None else h_bot_w_m2k

    requested_params = {
        "nx": nx,
        "ny": ny,
        "power_w": power_w,
        "h_base_w_m2k": h_base_w_m2k,
        "h_top_w_m2k": h_top_base,
        "h_bot_w_m2k": h_bot_base,
        "h_forced_w_m2k": h_forced_w_m2k,
        "t_amb_c": t_amb_c,
        "k_cu": k_cu,
        "k_fr4_xy": k_fr4_xy,
        "k_fr4_z": k_fr4_z,
        "component_powers_w": None if component_powers_w is None else dict(component_powers_w),
        "heat_sources": None if heat_sources is None else [dict(s) for s in heat_sources],
        "demo_synthetic": demo_synthetic,
        "memory_budget_mb": memory_budget_mb,
        "low_precision_opt_in": bool(low_precision_opt_in),
    }

    common_kw: dict[str, Any] = {
        "nx": nx,
        "ny": ny,
        "power_w": power_w,
        "t_amb_c": t_amb_c,
        "k_cu": k_cu,
        "k_fr4_xy": k_fr4_xy,
        "k_fr4_z": k_fr4_z,
        "component_powers_w": component_powers_w,
        "heat_sources": heat_sources,
        "demo_synthetic": demo_synthetic,
        "linear_tol": linear_tol,
        "linear_max_iter": linear_max_iter,
        "energy_rel_tol": energy_rel_tol,
        "memory_budget_mb": memory_budget_mb,
        "low_precision_opt_in": low_precision_opt_in,
        "board_sha256": board_meta["file_sha256"],
        "board_filename": board_meta["filename"],
        "board_index": board_index,
        "material_basis": material_basis,
    }

    base = solve_board_voxel_3d_thermal(
        board,
        h_conv_w_m2k=h_base_w_m2k,
        h_top_w_m2k=h_top_base,
        h_bot_w_m2k=h_bot_base,
        copper_thickness_scale=1.0,
        **common_kw,
    )
    hotspot_ref = base["hotspot_region"].get("nearest_refdes")
    has_heat = float(base["total_power_w"]) > 0.0

    cand_specs = [
        (
            "2oz_copper_spreading",
            {"copper_thickness_scale": 2.0, "h_conv_w_m2k": h_base_w_m2k, "h_top_w_m2k": h_top_base, "h_bot_w_m2k": h_bot_base},
        ),
        (
            "forced_air_35_w_m2k",
            {"copper_thickness_scale": 1.0, "h_conv_w_m2k": h_forced_w_m2k, "h_top_w_m2k": max(h_forced_w_m2k, h_top_base), "h_bot_w_m2k": max(h_forced_w_m2k, h_bot_base)},
        ),
        (
            "combined_2oz_forced_air",
            {"copper_thickness_scale": 2.0, "h_conv_w_m2k": h_forced_w_m2k, "h_top_w_m2k": max(h_forced_w_m2k, h_top_base), "h_bot_w_m2k": max(h_forced_w_m2k, h_bot_base)},
        ),
    ]
    candidates: list[dict[str, Any]] = []
    all_ok = bool(base["converged"] and base["energy_err_rel"] < energy_rel_tol)
    for label, kw in cand_specs:
        res = solve_board_voxel_3d_thermal(board, **common_kw, **kw)
        drop_k = float(base["t_max_voxel_c"] - res["t_max_voxel_c"])
        drop_ok = (drop_k > 0.0) if has_heat else (drop_k >= -1e-12)
        ok_c = bool(res["converged"] and res["energy_err_rel"] < energy_rel_tol and drop_ok)
        all_ok = all_ok and ok_c
        candidates.append(
            {
                "action": label,
                "t_max_c": float(res["t_max_voxel_c"]),
                "delta_t_reduction_k": drop_k,
                "energy_err_rel": float(res["energy_err_rel"]),
                "converged": bool(res["converged"]),
                "copper_thickness_scale": float(kw["copper_thickness_scale"]),
                "h_conv_w_m2k": float(kw["h_conv_w_m2k"]),
                "passed": ok_c,
            }
        )

    candidates.sort(key=lambda c: c["delta_t_reduction_k"], reverse=True)
    best = candidates[0]

    warnings = list(base.get("warnings") or [])
    conf_level = (
        "unverified"
        if not all_ok
        else ("screen_only" if base["source_mode"] == "demo_synthetic" or "low_precision_opt_in_applied" in warnings else "verified")
    )

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_Voxel_FVM_ClosedLoop_Thermal_Redesign_Sweep",
        material_basis=material_basis,
        validity_bounds=(
            f"base={base['t_max_voxel_c']:.1f}C -> best={best['t_max_c']:.1f}C "
            f"(-{best['delta_t_reduction_k']:.1f}K)",
            f"hotspot_ref={hotspot_ref or 'none'}",
        ),
        failure_conditions=(
            "2 oz copper modeled via 2x copper foil thickness (copper_thickness_scale=2.0) at k_cu=385 W/(m*K)",
        ),
        confidence_level=conf_level,
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(all_ok),
        "base_energy_err_rel": float(base["energy_err_rel"]),
    }

    return {
        "board": board_meta["filename"],
        "hotspot_voxel": base["peak_voxel"],
        "hotspot_mm": base["hotspot_mm"],
        "hotspot_region": base["hotspot_region"],
        "hotspot_refdes": hotspot_ref,
        "baseline_t_max_c": float(base["t_max_voxel_c"]),
        "baseline_energy_err_rel": float(base["energy_err_rel"]),
        "candidates": candidates,
        "recommended_action": best["action"],
        "max_reduction_k": best["delta_t_reduction_k"],
        "all_conservation_passed": bool(all_ok),
        "warnings": warnings,
        "requested_params": requested_params,
        "applied_params": dict(base["applied_params"]),
        "case_spec": base["case_spec"],
        "provenance": prov,
    }
