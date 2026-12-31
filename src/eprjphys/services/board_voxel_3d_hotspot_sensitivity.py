"""Real-board 3D discrete-adjoint thermal hotspot sensitivity service.

Voxelizes any ``.epro2`` / ``.eprj3`` PCB, solves steady 3D anisotropic thermal
conduction ``A T = q`` via ``assemble_structured_3d_fvm_diffusion`` + SSOR-PCG,
then solves **one single symmetric adjoint system** ``A lambda = e_{p*}`` for
the hotspot voxel ``p* = argmax(T)``.

Computes the exact analytical sensitivity ``dT_peak / dk_xy[p]`` for EVERY
voxel in ``O(N)`` time using harmonic-mean face derivatives, and independently
validates the top-ranked voxel against central finite differences.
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


def compute_board_voxel_3d_hotspot_sensitivity(
    board_path: str | Path,
    *,
    nx: int = 12,
    ny: int = 12,
    power_w: float = 3.0,
    h_conv_w_m2k: float = 18.0,
    t_amb_c: float = 25.0,
    top_k: int = 5,
) -> dict[str, Any]:
    """Compute exact discrete-adjoint dT_peak/dk_xy across all 3D PCB voxels."""
    path_str = str(board_path)
    name = Path(path_str).name
    board = load_board(Path(path_str))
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

    mat, g_top, g_bot = assemble_structured_3d_fvm_diffusion(
        k_xy, k_z, dx, dy, dz, h_top=h_conv_w_m2k, h_bot=h_conv_w_m2k
    )
    idx_grid = np.arange(n, dtype=np.int64).reshape((nz, ny, nx))
    rhs = np.zeros(n, dtype=np.float64)
    cy0, cy1 = max(ny // 2 - 1, 0), min(ny // 2 + 1, ny)
    cx0, cx1 = max(nx // 2 - 1, 0), min(nx // 2 + 1, nx)
    src = idx_grid[nz - 1, cy0:cy1, cx0:cx1].ravel()
    rhs[src] = power_w / max(src.size, 1)

    fwd = pcg_solve(mat, rhs, tol=1e-11, max_iter=1200, precond="ssor")
    t_vec = fwd.x
    t_3d = t_vec.reshape((nz, ny, nx))
    q_conv = float(
        np.sum(g_top * t_3d[nz - 1]) + np.sum(g_bot * t_3d[0])
    )
    energy_err_rel = abs(power_w - q_conv) / max(power_w, 1e-30)

    p_star = int(np.argmax(t_vec))
    t_peak_c = float(t_amb_c + t_vec[p_star])

    e_star = np.zeros(n, dtype=np.float64)
    e_star[p_star] = 1.0
    adj = pcg_solve(mat, e_star, tol=1e-11, max_iter=1200, precond="ssor")
    lam_3d = adj.x.reshape((nz, ny, nx))

    # Vectorized exact harmonic-mean face derivative:
    # For face between p and q with conductance c = (2 a b / (a + b)) * geom:
    #   lam^T (dA/da) T = (lam_p - lam_q) * (T_p - T_q) * geom * 2 b^2 / (a + b)^2
    sens = np.zeros((nz, ny, nx), dtype=np.float64)
    if nx > 1:
        a = k_xy[:, :, :-1]
        b = k_xy[:, :, 1:]
        geom = dy * dz / dx
        diff_prod = (lam_3d[:, :, :-1] - lam_3d[:, :, 1:]) * (t_3d[:, :, :-1] - t_3d[:, :, 1:])
        denom = (a + b) ** 2
        sens[:, :, :-1] -= diff_prod * geom * (2.0 * b * b / denom)
        sens[:, :, 1:] -= diff_prod * geom * (2.0 * a * a / denom)
    if ny > 1:
        a = k_xy[:, :-1, :]
        b = k_xy[:, 1:, :]
        geom = dx * dz / dy
        diff_prod = (lam_3d[:, :-1, :] - lam_3d[:, 1:, :]) * (t_3d[:, :-1, :] - t_3d[:, 1:, :])
        denom = (a + b) ** 2
        sens[:, :-1, :] -= diff_prod * geom * (2.0 * b * b / denom)
        sens[:, 1:, :] -= diff_prod * geom * (2.0 * a * a / denom)

    # Report global sign diagnostic: for a multi-voxel heat patch, compliance q^T T
    # is always monotone in k_xy, while a single hotspot point p* can see tiny positive
    # dT_p*/dk_xy at adjacent source voxels redirecting heat toward p*.
    all_nonpositive = bool(np.max(sens) <= 1e-12)
    max_sens = float(np.max(sens))

    # Rank voxels with largest cooling leverage (most negative dT_peak/dk_xy)
    flat_order = np.argsort(sens.ravel())
    ranked: list[dict[str, Any]] = []
    for flat_idx in flat_order[: max(1, top_k)]:
        iz, rem = divmod(int(flat_idx), ny * nx)
        iy, ix = divmod(rem, nx)
        ranked.append(
            {
                "iz": int(iz),
                "iy": int(iy),
                "ix": int(ix),
                "x_mm": float((ix + 0.5) * lx_mm / nx),
                "y_mm": float((iy + 0.5) * ly_mm / ny),
                "is_copper": bool(cu_mask[iz, iy, ix]),
                "k_xy_w_mk": float(k_xy[iz, iy, ix]),
                "dt_dk_xy_k_per_w_mk": float(sens[iz, iy, ix]),
            }
        )

    # Independent central finite-difference validation on top-ranked voxel
    top = ranked[0]
    iz0, iy0, ix0 = top["iz"], top["iy"], top["ix"]
    dk = max(1e-3 * k_xy[iz0, iy0, ix0], 1e-4)
    k_p = k_xy.copy()
    k_p[iz0, iy0, ix0] += dk
    m_p, _, _ = assemble_structured_3d_fvm_diffusion(
        k_p, k_z, dx, dy, dz, h_top=h_conv_w_m2k, h_bot=h_conv_w_m2k
    )
    tp = float(pcg_solve(m_p, rhs, tol=1e-11, max_iter=1200, precond="ssor").x[p_star])

    k_m = k_xy.copy()
    k_m[iz0, iy0, ix0] -= dk
    m_m, _, _ = assemble_structured_3d_fvm_diffusion(
        k_m, k_z, dx, dy, dz, h_top=h_conv_w_m2k, h_bot=h_conv_w_m2k
    )
    tm = float(pcg_solve(m_m, rhs, tol=1e-11, max_iter=1200, precond="ssor").x[p_star])

    fd_sens = (tp - tm) / (2.0 * dk)
    adj_sens = top["dt_dk_xy_k_per_w_mk"]
    fd_rel_err = abs(adj_sens - fd_sens) / max(abs(fd_sens), 1e-30)

    top_is_cooling = bool(adj_sens < 0.0)
    ok = (
        fwd.converged
        and adj.converged
        and energy_err_rel < 1e-10
        and top_is_cooling
        and fd_rel_err < 1e-4
    )

    lines = [
        f"# 实板三维离散伴随热点灵敏度：`{name}`",
        "",
        f"热点峰值：`{t_peak_c:.2f} C`（网格 `{nx}×{ny}×{nz}`），"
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
        material_basis="homogenized_real_pcb_copper_and_fr4",
        validity_bounds=(
            f"Tpk={t_peak_c:.1f}C, fd_err={fd_rel_err:.2e}, E_err={energy_err_rel:.2e}",
        ),
        failure_conditions=("Fixed hotspot voxel linearization around baseline layout",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "energy_err_rel": float(energy_err_rel),
        "fd_rel_err": float(fd_rel_err),
        "top_is_cooling": top_is_cooling,
        "all_nonpositive": bool(all_nonpositive),
        "max_sens": max_sens,
    }

    return {
        "board": name,
        "grid": [nx, ny, nz],
        "t_peak_c": t_peak_c,
        "energy_err_rel": float(energy_err_rel),
        "top_is_cooling": top_is_cooling,
        "all_nonpositive": bool(all_nonpositive),
        "max_sens": max_sens,
        "adjoint_top_sens": float(adj_sens),
        "fd_top_sens": float(fd_sens),
        "fd_rel_err": float(fd_rel_err),
        "top_voxels": ranked,
        "markdown": "\n".join(lines),
        "provenance": prov,
    }
