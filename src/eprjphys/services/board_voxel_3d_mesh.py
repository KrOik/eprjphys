"""Real-board 3D anisotropic copper/FR-4 voxelizer & SSOR-PCG thermal FVM solver.

Reads a ``.epro2`` / ``.eprj3`` / ``.kicad_pcb`` board or in-memory
``BoardGeometry``, normalizes copper stackup bottom-to-top (``iz=0`` bottom
to ``iz=nz-1`` top), rasterizes pours/polygons (with holes), traces, pads, and
plated vias onto a 3D voxel grid ``(nx × ny × nz)``, validates heat sources
strictly without silent fallback, preserves physical source footprints across
mesh refinement via exact cell-rectangle overlap weighting, and solves
steady-state 3D heat conduction with dual-face Robin convection via
``pcg_solve(..., precond="ssor")``.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import shapely
from shapely.geometry import Polygon

from eprjphys.services.board_voxel_3d_case import (
    board_bounds_mm,
    build_case_spec,
    build_net_aware_3d_masks,
    build_thermal_voxel_conductances,
    compute_hotspot_summary,
    compute_stackup_z_geometry,
    enforce_memory_budget,
    extract_comparison_regions,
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
    assemble_structured_3d_fvm_diffusion,
    pcg_solve,
)
from eprjphys.solvers.progressive_hooks import check_solver_cancelled


def _board_bounds(board: Any) -> tuple[float, float, float, float]:
    return board_bounds_mm(board)


def _rasterize_polygon(
    cu_mask: np.ndarray,
    iz: int,
    exterior_mm: Any,
    holes_mm: Any,
    xx_grid: np.ndarray,
    yy_grid: np.ndarray,
) -> None:
    if not exterior_mm or len(exterior_mm) < 3:
        return
    try:
        poly = Polygon(exterior_mm, holes=holes_mm or None)
        if not poly.is_valid:
            poly = poly.buffer(0)
        if poly.is_empty:
            return
        hits = shapely.contains_xy(poly, xx_grid, yy_grid)
        cu_mask[iz] |= hits
    except Exception:
        return


def _solve_voxel_thermal(
    k_xy: np.ndarray,
    k_z: np.ndarray,
    lx_mm: float,
    ly_mm: float,
    lz_mm: float,
    power_w: float,
    h_top_w_m2k: float,
    h_bot_w_m2k: float,
    t_amb_c: float,
    rhs_override: np.ndarray | None = None,
    *,
    linear_tol: float = 1e-11,
    linear_max_iter: int = 1200,
) -> dict[str, Any]:
    nz, ny, nx = k_xy.shape
    n = nx * ny * nz
    dx = (lx_mm * 1e-3) / nx
    dy = (ly_mm * 1e-3) / ny
    dz = (lz_mm * 1e-3) / nz

    idx_grid = np.arange(n, dtype=np.int64).reshape((nz, ny, nx))
    mat, g_top, g_bot = assemble_structured_3d_fvm_diffusion(
        k_xy, k_z, dx, dy, dz, h_top=h_top_w_m2k, h_bot=h_bot_w_m2k
    )

    if rhs_override is not None:
        rhs = np.asarray(rhs_override, dtype=np.float64).ravel()
        total_p = float(np.sum(rhs))
    else:
        rhs = np.zeros(n, dtype=np.float64)
        cy0, cy1 = max(ny // 2 - 1, 0), min(ny // 2 + 1, ny)
        cx0, cx1 = max(nx // 2 - 1, 0), min(nx // 2 + 1, nx)
        src = idx_grid[nz - 1, cy0:cy1, cx0:cx1].ravel()
        rhs[src] = power_w / max(src.size, 1)
        total_p = float(power_w)

    if total_p == 0.0:
        dt = np.zeros(n, dtype=np.float64)
        return {
            "dt_grid": dt.reshape((nz, ny, nx)),
            "t_max_c": float(t_amb_c),
            "peak_voxel": [0, 0, nz - 1],
            "total_power_w": 0.0,
            "energy_err_rel": 0.0,
            "pcg_iters": 0,
            "pcg_res": 0.0,
            "converged": True,
        }

    sr = pcg_solve(mat, rhs, tol=linear_tol, max_iter=linear_max_iter, precond="ssor")
    dt = sr.x
    q_conv = float(
        np.sum(g_top.ravel() * dt[idx_grid[nz - 1, :, :].ravel()])
        + np.sum(g_bot.ravel() * dt[idx_grid[0, :, :].ravel()])
    )
    e_err = float(abs(total_p - q_conv) / max(total_p, 1e-30))
    max_flat = int(np.argmax(dt))
    iz_pk, rem = divmod(max_flat, ny * nx)
    iy_pk, ix_pk = divmod(rem, nx)
    return {
        "dt_grid": dt.reshape((nz, ny, nx)),
        "t_max_c": float(t_amb_c) + float(np.max(dt)),
        "peak_voxel": [int(ix_pk), int(iy_pk), int(iz_pk)],
        "total_power_w": total_p,
        "energy_err_rel": e_err,
        "pcg_iters": sr.iterations,
        "pcg_res": float(sr.rel_residual),
        "converged": bool(sr.converged),
    }


def _solve_voxel_thermal_conductances(
    g_x: np.ndarray,
    g_y: np.ndarray,
    g_z: np.ndarray,
    g_top: np.ndarray,
    g_bot: np.ndarray,
    t_amb_c: float,
    rhs_3d: np.ndarray,
    *,
    linear_tol: float = 1e-11,
    linear_max_iter: int = 1200,
) -> dict[str, Any]:
    nz, ny, nx = rhs_3d.shape
    n = nx * ny * nz
    idx_grid = np.arange(n, dtype=np.int64).reshape((nz, ny, nx))
    mat = assemble_structured_3d_fvm_conductance(
        g_x, g_y, g_z, g_top=g_top, g_bot=g_bot
    )
    rhs = np.asarray(rhs_3d, dtype=np.float64).ravel()
    total_p = float(np.sum(rhs))
    if total_p == 0.0:
        dt = np.zeros(n, dtype=np.float64)
        return {
            "dt_grid": dt.reshape((nz, ny, nx)),
            "t_max_c": float(t_amb_c),
            "peak_voxel": [0, 0, nz - 1],
            "total_power_w": 0.0,
            "energy_err_rel": 0.0,
            "pcg_iters": 0,
            "pcg_res": 0.0,
            "converged": True,
        }
    sr = pcg_solve(mat, rhs, tol=linear_tol, max_iter=linear_max_iter, precond="ssor")
    dt = sr.x
    q_conv = float(
        np.sum(g_top.ravel() * dt[idx_grid[nz - 1, :, :].ravel()])
        + np.sum(g_bot.ravel() * dt[idx_grid[0, :, :].ravel()])
    )
    e_err = float(abs(total_p - q_conv) / max(total_p, 1e-30))
    max_flat = int(np.argmax(dt))
    iz_pk, rem = divmod(max_flat, ny * nx)
    iy_pk, ix_pk = divmod(rem, nx)
    return {
        "dt_grid": dt.reshape((nz, ny, nx)),
        "t_max_c": float(t_amb_c) + float(np.max(dt)),
        "peak_voxel": [int(ix_pk), int(iy_pk), int(iz_pk)],
        "total_power_w": total_p,
        "energy_err_rel": e_err,
        "pcg_iters": sr.iterations,
        "pcg_res": float(sr.rel_residual),
        "converged": bool(sr.converged),
    }


def solve_board_voxel_3d_thermal(
    board_path: str | Path | Any,
    *,
    nx: int = 24,
    ny: int = 24,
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
    linear_tol: float = 1e-11,
    linear_max_iter: int = 1200,
    energy_rel_tol: float = 1e-10,
    memory_budget_mb: float = 2048.0,
    low_precision_opt_in: bool = False,
    comparison_regions: Sequence[Mapping[str, Any]] | None = None,
    board_sha256: str | None = None,
    board_filename: str | None = None,
    board_index: int = 0,
    material_basis: str = "nominal_assumed",
) -> dict[str, Any]:
    """Voxelize real PCB pours/polygons/traces/pads/vias and solve 3D thermal FVM."""
    t_start = time.perf_counter()
    check_solver_cancelled()

    h_top = _require_nonneg_finite(
        h_conv_w_m2k if h_top_w_m2k is None else h_top_w_m2k, "h_top_w_m2k"
    )
    h_bot = _require_nonneg_finite(
        h_conv_w_m2k if h_bot_w_m2k is None else h_bot_w_m2k, "h_bot_w_m2k"
    )
    if h_top + h_bot <= 0.0:
        from eprjphys.services.board_voxel_3d_case import InputValidationError

        raise InputValidationError(
            "Steady-state thermal solve requires h_top_w_m2k + h_bot_w_m2k > 0",
            error_code="INVALID_BOUNDARY_CONDITION",
        )
    t_amb = _require_finite_real(t_amb_c, "t_amb_c")
    k_cu_val = _require_positive_finite(k_cu, "k_cu")
    k_xy_val = _require_positive_finite(k_fr4_xy, "k_fr4_xy")
    k_z_val = _require_positive_finite(k_fr4_z, "k_fr4_z")
    cu_scale = _require_positive_finite(copper_thickness_scale, "copper_thickness_scale")
    lin_tol = _require_positive_finite(linear_tol, "linear_tol")

    requested_params = {
        "nx": nx,
        "ny": ny,
        "power_w": power_w,
        "h_conv_w_m2k": h_conv_w_m2k,
        "h_top_w_m2k": h_top,
        "h_bot_w_m2k": h_bot,
        "t_amb_c": t_amb,
        "k_cu": k_cu_val,
        "k_fr4_xy": k_xy_val,
        "k_fr4_z": k_z_val,
        "copper_thickness_scale": cu_scale,
        "component_powers_w": None if component_powers_w is None else dict(component_powers_w),
        "heat_sources": None if heat_sources is None else [dict(s) for s in heat_sources],
        "demo_synthetic": demo_synthetic,
        "memory_budget_mb": memory_budget_mb,
        "low_precision_opt_in": bool(low_precision_opt_in),
    }

    t0 = time.perf_counter()
    board, board_meta = resolve_board_input(
        board_path,
        board_sha256=board_sha256,
        board_filename=board_filename,
        board_index=board_index,
    )
    cu_layers, x0, y0, lx_mm, ly_mm, lz_mm = normalize_copper_stackup(board)
    nz = len(cu_layers)
    t_load = time.perf_counter() - t0

    nx_eff, ny_eff, budget_warnings = enforce_memory_budget(
        nx,
        ny,
        nz,
        workflow="steady_thermal",
        memory_budget_mb=memory_budget_mb,
        low_precision_opt_in=low_precision_opt_in,
    )

    t1 = time.perf_counter()
    masks = build_net_aware_3d_masks(board, cu_layers, x0, y0, lx_mm, ly_mm, nx_eff, ny_eff)
    cu_mask = masks.cu_mask
    via_mask = masks.via_mask
    cu_frac = float(np.mean(cu_mask))
    t_vox = time.perf_counter() - t1

    t2 = time.perf_counter()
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
    t_sources = time.perf_counter() - t2

    warnings = list(dict.fromkeys([*budget_warnings, *masks.warnings, *hs_res.warnings]))

    z_geom = compute_stackup_z_geometry(
        board, cu_layers, lz_mm, copper_thickness_scale=cu_scale
    )
    dx = (lx_mm * 1e-3) / nx_eff
    dy = (ly_mm * 1e-3) / ny_eff

    g_x, g_y, g_z, g_top, g_bot, _, _ = build_thermal_voxel_conductances(
        masks,
        z_geom,
        dx,
        dy,
        k_cu=k_cu_val,
        k_fr4_xy=k_xy_val,
        k_fr4_z=k_z_val,
        h_top=h_top,
        h_bot=h_bot,
    )
    g_x_f, g_y_f, g_z_f, g_top_f, g_bot_f, _, _ = build_thermal_voxel_conductances(
        None,
        z_geom,
        dx,
        dy,
        ny=ny_eff,
        nx=nx_eff,
        k_cu=k_cu_val,
        k_fr4_xy=k_xy_val,
        k_fr4_z=k_z_val,
        h_top=h_top,
        h_bot=h_bot,
    )

    check_solver_cancelled()
    t3 = time.perf_counter()
    res_vox = _solve_voxel_thermal_conductances(
        g_x,
        g_y,
        g_z,
        g_top,
        g_bot,
        t_amb,
        hs_res.rhs_3d,
        linear_tol=lin_tol,
        linear_max_iter=linear_max_iter,
    )
    res_fr4 = _solve_voxel_thermal_conductances(
        g_x_f,
        g_y_f,
        g_z_f,
        g_top_f,
        g_bot_f,
        t_amb,
        hs_res.rhs_3d,
        linear_tol=lin_tol,
        linear_max_iter=linear_max_iter,
    )
    t_solve = time.perf_counter() - t3

    delta_t_benefit = float(res_fr4["t_max_c"] - res_vox["t_max_c"])
    converged = bool(res_vox["converged"] and res_fr4["converged"])
    ok = bool(
        converged
        and res_vox["energy_err_rel"] < energy_rel_tol
        and res_fr4["energy_err_rel"] < energy_rel_tol
    )

    peak_voxel, hotspot_mm, hotspot_region = compute_hotspot_summary(
        res_vox["dt_grid"], board, cu_layers, x0, y0, lx_mm, ly_mm, lz_mm, z_geom=z_geom
    )

    if not ok:
        conf_level = "unverified"
    elif hs_res.source_mode == "demo_synthetic" or "low_precision_opt_in_applied" in warnings:
        conf_level = "screen_only"
    else:
        conf_level = "verified"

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
        t_amb_c=t_amb,
        t_init_c=t_amb,
        h_top_w_m2k=h_top,
        h_bot_w_m2k=h_bot,
        k_cu=k_cu_val,
        k_fr4_xy=k_xy_val,
        k_fr4_z=k_z_val,
        copper_thickness_scale=cu_scale,
        material_basis=material_basis,
        memory_budget_mb=memory_budget_mb,
        low_precision_opt_in=low_precision_opt_in,
        linear_tol=lin_tol,
        linear_max_iter=linear_max_iter,
        energy_rel_tol=energy_rel_tol,
        comparison_regions=comparison_regions,
    ).to_dict()

    applied_params = {
        "nx": nx_eff,
        "ny": ny_eff,
        "nz": nz,
        "total_power_w": hs_res.total_power_w,
        "h_top_w_m2k": h_top,
        "h_bot_w_m2k": h_bot,
        "t_amb_c": t_amb,
        "k_cu": k_cu_val,
        "k_fr4_xy": k_xy_val,
        "k_fr4_z": k_z_val,
        "copper_thickness_scale": cu_scale,
        "source_mode": hs_res.source_mode,
        "low_precision_opt_in": bool(low_precision_opt_in),
    }

    n_polys = len(getattr(board, "polygons", None) or [])
    n_pours = len(getattr(board, "pours", None) or [])
    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_RealBoard_Voxel_Pours_Holes_FVM_SSOR_PCG",
        material_basis=material_basis,
        validity_bounds=(
            f"grid={nx_eff}x{ny_eff}x{nz}, cu_frac={cu_frac * 100:.1f}%, "
            f"pours={n_pours}, polys={n_polys}",
            f"Tmax={res_vox['t_max_c']:.1f} vs {res_fr4['t_max_c']:.1f} C, "
            f"E_err={res_vox['energy_err_rel']:.2e}",
        ),
        failure_conditions=(
            "Steady homogenized layer-voxel thermal model; no package Tj model",
        ),
        confidence_level=conf_level,
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "converged": bool(converged),
        "energy_err_rel": float(res_vox["energy_err_rel"]),
    }

    stage_timings_s = {
        "load_and_stackup": round(t_load, 6),
        "voxel_masks": round(t_vox, 6),
        "heat_source_raster": round(t_sources, 6),
        "assemble_and_solve": round(t_solve, 6),
        "total": round(time.perf_counter() - t_start, 6),
    }

    out: dict[str, Any] = {
        "board": board_meta["filename"],
        "grid": [nx_eff, ny_eff, nz],
        "n_polygons": n_polys,
        "n_pours": n_pours,
        "mapped_components": hs_res.mapped_components,
        "source_mode": hs_res.source_mode,
        "heat_sources": hs_res.heat_sources_resolved,
        "heat_source_footprint_mm2": hs_res.heat_source_footprint_mm2,
        "applied_source_area_mm2": hs_res.applied_source_area_mm2,
        "requested_power_w": hs_res.requested_power_w,
        "mapped_power_w": hs_res.mapped_power_w,
        "unmapped_power_w": hs_res.unmapped_power_w,
        "peak_voxel": peak_voxel,
        "hotspot_mm": hotspot_mm,
        "hotspot_region": hotspot_region,
        "total_power_w": hs_res.total_power_w,
        "cu_voxel_fraction": cu_frac,
        "cross_net_voxel_conflicts": masks.cross_net_voxel_conflicts,
        "t_max_voxel_c": float(res_vox["t_max_c"]),
        "t_max_all_fr4_c": float(res_fr4["t_max_c"]),
        "delta_t_max_k": float(res_vox["t_max_c"] - t_amb),
        "cooling_benefit_k": delta_t_benefit,
        "energy_err_rel": float(res_vox["energy_err_rel"]),
        "pcg_iters": int(res_vox["pcg_iters"]),
        "pcg_res": float(res_vox["pcg_res"]),
        "converged": bool(converged),
        "warnings": warnings,
        "stage_timings_s": stage_timings_s,
        "requested_params": requested_params,
        "applied_params": applied_params,
        "case_spec": case_spec,
        "provenance": prov,
    }
    if comparison_regions is not None:
        out["regions"] = extract_comparison_regions(
            comparison_regions,
            cu_layers,
            x0,
            y0,
            lx_mm,
            ly_mm,
            nx_eff,
            ny_eff,
            dt_3d=res_vox["dt_grid"],
        )
    return out
