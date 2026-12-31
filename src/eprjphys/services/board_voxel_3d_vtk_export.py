"""Real-board 3D voxel field exporter in standard ASCII Legacy VTK format.

Voxelizes any ``.epro2`` / ``.eprj3`` / ``.kicad_pcb`` board or ``BoardGeometry``,
solves steady 3D anisotropic thermal conduction via SSOR-PCG using the unified
case validation and physical heat-source overlap rasterizer, exports an ASCII
Legacy VTK ``STRUCTURED_POINTS`` document containing ``T_C``, ``k_xy_W_mK``,
and ``cu_mask`` scalar arrays plus per-layer ``min/max/mean`` temperature slice
summaries, and provides a lossless round-trip parser ``parse_vtk_structured_scalars``.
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


def _format_vtk_array(name: str, values: np.ndarray) -> list[str]:
    lines = [f"SCALARS {name} float 1", "LOOKUP_TABLE default"]
    flat = values.ravel()
    for i in range(0, flat.size, 8):
        lines.append(" ".join(f"{float(v):.6f}" for v in flat[i : i + 8]))
    return lines


def parse_vtk_structured_scalars(vtk_text: str) -> dict[str, Any]:
    """Parse dimensions and scalar arrays from an ASCII Legacy VTK STRUCTURED_POINTS file."""
    lines = [ln.strip() for ln in vtk_text.splitlines() if ln.strip()]
    dims = (0, 0, 0)
    scalars: dict[str, np.ndarray] = {}
    i = 0
    while i < len(lines):
        tok = lines[i].split()
        if tok[0] == "DIMENSIONS":
            dims = (int(tok[1]), int(tok[2]), int(tok[3]))
            i += 1
        elif tok[0] == "SCALARS":
            name = tok[1]
            i += 2  # skip LOOKUP_TABLE default
            n_tot = dims[0] * dims[1] * dims[2]
            vals: list[float] = []
            while len(vals) < n_tot and i < len(lines):
                vals.extend(float(x) for x in lines[i].split())
                i += 1
            scalars[name] = np.asarray(vals, dtype=np.float64).reshape((dims[2], dims[1], dims[0]))
        else:
            i += 1
    return {"dimensions": dims, "scalars": scalars}


def export_board_voxel_3d_vtk(
    board_path: str | Path | Any,
    *,
    nx: int = 16,
    ny: int = 16,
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
    memory_budget_mb: float = 2048.0,
    low_precision_opt_in: bool = False,
    output_path: str | Path | None = None,
    board_sha256: str | None = None,
    board_filename: str | None = None,
    board_index: int = 0,
    material_basis: str = "nominal_assumed",
) -> dict[str, Any]:
    """Solve 3D voxel thermal FVM on a real PCB and export Legacy VTK + slice stats."""
    check_solver_cancelled()
    h_top = _require_nonneg_finite(
        h_conv_w_m2k if h_top_w_m2k is None else h_top_w_m2k, "h_top_w_m2k"
    )
    h_bot = _require_nonneg_finite(
        h_conv_w_m2k if h_bot_w_m2k is None else h_bot_w_m2k, "h_bot_w_m2k"
    )
    if h_top + h_bot <= 0.0:
        raise InputValidationError(
            "VTK steady thermal export requires h_top_w_m2k + h_bot_w_m2k > 0",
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
        "memory_budget_mb": memory_budget_mb,
        "low_precision_opt_in": bool(low_precision_opt_in),
    }

    board, board_meta = resolve_board_input(
        board_path,
        board_sha256=board_sha256,
        board_filename=board_filename,
        board_index=board_index,
    )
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

    n = nx_eff * ny_eff * nz
    dx, dy, dz = (lx_mm * 1e-3) / nx_eff, (ly_mm * 1e-3) / ny_eff, (lz_mm * 1e-3) / nz
    z_geom = compute_stackup_z_geometry(
        board, cu_layers, lz_mm, copper_thickness_scale=copper_thickness_scale
    )
    g_x, g_y, g_z, g_top, g_bot, k_xy_eff, _ = build_thermal_voxel_conductances(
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

    idx_grid = np.arange(n, dtype=np.int64).reshape((nz, ny_eff, nx_eff))
    mat = assemble_structured_3d_fvm_conductance(
        g_x, g_y, g_z, g_top=g_top, g_bot=g_bot
    )
    rhs = hs_res.rhs_3d.ravel()
    total_p = hs_res.total_power_w
    if total_p == 0.0:
        dt_vec = np.zeros(n, dtype=np.float64)
        e_err = 0.0
        converged = True
    else:
        sr = pcg_solve(mat, rhs, tol=1e-11, max_iter=1200, precond="ssor")
        dt_vec = sr.x
        q_conv = float(
            np.sum(g_top.ravel() * dt_vec[idx_grid[nz - 1, :, :].ravel()])
            + np.sum(g_bot.ravel() * dt_vec[idx_grid[0, :, :].ravel()])
        )
        e_err = abs(total_p - q_conv) / max(total_p, 1e-30)
        converged = bool(sr.converged)

    dt_3d = dt_vec.reshape((nz, ny_eff, nx_eff))
    t_grid = t_amb_c + dt_3d

    vtk_lines = [
        "# vtk DataFile Version 3.0",
        f"EprjPhys 3D Voxel Thermal {board_meta['filename']}",
        "ASCII",
        "DATASET STRUCTURED_POINTS",
        f"DIMENSIONS {nx_eff} {ny_eff} {nz}",
        "ORIGIN 0 0 0",
        f"SPACING {dx * 1e3:.6f} {dy * 1e3:.6f} {dz * 1e3:.6f}",
        f"POINT_DATA {n}",
    ]
    vtk_lines.extend(_format_vtk_array("T_C", t_grid))
    vtk_lines.extend(_format_vtk_array("k_xy_W_mK", k_xy_eff))
    vtk_lines.extend(_format_vtk_array("cu_mask", masks.cu_mask.astype(np.float64)))
    vtk_text = "\n".join(vtk_lines) + "\n"

    if output_path is not None:
        Path(output_path).write_text(vtk_text, encoding="utf-8")

    parsed = parse_vtk_structured_scalars(vtk_text)
    rt_err = float(np.max(np.abs(parsed["scalars"]["T_C"] - t_grid)))
    layer_slices = [
        {
            "layer_index": iz,
            "layer_name": str(cu_layers[iz].name),
            "t_min_c": float(np.min(t_grid[iz])),
            "t_mean_c": float(np.mean(t_grid[iz])),
            "t_max_c": float(np.max(t_grid[iz])),
            "cu_fraction": float(np.mean(masks.cu_mask[iz])),
        }
        for iz in range(nz)
    ]

    ok = bool(converged and e_err < 1e-10 and rt_err < 1e-5)
    peak_voxel, hotspot_mm, hotspot_region = compute_hotspot_summary(
        dt_3d, board, cu_layers, x0, y0, lx_mm, ly_mm, lz_mm, z_geom=z_geom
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

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_RealBoard_Voxel_FVM_VTK_Legacy_Export",
        material_basis=material_basis,
        validity_bounds=(
            f"grid={nx_eff}x{ny_eff}x{nz}, E_err={e_err:.2e}, rt_err={rt_err:.2e}",
        ),
        failure_conditions=("ASCII Legacy VTK float precision (6 decimal digits)",),
        confidence_level=conf_level,
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "converged": bool(converged),
        "energy_err_rel": float(e_err),
        "vtk_roundtrip_err_k": rt_err,
    }

    return {
        "board": board_meta["filename"],
        "dimensions": [nx_eff, ny_eff, nz],
        "t_max_c": float(np.max(t_grid)),
        "total_power_w": total_p,
        "energy_err_rel": float(e_err),
        "vtk_roundtrip_err_k": rt_err,
        "vtk_bytes": len(vtk_text.encode("utf-8")),
        "vtk_text": vtk_text,
        "layer_slices": layer_slices,
        "peak_voxel": peak_voxel,
        "hotspot_mm": hotspot_mm,
        "hotspot_region": hotspot_region,
        "converged": bool(converged),
        "warnings": warnings,
        "requested_params": requested_params,
        "applied_params": applied_params,
        "case_spec": case_spec,
        "provenance": prov,
    }
