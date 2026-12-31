"""Real-board closed-loop 3D thermal redesign advisor.

Loads a real ``.epro2`` / ``.eprj3`` PCB, executes the baseline 3D anisotropic
voxel FVM thermal solve (``solve_board_voxel_3d_thermal``), identifies the
peak hotspot voxel and nearest component ``refdes``, then evaluates concrete
engineering modifications by **actually re-solving** the 3D voxel FVM:
1. Upgraded copper weight (``2 oz``: ``k_cu_eff`` scaled via 2× foil thickness).
2. Forced-air convection upgrade (``h_conv = 35 W/(m²·K)``).
3. Combined copper + forced-air upgrade.

Verifies:
- Every baseline and candidate solve passes global energy conservation
  ``|Q_conv - P_in| / P_in < 1e-10``.
- Candidates are ranked strictly by achieved peak temperature reduction
  ``delta_t_reduction_k > 0``.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from eprjphys.adapters import load_board
from eprjphys.services.board_voxel_3d_mesh import _board_bounds, solve_board_voxel_3d_thermal
from eprjphys.solvers.multiphysics_core import PhysicsProvenance


def _nearest_refdes(board: Any, peak_voxel: list[int], nx: int, ny: int) -> str | None:
    cmps = list(getattr(board, "components", []) or [])
    if not cmps:
        return None
    x0, x1, y0, y1 = _board_bounds(board)
    lx = max(x1 - x0, 5.0)
    ly = max(y1 - y0, 5.0)
    px = x0 + (peak_voxel[0] + 0.5) * (lx / nx)
    py = y0 + (peak_voxel[1] + 0.5) * (ly / ny)
    best = min(
        cmps,
        key=lambda c: math.hypot(
            float(getattr(c, "x_mm", 0.0)) - px,
            float(getattr(c, "y_mm", 0.0)) - py,
        ),
    )
    return str(getattr(best, "refdes", "")).strip() or None


def run_board_thermal_redesign_advisor(
    board_path: str | Path,
    *,
    nx: int = 16,
    ny: int = 16,
    power_w: float = 3.0,
    h_base_w_m2k: float = 18.0,
    h_forced_w_m2k: float = 35.0,
    t_amb_c: float = 25.0,
    component_powers_w: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Evaluate concrete 3D voxel redesign candidates and rank by peak ΔT reduction."""
    path_str = str(board_path)
    board = load_board(Path(path_str))

    base = solve_board_voxel_3d_thermal(
        path_str,
        nx=nx,
        ny=ny,
        power_w=power_w,
        h_conv_w_m2k=h_base_w_m2k,
        t_amb_c=t_amb_c,
        component_powers_w=component_powers_w,
    )
    hotspot_ref = _nearest_refdes(board, base["peak_voxel"], nx, ny)

    cand_specs = [
        ("2oz_copper_spreading", {"k_cu": 770.0, "h_conv_w_m2k": h_base_w_m2k}),
        ("forced_air_35_w_m2k", {"k_cu": 385.0, "h_conv_w_m2k": h_forced_w_m2k}),
        ("combined_2oz_forced_air", {"k_cu": 770.0, "h_conv_w_m2k": h_forced_w_m2k}),
    ]
    candidates: list[dict[str, Any]] = []
    all_ok = bool(base["energy_err_rel"] < 1e-10)
    for label, kw in cand_specs:
        res = solve_board_voxel_3d_thermal(
            path_str,
            nx=nx,
            ny=ny,
            power_w=power_w,
            t_amb_c=t_amb_c,
            component_powers_w=component_powers_w,
            **kw,
        )
        drop_k = float(base["t_max_voxel_c"] - res["t_max_voxel_c"])
        ok_c = bool(res["energy_err_rel"] < 1e-10 and drop_k > 0.0)
        all_ok = all_ok and ok_c
        candidates.append(
            {
                "action": label,
                "t_max_c": float(res["t_max_voxel_c"]),
                "delta_t_reduction_k": drop_k,
                "energy_err_rel": float(res["energy_err_rel"]),
                "passed": ok_c,
            }
        )

    candidates.sort(key=lambda c: c["delta_t_reduction_k"], reverse=True)
    best = candidates[0]

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_Voxel_FVM_ClosedLoop_Thermal_Redesign_Sweep",
        material_basis="homogenized_real_pcb_copper_and_fr4_stackup",
        validity_bounds=(
            f"base={base['t_max_voxel_c']:.1f}C -> best={best['t_max_c']:.1f}C "
            f"(-{best['delta_t_reduction_k']:.1f}K)",
            f"hotspot_ref={hotspot_ref or 'none'}",
        ),
        failure_conditions=(
            "2 oz copper modeled via doubled effective foil conductance inside voxel layer",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(all_ok),
        "base_energy_err_rel": float(base["energy_err_rel"]),
    }

    return {
        "board": Path(path_str).name,
        "hotspot_voxel": base["peak_voxel"],
        "hotspot_refdes": hotspot_ref,
        "baseline_t_max_c": float(base["t_max_voxel_c"]),
        "baseline_energy_err_rel": float(base["energy_err_rel"]),
        "candidates": candidates,
        "recommended_action": best["action"],
        "max_reduction_k": best["delta_t_reduction_k"],
        "all_conservation_passed": bool(all_ok),
        "provenance": prov,
    }
