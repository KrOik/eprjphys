"""Real-board 3D voxel thermal grid-convergence (GCI) verification service.

Runs ``solve_board_voxel_3d_thermal`` across three progressively refined voxel
grids (default ``8x8``, ``12x12``, ``16x16``) on any ``.epro2`` / ``.eprj3``
PCB, verifying global energy conservation at every grid level and computing
the fine-vs-medium Grid Convergence Index (GCI) estimate.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from eprjphys.services.board_voxel_3d_mesh import solve_board_voxel_3d_thermal
from eprjphys.solvers.multiphysics_core import PhysicsProvenance


def run_board_voxel_3d_grid_convergence(
    board_path: str | Path,
    *,
    grids: tuple[tuple[int, int], ...] = ((8, 8), (12, 12), (16, 16)),
    power_w: float = 3.0,
    h_conv_w_m2k: float = 18.0,
    t_amb_c: float = 25.0,
) -> dict[str, Any]:
    """Evaluate 3D voxel thermal PDE conservation and GCI across 3 grid levels."""
    if len(grids) < 2:
        raise ValueError("Require at least 2 grid levels")

    path_str = str(board_path)
    name = Path(path_str).name
    levels: list[dict[str, Any]] = []
    for nx, ny in grids:
        res = solve_board_voxel_3d_thermal(
            path_str,
            nx=nx,
            ny=ny,
            power_w=power_w,
            h_conv_w_m2k=h_conv_w_m2k,
            t_amb_c=t_amb_c,
        )
        grid = res["grid"]
        n_voxels = int(grid[0] * grid[1] * grid[2])
        levels.append(
            {
                "nx": int(grid[0]),
                "ny": int(grid[1]),
                "nz": int(grid[2]),
                "n_voxels": n_voxels,
                "t_max_voxel_c": float(res["t_max_voxel_c"]),
                "cu_voxel_fraction": float(res["cu_voxel_fraction"]),
                "energy_err_rel": float(res["energy_err_rel"]),
                "conservation_passed": bool(res["provenance"]["conservation"]["passed"]),
            }
        )

    med = levels[-2]
    fine = levels[-1]
    dt_fine = max(fine["t_max_voxel_c"] - t_amb_c, 1e-12)
    rel_diff = abs(fine["t_max_voxel_c"] - med["t_max_voxel_c"]) / dt_fine
    r_eff = math.sqrt(fine["n_voxels"] / max(med["n_voxels"], 1))
    gci_fine_pct = (1.25 * rel_diff / max(r_eff * r_eff - 1.0, 1e-6)) * 100.0
    max_energy_err = max(lv["energy_err_rel"] for lv in levels)
    all_passed = all(lv["conservation_passed"] and lv["energy_err_rel"] < 1e-10 for lv in levels)

    lines = [
        f"# 实板三维体素热网格收敛（GCI）：`{name}`",
        "",
        "| 网格 (`nx×ny×nz`) | 体素数 | 覆铜率 | 最高温 (`C`) | 能量误差 | 状态 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for lv in levels:
        tag = "**PASS**" if lv["conservation_passed"] else "**FAIL**"
        lines.append(
            f"| `{lv['nx']}×{lv['ny']}×{lv['nz']}` | `{lv['n_voxels']}` | "
            f"`{lv['cu_voxel_fraction'] * 100:.2f}%` | `{lv['t_max_voxel_c']:.2f}` | "
            f"`{lv['energy_err_rel']:.2e}` | {tag} |"
        )
    lines.extend(
        [
            "",
            f"细/中网格相对变化：`{rel_diff * 100:.2f}%`（`r={r_eff:.3f}`），"
            f"二阶 GCI 估计：`{gci_fine_pct:.2f}%`。",
            "注：粗网格下走线/焊盘离散光栅化会改变覆铜体素占比，PDE 能量守恒已逐级验证。",
        ]
    )

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_RealBoard_Voxel_Thermal_GCI_3Level",
        material_basis="homogenized_copper_and_fr4_stackup",
        validity_bounds=(
            f"levels={len(levels)}, GCI={gci_fine_pct:.2f}%, max_E={max_energy_err:.2e}",
        ),
        failure_conditions=("Rasterized copper fraction varies across coarse grids",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(all_passed),
        "max_energy_err_rel": float(max_energy_err),
        "gci_fine_pct": float(gci_fine_pct),
    }

    return {
        "board": name,
        "all_conservation_passed": bool(all_passed),
        "levels": levels,
        "rel_diff_fine_med": float(rel_diff),
        "refinement_ratio": float(r_eff),
        "gci_fine_pct": float(gci_fine_pct),
        "max_energy_err_rel": float(max_energy_err),
        "markdown": "\n".join(lines),
        "provenance": prov,
    }
