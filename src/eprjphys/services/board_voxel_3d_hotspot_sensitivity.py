"""Real-board 3D discrete-adjoint thermal hotspot sensitivity service.

Voxelizes any ``.epro2`` / ``.eprj3`` / ``.kicad_pcb`` board or ``BoardGeometry``,
solves steady 3D anisotropic thermal conduction ``A T = q`` via
``assemble_structured_3d_fvm_diffusion`` + SSOR-PCG, then solves **one single
symmetric adjoint system** ``A lambda = e_{p*}`` for the hotspot voxel
``p* = argmax(T)``.

Computes the exact analytical sensitivity ``dT_peak / dk_xy[p]`` for EVERY
voxel in ``O(N)`` time using harmonic-mean face derivatives, and independently
validates the top-ranked voxel against central finite differences.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from eprjphys.services.board_voxel_3d_case import (
    InputValidationError,
    build_case_spec,
    build_net_aware_3d_masks,
    build_thermal_voxel_conductances,
    compute_hotspot_summary,
    compute_stackup_z_geometry,
    enforce_memory_budget,
    normalize_copper_stackup,
    resolve_board_input,
    validate_and_rasterize_heat_sources,
    _require_finite_real,
    _require_nonneg_finite,
    _require_positive_finite,
)
from eprjphys.solvers.multiphysics_core import (
    PhysicsProvenance,
    assemble_structured_3d_fvm_conductance,
    pcg_solve,
)
from eprjphys.solvers.progressive_hooks import check_solver_cancelled


def compute_board_voxel_3d_hotspot_sensitivity(
    board_path: str | Path | Any,
    *,
    nx: int = 12,
    ny: int = 12,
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
    top_k: int = 5,
    memory_budget_mb: float = 2048.0,
    low_precision_opt_in: bool = False,
    board_sha256: str | None = None,
    board_filename: str | None = None,
    board_index: int = 0,
    material_basis: str = "nominal_assumed",
) -> dict[str, Any]:
    """Compute exact discrete-adjoint dT_peak/dk_xy across all 3D PCB voxels."""
    check_solver_cancelled()
    h_top = _require_nonneg_finite(
        h_conv_w_m2k if h_top_w_m2k is None else h_top_w_m2k, "h_top_w_m2k"
    )
    h_bot = _require_nonneg_finite(
        h_conv_w_m2k if h_bot_w_m2k is None else h_bot_w_m2k, "h_bot_w_m2k"
    )
    if h_top + h_bot <= 0.0:
        raise InputValidationError(
            "Hotspot sensitivity requires h_top_w_m2k + h_bot_w_m2k > 0",
            error_code="INVALID_BOUNDARY_CONDITION",
        )
    t_amb_c = _require_finite_real(t_amb_c, "t_amb_c")
    k_cu = _require_positive_finite(k_cu, "k_cu")
    k_fr4_xy = _require_positive_finite(k_fr4_xy, "k_fr4_xy")
    k_fr4_z = _require_positive_finite(k_fr4_z, "k_fr4_z")
    copper_thickness_scale = _require_positive_finite(copper_thickness_scale, "copper_thickness_scale")

    requested_params = {
        "nx": nx,
        "ny": ny,
        "power_w": power_w,
        "h_conv_w_m2k": h_conv_w_m2k,
        "h_top_w_m2k": h_top,
        "h_bot_w_m2k": h_bot,
        "t_amb_c": t_amb_c,
        "k_cu": k_cu,
        "k_fr4_xy": k_fr4_xy,
        "k_fr4_z": k_fr4_z,
        "copper_thickness_scale": copper_thickness_scale,
        "component_powers_w": None if component_powers_w is None else dict(component_powers_w),
        "heat_sources": None if heat_sources is None else [dict(s) for s in heat_sources],
        "demo_synthetic": demo_synthetic,
        "top_k": top_k,
        "memory_budget_mb": memory_budget_mb,
        "low_precision_opt_in": bool(low_precision_opt_in),
    }

    board, board_meta = resolve_board_input(
        board_path,
        board_sha256=board_sha256,
        board_filename=board_filename,
        board_index=board_index,
    )
    name = board_meta["filename"]
    cu_layers, x0, y0, lx_mm, ly_mm, lz_mm = normalize_copper_stackup(board)
    nz = len(cu_layers)
    nx_eff, ny_eff, budget_warnings = enforce_memory_budget(
        nx,
        ny,
        nz,
        workflow="steady_thermal",
        memory_budget_mb=memory_budget_mb,
        low_precision_opt_in=low_precision_opt_in,
    )
    masks = build_net_aware_3d_masks(board, cu_layers, x0, y0, lx_mm, ly_mm, nx_eff, ny_eff)
    hs_res = validate_and_rasterize_heat_sources(
        board,
        cu_layers,
        x0,
        y0,
        lx_mm,
        ly_mm,
        nx_eff,
        ny_eff,
        component_powers_w=component_powers_w,
        heat_sources=heat_sources,
        power_w=power_w,
        demo_synthetic=demo_synthetic,
        allow_empty=False,
    )
    warnings = list(dict.fromkeys([*budget_warnings, *masks.warnings, *hs_res.warnings]))

    cu_mask = masks.cu_mask
    n = nx_eff * ny_eff * nz
    dx, dy = (lx_mm * 1e-3) / nx_eff, (ly_mm * 1e-3) / ny_eff
    z_geom = compute_stackup_z_geometry(
        board, cu_layers, lz_mm, copper_thickness_scale=copper_thickness_scale
    )
    g_x, g_y, g_z, g_top, g_bot, k_xy_eff, t_slice = build_thermal_voxel_conductances(
        masks,
        z_geom,
        dx,
        dy,
        k_cu=k_cu,
        k_fr4_xy=k_fr4_xy,
        k_fr4_z=k_fr4_z,
        h_top=h_top,
        h_bot=h_bot,
    )

    t_cu_arr = z_geom.t_cu_m[:, None, None]
    w_tx = masks.trace_dir_weight_x
    w_ty = masks.trace_dir_weight_y
    if nx_eff > 1 and w_tx is not None and np.any(w_tx > 0.0):
        g_x_floor = np.where(
            w_tx > 0.0,
            k_fr4_xy * t_slice * (dy / dx) + k_cu * t_cu_arr * w_tx / dx,
            0.0,
        )
    else:
        g_x_floor = np.zeros_like(g_x)

    if ny_eff > 1 and w_ty is not None and np.any(w_ty > 0.0):
        g_y_floor = np.where(
            w_ty > 0.0,
            k_fr4_xy * t_slice * (dx / dy) + k_cu * t_cu_arr * w_ty / dy,
            0.0,
        )
    else:
        g_y_floor = np.zeros_like(g_y)

    def _face_conductances_from_k(k_arr: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        gx_c = k_arr * t_slice * (dy / dx)
        gy_c = k_arr * t_slice * (dx / dy)
        gx_h = (
            2.0
            * gx_c[:, :, :-1]
            * gx_c[:, :, 1:]
            / np.maximum(gx_c[:, :, :-1] + gx_c[:, :, 1:], 1e-300)
            if nx_eff > 1
            else np.zeros_like(g_x)
        )
        gy_h = (
            2.0
            * gy_c[:, :-1, :]
            * gy_c[:, 1:, :]
            / np.maximum(gy_c[:, :-1, :] + gy_c[:, 1:, :], 1e-300)
            if ny_eff > 1
            else np.zeros_like(g_y)
        )
        return np.maximum(gx_h, g_x_floor), np.maximum(gy_h, g_y_floor)

    mat = assemble_structured_3d_fvm_conductance(
        g_x, g_y, g_z, g_top=g_top, g_bot=g_bot
    )
    rhs = hs_res.rhs_3d.ravel()
    total_p = hs_res.total_power_w

    fwd = pcg_solve(mat, rhs, tol=1e-11, max_iter=1200, precond="ssor")
    t_vec = fwd.x
    t_3d = t_vec.reshape((nz, ny_eff, nx_eff))
    q_conv = float(
        np.sum(g_top * t_3d[nz - 1]) + np.sum(g_bot * t_3d[0])
    )
    energy_err_rel = abs(total_p - q_conv) / max(total_p, 1e-30) if total_p > 0.0 else 0.0

    p_star = int(np.argmax(t_vec))
    t_peak_c = float(t_amb_c + t_vec[p_star])

    e_star = np.zeros(n, dtype=np.float64)
    e_star[p_star] = 1.0
    adj = pcg_solve(mat, e_star, tol=1e-11, max_iter=1200, precond="ssor")
    lam_3d = adj.x.reshape((nz, ny_eff, nx_eff))

    sens = np.zeros((nz, ny_eff, nx_eff), dtype=np.float64)
    if nx_eff > 1:
        gx_c = k_xy_eff * t_slice * (dy / dx)
        a = gx_c[:, :, :-1]
        b = gx_c[:, :, 1:]
        gx_h = 2.0 * a * b / np.maximum(a + b, 1e-300)
        active_x = gx_h >= g_x_floor
        geom_x = t_slice * (dy / dx)
        diff_prod = (lam_3d[:, :, :-1] - lam_3d[:, :, 1:]) * (t_3d[:, :, :-1] - t_3d[:, :, 1:])
        denom = np.maximum((a + b) ** 2, 1e-300)
        sens[:, :, :-1] -= np.where(active_x, diff_prod * geom_x * (2.0 * b * b / denom), 0.0)
        sens[:, :, 1:] -= np.where(active_x, diff_prod * geom_x * (2.0 * a * a / denom), 0.0)
    if ny_eff > 1:
        gy_c = k_xy_eff * t_slice * (dx / dy)
        a = gy_c[:, :-1, :]
        b = gy_c[:, 1:, :]
        gy_h = 2.0 * a * b / np.maximum(a + b, 1e-300)
        active_y = gy_h >= g_y_floor
        geom_y = t_slice * (dx / dy)
        diff_prod = (lam_3d[:, :-1, :] - lam_3d[:, 1:, :]) * (t_3d[:, :-1, :] - t_3d[:, 1:, :])
        denom = np.maximum((a + b) ** 2, 1e-300)
        sens[:, :-1, :] -= np.where(active_y, diff_prod * geom_y * (2.0 * b * b / denom), 0.0)
        sens[:, 1:, :] -= np.where(active_y, diff_prod * geom_y * (2.0 * a * a / denom), 0.0)

    all_nonpositive = bool(np.max(sens) <= 1e-12)
    max_sens = float(np.max(sens))

    flat_order = np.argsort(sens.ravel())
    ranked: list[dict[str, Any]] = []
    for flat_idx in flat_order[: max(1, top_k)]:
        iz, rem = divmod(int(flat_idx), ny_eff * nx_eff)
        iy, ix = divmod(rem, nx_eff)
        ranked.append(
            {
                "iz": int(iz),
                "iy": int(iy),
                "ix": int(ix),
                "x_mm": float(x0 + (ix + 0.5) * lx_mm / nx_eff),
                "y_mm": float(y0 + (iy + 0.5) * ly_mm / ny_eff),
                "is_copper": bool(cu_mask[iz, iy, ix]),
                "k_xy_w_mk": float(k_xy_eff[iz, iy, ix]),
                "dt_dk_xy_k_per_w_mk": float(sens[iz, iy, ix]),
            }
        )

    top = ranked[0]
    iz0, iy0, ix0 = top["iz"], top["iy"], top["ix"]
    dk = max(1e-3 * float(k_xy_eff[iz0, iy0, ix0]), 1e-4)
    k_p = k_xy_eff.copy()
    k_p[iz0, iy0, ix0] += dk
    gxp, gyp = _face_conductances_from_k(k_p)
    m_p = assemble_structured_3d_fvm_conductance(
        gxp, gyp, g_z, g_top=g_top, g_bot=g_bot
    )
    tp_res = pcg_solve(m_p, rhs, tol=1e-11, max_iter=1200, precond="ssor")

    k_m = k_xy_eff.copy()
    k_m[iz0, iy0, ix0] -= dk
    gxm, gym = _face_conductances_from_k(k_m)
    m_m = assemble_structured_3d_fvm_conductance(
        gxm, gym, g_z, g_top=g_top, g_bot=g_bot
    )
    tm_res = pcg_solve(m_m, rhs, tol=1e-11, max_iter=1200, precond="ssor")

    fd_sens = (float(tp_res.x[p_star]) - float(tm_res.x[p_star])) / (2.0 * dk)
    adj_sens = top["dt_dk_xy_k_per_w_mk"]
    if total_p == 0.0:
        fd_rel_err = 0.0
        top_is_cooling = False
    else:
        fd_rel_err = abs(adj_sens - fd_sens) / max(abs(fd_sens), 1e-30)
        top_is_cooling = bool(adj_sens < 0.0)

    converged = bool(fwd.converged and adj.converged and tp_res.converged and tm_res.converged)
    ok = bool(
        converged
        and energy_err_rel < 1e-10
        and ((top_is_cooling and fd_rel_err < 1e-4) if total_p > 0.0 else True)
    )

    peak_voxel, hotspot_mm, hotspot_region = compute_hotspot_summary(
        t_3d, board, cu_layers, x0, y0, lx_mm, ly_mm, lz_mm, z_geom=z_geom
    )
    conf_level = (
        "unverified"
        if not ok
        else ("screen_only" if hs_res.source_mode == "demo_synthetic" or "low_precision_opt_in_applied" in warnings else "verified")
    )

    case_spec = build_case_spec(
        workflow="steady_thermal",
        board=board,
        board_meta=board_meta,
        cu_layers=cu_layers,
        x0=x0,
        y0=y0,
        lx_mm=lx_mm,
        ly_mm=ly_mm,
        nx=nx_eff,
        ny=ny_eff,
        nz=nz,
        heat_sources=hs_res.heat_sources_resolved,
        t_amb_c=t_amb_c,
        t_init_c=t_amb_c,
        h_top_w_m2k=h_top,
        h_bot_w_m2k=h_bot,
        k_cu=k_cu,
        k_fr4_xy=k_fr4_xy,
        k_fr4_z=k_fr4_z,
        copper_thickness_scale=copper_thickness_scale,
        material_basis=material_basis,
        memory_budget_mb=memory_budget_mb,
        low_precision_opt_in=low_precision_opt_in,
    ).to_dict()

    applied_params = {
        "nx": nx_eff,
        "ny": ny_eff,
        "nz": nz,
        "total_power_w": total_p,
        "h_top_w_m2k": h_top,
        "h_bot_w_m2k": h_bot,
        "t_amb_c": t_amb_c,
        "k_cu": k_cu,
        "k_fr4_xy": k_fr4_xy,
        "k_fr4_z": k_fr4_z,
        "copper_thickness_scale": copper_thickness_scale,
        "source_mode": hs_res.source_mode,
        "low_precision_opt_in": bool(low_precision_opt_in),
    }

    lines = [
        f"# 实板三维离散伴随热点灵敏度：`{name}`",
        "",
        f"热点峰值：`{t_peak_c:.2f} C`（网格 `{nx_eff}×{ny_eff}×{nz}`），"
        f"能量误差：`{energy_err_rel:.2e}`，"
        f"伴随 vs 中心差分误差：`{fd_rel_err:.2e}`。",
        "",
        "| 排名 | 层/体素 `(iz,iy,ix)` | 坐标 `(mm)` | 覆铜 | `k_xy` (`W/mK`) | `dT_pk/dk_xy` |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for rank, row in enumerate(ranked, start=1):
        cu_lbl = "是" if row["is_copper"] else "否（优先铺铜）"
        lines.append(
            f"| {rank} | `({row['iz']},{row['iy']},{row['ix']})` | "
            f"`({row['x_mm']:.1f}, {row['y_mm']:.1f})` | {cu_lbl} | "
            f"`{row['k_xy_w_mk']:.2f}` | `{row['dt_dk_xy_k_per_w_mk']:.4e}` |"
        )
    lines.append("")
    lines.append(f"核验状态：{'**PASS**' if ok else '**FAIL**'}（仅供局部铺铜/散热优化初筛）。")

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_DiscreteAdjoint_Orthotropic_FVM_Thermal_Sensitivity",
        material_basis=material_basis,
        validity_bounds=(
            f"Tpk={t_peak_c:.1f}C, fd_err={fd_rel_err:.2e}, E_err={energy_err_rel:.2e}",
        ),
        failure_conditions=("Fixed hotspot voxel linearization around baseline layout",),
        confidence_level=conf_level,
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "converged": bool(converged),
        "energy_err_rel": float(energy_err_rel),
        "fd_rel_err": float(fd_rel_err),
        "top_is_cooling": top_is_cooling,
        "all_nonpositive": bool(all_nonpositive),
        "max_sens": max_sens,
    }

    return {
        "board": name,
        "grid": [nx_eff, ny_eff, nz],
        "t_peak_c": t_peak_c,
        "total_power_w": total_p,
        "energy_err_rel": float(energy_err_rel),
        "top_is_cooling": top_is_cooling,
        "all_nonpositive": bool(all_nonpositive),
        "max_sens": max_sens,
        "adjoint_top_sens": float(adj_sens),
        "fd_top_sens": float(fd_sens),
        "fd_rel_err": float(fd_rel_err),
        "top_voxels": ranked,
        "peak_voxel": peak_voxel,
        "hotspot_mm": hotspot_mm,
        "hotspot_region": hotspot_region,
        "converged": bool(converged),
        "warnings": warnings,
        "requested_params": requested_params,
        "applied_params": applied_params,
        "case_spec": case_spec,
        "markdown": "\n".join(lines),
        "provenance": prov,
    }
