"""Real-board 3D DC IR drop & coupled electro-thermal voxelizer (SSOR-PCG).

Provides:
- ``solve_board_voxel_3d_dc_ir``: standalone 3D steady DC IR drop solver with
  net-aware cross-net barriers and explicit/exploratory power port validation.
- ``solve_board_voxel_3d_electrothermal``: bidirectionally coupled 3D
  electrical-thermal FVM with temperature-dependent copper resistivity (TCR),
  physical footprint IC heat sources, net-aware cross-net barriers, damped
  Picard iteration, per-step convergence & cancellation checks, and exact
  KCL + energy conservation verification.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import splu

from eprjphys.services.board_voxel_3d_case import (
    InputValidationError,
    NetAwareVoxelMasks,
    build_case_spec,
    build_electrical_face_conductances,
    build_net_aware_3d_masks,
    build_thermal_voxel_conductances,
    compute_hotspot_summary,
    compute_stackup_z_geometry,
    enforce_memory_budget,
    extract_comparison_regions,
    normalize_copper_stackup,
    pick_farthest_connected_copper,
    resolve_and_validate_ports,
    resolve_board_input,
    validate_and_rasterize_heat_sources,
    _require_finite_real,
    _require_nonneg_finite,
    _require_positive_finite,
)
from eprjphys.solvers.multiphysics_core import (
    PhysicsProvenance,
    SparseSolveResult,
    assemble_structured_3d_fvm_conductance,
    pcg_solve,
)
from eprjphys.solvers.progressive_hooks import check_solver_cancelled


def _build_3d_masks(
    board: Any, nx: int, ny: int
) -> tuple[np.ndarray, np.ndarray, list[Any], float, float, float, float, float]:
    cu_layers, x0, y0, lx_mm, ly_mm, lz_mm = normalize_copper_stackup(board)
    masks = build_net_aware_3d_masks(board, cu_layers, x0, y0, lx_mm, ly_mm, nx, ny)
    return masks.cu_mask, masks.via_mask, cu_layers, x0, y0, lx_mm, ly_mm, lz_mm


def _pick_farthest_connected_copper(
    cu_mask_or_masks: np.ndarray | NetAwareVoxelMasks,
) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    if isinstance(cu_mask_or_masks, NetAwareVoxelMasks):
        p_src, p_snk, _ = pick_farthest_connected_copper(cu_mask_or_masks)
        return p_src, p_snk
    cu_mask = np.asarray(cu_mask_or_masks, dtype=bool)
    nz, ny, nx = cu_mask.shape
    masks = NetAwareVoxelMasks(
        cu_mask=cu_mask,
        via_mask=np.zeros_like(cu_mask, dtype=bool),
        via_z_link=np.zeros((max(nz - 1, 1), ny, nx), dtype=bool),
        net_grid=np.zeros((nz, ny, nx), dtype=np.int32),
        multi_net_conflict=np.zeros((nz, ny, nx), dtype=bool),
        conflict_nets={},
        net_name_to_id={},
        id_to_net_name={},
        has_labeled_nets=False,
        cross_net_voxel_conflicts=0,
    )
    p_src, p_snk, _ = pick_farthest_connected_copper(masks)
    return p_src, p_snk


def _assemble_fvm_matrix(
    g_x: np.ndarray,
    g_y: np.ndarray,
    g_z: np.ndarray,
    robin_top: np.ndarray | None = None,
    robin_bot: np.ndarray | None = None,
    ground_idx: int | None = None,
) -> sparse.csc_matrix:
    nz, ny, nx = g_x.shape[0], g_x.shape[1], g_x.shape[2] + 1
    n = nx * ny * nz
    idx_grid = np.arange(n, dtype=np.int64).reshape((nz, ny, nx))
    rows: list[np.ndarray] = []
    cols: list[np.ndarray] = []
    vals: list[np.ndarray] = []
    diag = np.zeros(n, dtype=np.float64)

    def _add(p: np.ndarray, q: np.ndarray, c: np.ndarray) -> None:
        pf, qf, cf = p.ravel(), q.ravel(), c.ravel()
        rows.extend([pf, qf])
        cols.extend([qf, pf])
        vals.extend([-cf, -cf])
        np.add.at(diag, pf, cf)
        np.add.at(diag, qf, cf)

    if nx > 1:
        _add(idx_grid[:, :, :-1], idx_grid[:, :, 1:], g_x)
    if ny > 1:
        _add(idx_grid[:, :-1, :], idx_grid[:, 1:, :], g_y)
    if nz > 1:
        _add(idx_grid[:-1, :, :], idx_grid[1:, :, :], g_z)

    if robin_top is not None:
        np.add.at(diag, idx_grid[nz - 1, :, :].ravel(), robin_top.ravel())
    if robin_bot is not None:
        np.add.at(diag, idx_grid[0, :, :].ravel(), robin_bot.ravel())

    all_i = np.arange(n, dtype=np.int64)
    rows.append(all_i)
    cols.append(all_i)
    vals.append(diag)
    mat = sparse.csc_matrix(
        (np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))),
        shape=(n, n),
    )
    if ground_idx is not None:
        mat = mat.tolil()
        mat.rows[ground_idx] = [ground_idx]
        mat.data[ground_idx] = [1.0]
        mat = mat.tocsc()
    return mat


def _face_conductivities_net_aware(
    sig_xy: np.ndarray,
    sig_z: np.ndarray,
    masks: NetAwareVoxelMasks | None,
    sigma_fr4_s_m: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    nz, ny, nx = sig_xy.shape
    if masks is None:
        sh_x = 2.0 * sig_xy[:, :, :-1] * sig_xy[:, :, 1:] / np.maximum(sig_xy[:, :, :-1] + sig_xy[:, :, 1:], 1e-300)
        sh_y = 2.0 * sig_xy[:, :-1, :] * sig_xy[:, 1:, :] / np.maximum(sig_xy[:, :-1, :] + sig_xy[:, 1:, :], 1e-300)
        sh_z = 2.0 * sig_z[:-1, :, :] * sig_z[1:, :, :] / np.maximum(sig_z[:-1, :, :] + sig_z[1:, :, :], 1e-300)
        return sh_x, sh_y, sh_z

    net_grid = masks.net_grid
    cu_mask = masks.cu_mask
    via_z_link = masks.via_z_link

    if masks.has_labeled_nets:
        same_x = (net_grid[:, :, :-1] > 0) & (net_grid[:, :, :-1] == net_grid[:, :, 1:])
        same_y = (net_grid[:, :-1, :] > 0) & (net_grid[:, :-1, :] == net_grid[:, 1:, :])
        same_z = via_z_link[: nz - 1] & (net_grid[:-1, :, :] > 0) & (net_grid[:-1, :, :] == net_grid[1:, :, :])
    else:
        same_x = cu_mask[:, :, :-1] & cu_mask[:, :, 1:]
        same_y = cu_mask[:, :-1, :] & cu_mask[:, 1:, :]
        same_z = via_z_link[: nz - 1] & cu_mask[:-1, :, :] & cu_mask[1:, :, :]

    harm_x = 2.0 * sig_xy[:, :, :-1] * sig_xy[:, :, 1:] / np.maximum(sig_xy[:, :, :-1] + sig_xy[:, :, 1:], 1e-300)
    harm_y = 2.0 * sig_xy[:, :-1, :] * sig_xy[:, 1:, :] / np.maximum(sig_xy[:, :-1, :] + sig_xy[:, 1:, :], 1e-300)
    harm_z = 2.0 * sig_z[:-1, :, :] * sig_z[1:, :, :] / np.maximum(sig_z[:-1, :, :] + sig_z[1:, :, :], 1e-300)

    sh_x = np.where(same_x, harm_x, sigma_fr4_s_m)
    sh_y = np.where(same_y, harm_y, sigma_fr4_s_m)
    sh_z = np.where(same_z, harm_z, sigma_fr4_s_m)
    return sh_x, sh_y, sh_z


def _solve_spd_with_fallback(
    a_mat: sparse.csc_matrix,
    b_vec: np.ndarray,
    *,
    tol: float,
    max_iter: int,
    direct_threshold: int = 20000,
) -> SparseSolveResult:
    """Solve SPD sparse system via SSOR-PCG, retrying or falling back to splu on stall."""
    sr = pcg_solve(a_mat, b_vec, tol=tol, max_iter=max_iter, precond="ssor")
    if sr.converged:
        return sr
    b_norm = float(np.linalg.norm(b_vec))
    if b_norm == 0.0:
        return sr
    if sr.rel_residual <= tol * 100.0:
        sr_tight = pcg_solve(
            a_mat, b_vec, tol=max(tol * 0.02, 1e-14), max_iter=max_iter, precond="ssor"
        )
        if sr_tight.rel_residual <= tol * 10.0:
            return SparseSolveResult(
                x=sr_tight.x,
                method_used=sr_tight.method_used,
                precond_used=sr_tight.precond_used,
                iterations=sr_tight.iterations,
                rel_residual=sr_tight.rel_residual,
                converged=True,
                solve_ms=sr.solve_ms + sr_tight.solve_ms,
            )
        if sr_tight.rel_residual < sr.rel_residual:
            sr = sr_tight
    if a_mat.shape[0] <= direct_threshold:
        t0 = time.perf_counter()
        b_arr = np.asarray(b_vec, dtype=np.float64)
        lu = splu(a_mat)
        x_dir = lu.solve(b_arr)
        for _ in range(2):
            x_dir = x_dir + lu.solve(b_arr - a_mat @ x_dir)
        true_res = float(np.linalg.norm(a_mat @ x_dir - b_arr) / b_norm)
        return SparseSolveResult(
            x=x_dir,
            method_used="splu",
            precond_used="none",
            iterations=sr.iterations,
            rel_residual=true_res,
            converged=bool(true_res <= tol * 10.0),
            solve_ms=sr.solve_ms + (time.perf_counter() - t0) * 1e3,
        )
    return sr


def _solve_electrical_step(
    sig_xy: np.ndarray,
    sig_z: np.ndarray,
    dx: float,
    dy: float,
    dz: float,
    src_idx: int,
    snk_idx: int,
    current_a: float,
    *,
    masks: NetAwareVoxelMasks | None = None,
    sigma_fr4_s_m: float = 1.0e-12,
    linear_tol: float = 1e-12,
    linear_max_iter: int = 1200,
) -> dict[str, Any]:
    """Solve 3D conduction with Dirichlet V=0 at sink and current source at src."""
    nz, ny, nx = sig_xy.shape
    n = nx * ny * nz
    sh_x, sh_y, sh_z = _face_conductivities_net_aware(sig_xy, sig_z, masks, sigma_fr4_s_m)
    gx = sh_x * (dy * dz / dx)
    gy = sh_y * (dx * dz / dy)
    gz = sh_z * (dx * dy / dz)

    a_el_raw = _assemble_fvm_matrix(gx, gy, gz)
    diag_raw = a_el_raw.diagonal()
    active = (diag_raw > 0.0)
    if masks is not None and sigma_fr4_s_m <= 1e-6:
        # Isolate the active copper connected component containing src_idx & snk_idx
        # to eliminate 1e19-contrast floating FR-4 / island conditioning degradation.
        from collections import deque

        sz0, rem0 = divmod(src_idx, ny * nx)
        sy0, sx0 = divmod(rem0, nx)
        kz0, remk = divmod(snk_idx, ny * nx)
        ky0, kxk = divmod(remk, nx)
        nid_src = int(masks.net_grid[sz0, sy0, sx0])
        if (not masks.has_labeled_nets) or nid_src > 0:
            visited = np.zeros((nz, ny, nx), dtype=bool)
            visited[sz0, sy0, sx0] = True
            q: deque[tuple[int, int, int]] = deque([(sz0, sy0, sx0)])
            while q:
                cz, cy, cx = q.popleft()
                for dy_s, dx_s in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    ny_, nx_ = cy + dy_s, cx + dx_s
                    if 0 <= ny_ < ny and 0 <= nx_ < nx and not visited[cz, ny_, nx_]:
                        ok_n = (
                            masks.net_grid[cz, ny_, nx_] == nid_src
                            if masks.has_labeled_nets
                            else bool(masks.cu_mask[cz, ny_, nx_])
                        )
                        if ok_n:
                            visited[cz, ny_, nx_] = True
                            q.append((cz, ny_, nx_))
                if cz + 1 < nz and masks.via_z_link[cz, cy, cx] and not visited[cz + 1, cy, cx]:
                    ok_u = (
                        masks.net_grid[cz + 1, cy, cx] == nid_src
                        if masks.has_labeled_nets
                        else bool(masks.cu_mask[cz + 1, cy, cx])
                    )
                    if ok_u:
                        visited[cz + 1, cy, cx] = True
                        q.append((cz + 1, cy, cx))
                if cz - 1 >= 0 and masks.via_z_link[cz - 1, cy, cx] and not visited[cz - 1, cy, cx]:
                    ok_d = (
                        masks.net_grid[cz - 1, cy, cx] == nid_src
                        if masks.has_labeled_nets
                        else bool(masks.cu_mask[cz - 1, cy, cx])
                    )
                    if ok_d:
                        visited[cz - 1, cy, cx] = True
                        q.append((cz - 1, cy, cx))
            if visited[kz0, ky0, kxk]:
                active &= visited.ravel()
    active[snk_idx] = False
    free = np.flatnonzero(active)

    v_vec = np.zeros(n, dtype=np.float64)
    if free.size == 0 or not active[src_idx]:
        return {
            "v_vec": v_vec,
            "q_joule": np.zeros(n, dtype=np.float64),
            "v_drop": 0.0,
            "kcl_err": 1.0 if current_a != 0.0 else 0.0,
            "p_joule_w": 0.0,
            "converged": current_a == 0.0,
            "pcg_iters": 0,
            "pcg_res": 0.0,
        }

    a_free = a_el_raw[free][:, free].tocsc()
    rhs_full = np.zeros(n, dtype=np.float64)
    rhs_full[src_idx] = current_a
    sr = _solve_spd_with_fallback(
        a_free, rhs_full[free], tol=linear_tol, max_iter=linear_max_iter
    )
    v_vec[free] = sr.x

    i_react = a_el_raw @ v_vec
    i_in = float(i_react[src_idx])
    i_out = float(-i_react[snk_idx])
    kcl_err = abs(i_in - i_out) / max(abs(current_a), 1e-30) if current_a > 0.0 else 0.0

    idx_grid = np.arange(n, dtype=np.int64).reshape((nz, ny, nx))
    v_grid = v_vec.reshape((nz, ny, nx))
    q_joule = np.zeros(n, dtype=np.float64)

    def _scatter(p: np.ndarray, q: np.ndarray, g: np.ndarray, dv: np.ndarray) -> None:
        pj = g * dv * dv
        np.add.at(q_joule, p.ravel(), (0.5 * pj).ravel())
        np.add.at(q_joule, q.ravel(), (0.5 * pj).ravel())

    if nx > 1:
        _scatter(idx_grid[:, :, :-1], idx_grid[:, :, 1:], gx, v_grid[:, :, :-1] - v_grid[:, :, 1:])
    if ny > 1:
        _scatter(idx_grid[:, :-1, :], idx_grid[:, 1:, :], gy, v_grid[:, :-1, :] - v_grid[:, 1:, :])
    if nz > 1:
        _scatter(idx_grid[:-1, :, :], idx_grid[1:, :, :], gz, v_grid[:-1, :, :] - v_grid[1:, :, :])

    v_drop = float(v_vec[src_idx] - v_vec[snk_idx])
    return {
        "v_vec": v_vec,
        "q_joule": q_joule,
        "v_drop": v_drop,
        "kcl_err": float(kcl_err),
        "p_joule_w": float(np.sum(q_joule)),
        "converged": bool(sr.converged),
        "pcg_iters": int(sr.iterations),
        "pcg_res": float(sr.rel_residual),
    }


def _build_electrical_conductivity(
    masks: NetAwareVoxelMasks,
    cu_layers: list[Any],
    dz: float,
    sigma_cu_s_m: float,
    sigma_fr4_s_m: float,
    copper_thickness_scale: float,
) -> tuple[np.ndarray, np.ndarray]:
    nz, ny, nx = masks.cu_mask.shape
    sig0_xy = np.full((nz, ny, nx), sigma_fr4_s_m, dtype=np.float64)
    sig0_z = np.full((nz, ny, nx), sigma_fr4_s_m, dtype=np.float64)
    for iz in range(nz):
        t_cu_m = float(getattr(cu_layers[iz], "thickness_m", 35e-6) or 35e-6) * copper_thickness_scale
        phi = min(max(t_cu_m / max(dz, 1e-6), 0.02), 0.95)
        sig_eff_xy = phi * sigma_cu_s_m
        sig0_xy[iz] = np.where(masks.cu_mask[iz], sig_eff_xy, sigma_fr4_s_m)
        sig0_z[iz] = np.where(masks.via_mask[iz], 0.25 * sigma_cu_s_m, sigma_fr4_s_m)
    return sig0_xy, sig0_z


def _solve_electrical_conductances_step(
    gx: np.ndarray,
    gy: np.ndarray,
    gz: np.ndarray,
    src_idx: int,
    snk_idx: int,
    current_a: float,
    *,
    masks: NetAwareVoxelMasks | None = None,
    sigma_fr4_s_m: float = 1.0e-12,
    linear_tol: float = 1e-12,
    linear_max_iter: int = 1200,
) -> dict[str, Any]:
    """Solve 3D conduction from precomputed face conductances [S] with V=0 at sink."""
    nz = int(gx.shape[0])
    ny = int(gx.shape[1])
    nx = int(gx.shape[2]) + 1
    n = nx * ny * nz

    a_el_raw = assemble_structured_3d_fvm_conductance(gx, gy, gz)
    diag_raw = a_el_raw.diagonal()
    active = diag_raw > 0.0
    if masks is not None and sigma_fr4_s_m <= 1e-6:
        from collections import deque

        sz0, rem0 = divmod(src_idx, ny * nx)
        sy0, sx0 = divmod(rem0, nx)
        kz0, remk = divmod(snk_idx, ny * nx)
        ky0, kxk = divmod(remk, nx)
        nid_src = int(masks.net_grid[sz0, sy0, sx0])
        if (not masks.has_labeled_nets) or nid_src > 0:
            visited = np.zeros((nz, ny, nx), dtype=bool)
            visited[sz0, sy0, sx0] = True
            q: deque[tuple[int, int, int]] = deque([(sz0, sy0, sx0)])
            while q:
                cz, cy, cx = q.popleft()
                for dy_s, dx_s in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    ny_, nx_ = cy + dy_s, cx + dx_s
                    if 0 <= ny_ < ny and 0 <= nx_ < nx and not visited[cz, ny_, nx_]:
                        ok_n = (
                            masks.net_grid[cz, ny_, nx_] == nid_src
                            if masks.has_labeled_nets
                            else bool(masks.cu_mask[cz, ny_, nx_])
                        )
                        if ok_n:
                            visited[cz, ny_, nx_] = True
                            q.append((cz, ny_, nx_))
                if cz + 1 < nz and masks.via_z_link[cz, cy, cx] and not visited[cz + 1, cy, cx]:
                    ok_u = (
                        masks.net_grid[cz + 1, cy, cx] == nid_src
                        if masks.has_labeled_nets
                        else bool(masks.cu_mask[cz + 1, cy, cx])
                    )
                    if ok_u:
                        visited[cz + 1, cy, cx] = True
                        q.append((cz + 1, cy, cx))
                if cz - 1 >= 0 and masks.via_z_link[cz - 1, cy, cx] and not visited[cz - 1, cy, cx]:
                    ok_d = (
                        masks.net_grid[cz - 1, cy, cx] == nid_src
                        if masks.has_labeled_nets
                        else bool(masks.cu_mask[cz - 1, cy, cx])
                    )
                    if ok_d:
                        visited[cz - 1, cy, cx] = True
                        q.append((cz - 1, cy, cx))
            if visited[kz0, ky0, kxk]:
                active &= visited.ravel()
    active[snk_idx] = False
    free = np.flatnonzero(active)

    v_vec = np.zeros(n, dtype=np.float64)
    if free.size == 0 or not active[src_idx]:
        return {
            "v_vec": v_vec,
            "q_joule": np.zeros(n, dtype=np.float64),
            "v_drop": 0.0,
            "kcl_err": 1.0 if current_a != 0.0 else 0.0,
            "p_joule_w": 0.0,
            "converged": current_a == 0.0,
            "pcg_iters": 0,
            "pcg_res": 0.0,
        }

    a_free = a_el_raw[free][:, free].tocsc()
    rhs_full = np.zeros(n, dtype=np.float64)
    rhs_full[src_idx] = current_a
    sr = _solve_spd_with_fallback(
        a_free, rhs_full[free], tol=linear_tol, max_iter=linear_max_iter
    )
    v_vec[free] = sr.x

    i_react = a_el_raw @ v_vec
    i_in = float(i_react[src_idx])
    i_out = float(-i_react[snk_idx])
    kcl_err = abs(i_in - i_out) / max(abs(current_a), 1e-30) if current_a > 0.0 else 0.0

    idx_grid = np.arange(n, dtype=np.int64).reshape((nz, ny, nx))
    v_grid = v_vec.reshape((nz, ny, nx))
    q_joule = np.zeros(n, dtype=np.float64)

    def _scatter(p: np.ndarray, q: np.ndarray, g: np.ndarray, dv: np.ndarray) -> None:
        pj = g * dv * dv
        np.add.at(q_joule, p.ravel(), (0.5 * pj).ravel())
        np.add.at(q_joule, q.ravel(), (0.5 * pj).ravel())

    if nx > 1:
        _scatter(idx_grid[:, :, :-1], idx_grid[:, :, 1:], gx, v_grid[:, :, :-1] - v_grid[:, :, 1:])
    if ny > 1:
        _scatter(idx_grid[:, :-1, :], idx_grid[:, 1:, :], gy, v_grid[:, :-1, :] - v_grid[:, 1:, :])
    if nz > 1:
        _scatter(idx_grid[:-1, :, :], idx_grid[1:, :, :], gz, v_grid[:-1, :, :] - v_grid[1:, :, :])

    v_drop = float(v_vec[src_idx] - v_vec[snk_idx])
    return {
        "v_vec": v_vec,
        "q_joule": q_joule,
        "v_drop": v_drop,
        "kcl_err": float(kcl_err),
        "p_joule_w": float(np.sum(q_joule)),
        "converged": bool(sr.converged),
        "pcg_iters": int(sr.iterations),
        "pcg_res": float(sr.rel_residual),
    }


def solve_board_voxel_3d_dc_ir(
    board_path: str | Path | Any,
    *,
    nx: int = 16,
    ny: int = 16,
    current_a: float = 3.0,
    t_ref_c: float = 25.0,
    sigma_cu_s_m: float = 5.8e7,
    sigma_fr4_s_m: float = 1.0e-12,
    copper_thickness_scale: float = 1.0,
    ports: Sequence[Mapping[str, Any]] | None = None,
    allow_auto_ports: bool = True,
    linear_tol: float = 1e-12,
    linear_max_iter: int = 1200,
    kcl_rel_tol: float = 1e-10,
    memory_budget_mb: float = 2048.0,
    low_precision_opt_in: bool = False,
    comparison_regions: Sequence[Mapping[str, Any]] | None = None,
    board_sha256: str | None = None,
    board_filename: str | None = None,
    board_index: int = 0,
    material_basis: str = "nominal_assumed",
) -> dict[str, Any]:
    """Solve standalone 3D DC IR drop with net-aware cross-net barriers."""
    t_start = time.perf_counter()
    check_solver_cancelled()

    curr_val = _require_nonneg_finite(current_a, "current_a", error_code="INVALID_CURRENT")
    t_ref_val = _require_finite_real(t_ref_c, "t_ref_c")
    sig_cu_val = _require_positive_finite(sigma_cu_s_m, "sigma_cu_s_m")
    sig_fr4_val = _require_nonneg_finite(sigma_fr4_s_m, "sigma_fr4_s_m")
    cu_scale = _require_positive_finite(copper_thickness_scale, "copper_thickness_scale")
    lin_tol = _require_positive_finite(linear_tol, "linear_tol")

    requested_params = {
        "nx": nx,
        "ny": ny,
        "current_a": curr_val,
        "t_ref_c": t_ref_val,
        "sigma_cu_s_m": sig_cu_val,
        "sigma_fr4_s_m": sig_fr4_val,
        "copper_thickness_scale": cu_scale,
        "ports": None if ports is None else [dict(p) for p in ports],
        "allow_auto_ports": bool(allow_auto_ports),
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
        workflow="dc_ir",
        memory_budget_mb=memory_budget_mb,
        low_precision_opt_in=low_precision_opt_in,
    )

    t1 = time.perf_counter()
    masks = build_net_aware_3d_masks(board, cu_layers, x0, y0, lx_mm, ly_mm, nx_eff, ny_eff)
    t_vox = time.perf_counter() - t1

    resolved_ports = resolve_and_validate_ports(
        masks,
        cu_layers,
        x0,
        y0,
        lx_mm,
        ly_mm,
        ports=ports,
        allow_auto_ports=allow_auto_ports,
    )
    warnings = list(dict.fromkeys([*budget_warnings, *resolved_ports.warnings]))
    if sig_fr4_val > 1e-6:
        warnings.append("elevated_dielectric_conductivity")

    src_pt = resolved_ports.src_voxel
    snk_pt = resolved_ports.snk_voxel
    src_idx = (src_pt[0] * ny_eff + src_pt[1]) * nx_eff + src_pt[2]
    snk_idx = (snk_pt[0] * ny_eff + snk_pt[1]) * nx_eff + snk_pt[2]

    dx = (lx_mm * 1e-3) / nx_eff
    dy = (ly_mm * 1e-3) / ny_eff
    z_geom = compute_stackup_z_geometry(
        board, cu_layers, lz_mm, copper_thickness_scale=cu_scale
    )
    gx_el, gy_el, gz_el = build_electrical_face_conductances(
        masks,
        z_geom,
        dx,
        dy,
        sigma_cu=sig_cu_val,
        sigma_fr4=sig_fr4_val,
    )

    t2 = time.perf_counter()
    if curr_val == 0.0:
        unit_el = _solve_electrical_conductances_step(
            gx_el,
            gy_el,
            gz_el,
            src_idx,
            snk_idx,
            1.0,
            masks=masks,
            sigma_fr4_s_m=sig_fr4_val,
            linear_tol=lin_tol,
            linear_max_iter=linear_max_iter,
        )
        r_dc = float(unit_el["v_drop"])
        v_drop = 0.0
        p_joule = 0.0
        kcl_err = 0.0
        converged = bool(unit_el["converged"])
        q_joule = np.zeros(nx_eff * ny_eff * nz, dtype=np.float64)
        v_vec_out = np.zeros(nx_eff * ny_eff * nz, dtype=np.float64)
        pcg_iters = int(unit_el["pcg_iters"])
        pcg_res = float(unit_el["pcg_res"])
    else:
        el_res = _solve_electrical_conductances_step(
            gx_el,
            gy_el,
            gz_el,
            src_idx,
            snk_idx,
            curr_val,
            masks=masks,
            sigma_fr4_s_m=sig_fr4_val,
            linear_tol=lin_tol,
            linear_max_iter=linear_max_iter,
        )
        v_drop = float(el_res["v_drop"])
        r_dc = float(v_drop / curr_val)
        p_joule = float(el_res["p_joule_w"])
        kcl_err = float(el_res["kcl_err"])
        converged = bool(el_res["converged"])
        q_joule = el_res["q_joule"]
        v_vec_out = el_res["v_vec"]
        pcg_iters = int(el_res["pcg_iters"])
        pcg_res = float(el_res["pcg_res"])
    t_solve = time.perf_counter() - t2

    ok = bool(converged and kcl_err < kcl_rel_tol)
    if not converged:
        warnings.append("linear_solver_non_converged")

    if not ok:
        conf_level = "unverified"
    elif (
        resolved_ports.port_mode == "auto_exploratory"
        or "low_precision_opt_in_applied" in warnings
        or sig_fr4_val > 1e-6
    ):
        conf_level = "screen_only"
    else:
        conf_level = "verified"

    pk_field = q_joule.reshape((nz, ny_eff, nx_eff))
    if np.max(pk_field) == 0.0:
        pk_field[src_pt] = 1.0
    peak_voxel, hotspot_mm, hotspot_region = compute_hotspot_summary(
        pk_field, board, cu_layers, x0, y0, lx_mm, ly_mm, lz_mm, z_geom=z_geom
    )

    case_spec = build_case_spec(
        workflow="dc_ir",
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
        current_a=curr_val,
        port_mode=resolved_ports.port_mode,
        ports=resolved_ports.ports_resolved,
        sigma_cu_s_m=sig_cu_val,
        sigma_fr4_s_m=sig_fr4_val,
        tcr_cu_per_k=0.0,
        t_ref_c=t_ref_val,
        copper_thickness_scale=cu_scale,
        material_basis=material_basis,
        memory_budget_mb=memory_budget_mb,
        low_precision_opt_in=low_precision_opt_in,
        linear_tol=lin_tol,
        linear_max_iter=linear_max_iter,
        kcl_rel_tol=kcl_rel_tol,
        comparison_regions=comparison_regions,
    ).to_dict()

    applied_params = {
        "nx": nx_eff,
        "ny": ny_eff,
        "nz": nz,
        "current_a": curr_val,
        "t_ref_c": t_ref_val,
        "sigma_cu_s_m": sig_cu_val,
        "sigma_fr4_s_m": sig_fr4_val,
        "copper_thickness_scale": cu_scale,
        "port_mode": resolved_ports.port_mode,
        "low_precision_opt_in": bool(low_precision_opt_in),
    }

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_RealBoard_Voxel_DC_IR_NetAware_FVM_SSOR_PCG",
        material_basis=material_basis,
        validity_bounds=(
            f"grid={nx_eff}x{ny_eff}x{nz}, I={curr_val:.2f}A, port_mode={resolved_ports.port_mode}",
            f"Vdrop={v_drop * 1e3:.3f}mV, R={r_dc * 1e3:.3f}mOhm, KCL={kcl_err:.2e}",
        ),
        failure_conditions=(
            "Steady isothermal DC conduction at t_ref_c (decoupled from self-heating)",
        ),
        confidence_level=conf_level,
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "converged": bool(converged),
        "kcl_err_rel": float(kcl_err),
    }

    out_dc: dict[str, Any] = {
        "board": board_meta["filename"],
        "grid": [nx_eff, ny_eff, nz],
        "cu_voxel_fraction": float(np.mean(masks.cu_mask)),
        "cross_net_voxel_conflicts": masks.cross_net_voxel_conflicts,
        "src_voxel": list(src_pt),
        "snk_voxel": list(snk_pt),
        "port_mode": resolved_ports.port_mode,
        "rail_verified": bool(resolved_ports.rail_verified and ok),
        "net_name": resolved_ports.net_name,
        "ports": resolved_ports.ports_resolved,
        "current_a": curr_val,
        "v_drop_v": v_drop,
        "r_dc_ohm": r_dc,
        "p_joule_w": p_joule,
        "kcl_err_rel": kcl_err,
        "converged": bool(converged),
        "pcg_iters": pcg_iters,
        "pcg_res": pcg_res,
        "peak_voxel": peak_voxel,
        "hotspot_mm": hotspot_mm,
        "hotspot_region": hotspot_region,
        "warnings": warnings,
        "stage_timings_s": {
            "load_and_stackup": round(t_load, 6),
            "voxel_masks": round(t_vox, 6),
            "solve_dc_ir": round(t_solve, 6),
            "total": round(time.perf_counter() - t_start, 6),
        },
        "requested_params": requested_params,
        "applied_params": applied_params,
        "case_spec": case_spec,
        "provenance": prov,
    }
    if comparison_regions is not None:
        v_3d_out = v_vec_out.reshape((nz, ny_eff, nx_eff))
        out_dc["regions"] = extract_comparison_regions(
            comparison_regions,
            cu_layers,
            x0,
            y0,
            lx_mm,
            ly_mm,
            nx_eff,
            ny_eff,
            v_3d=v_3d_out,
            v_snk=float(v_3d_out[snk_pt]),
            masks=masks,
            active_net_name=resolved_ports.net_name,
        )
    return out_dc


def solve_board_voxel_3d_electrothermal(
    board_path: str | Path | Any,
    *,
    nx: int = 16,
    ny: int = 16,
    current_a: float = 3.0,
    h_conv_w_m2k: float = 18.0,
    h_top_w_m2k: float | None = None,
    h_bot_w_m2k: float | None = None,
    t_amb_c: float = 25.0,
    t_ref_c: float = 25.0,
    tcr_cu_per_k: float = 0.00393,
    k_cu: float = 385.0,
    k_fr4_xy: float = 0.8,
    k_fr4_z: float = 0.35,
    sigma_cu_s_m: float = 5.8e7,
    sigma_fr4_s_m: float = 1.0e-12,
    copper_thickness_scale: float = 1.0,
    component_powers_w: Mapping[str, float] | None = None,
    heat_sources: Sequence[Mapping[str, Any]] | None = None,
    demo_synthetic: bool = False,
    ports: Sequence[Mapping[str, Any]] | None = None,
    allow_auto_ports: bool = True,
    max_picard: int = 20,
    tol_t_k: float = 1e-4,
    picard_damping: float = 0.5,
    linear_tol: float = 1e-12,
    linear_max_iter: int = 1200,
    energy_rel_tol: float = 1e-10,
    kcl_rel_tol: float = 1e-10,
    memory_budget_mb: float = 2048.0,
    low_precision_opt_in: bool = False,
    comparison_regions: Sequence[Mapping[str, Any]] | None = None,
    board_sha256: str | None = None,
    board_filename: str | None = None,
    board_index: int = 0,
    material_basis: str = "nominal_assumed",
) -> dict[str, Any]:
    """Solve bidirectionally coupled 3D electro-thermal FVM on a real PCB."""
    t_start = time.perf_counter()
    check_solver_cancelled()

    curr_val = _require_nonneg_finite(current_a, "current_a", error_code="INVALID_CURRENT")
    h_top = _require_nonneg_finite(
        h_conv_w_m2k if h_top_w_m2k is None else h_top_w_m2k, "h_top_w_m2k"
    )
    h_bot = _require_nonneg_finite(
        h_conv_w_m2k if h_bot_w_m2k is None else h_bot_w_m2k, "h_bot_w_m2k"
    )
    if h_top + h_bot <= 0.0:
        raise InputValidationError(
            "Electrothermal solve requires h_top_w_m2k + h_bot_w_m2k > 0",
            error_code="INVALID_BOUNDARY_CONDITION",
        )
    t_amb = _require_finite_real(t_amb_c, "t_amb_c")
    t_ref_val = _require_finite_real(t_ref_c, "t_ref_c")
    tcr_val = _require_nonneg_finite(tcr_cu_per_k, "tcr_cu_per_k")
    k_cu_val = _require_positive_finite(k_cu, "k_cu")
    k_xy_val = _require_positive_finite(k_fr4_xy, "k_fr4_xy")
    k_z_val = _require_positive_finite(k_fr4_z, "k_fr4_z")
    sig_cu_val = _require_positive_finite(sigma_cu_s_m, "sigma_cu_s_m")
    sig_fr4_val = _require_nonneg_finite(sigma_fr4_s_m, "sigma_fr4_s_m")
    cu_scale = _require_positive_finite(copper_thickness_scale, "copper_thickness_scale")
    lin_tol = _require_positive_finite(linear_tol, "linear_tol")
    omega = _require_positive_finite(picard_damping, "picard_damping")
    if omega > 1.0:
        raise InputValidationError(
            f"picard_damping must be in (0, 1], got {omega}",
            error_code="INVALID_PARAMETER",
        )
    if isinstance(max_picard, bool) or not isinstance(max_picard, int) or max_picard < 1:
        raise InputValidationError(
            f"max_picard must be an integer >= 1, got {max_picard!r}",
            error_code="INVALID_PARAMETER",
        )

    requested_params = {
        "nx": nx,
        "ny": ny,
        "current_a": curr_val,
        "h_conv_w_m2k": h_conv_w_m2k,
        "h_top_w_m2k": h_top,
        "h_bot_w_m2k": h_bot,
        "t_amb_c": t_amb,
        "t_ref_c": t_ref_val,
        "tcr_cu_per_k": tcr_val,
        "k_cu": k_cu_val,
        "k_fr4_xy": k_xy_val,
        "k_fr4_z": k_z_val,
        "sigma_cu_s_m": sig_cu_val,
        "sigma_fr4_s_m": sig_fr4_val,
        "copper_thickness_scale": cu_scale,
        "component_powers_w": None if component_powers_w is None else dict(component_powers_w),
        "heat_sources": None if heat_sources is None else [dict(s) for s in heat_sources],
        "demo_synthetic": bool(demo_synthetic),
        "ports": None if ports is None else [dict(p) for p in ports],
        "allow_auto_ports": bool(allow_auto_ports),
        "max_picard": max_picard,
        "tol_t_k": tol_t_k,
        "picard_damping": omega,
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
        workflow="electrothermal",
        memory_budget_mb=memory_budget_mb,
        low_precision_opt_in=low_precision_opt_in,
    )

    t1 = time.perf_counter()
    masks = build_net_aware_3d_masks(board, cu_layers, x0, y0, lx_mm, ly_mm, nx_eff, ny_eff)
    t_vox = time.perf_counter() - t1

    resolved_ports = resolve_and_validate_ports(
        masks,
        cu_layers,
        x0,
        y0,
        lx_mm,
        ly_mm,
        ports=ports,
        allow_auto_ports=allow_auto_ports,
    )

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
        power_w=0.0,
        demo_synthetic=bool(demo_synthetic),
        allow_empty=True,
    )

    warnings = list(dict.fromkeys([*budget_warnings, *resolved_ports.warnings, *hs_res.warnings]))
    if sig_fr4_val > 1e-6:
        warnings.append("elevated_dielectric_conductivity")

    src_pt = resolved_ports.src_voxel
    snk_pt = resolved_ports.snk_voxel
    src_idx = (src_pt[0] * ny_eff + src_pt[1]) * nx_eff + src_pt[2]
    snk_idx = (snk_pt[0] * ny_eff + snk_pt[1]) * nx_eff + snk_pt[2]

    n = nx_eff * ny_eff * nz
    dx = (lx_mm * 1e-3) / nx_eff
    dy = (ly_mm * 1e-3) / ny_eff
    z_geom = compute_stackup_z_geometry(
        board, cu_layers, lz_mm, copper_thickness_scale=cu_scale
    )

    gx_th, gy_th, gz_th, g_top, g_bot, _, _ = build_thermal_voxel_conductances(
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
    a_th = assemble_structured_3d_fvm_conductance(
        gx_th, gy_th, gz_th, g_top=g_top, g_bot=g_bot
    )

    gx0_el, gy0_el, gz0_el = build_electrical_face_conductances(
        masks,
        z_geom,
        dx,
        dy,
        sigma_cu=sig_cu_val,
        sigma_fr4=sig_fr4_val,
    )

    q_ic = hs_res.rhs_3d.ravel()
    p_ic_w = float(np.sum(q_ic))
    dt_grid = np.zeros((nz, ny_eff, nx_eff), dtype=np.float64)
    idx_grid = np.arange(n, dtype=np.int64).reshape((nz, ny_eff, nx_eff))

    v_vec_final = np.zeros(n, dtype=np.float64)
    v_drop_cold = 0.0
    v_drop_hot = 0.0
    r_cold = 0.0
    r_hot = 0.0
    p_joule_w = 0.0
    kcl_err = 0.0
    e_err = 0.0
    picard_iters = 0
    converged = False
    clamp_triggered = False
    el_converged = True
    th_converged = True

    t_solve0 = time.perf_counter()
    if curr_val == 0.0:
        unit_cold = _solve_electrical_conductances_step(
            gx0_el,
            gy0_el,
            gz0_el,
            src_idx,
            snk_idx,
            1.0,
            masks=masks,
            sigma_fr4_s_m=sig_fr4_val,
            linear_tol=lin_tol,
            linear_max_iter=linear_max_iter,
        )
        r_cold = float(unit_cold["v_drop"])
        el_converged = bool(unit_cold["converged"])
        if p_ic_w > 0.0:
            sr_th = _solve_spd_with_fallback(a_th, q_ic, tol=lin_tol, max_iter=linear_max_iter)
            th_converged = bool(sr_th.converged)
            dt_grid = sr_th.x.reshape((nz, ny_eff, nx_eff))
            q_conv = float(
                np.sum(g_top.ravel() * dt_grid.ravel()[idx_grid[nz - 1, :, :].ravel()])
                + np.sum(g_bot.ravel() * dt_grid.ravel()[idx_grid[0, :, :].ravel()])
            )
            e_err = abs(p_ic_w - q_conv) / max(p_ic_w, 1e-30)
        dt_eff = (t_amb + dt_grid) - t_ref_val
        if np.any(dt_eff > 220.0):
            clamp_triggered = True
            dt_eff = np.clip(dt_eff, -200.0, 220.0)
        t_factor_hot = np.maximum(1.0 + tcr_val * dt_eff, 1e-6)
        gx_hot, gy_hot, gz_hot = build_electrical_face_conductances(
            masks,
            z_geom,
            dx,
            dy,
            sigma_cu=sig_cu_val,
            sigma_fr4=sig_fr4_val,
            t_factor_3d=t_factor_hot,
        )
        unit_hot = _solve_electrical_conductances_step(
            gx_hot,
            gy_hot,
            gz_hot,
            src_idx,
            snk_idx,
            1.0,
            masks=masks,
            sigma_fr4_s_m=sig_fr4_val,
            linear_tol=lin_tol,
            linear_max_iter=linear_max_iter,
        )
        r_hot = float(unit_hot["v_drop"])
        el_converged = el_converged and bool(unit_hot["converged"])
        picard_iters = 1
        converged = bool(el_converged and th_converged)
    else:
        for it in range(1, max_picard + 1):
            check_solver_cancelled()
            picard_iters = it
            dt_eff = (t_amb + dt_grid) - t_ref_val
            if np.any(dt_eff > 220.0):
                clamp_triggered = True
                dt_eff = np.clip(dt_eff, -200.0, 220.0)
            t_factor = np.maximum(1.0 + tcr_val * dt_eff, 1e-6)
            gx_t, gy_t, gz_t = build_electrical_face_conductances(
                masks,
                z_geom,
                dx,
                dy,
                sigma_cu=sig_cu_val,
                sigma_fr4=sig_fr4_val,
                t_factor_3d=t_factor,
            )

            el_step = _solve_electrical_conductances_step(
                gx_t,
                gy_t,
                gz_t,
                src_idx,
                snk_idx,
                curr_val,
                masks=masks,
                sigma_fr4_s_m=sig_fr4_val,
                linear_tol=lin_tol,
                linear_max_iter=linear_max_iter,
            )
            if not el_step["converged"]:
                el_converged = False
            if it == 1:
                v_drop_cold = float(el_step["v_drop"])
            v_drop_hot = float(el_step["v_drop"])
            q_joule = el_step["q_joule"]
            kcl_err = float(el_step["kcl_err"])
            p_joule_w = float(el_step["p_joule_w"])

            rhs_th = q_joule + q_ic
            sr_th = _solve_spd_with_fallback(a_th, rhs_th, tol=lin_tol, max_iter=linear_max_iter)
            if not sr_th.converged:
                th_converged = False
            dt_new = sr_th.x.reshape((nz, ny_eff, nx_eff))

            max_delta = float(np.max(np.abs(dt_new - dt_grid)))
            if it >= 2 and max_delta < tol_t_k and el_step["converged"] and sr_th.converged:
                dt_grid = dt_new
                converged = True
                break
            dt_grid = dt_new if it == 1 else (1.0 - omega) * dt_grid + omega * dt_new

        dt_eff_final = (t_amb + dt_grid) - t_ref_val
        if np.any(dt_eff_final > 220.0):
            clamp_triggered = True
            dt_eff_final = np.clip(dt_eff_final, -200.0, 220.0)
        t_factor_final = np.maximum(1.0 + tcr_val * dt_eff_final, 1e-6)
        gx_fin, gy_fin, gz_fin = build_electrical_face_conductances(
            masks,
            z_geom,
            dx,
            dy,
            sigma_cu=sig_cu_val,
            sigma_fr4=sig_fr4_val,
            t_factor_3d=t_factor_final,
        )
        el_final = _solve_electrical_conductances_step(
            gx_fin,
            gy_fin,
            gz_fin,
            src_idx,
            snk_idx,
            curr_val,
            masks=masks,
            sigma_fr4_s_m=sig_fr4_val,
            linear_tol=lin_tol,
            linear_max_iter=linear_max_iter,
        )
        el_converged = bool(el_final["converged"])
        v_vec_final = el_final["v_vec"]
        v_drop_hot = float(el_final["v_drop"])
        kcl_err = float(el_final["kcl_err"])
        p_joule_w = float(el_final["p_joule_w"])
        rhs_final = el_final["q_joule"] + q_ic
        sr_final = _solve_spd_with_fallback(
            a_th, rhs_final, tol=lin_tol, max_iter=linear_max_iter
        )
        th_converged = bool(sr_final.converged)
        dt_grid = sr_final.x.reshape((nz, ny_eff, nx_eff))

        p_tot = float(np.sum(rhs_final))
        q_conv = float(
            np.sum(g_top.ravel() * dt_grid.ravel()[idx_grid[nz - 1, :, :].ravel()])
            + np.sum(g_bot.ravel() * dt_grid.ravel()[idx_grid[0, :, :].ravel()])
        )
        e_err = abs(p_tot - q_conv) / max(p_tot, 1e-30) if p_tot > 0.0 else 0.0

        r_cold = v_drop_cold / curr_val
        r_hot = v_drop_hot / curr_val

    t_solve = time.perf_counter() - t_solve0
    t_max_c = t_amb + float(np.max(dt_grid))

    if clamp_triggered:
        warnings.append("temperature_clamp_triggered")
    if not (converged and el_converged and th_converged):
        warnings.append("electrothermal_non_converged")

    tcr_feedback_ok = (r_hot >= r_cold - 1e-15) if t_amb >= t_ref_val - 1e-12 else True
    ok = bool(
        converged
        and el_converged
        and th_converged
        and kcl_err < kcl_rel_tol
        and e_err < energy_rel_tol
        and tcr_feedback_ok
    )

    if not ok:
        conf_level = "unverified"
    elif (
        resolved_ports.port_mode == "auto_exploratory"
        or clamp_triggered
        or "low_precision_opt_in_applied" in warnings
        or sig_fr4_val > 1e-6
    ):
        conf_level = "screen_only"
    else:
        conf_level = "verified"

    peak_voxel, hotspot_mm, hotspot_region = compute_hotspot_summary(
        dt_grid, board, cu_layers, x0, y0, lx_mm, ly_mm, lz_mm, z_geom=z_geom
    )

    case_spec = build_case_spec(
        workflow="electrothermal",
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
        current_a=curr_val,
        port_mode=resolved_ports.port_mode,
        ports=resolved_ports.ports_resolved,
        t_amb_c=t_amb,
        t_init_c=t_amb,
        h_top_w_m2k=h_top,
        h_bot_w_m2k=h_bot,
        k_cu=k_cu_val,
        k_fr4_xy=k_xy_val,
        k_fr4_z=k_z_val,
        sigma_cu_s_m=sig_cu_val,
        sigma_fr4_s_m=sig_fr4_val,
        tcr_cu_per_k=tcr_val,
        t_ref_c=t_ref_val,
        copper_thickness_scale=cu_scale,
        material_basis=material_basis,
        memory_budget_mb=memory_budget_mb,
        low_precision_opt_in=low_precision_opt_in,
        linear_tol=lin_tol,
        linear_max_iter=linear_max_iter,
        picard_tol_k=tol_t_k,
        max_picard=max_picard,
        picard_damping=omega,
        energy_rel_tol=energy_rel_tol,
        kcl_rel_tol=kcl_rel_tol,
        comparison_regions=comparison_regions,
    ).to_dict()

    applied_params = {
        "nx": nx_eff,
        "ny": ny_eff,
        "nz": nz,
        "current_a": curr_val,
        "h_top_w_m2k": h_top,
        "h_bot_w_m2k": h_bot,
        "t_amb_c": t_amb,
        "t_ref_c": t_ref_val,
        "tcr_cu_per_k": tcr_val,
        "k_cu": k_cu_val,
        "k_fr4_xy": k_xy_val,
        "k_fr4_z": k_z_val,
        "sigma_cu_s_m": sig_cu_val,
        "sigma_fr4_s_m": sig_fr4_val,
        "copper_thickness_scale": cu_scale,
        "p_ic_w": p_ic_w,
        "port_mode": resolved_ports.port_mode,
        "max_picard": max_picard,
        "tol_t_k": tol_t_k,
        "picard_damping": omega,
        "low_precision_opt_in": bool(low_precision_opt_in),
    }

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_RealBoard_Voxel_Coupled_ElectroThermal_Picard_PCG",
        material_basis=material_basis,
        validity_bounds=(
            f"grid={nx_eff}x{ny_eff}x{nz}, I={curr_val:.2f}A, iters={picard_iters}",
            f"KCL={kcl_err:.2e}, E_err={e_err:.2e}, Tpk={t_max_c:.1f}C",
        ),
        failure_conditions=(
            "Steady DC conduction with effective copper-layer sheet homogenization",
        ),
        confidence_level=conf_level,
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "converged": bool(converged and el_converged and th_converged),
        "kcl_err_rel": float(kcl_err),
        "energy_err_rel": float(e_err),
    }

    out_et: dict[str, Any] = {
        "board": board_meta["filename"],
        "grid": [nx_eff, ny_eff, nz],
        "cu_voxel_fraction": float(np.mean(masks.cu_mask)),
        "cross_net_voxel_conflicts": masks.cross_net_voxel_conflicts,
        "src_voxel": list(src_pt),
        "snk_voxel": list(snk_pt),
        "port_mode": resolved_ports.port_mode,
        "rail_verified": bool(resolved_ports.rail_verified and ok),
        "net_name": resolved_ports.net_name,
        "ports": resolved_ports.ports_resolved,
        "mapped_components": hs_res.mapped_components,
        "heat_sources": hs_res.heat_sources_resolved,
        "current_a": curr_val,
        "v_drop_cold_v": float(v_drop_cold),
        "v_drop_hot_v": float(v_drop_hot),
        "r_cold_ohm": float(r_cold),
        "r_hot_ohm": float(r_hot),
        "p_joule_w": float(p_joule_w),
        "p_ic_w": p_ic_w,
        "t_max_c": float(t_max_c),
        "delta_t_max_k": float(t_max_c - t_amb),
        "picard_iters": int(picard_iters),
        "converged": bool(converged and el_converged and th_converged),
        "thermal_runaway_or_clamp_hit": bool(clamp_triggered),
        "kcl_err_rel": float(kcl_err),
        "energy_err_rel": float(e_err),
        "peak_voxel": peak_voxel,
        "hotspot_mm": hotspot_mm,
        "hotspot_region": hotspot_region,
        "warnings": warnings,
        "stage_timings_s": {
            "load_and_stackup": round(t_load, 6),
            "voxel_masks": round(t_vox, 6),
            "picard_solve": round(t_solve, 6),
            "total": round(time.perf_counter() - t_start, 6),
        },
        "requested_params": requested_params,
        "applied_params": applied_params,
        "case_spec": case_spec,
        "provenance": prov,
    }
    if comparison_regions is not None:
        v_3d_out = v_vec_final.reshape((nz, ny_eff, nx_eff))
        out_et["regions"] = extract_comparison_regions(
            comparison_regions,
            cu_layers,
            x0,
            y0,
            lx_mm,
            ly_mm,
            nx_eff,
            ny_eff,
            dt_3d=dt_grid,
            v_3d=v_3d_out,
            v_snk=float(v_3d_out[snk_pt]),
            masks=masks,
            active_net_name=resolved_ports.net_name,
        )
    return out_et
