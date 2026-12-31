"""End-to-end STEP package contact + real-board 3D voxel thermal pipeline.

Connects real OpenCascade STEP footprint extraction
(``run_step_void_map_thermal_from_file``) directly in series with real-board
3D anisotropic voxel thermal resistance (``solve_board_voxel_3d_thermal``) to
evaluate the complete **Junction -> TIM/Solder (0% / 20% / 40% void) -> PCB -> Ambient**
thermal stack.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from eprjphys.services.board_voxel_3d_mesh import solve_board_voxel_3d_thermal
from eprjphys.services.step_contact import run_step_void_map_thermal_from_file
from eprjphys.solvers.multiphysics_core import PhysicsProvenance


def run_board_step_contact_pipeline(
    board_path: str | Path | Any,
    step_path: str | Path,
    *,
    power_w: float = 3.5,
    t_amb_c: float = 25.0,
    nx: int = 14,
    ny: int = 14,
    h_conv_w_m2k: float = 18.0,
    h_top_w_m2k: float | None = None,
    h_bot_w_m2k: float | None = None,
    k_cu: float = 385.0,
    k_fr4_xy: float = 0.8,
    k_fr4_z: float = 0.35,
    copper_thickness_scale: float = 1.0,
    component_powers_w: Mapping[str, float] | None = None,
    heat_sources: Sequence[Mapping[str, Any]] | None = None,
    demo_synthetic: bool | None = None,
    memory_budget_mb: float = 2048.0,
    low_precision_opt_in: bool = False,
    board_sha256: str | None = None,
    board_filename: str | None = None,
    board_index: int = 0,
) -> dict[str, Any]:
    """Run coupled Junction -> STEP TIM void stack -> 3D PCB voxel -> Ambient analysis."""
    requested_params = {
        "nx": nx,
        "ny": ny,
        "power_w": power_w,
        "t_amb_c": t_amb_c,
        "h_conv_w_m2k": h_conv_w_m2k,
        "k_cu": k_cu,
        "k_fr4_xy": k_fr4_xy,
        "k_fr4_z": k_fr4_z,
        "copper_thickness_scale": copper_thickness_scale,
        "component_powers_w": None if component_powers_w is None else dict(component_powers_w),
        "heat_sources": None if heat_sources is None else [dict(s) for s in heat_sources],
        "demo_synthetic": demo_synthetic,
        "memory_budget_mb": memory_budget_mb,
        "low_precision_opt_in": bool(low_precision_opt_in),
    }

    vox = solve_board_voxel_3d_thermal(
        board_path,
        nx=nx,
        ny=ny,
        power_w=power_w,
        h_conv_w_m2k=h_conv_w_m2k,
        h_top_w_m2k=h_top_w_m2k,
        h_bot_w_m2k=h_bot_w_m2k,
        t_amb_c=t_amb_c,
        k_cu=k_cu,
        k_fr4_xy=k_fr4_xy,
        k_fr4_z=k_fr4_z,
        copper_thickness_scale=copper_thickness_scale,
        component_powers_w=component_powers_w,
        heat_sources=heat_sources,
        demo_synthetic=demo_synthetic,
        memory_budget_mb=memory_budget_mb,
        low_precision_opt_in=low_precision_opt_in,
        board_sha256=board_sha256,
        board_filename=board_filename,
        board_index=board_index,
    )
    t_pcb_peak = float(vox["t_max_voxel_c"])
    p_eff = float(vox["total_power_w"])
    r_pcb_k_w = (t_pcb_peak - t_amb_c) / p_eff if p_eff > 0.0 else 0.0

    step_res = run_step_void_map_thermal_from_file(
        step_path, power_w=p_eff, void_fraction=0.2, t_sink_c=t_pcb_peak
    )
    t_j_0 = float(step_res["t_j_0pct_c"])
    t_j_20 = float(step_res["t_j_20pct_c"])
    t_j_40 = float(step_res["t_j_40pct_c"])
    monotone = (t_j_0 < t_j_20 < t_j_40) if p_eff > 0.0 else (t_j_0 <= t_j_20 <= t_j_40)

    max_err = max(float(vox["energy_err_rel"]), float(step_res["max_flux_err_rel"]))
    ok = bool(vox["converged"] and max_err < 1e-10 and monotone)

    warnings = list(vox.get("warnings") or [])
    conf_level = (
        "unverified"
        if not ok
        else ("screen_only" if vox["source_mode"] == "demo_synthetic" or "low_precision_opt_in_applied" in warnings else "verified")
    )

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="Series_STEP_VoidMap_3DFVM_to_RealBoard_Voxel_3DFVM",
        material_basis="step_brep_tim_stack_and_homogenized_real_pcb",
        validity_bounds=(
            f"Tj_sys(0/20/40%)={t_j_0:.1f}/{t_j_20:.1f}/{t_j_40:.1f} C",
            f"R_pcb={r_pcb_k_w:.2f} K/W, max_err={max_err:.2e}",
        ),
        failure_conditions=(
            "One-way series stack coupling (PCB peak T feeds STEP sink boundary)",
        ),
        confidence_level=conf_level,
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "converged": bool(vox["converged"]),
        "max_flux_err_rel": float(max_err),
        "monotone": bool(monotone),
    }

    return {
        "board": vox["board"],
        "step_file": Path(step_path).name,
        "contact_source": step_res["contact_source"],
        "step_face_count": step_res["step_face_count"],
        "t_pcb_peak_c": t_pcb_peak,
        "r_pcb_k_w": float(r_pcb_k_w),
        "t_j_system_0pct_c": t_j_0,
        "t_j_system_20pct_c": t_j_20,
        "t_j_system_40pct_c": t_j_40,
        "monotone": bool(monotone),
        "max_flux_err_rel": float(max_err),
        "converged": bool(vox["converged"]),
        "warnings": warnings,
        "requested_params": requested_params,
        "applied_params": dict(vox["applied_params"]),
        "case_spec": vox["case_spec"],
        "provenance": prov,
    }
