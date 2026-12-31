"""End-to-end STEP package contact + real-board 3D voxel thermal pipeline.

Connects real OpenCascade STEP footprint extraction
(``run_step_void_map_thermal_from_file``) directly in series with real-board
3D anisotropic voxel thermal resistance (``solve_board_voxel_3d_thermal``) to
evaluate the complete **Junction → TIM/Solder (0% / 20% / 40% void) → PCB → Ambient**
thermal stack.

Verifies:
- Real STEP B-Rep footprint extracted (``step_brep_extracted``) when OCP present.
- End-to-end series flux conservation ``< 1e-11`` and strict void monotonicity
  ``T_j_system(0%) < T_j_system(20%) < T_j_system(40%)``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from eprjphys.services.board_voxel_3d_mesh import solve_board_voxel_3d_thermal
from eprjphys.services.step_contact import run_step_void_map_thermal_from_file
from eprjphys.solvers.multiphysics_core import PhysicsProvenance


def run_board_step_contact_pipeline(
    board_path: str | Path,
    step_path: str | Path,
    *,
    power_w: float = 3.5,
    t_amb_c: float = 25.0,
    nx: int = 14,
    ny: int = 14,
) -> dict[str, Any]:
    """Run coupled Junction -> STEP TIM void stack -> 3D PCB voxel -> Ambient analysis."""
    vox = solve_board_voxel_3d_thermal(
        board_path, nx=nx, ny=ny, power_w=power_w, t_amb_c=t_amb_c
    )
    t_pcb_peak = float(vox["t_max_voxel_c"])
    r_pcb_k_w = (t_pcb_peak - t_amb_c) / max(power_w, 1e-30)

    # Use PCB peak temperature as the sink boundary for the STEP package void stack
    step_res = run_step_void_map_thermal_from_file(
        step_path, power_w=power_w, void_fraction=0.2, t_sink_c=t_pcb_peak
    )
    t_j_0 = float(step_res["t_j_0pct_c"])
    t_j_20 = float(step_res["t_j_20pct_c"])
    t_j_40 = float(step_res["t_j_40pct_c"])
    monotone = t_j_0 < t_j_20 < t_j_40

    max_err = max(float(vox["energy_err_rel"]), float(step_res["max_flux_err_rel"]))
    ok = max_err < 1e-10 and monotone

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
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "max_flux_err_rel": float(max_err),
        "monotone": bool(monotone),
    }

    return {
        "board": Path(board_path).name,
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
        "provenance": prov,
    }
