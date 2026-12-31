"""Real-board 3D voxel thermal grid-convergence (GCI) verification service.

Runs ``solve_board_voxel_3d_thermal`` across three progressively refined voxel
grids (default ``8x8``, ``12x12``, ``16x16``) forwarding all heat-source,
boundary, and material parameters identically, verifying global energy
conservation and convergence at every grid level, classifying the convergence
regime, and gating comparable GCI reporting on physical invariance guards.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from eprjphys.services.board_voxel_3d_case import InputValidationError, board_bounds_mm, resolve_board_input
from eprjphys.services.board_voxel_3d_mesh import solve_board_voxel_3d_thermal
from eprjphys.solvers.multiphysics_core import PhysicsProvenance


def _estimate_observed_order(
    levels: list[dict[str, Any]],
) -> tuple[str, float | None]:
    if len(levels) < 3:
        return "non_asymptotic", None
    f3 = float(levels[-3]["t_max_voxel_c"])
    f2 = float(levels[-2]["t_max_voxel_c"])
    f1 = float(levels[-1]["t_max_voxel_c"])
    e32 = f2 - f3
    e21 = f1 - f2
    r32 = math.sqrt(levels[-2]["n_voxels"] / max(levels[-3]["n_voxels"], 1))
    r21 = math.sqrt(levels[-1]["n_voxels"] / max(levels[-2]["n_voxels"], 1))

    if abs(e21) < 1e-12 and abs(e32) < 1e-12:
        return "monotone_convergent", None
    if r32 <= 1.0 + 1e-9 or r21 <= 1.0 + 1e-9 or abs(e21) < 1e-14 or abs(e32) < 1e-14:
        return "non_asymptotic", None
    if e21 * e32 < 0.0:
        return "oscillatory", None
    if abs(e21) >= abs(e32):
        return "divergent", None

    s = 1.0 if (e32 / e21) > 0.0 else -1.0
    p = math.log(abs(e32 / e21)) / math.log(r21)
    if abs(r21 - r32) > 1e-6:
        for _ in range(10):
            denom = math.log(r21)
            if abs(denom) < 1e-12:
                break
            q_num = (r21 ** p) - s
            q_den = (r32 ** p) - s
            if q_num <= 0.0 or q_den <= 0.0:
                break
            p_next = (math.log(abs(e32 / e21)) + math.log(q_num / q_den)) / denom
            if not math.isfinite(p_next):
                break
            if abs(p_next - p) < 1e-9:
                p = p_next
                break
            p = p_next
    if not math.isfinite(p) or p <= 0.0:
        return "non_asymptotic", None
    return "monotone_convergent", float(p)


def run_board_voxel_3d_grid_convergence(
    board_path: str | Path | Any,
    *,
    grids: tuple[tuple[int, int], ...] = ((8, 8), (12, 12), (16, 16)),
    power_w: float = 3.0,
    h_conv_w_m2k: float = 18.0,
    h_top_w_m2k: float | None = None,
    h_bot_w_m2k: float | None = None,
    t_amb_c: float = 25.0,
    k_cu: float = 385.0,
    k_fr4_xy: float = 0.8,
    k_fr4_z: float = 0.35,
    copper_thickness_scale: float = 1.0,
    component_powers_w: Mapping[str, float] | None = None,
    heat_sources: Sequence[Mapping[str, Any]] | None = None,
    demo_synthetic: bool | None = None,
    energy_rel_tol: float = 1e-10,
    memory_budget_mb: float = 2048.0,
    low_precision_opt_in: bool = False,
    board_sha256: str | None = None,
    board_filename: str | None = None,
    board_index: int = 0,
    material_basis: str = "nominal_assumed",
) -> dict[str, Any]:
    """Evaluate 3D voxel thermal PDE conservation and GCI across grid levels."""
    if len(grids) < 2:
        raise InputValidationError(
            "Grid convergence study requires at least 2 grid levels",
            error_code="INVALID_GCI_GRIDS",
        )

    board, board_meta = resolve_board_input(
        board_path,
        board_sha256=board_sha256,
        board_filename=board_filename,
        board_index=board_index,
    )
    x0, x1, y0, y1 = board_bounds_mm(board)
    lx_mm = max(x1 - x0, 5.0)
    ly_mm = max(y1 - y0, 5.0)
    name = board_meta["filename"]

    requested_params = {
        "grids": [list(g) for g in grids],
        "power_w": power_w,
        "h_conv_w_m2k": h_conv_w_m2k,
        "h_top_w_m2k": h_conv_w_m2k if h_top_w_m2k is None else h_top_w_m2k,
        "h_bot_w_m2k": h_conv_w_m2k if h_bot_w_m2k is None else h_bot_w_m2k,
        "t_amb_c": t_amb_c,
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

    levels: list[dict[str, Any]] = []
    any_downscaled = False
    source_mode = "unknown"
    for nx, ny in grids:
        res = solve_board_voxel_3d_thermal(
            board,
            nx=int(nx),
            ny=int(ny),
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
            energy_rel_tol=energy_rel_tol,
            memory_budget_mb=memory_budget_mb,
            low_precision_opt_in=low_precision_opt_in,
            board_sha256=board_meta["file_sha256"],
            board_filename=name,
            board_index=board_index,
            material_basis=material_basis,
        )
        source_mode = str(res["source_mode"])
        if "low_precision_opt_in_applied" in (res.get("warnings") or []):
            any_downscaled = True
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
                "total_power_w": float(res["total_power_w"]),
                "applied_source_area_mm2": float(res["applied_source_area_mm2"]),
                "hotspot_mm": list(res["hotspot_mm"]),
                "energy_err_rel": float(res["energy_err_rel"]),
                "pcg_iters": int(res["pcg_iters"]),
                "converged": bool(res["converged"]),
                "conservation_passed": bool(res["provenance"]["conservation"]["passed"] and res["converged"]),
            }
        )

    med = levels[-2]
    fine = levels[-1]
    dt_fine = max(abs(fine["t_max_voxel_c"] - t_amb_c), 1e-12)
    rel_diff = abs(fine["t_max_voxel_c"] - med["t_max_voxel_c"]) / dt_fine
    r_eff = math.sqrt(fine["n_voxels"] / max(med["n_voxels"], 1))
    max_energy_err = max(lv["energy_err_rel"] for lv in levels)
    all_passed = all(lv["conservation_passed"] and lv["energy_err_rel"] < energy_rel_tol for lv in levels)

    convergence_regime, p_obs = _estimate_observed_order(levels)

    # Comparability guards
    non_comparable_reasons: list[str] = []
    if not all_passed:
        non_comparable_reasons.append("conservation_or_convergence_failed")
    if any_downscaled:
        non_comparable_reasons.append("low_precision_opt_in_applied")
    if r_eff <= 1.0 + 1e-9:
        non_comparable_reasons.append("grid_not_refined")

    p_vals = [lv["total_power_w"] for lv in levels]
    p_ref = max(abs(p_vals[0]), 1e-30)
    if max(abs(pv - p_vals[0]) for pv in p_vals) / p_ref > 1e-9:
        non_comparable_reasons.append("power_not_invariant")

    areas = [lv["applied_source_area_mm2"] for lv in levels]
    max_area = max(areas)
    if max_area > 0.0 and (max_area - min(areas)) / max_area > 0.15:
        non_comparable_reasons.append("heat_source_area_drifted")

    if max(p_vals) > 0.0:
        dx_c = lx_mm / max(levels[0]["nx"], 1)
        dy_c = ly_mm / max(levels[0]["ny"], 1)
        h_tol = max(0.5 * max(dx_c, dy_c), 0.5 * math.hypot(dx_c, dy_c))
        hx0, hy0 = levels[0]["hotspot_mm"][0], levels[0]["hotspot_mm"][1]
        max_shift = max(math.hypot(lv["hotspot_mm"][0] - hx0, lv["hotspot_mm"][1] - hy0) for lv in levels)
        if max_shift > h_tol + 1e-6:
            non_comparable_reasons.append("hotspot_centroid_shifted")

    cu_vals = [lv["cu_voxel_fraction"] for lv in levels]
    max_cu = max(cu_vals)
    if max_cu > 0.0 and (max_cu - min(cu_vals)) / max_cu >= 0.25:
        non_comparable_reasons.append("copper_fraction_drifted")

    if convergence_regime != "monotone_convergent":
        non_comparable_reasons.append(f"regime_{convergence_regime}")

    gci_comparable = len(non_comparable_reasons) == 0
    if gci_comparable:
        p_use = min(max(p_obs, 0.5), 4.0) if p_obs is not None else 2.0
        gci_fine_pct: float | None = (1.25 * rel_diff / max((r_eff ** p_use) - 1.0, 1e-6)) * 100.0
    else:
        gci_fine_pct = None

    warnings: list[str] = []
    if source_mode == "demo_synthetic":
        warnings.append("demo_synthetic_source")
    if not gci_comparable:
        warnings.append("non_comparable_gci")

    if not all_passed:
        conf_level = "unverified"
    elif not gci_comparable or source_mode == "demo_synthetic":
        conf_level = "screen_only"
    else:
        conf_level = "verified"

    lines = [
        f"# 实板三维体素热网格收敛（GCI）：`{name}`",
        "",
        "| 网格 (`nx×ny×nz`) | 体素数 | 覆铜率 | 热源面积 (`mm^2`) | 最高温 (`C`) | 能量误差 | 状态 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for lv in levels:
        tag = "**PASS**" if lv["conservation_passed"] else "**FAIL**"
        lines.append(
            f"| `{lv['nx']}×{lv['ny']}×{lv['nz']}` | `{lv['n_voxels']}` | "
            f"`{lv['cu_voxel_fraction'] * 100:.2f}%` | `{lv['applied_source_area_mm2']:.2f}` | "
            f"`{lv['t_max_voxel_c']:.2f}` | `{lv['energy_err_rel']:.2e}` | {tag} |"
        )
    gci_line = (
        f"细/中网格相对变化：`{rel_diff * 100:.2f}%`（`r={r_eff:.3f}`），"
        f"观测阶数 `p_obs={p_obs:.2f}`，GCI 估计：`{gci_fine_pct:.2f}%`。"
        if gci_comparable and gci_fine_pct is not None and p_obs is not None
        else (
            f"细/中网格相对变化：`{rel_diff * 100:.2f}%`（`r={r_eff:.3f}`），"
            f"GCI 估计：`{gci_fine_pct:.2f}%`。"
            if gci_comparable and gci_fine_pct is not None
            else (
                f"细/中网格相对变化：`{rel_diff * 100:.2f}%`（`r={r_eff:.3f}`），"
                f"GCI 不可比（`regime={convergence_regime}`，原因：`{', '.join(non_comparable_reasons)}`）。"
            )
        )
    )
    lines.extend(
        [
            "",
            gci_line,
            "注：PDE 能量守恒已逐级核验；当铜覆率离散波动或非单调收敛时，禁止将粗网格差值当作渐近 GCI 精度签核。",
        ]
    )

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_RealBoard_Voxel_Thermal_GCI_3Level",
        material_basis=material_basis,
        validity_bounds=(
            f"levels={len(levels)}, regime={convergence_regime}, comparable={gci_comparable}, max_E={max_energy_err:.2e}",
        ),
        failure_conditions=("Rasterized copper fraction varies across coarse grids",),
        confidence_level=conf_level,
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(all_passed),
        "max_energy_err_rel": float(max_energy_err),
        "gci_comparable": bool(gci_comparable),
        "gci_fine_pct": gci_fine_pct,
        "convergence_regime": convergence_regime,
    }

    applied_params = {
        "grids": [[lv["nx"], lv["ny"]] for lv in levels],
        "total_power_w": levels[0]["total_power_w"],
        "h_top_w_m2k": requested_params["h_top_w_m2k"],
        "h_bot_w_m2k": requested_params["h_bot_w_m2k"],
        "t_amb_c": t_amb_c,
        "k_cu": k_cu,
        "k_fr4_xy": k_fr4_xy,
        "k_fr4_z": k_fr4_z,
        "copper_thickness_scale": copper_thickness_scale,
        "source_mode": source_mode,
    }

    return {
        "board": name,
        "all_conservation_passed": bool(all_passed),
        "levels": levels,
        "rel_diff_fine_med": float(rel_diff),
        "refinement_ratio": float(r_eff),
        "convergence_regime": convergence_regime,
        "p_obs": p_obs,
        "gci_comparable": bool(gci_comparable),
        "non_comparable_reason": non_comparable_reasons,
        "gci_fine_pct": gci_fine_pct,
        "max_energy_err_rel": float(max_energy_err),
        "warnings": warnings,
        "requested_params": requested_params,
        "applied_params": applied_params,
        "markdown": "\n".join(lines),
        "provenance": prov,
    }
