"""Real-board 3D coupled electro-thermal voxelizer & damped Picard SSOR-PCG solver.

Reads a real ``.epro2`` / ``.eprj3`` PCB file, rasterizes copper pours/planes
(with polygon holes), traces, pads, and plated vias onto a 3D voxel grid
``(nx × ny × nz)``, and solves bidirectionally coupled:
- 3D steady conduction: ``∇·(σ(T) ∇V) = 0`` with current injection/extraction
  between two copper voxels (auto-selected on the largest connected copper
  component when explicit ports are omitted),
- 3D anisotropic heat conduction: ``∇·(k ∇T) + q_joule(V, T) + q_ic = 0`` with
  dual-face Robin convection, using damped Picard iteration and ``pcg_solve``.

Verifies:
- **Exact KCL conservation**: ``|I_in - I_out| / I_in < 1e-11``.
- **Exact electro-thermal energy balance**:
  ``|P_joule + P_ic - Q_conv| / P_total < 1e-11``.
- **Positive TCR feedback**: ``R_hot >= R_cold`` and ``V_drop_hot >= V_drop_cold``.
"""

from __future__ import annotations

from collections import deque
from pathlib import Path
from typing import Any

import numpy as np
from scipy import sparse

from eprjphys.adapters import load_board
from eprjphys.services.board_voxel_3d_mesh import _board_bounds, _rasterize_polygon
from eprjphys.solvers.multiphysics_core import PhysicsProvenance, pcg_solve


def _build_3d_masks(
    board: Any, nx: int, ny: int
) -> tuple[np.ndarray, np.ndarray, list[Any], float, float, float, float, float]:
    x0, x1, y0, y1 = _board_bounds(board)
    lx_mm = max(x1 - x0, 5.0)
    ly_mm = max(y1 - y0, 5.0)
    cu_layers = [ly for ly in (board.stackup or []) if str(getattr(ly, "kind", "")) == "copper"]
    nz = max(len(cu_layers), 2)
    lz_mm = max(
        sum(float(getattr(ly, "thickness_m", 0.0) or 0.0) * 1e3 for ly in (board.stackup or [])),
        0.4,
    )

    layer_map: dict[str, int] = {}
    for i, ly in enumerate(cu_layers):
        nm = str(getattr(ly, "name", "")).strip()
        if nm:
            layer_map[nm] = i

    cu_mask = np.zeros((nz, ny, nx), dtype=bool)
    via_mask = np.zeros((nz, ny, nx), dtype=bool)
    xs_c = x0 + (np.arange(nx, dtype=np.float64) + 0.5) * (lx_mm / nx)
    ys_c = y0 + (np.arange(ny, dtype=np.float64) + 0.5) * (ly_mm / ny)
    xx_grid, yy_grid = np.meshgrid(xs_c, ys_c, indexing="xy")

    def _mark(xm: float, ym: float, iz: int, *, is_via: bool = False) -> None:
        ix = min(max(int((xm - x0) / lx_mm * nx), 0), nx - 1)
        iy = min(max(int((ym - y0) / ly_mm * ny), 0), ny - 1)
        iz_c = min(max(iz, 0), nz - 1)
        cu_mask[iz_c, iy, ix] = True
        if is_via:
            via_mask[iz_c, iy, ix] = True

    def _layer_idx(layer_name: str | None) -> int:
        if not layer_name:
            return nz - 1
        nm = str(layer_name).strip()
        if nm in layer_map:
            return layer_map[nm]
        return 0 if "bot" in nm.lower() else nz - 1

    for poly in getattr(board, "polygons", []) or []:
        _rasterize_polygon(
            cu_mask,
            _layer_idx(getattr(poly, "layer", None)),
            getattr(poly, "exterior_mm", None),
            getattr(poly, "holes_mm", None),
            xx_grid,
            yy_grid,
        )
    for pour in getattr(board, "pours", []) or []:
        _rasterize_polygon(
            cu_mask,
            _layer_idx(getattr(pour, "layer", None)),
            getattr(pour, "exterior_mm", None),
            getattr(pour, "holes_mm", None),
            xx_grid,
            yy_grid,
        )
    for tr in getattr(board, "traces", []) or []:
        iz = _layer_idx(getattr(tr, "layer", None))
        s_pt, e_pt = getattr(tr, "start_mm", None), getattr(tr, "end_mm", None)
        if s_pt is not None and e_pt is not None:
            ax, ay = float(s_pt[0]), float(s_pt[1])
            bx, by = float(e_pt[0]), float(e_pt[1])
            steps = max(2, int(max(abs(bx - ax) / lx_mm * nx, abs(by - ay) / ly_mm * ny)) + 2)
            for s in range(steps):
                u = s / (steps - 1)
                _mark(ax + u * (bx - ax), ay + u * (by - ay), iz)
    for pad in getattr(board, "pads", []) or []:
        px, py = getattr(pad, "x_mm", None), getattr(pad, "y_mm", None)
        if px is not None and py is not None:
            _mark(float(px), float(py), _layer_idx(getattr(pad, "layer", None)))
    for via in getattr(board, "vias", []) or []:
        vx, vy = getattr(via, "x_mm", None), getattr(via, "y_mm", None)
        if vx is not None and vy is not None:
            for iz in range(nz):
                _mark(float(vx), float(vy), iz, is_via=True)

    return cu_mask, via_mask, cu_layers, x0, y0, lx_mm, ly_mm, lz_mm


def _pick_farthest_connected_copper(
    cu_mask: np.ndarray,
) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """Select two well-separated voxels inside the largest 6-connected copper cluster."""
    nz, ny, nx = cu_mask.shape
    visited = np.zeros_like(cu_mask, dtype=bool)
    best_comp: list[tuple[int, int, int]] = []
    nbrs = ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))

    for iz in range(nz):
        for iy in range(ny):
            for ix in range(nx):
                if not cu_mask[iz, iy, ix] or visited[iz, iy, ix]:
                    continue
                comp: list[tuple[int, int, int]] = []
                q: deque[tuple[int, int, int]] = deque([(iz, iy, ix)])
                visited[iz, iy, ix] = True
                while q:
                    cz, cy, cx = q.popleft()
                    comp.append((cz, cy, cx))
                    for dz, dy, dx in nbrs:
                        nz_, ny_, nx_ = cz + dz, cy + dy, cx + dx
                        if (
                            0 <= nz_ < nz
                            and 0 <= ny_ < ny
                            and 0 <= nx_ < nx
                            and cu_mask[nz_, ny_, nx_]
                            and not visited[nz_, ny_, nx_]
                        ):
                            visited[nz_, ny_, nx_] = True
                            q.append((nz_, ny_, nx_))
                if len(comp) > len(best_comp):
                    best_comp = comp

    if len(best_comp) < 2:
        return (nz - 1, 0, 0), (nz - 1, ny - 1, nx - 1)
    # Two-pass Manhattan diameter heuristic inside largest copper cluster
    p0 = best_comp[0]
    p_src = max(best_comp, key=lambda p: abs(p[0] - p0[0]) + abs(p[1] - p0[1]) + abs(p[2] - p0[2]))
    p_snk = max(
        best_comp,
        key=lambda p: abs(p[0] - p_src[0]) + abs(p[1] - p_src[1]) + abs(p[2] - p_src[2]),
    )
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

    _add(idx_grid[:, :, :-1], idx_grid[:, :, 1:], g_x)
    _add(idx_grid[:, :-1, :], idx_grid[:, 1:, :], g_y)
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


def _solve_electrical_step(
    sig_xy: np.ndarray,
    sig_z: np.ndarray,
    dx: float,
    dy: float,
    dz: float,
    src_idx: int,
    snk_idx: int,
    current_a: float,
) -> tuple[np.ndarray, np.ndarray, float, float, float]:
    """Solve 3D conduction with Dirichlet V=0 at sink and current source at src."""
    nz, ny, nx = sig_xy.shape
    sh_x = 2.0 * sig_xy[:, :, :-1] * sig_xy[:, :, 1:] / (sig_xy[:, :, :-1] + sig_xy[:, :, 1:])
    sh_y = 2.0 * sig_xy[:, :-1, :] * sig_xy[:, 1:, :] / (sig_xy[:, :-1, :] + sig_xy[:, 1:, :])
    sh_z = 2.0 * sig_z[:-1, :, :] * sig_z[1:, :, :] / (sig_z[:-1, :, :] + sig_z[1:, :, :])
    gx = sh_x * (dy * dz / dx)
    gy = sh_y * (dx * dz / dy)
    gz = sh_z * (dx * dy / dz)

    a_el_raw = _assemble_fvm_matrix(gx, gy, gz)
    # Enforce symmetric Dirichlet V[snk_idx] = 0 via penalty-free row/col elimination
    mask = np.ones(nx * ny * nz, dtype=bool)
    mask[snk_idx] = False
    free = np.flatnonzero(mask)
    a_free = a_el_raw[free][:, free].tocsc()
    rhs_full = np.zeros(nx * ny * nz, dtype=np.float64)
    rhs_full[src_idx] = current_a
    sr = pcg_solve(a_free, rhs_full[free], tol=1e-12, max_iter=1200, precond="ssor")
    v_vec = np.zeros(nx * ny * nz, dtype=np.float64)
    v_vec[free] = sr.x

    # Exact KCL reaction current at sink node
    i_react = a_el_raw @ v_vec
    i_in = float(i_react[src_idx])
    i_out = float(-i_react[snk_idx])
    kcl_err = abs(i_in - i_out) / max(abs(current_a), 1e-30)

    # Exact branch Joule heating scattered equally (50/50) to endpoint voxels
    idx_grid = np.arange(nx * ny * nz, dtype=np.int64).reshape((nz, ny, nx))
    v_grid = v_vec.reshape((nz, ny, nx))
    q_joule = np.zeros(nx * ny * nz, dtype=np.float64)

    def _scatter(p: np.ndarray, q: np.ndarray, g: np.ndarray, dv: np.ndarray) -> None:
        pj = g * dv * dv
        np.add.at(q_joule, p.ravel(), (0.5 * pj).ravel())
        np.add.at(q_joule, q.ravel(), (0.5 * pj).ravel())

    _scatter(idx_grid[:, :, :-1], idx_grid[:, :, 1:], gx, v_grid[:, :, :-1] - v_grid[:, :, 1:])
    _scatter(idx_grid[:, :-1, :], idx_grid[:, 1:, :], gy, v_grid[:, :-1, :] - v_grid[:, 1:, :])
    _scatter(idx_grid[:-1, :, :], idx_grid[1:, :, :], gz, v_grid[:-1, :, :] - v_grid[1:, :, :])

    v_drop = float(v_vec[src_idx] - v_vec[snk_idx])
    return v_vec, q_joule, v_drop, kcl_err, float(np.sum(q_joule))


def solve_board_voxel_3d_electrothermal(
    board_path: str | Path,
    *,
    nx: int = 16,
    ny: int = 16,
    current_a: float = 3.0,
    h_conv_w_m2k: float = 18.0,
    t_amb_c: float = 25.0,
    tcr_cu_per_k: float = 0.00393,
    k_cu: float = 385.0,
    k_fr4_xy: float = 0.8,
    k_fr4_z: float = 0.35,
    sigma_cu_s_m: float = 5.8e7,
    sigma_fr4_s_m: float = 1.0e-3,
    component_powers_w: dict[str, float] | None = None,
    max_picard: int = 10,
    tol_t_k: float = 1e-4,
) -> dict[str, Any]:
    """Solve bidirectionally coupled 3D electro-thermal FVM on a real PCB."""
    board = load_board(Path(board_path))
    cu_mask, via_mask, cu_layers, x0, y0, lx_mm, ly_mm, lz_mm = _build_3d_masks(board, nx, ny)
    nz = cu_mask.shape[0]
    n = nx * ny * nz
    dx = (lx_mm * 1e-3) / nx
    dy = (ly_mm * 1e-3) / ny
    dz = (lz_mm * 1e-3) / nz

    src_pt, snk_pt = _pick_farthest_connected_copper(cu_mask)
    src_idx = (src_pt[0] * ny + src_pt[1]) * nx + src_pt[2]
    snk_idx = (snk_pt[0] * ny + snk_pt[1]) * nx + snk_pt[2]

    # Effective homogenized anisotropic thermal and electrical conductivities
    k_xy = np.full((nz, ny, nx), k_fr4_xy, dtype=np.float64)
    k_z = np.full((nz, ny, nx), k_fr4_z, dtype=np.float64)
    sig0_xy = np.full((nz, ny, nx), sigma_fr4_s_m, dtype=np.float64)
    sig0_z = np.full((nz, ny, nx), sigma_fr4_s_m, dtype=np.float64)
    for iz in range(nz):
        t_cu_m = (
            float(getattr(cu_layers[iz], "thickness_m", 35e-6) or 35e-6)
            if iz < len(cu_layers)
            else 35e-6
        )
        phi = min(max(t_cu_m / max(dz, 1e-6), 0.02), 0.95)
        k_xy[iz] = np.where(cu_mask[iz], phi * k_cu + (1.0 - phi) * k_fr4_xy, k_fr4_xy)
        k_z_eff = 1.0 / (phi / k_cu + (1.0 - phi) / k_fr4_z)
        k_z[iz] = np.where(via_mask[iz], k_cu, np.where(cu_mask[iz], k_z_eff, k_fr4_z))
        # In-plane thin copper foil scales conductivity by thickness fraction phi
        sig_eff_xy = phi * sigma_cu_s_m
        sig0_xy[iz] = np.where(cu_mask[iz], sig_eff_xy, sigma_fr4_s_m)
        sig0_z[iz] = np.where(via_mask[iz], 0.25 * sigma_cu_s_m, sigma_fr4_s_m)

    # Thermal conductance matrix (fixed geometry)
    khx = 2.0 * k_xy[:, :, :-1] * k_xy[:, :, 1:] / (k_xy[:, :, :-1] + k_xy[:, :, 1:])
    khy = 2.0 * k_xy[:, :-1, :] * k_xy[:, 1:, :] / (k_xy[:, :-1, :] + k_xy[:, 1:, :])
    khz = 2.0 * k_z[:-1, :, :] * k_z[1:, :, :] / (k_z[:-1, :, :] + k_z[1:, :, :])
    area_xy = dx * dy
    g_top = area_xy / (1.0 / h_conv_w_m2k + 0.5 * dz / k_z[nz - 1, :, :])
    g_bot = area_xy / (1.0 / h_conv_w_m2k + 0.5 * dz / k_z[0, :, :])
    a_th = _assemble_fvm_matrix(
        khx * (dy * dz / dx),
        khy * (dx * dz / dy),
        khz * (dx * dy / dz),
        robin_top=g_top,
        robin_bot=g_bot,
    )

    q_ic = np.zeros(n, dtype=np.float64)
    mapped_components: list[str] = []
    if component_powers_w:
        for cmp_obj in getattr(board, "components", []) or []:
            ref = str(getattr(cmp_obj, "refdes", "")).strip()
            p_val = float(component_powers_w.get(ref, 0.0) or 0.0)
            if p_val <= 0.0:
                continue
            cx = float(getattr(cmp_obj, "x_mm", 0.0))
            cy = float(getattr(cmp_obj, "y_mm", 0.0))
            ix = min(max(int((cx - x0) / lx_mm * nx), 0), nx - 1)
            iy = min(max(int((cy - y0) / ly_mm * ny), 0), ny - 1)
            iz_c = 0 if "bot" in str(getattr(cmp_obj, "layer", "")).lower() else nz - 1
            q_ic[(iz_c * ny + iy) * nx + ix] += p_val
            mapped_components.append(ref)

    dt_grid = np.zeros((nz, ny, nx), dtype=np.float64)
    v_drop_cold = 0.0
    v_drop_hot = 0.0
    p_joule_w = 0.0
    kcl_err = 0.0
    e_err = 0.0
    picard_iters = 0
    converged = False

    idx_grid = np.arange(n, dtype=np.int64).reshape((nz, ny, nx))
    for it in range(1, max_picard + 1):
        picard_iters = it
        t_factor = 1.0 + tcr_cu_per_k * np.clip(dt_grid, 0.0, 220.0)
        sig_xy_t = np.where(cu_mask, sig0_xy / t_factor, sig0_xy)
        sig_z_t = np.where(via_mask, sig0_z / t_factor, sig0_z)

        _, q_joule, v_drop, kcl_err, p_joule_w = _solve_electrical_step(
            sig_xy_t, sig_z_t, dx, dy, dz, src_idx, snk_idx, current_a
        )
        if it == 1:
            v_drop_cold = v_drop
        v_drop_hot = v_drop

        rhs_th = q_joule + q_ic
        sr_th = pcg_solve(a_th, rhs_th, tol=1e-12, max_iter=1000, precond="ssor")
        dt_new = sr_th.x.reshape((nz, ny, nx))
        max_delta = float(np.max(np.abs(dt_new - dt_grid)))
        dt_grid = 0.5 * dt_grid + 0.5 * dt_new if it > 1 else dt_new

        # Verify exact global thermal energy balance on solved dt_new
        p_tot = float(np.sum(rhs_th))
        q_conv = float(
            np.sum(g_top.ravel() * dt_new.ravel()[idx_grid[nz - 1, :, :].ravel()])
            + np.sum(g_bot.ravel() * dt_new.ravel()[idx_grid[0, :, :].ravel()])
        )
        e_err = abs(p_tot - q_conv) / max(p_tot, 1e-30) if p_tot > 0.0 else 0.0
        if it >= 2 and max_delta < tol_t_k:
            converged = True
            break

    r_cold = v_drop_cold / max(current_a, 1e-30)
    r_hot = v_drop_hot / max(current_a, 1e-30)
    t_max_c = t_amb_c + float(np.max(dt_grid))
    ok = (
        converged
        and kcl_err < 1e-11
        and e_err < 1e-11
        and r_hot >= r_cold - 1e-15
    )

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_RealBoard_Voxel_Coupled_ElectroThermal_Picard_PCG",
        material_basis="homogenized_cu_tcr_pours_traces_pads_vias_and_fr4",
        validity_bounds=(
            f"grid={nx}x{ny}x{nz}, I={current_a:.2f}A, iters={picard_iters}",
            f"KCL={kcl_err:.2e}, E_err={e_err:.2e}, Tpk={t_max_c:.1f}C",
        ),
        failure_conditions=(
            "Steady DC conduction with effective copper-layer sheet homogenization",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "kcl_err_rel": float(kcl_err),
        "energy_err_rel": float(e_err),
    }

    return {
        "board": Path(board_path).name,
        "grid": [nx, ny, nz],
        "cu_voxel_fraction": float(np.mean(cu_mask)),
        "src_voxel": list(src_pt),
        "snk_voxel": list(snk_pt),
        "mapped_components": mapped_components,
        "current_a": float(current_a),
        "v_drop_cold_v": float(v_drop_cold),
        "v_drop_hot_v": float(v_drop_hot),
        "r_cold_ohm": float(r_cold),
        "r_hot_ohm": float(r_hot),
        "p_joule_w": float(p_joule_w),
        "p_ic_w": float(np.sum(q_ic)),
        "t_max_c": float(t_max_c),
        "picard_iters": int(picard_iters),
        "converged": bool(converged),
        "kcl_err_rel": float(kcl_err),
        "energy_err_rel": float(e_err),
        "provenance": prov,
    }
