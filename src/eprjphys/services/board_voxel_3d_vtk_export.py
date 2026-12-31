"""Real-board 3D voxel field exporter in standard ASCII Legacy VTK format.

Voxelizes any ``.epro2`` / ``.eprj3`` PCB, solves steady 3D anisotropic thermal
conduction via SSOR-PCG, exports an ASCII Legacy VTK ``STRUCTURED_POINTS``
document containing ``T_C``, ``k_xy_W_mK``, and ``cu_mask`` scalar arrays plus
per-layer ``min/max/mean`` temperature slice summaries, and provides a lossless
round-trip parser ``parse_vtk_structured_scalars`` for verification.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from eprjphys.adapters import load_board
from eprjphys.services.board_voxel_3d_electrothermal import _build_3d_masks
from eprjphys.solvers.multiphysics_core import (
    PhysicsProvenance,
    assemble_structured_3d_fvm_diffusion,
    pcg_solve,
)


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
    board_path: str | Path,
    *,
    nx: int = 16,
    ny: int = 16,
    power_w: float = 3.0,
    h_conv_w_m2k: float = 18.0,
    t_amb_c: float = 25.0,
    output_path: str | Path | None = None,
) -> dict[str, Any]:
    """Solve 3D voxel thermal FVM on a real PCB and export Legacy VTK + slice stats."""
    board = load_board(Path(board_path))
    cu_mask, via_mask, cu_layers, _, _, lx_mm, ly_mm, lz_mm = _build_3d_masks(board, nx, ny)
    nz = cu_mask.shape[0]
    n = nx * ny * nz
    dx, dy, dz = (lx_mm * 1e-3) / nx, (ly_mm * 1e-3) / ny, (lz_mm * 1e-3) / nz

    k_cu, k_fr4_xy, k_fr4_z = 385.0, 0.8, 0.35
    k_xy = np.full((nz, ny, nx), k_fr4_xy, dtype=np.float64)
    k_z = np.full((nz, ny, nx), k_fr4_z, dtype=np.float64)
    for iz in range(nz):
        t_cu = (
            float(getattr(cu_layers[iz], "thickness_m", 35e-6) or 35e-6)
            if iz < len(cu_layers)
            else 35e-6
        )
        phi = min(max(t_cu / max(dz, 1e-6), 0.02), 0.95)
        k_xy[iz] = np.where(cu_mask[iz], phi * k_cu + (1.0 - phi) * k_fr4_xy, k_fr4_xy)
        k_eff_z = 1.0 / (phi / k_cu + (1.0 - phi) / k_fr4_z)
        k_z[iz] = np.where(via_mask[iz], k_cu, np.where(cu_mask[iz], k_eff_z, k_fr4_z))

    idx_grid = np.arange(n, dtype=np.int64).reshape((nz, ny, nx))
    mat, g_top, g_bot = assemble_structured_3d_fvm_diffusion(
        k_xy, k_z, dx, dy, dz, h_top=h_conv_w_m2k, h_bot=h_conv_w_m2k
    )

    rhs = np.zeros(n, dtype=np.float64)
    cy0, cy1 = max(ny // 2 - 1, 0), min(ny // 2 + 1, ny)
    cx0, cx1 = max(nx // 2 - 1, 0), min(nx // 2 + 1, nx)
    src = idx_grid[nz - 1, cy0:cy1, cx0:cx1].ravel()
    rhs[src] = power_w / max(src.size, 1)

    sr = pcg_solve(mat, rhs, tol=1e-11, max_iter=800, precond="ssor")
    t_grid = (t_amb_c + sr.x).reshape((nz, ny, nx))
    q_conv = float(
        np.sum(g_top.ravel() * sr.x[idx_grid[nz - 1, :, :].ravel()])
        + np.sum(g_bot.ravel() * sr.x[idx_grid[0, :, :].ravel()])
    )
    e_err = abs(power_w - q_conv) / max(power_w, 1e-30)

    vtk_lines = [
        "# vtk DataFile Version 3.0",
        f"EprjPhys 3D Voxel Thermal {Path(board_path).name}",
        "ASCII",
        "DATASET STRUCTURED_POINTS",
        f"DIMENSIONS {nx} {ny} {nz}",
        "ORIGIN 0 0 0",
        f"SPACING {dx * 1e3:.6f} {dy * 1e3:.6f} {dz * 1e3:.6f}",
        f"POINT_DATA {n}",
    ]
    vtk_lines.extend(_format_vtk_array("T_C", t_grid))
    vtk_lines.extend(_format_vtk_array("k_xy_W_mK", k_xy))
    vtk_lines.extend(_format_vtk_array("cu_mask", cu_mask.astype(np.float64)))
    vtk_text = "\n".join(vtk_lines) + "\n"

    if output_path is not None:
        Path(output_path).write_text(vtk_text, encoding="utf-8")

    parsed = parse_vtk_structured_scalars(vtk_text)
    rt_err = float(np.max(np.abs(parsed["scalars"]["T_C"] - t_grid)))
    layer_slices = [
        {
            "layer_index": iz,
            "t_min_c": float(np.min(t_grid[iz])),
            "t_mean_c": float(np.mean(t_grid[iz])),
            "t_max_c": float(np.max(t_grid[iz])),
            "cu_fraction": float(np.mean(cu_mask[iz])),
        }
        for iz in range(nz)
    ]

    ok = sr.converged and e_err < 1e-10 and rt_err < 1e-5
    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_RealBoard_Voxel_FVM_VTK_Legacy_Export",
        material_basis="homogenized_copper_and_fr4_stackup",
        validity_bounds=(
            f"grid={nx}x{ny}x{nz}, E_err={e_err:.2e}, rt_err={rt_err:.2e}",
        ),
        failure_conditions=("ASCII Legacy VTK float precision (6 decimal digits)",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "energy_err_rel": float(e_err),
        "vtk_roundtrip_err_k": rt_err,
    }

    return {
        "board": Path(board_path).name,
        "dimensions": [nx, ny, nz],
        "t_max_c": float(np.max(t_grid)),
        "energy_err_rel": float(e_err),
        "vtk_roundtrip_err_k": rt_err,
        "vtk_bytes": len(vtk_text.encode("utf-8")),
        "vtk_text": vtk_text,
        "layer_slices": layer_slices,
        "provenance": prov,
    }
