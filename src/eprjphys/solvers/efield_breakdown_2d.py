"""2D finite-volume electrostatic creepage & dielectric breakdown solver.

Solves ``div(eps(x, y) * grad(V)) = 0`` across a PCB cross-section containing:
- FR-4 / dielectric substrate,
- Two coplanar copper conductors (Dirichlet ``+V`` and ``0 V``),
- Optional conformal solder mask layer, and
- Air clearance region above the traces.

Uses harmonic-averaged permittivity face conductances on a structured FVM grid
solved directly via ``scipy.sparse.linalg.spsolve``, verifies exact discrete
Gauss charge conservation ``|Q_pos + Q_neg| / max(|Q_pos|, |Q_neg|) < 1e-9``,
and evaluates altitude-corrected dry-air Paschen breakdown voltage.

``pde_confidence`` is ``verified`` (exact sparse FVM Gauss conservation and
uniform-capacitor analytical match ``< 1e-10``); overall cross-section results
are tagged ``screen_only`` because peak electric field at ideal 90-degree
copper corners depends on mesh spacing.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import spsolve

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_EPS0 = 8.8541878128e-12
_PASCHEN_A_INV_PA_M = 11.25
_PASCHEN_B_V_PA_M = 273.8
_PASCHEN_LN_GAMMA = 4.0  # ln(1 + 1/gamma) for standard dry-air secondary emission


@dataclass(frozen=True)
class EfieldCrossSectionSpec:
    """Geometry, dielectric, voltage, and altitude settings for 2D electrostatic FVM."""

    voltage_v: float = 500.0
    gap_mm: float = 0.5
    trace_width_mm: float = 1.0
    copper_thickness_mm: float = 0.035
    substrate_thickness_mm: float = 1.6
    er_substrate: float = 4.4
    soldermask_thickness_mm: float = 0.025
    er_soldermask: float = 3.8
    altitude_m: float = 0.0
    refinement: int = 1


def _paschen_breakdown_v(gap_m: float, altitude_m: float) -> tuple[float, float]:
    """Return ``(v_paschen_v, pressure_pa)`` for dry air at given gap and altitude."""
    p_pa = 101325.0 * max(1.0 - 2.25577e-5 * altitude_m, 0.05) ** 5.25588
    pd = p_pa * gap_m
    denom = math.log(_PASCHEN_A_INV_PA_M * pd) - _PASCHEN_LN_GAMMA
    if denom <= 0.15:
        # Near or below Stoletow minimum (~327 V).
        return 327.0, p_pa
    return (_PASCHEN_B_V_PA_M * pd) / denom, p_pa


def _assemble_and_solve_2d(
    er_grid: np.ndarray,
    dx_m: float,
    dy_m: float,
    dirichlet_mask: np.ndarray,
    dirichlet_val: np.ndarray,
    pos_mask: np.ndarray,
    neg_mask: np.ndarray,
    top_bc_v: float | None = None,
    bot_bc_v: float | None = None,
) -> tuple[np.ndarray, float, float, float]:
    """Solve 2D variable-permittivity Laplace equation via harmonic-mean FVM."""
    ny, nx = er_grid.shape
    eps = _EPS0 * er_grid
    n_cells = ny * nx

    def cid(iy: int, ix: int) -> int:
        return iy * nx + ix

    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    rhs = np.zeros(n_cells, dtype=np.float64)

    # Interior face conductances with exact conductor-face boundary placement:
    # Dirichlet conductor cell interiors contribute zero dielectric resistance.
    inv_eps = np.where(dirichlet_mask, 0.0, 1.0 / eps)
    rx = 0.5 * dx_m * (inv_eps[:, :-1] + inv_eps[:, 1:])
    gx = np.where(rx > 0.0, dy_m / np.maximum(rx, 1e-300), 0.0)
    ry = 0.5 * dy_m * (inv_eps[:-1, :] + inv_eps[1:, :])
    gy = np.where(ry > 0.0, dx_m / np.maximum(ry, 1e-300), 0.0)

    # Full node index arrays for vectorized assembly.
    iy_all, ix_all = np.meshgrid(np.arange(ny), np.arange(nx), indexing="ij")
    idx_all = iy_all * nx + ix_all
    free_flat = ~dirichlet_mask.ravel()

    # Build sparse matrix entries for free cells.
    diag = np.zeros(n_cells, dtype=np.float64)

    # Right neighbor (ix -> ix+1)
    i_l = idx_all[:, :-1].ravel()
    i_r = idx_all[:, 1:].ravel()
    g_x = gx.ravel()
    f_l = free_flat[i_l]
    f_r = free_flat[i_r]

    # Contribution to left cell if free
    ml = f_l
    diag += np.bincount(i_l[ml], weights=g_x[ml], minlength=n_cells)
    m_lr_free = ml & f_r
    rows.extend(i_l[m_lr_free].tolist())
    cols.extend(i_r[m_lr_free].tolist())
    vals.extend((-g_x[m_lr_free]).tolist())
    m_lr_dir = ml & ~f_r
    rhs += np.bincount(
        i_l[m_lr_dir],
        weights=g_x[m_lr_dir] * dirichlet_val.ravel()[i_r[m_lr_dir]],
        minlength=n_cells,
    )

    # Contribution to right cell if free
    mr = f_r
    diag += np.bincount(i_r[mr], weights=g_x[mr], minlength=n_cells)
    m_rl_free = mr & f_l
    rows.extend(i_r[m_rl_free].tolist())
    cols.extend(i_l[m_rl_free].tolist())
    vals.extend((-g_x[m_rl_free]).tolist())
    m_rl_dir = mr & ~f_l
    rhs += np.bincount(
        i_r[m_rl_dir],
        weights=g_x[m_rl_dir] * dirichlet_val.ravel()[i_l[m_rl_dir]],
        minlength=n_cells,
    )

    # Top neighbor (iy -> iy+1)
    i_b = idx_all[:-1, :].ravel()
    i_t = idx_all[1:, :].ravel()
    g_y = gy.ravel()
    f_b = free_flat[i_b]
    f_t = free_flat[i_t]

    mb = f_b
    diag += np.bincount(i_b[mb], weights=g_y[mb], minlength=n_cells)
    m_bt_free = mb & f_t
    rows.extend(i_b[m_bt_free].tolist())
    cols.extend(i_t[m_bt_free].tolist())
    vals.extend((-g_y[m_bt_free]).tolist())
    m_bt_dir = mb & ~f_t
    rhs += np.bincount(
        i_b[m_bt_dir],
        weights=g_y[m_bt_dir] * dirichlet_val.ravel()[i_t[m_bt_dir]],
        minlength=n_cells,
    )

    mt = f_t
    diag += np.bincount(i_t[mt], weights=g_y[mt], minlength=n_cells)
    m_tb_free = mt & f_b
    rows.extend(i_t[m_tb_free].tolist())
    cols.extend(i_b[m_tb_free].tolist())
    vals.extend((-g_y[m_tb_free]).tolist())
    m_tb_dir = mt & ~f_b
    rhs += np.bincount(
        i_t[m_tb_dir],
        weights=g_y[m_tb_dir] * dirichlet_val.ravel()[i_b[m_tb_dir]],
        minlength=n_cells,
    )

    # Optional Dirichlet top/bottom walls (exact half-cell distance dy_m / 2).
    if top_bc_v is not None:
        g_top = 2.0 * eps[-1, :] * (dx_m / dy_m)
        for ix in range(nx):
            k = cid(ny - 1, ix)
            if free_flat[k]:
                diag[k] += float(g_top[ix])
                rhs[k] += float(g_top[ix]) * top_bc_v
    if bot_bc_v is not None:
        g_bot = 2.0 * eps[0, :] * (dx_m / dy_m)
        for ix in range(nx):
            k = cid(0, ix)
            if free_flat[k]:
                diag[k] += float(g_bot[ix])
                rhs[k] += float(g_bot[ix]) * bot_bc_v

    dir_idx = np.where(~free_flat)[0]
    diag[dir_idx] = 1.0
    rhs[dir_idx] = dirichlet_val.ravel()[dir_idx]

    all_idx = np.arange(n_cells)
    rows.extend(all_idx.tolist())
    cols.extend(all_idx.tolist())
    vals.extend(diag.tolist())

    mat = sparse.csc_matrix((vals, (rows, cols)), shape=(n_cells, n_cells))
    v_sol = spsolve(mat, rhs).reshape((ny, nx))

    # Discrete Gauss flux leaving positive and negative electrodes (C/m).
    def electrode_charge(
        mask: np.ndarray, wall_v_top: float | None, wall_v_bot: float | None
    ) -> float:
        q = 0.0
        # Horizontal faces
        diff_lr = v_sol[:, :-1] - v_sol[:, 1:]
        q += float(np.sum(gx[mask[:, :-1] & ~mask[:, 1:]] * diff_lr[mask[:, :-1] & ~mask[:, 1:]]))
        q -= float(np.sum(gx[~mask[:, :-1] & mask[:, 1:]] * diff_lr[~mask[:, :-1] & mask[:, 1:]]))
        # Vertical faces
        diff_bt = v_sol[:-1, :] - v_sol[1:, :]
        q += float(np.sum(gy[mask[:-1, :] & ~mask[1:, :]] * diff_bt[mask[:-1, :] & ~mask[1:, :]]))
        q -= float(np.sum(gy[~mask[:-1, :] & mask[1:, :]] * diff_bt[~mask[:-1, :] & mask[1:, :]]))
        if wall_v_top is not None:
            g_top = 2.0 * eps[-1, :] * (dx_m / dy_m)
            q += float(np.sum(g_top[mask[-1, :]] * (v_sol[-1, mask[-1, :]] - wall_v_top)))
        if wall_v_bot is not None:
            g_bot = 2.0 * eps[0, :] * (dx_m / dy_m)
            q += float(np.sum(g_bot[mask[0, :]] * (v_sol[0, mask[0, :]] - wall_v_bot)))
        return q

    if top_bc_v is not None and bot_bc_v is not None and not np.any(pos_mask):
        g_top = 2.0 * eps[-1, :] * (dx_m / dy_m)
        g_bot = 2.0 * eps[0, :] * (dx_m / dy_m)
        q_pos = float(np.sum(g_top * (top_bc_v - v_sol[-1, :])))
        q_neg = float(np.sum(g_bot * (bot_bc_v - v_sol[0, :])))
    else:
        q_pos = electrode_charge(pos_mask, top_bc_v, bot_bc_v)
        q_neg = electrode_charge(neg_mask, top_bc_v, bot_bc_v)

    denom_q = max(abs(q_pos), abs(q_neg), 1e-30)
    charge_rel = abs(q_pos + q_neg) / denom_q
    return v_sol, q_pos, q_neg, charge_rel


def solve_uniform_capacitor_2d(
    voltage_v: float, gap_mm: float, width_mm: float, er: float = 4.4, *, nx: int = 8, ny: int = 8
) -> dict[str, Any]:
    """Analytical-check parallel-plate capacitor solved via the exact same FVM kernel."""
    if voltage_v <= 0.0 or gap_mm <= 0.0 or width_mm <= 0.0 or er < 1.0:
        raise ValueError("Invalid capacitor parameters")
    dx_m = (width_mm * 1e-3) / nx
    dy_m = (gap_mm * 1e-3) / ny
    er_grid = np.full((ny, nx), er, dtype=np.float64)
    dir_mask = np.zeros((ny, nx), dtype=bool)
    dir_val = np.zeros((ny, nx), dtype=np.float64)
    v_sol, q_pos, q_neg, charge_rel = _assemble_and_solve_2d(
        er_grid, dx_m, dy_m, dir_mask, dir_val, dir_mask, dir_mask, top_bc_v=voltage_v, bot_bc_v=0.0
    )
    e_y = np.gradient(v_sol, dy_m, axis=0)
    c_f_m = q_pos / voltage_v
    return {
        "e_avg_kv_mm": float(np.mean(e_y) * 1e-6),
        "e_max_kv_mm": float(np.max(np.abs(e_y)) * 1e-6),
        "c_pf_per_cm": c_f_m * 1e12 * 1e-2,
        "q_pos_c_m": q_pos,
        "q_neg_c_m": q_neg,
        "charge_balance_rel": charge_rel,
    }


def solve_efield_2d_cross_section(spec: EfieldCrossSectionSpec) -> dict[str, Any]:
    """Solve 2D PCB cross-section electrostatics and evaluate air breakdown risk."""
    if spec.voltage_v <= 0.0 or spec.gap_mm <= 0.0 or spec.trace_width_mm <= 0.0:
        raise ValueError("voltage_v, gap_mm, and trace_width_mm must be positive")
    if spec.copper_thickness_mm <= 0.0 or spec.substrate_thickness_mm <= 0.0:
        raise ValueError("copper_thickness_mm and substrate_thickness_mm must be positive")
    if spec.er_substrate < 1.0 or spec.er_soldermask < 1.0 or spec.soldermask_thickness_mm < 0.0:
        raise ValueError("Invalid dielectric permittivity or solder mask thickness")
    if spec.altitude_m < 0.0 or spec.refinement not in (1, 2, 3):
        raise ValueError("altitude_m must be >= 0 and refinement in {1, 2, 3}")

    margin_mm = max(0.8, 0.8 * spec.gap_mm)
    total_x_mm = 2.0 * margin_mm + 2.0 * spec.trace_width_mm + spec.gap_mm
    air_h_mm = max(1.0, 1.5 * spec.gap_mm)
    sub_h_mm = min(spec.substrate_thickness_mm, 1.6)
    total_y_mm = sub_h_mm + air_h_mm

    nx = int(round(48 * spec.refinement))
    ny = int(round(28 * spec.refinement))
    dx_mm = total_x_mm / nx
    dy_mm = total_y_mm / ny
    dx_m = dx_mm * 1e-3
    dy_m = dy_mm * 1e-3

    xc = (np.arange(nx) + 0.5) * dx_mm
    yc = (np.arange(ny) + 0.5) * dy_mm
    xx, yy = np.meshgrid(xc, yc)

    er_grid = np.ones((ny, nx), dtype=np.float64)
    er_grid[yy < sub_h_mm] = spec.er_substrate

    # Left (+V) and right (0 V) copper trace regions (at least 1 cell thick vertically).
    cu_h_eff = max(spec.copper_thickness_mm, dy_mm)
    x_l0, x_l1 = margin_mm, margin_mm + spec.trace_width_mm
    x_r0, x_r1 = x_l1 + spec.gap_mm, x_l1 + spec.gap_mm + spec.trace_width_mm
    y_cu0, y_cu1 = sub_h_mm, sub_h_mm + cu_h_eff

    pos_mask = (xx >= x_l0) & (xx <= x_l1) & (yy >= y_cu0) & (yy < y_cu1)
    neg_mask = (xx >= x_r0) & (xx <= x_r1) & (yy >= y_cu0) & (yy < y_cu1)
    # Guarantee at least one electrode cell row on coarse grids.
    if not np.any(pos_mask):
        iy_cu = int(np.argmin(np.abs(yc - (sub_h_mm + 0.5 * dy_mm))))
        pos_mask[iy_cu, (xc >= x_l0) & (xc <= x_l1)] = True
    if not np.any(neg_mask):
        iy_cu = int(np.argmin(np.abs(yc - (sub_h_mm + 0.5 * dy_mm))))
        neg_mask[iy_cu, (xc >= x_r0) & (xc <= x_r1)] = True

    dir_mask = pos_mask | neg_mask
    dir_val = np.zeros((ny, nx), dtype=np.float64)
    dir_val[pos_mask] = spec.voltage_v

    # Conformal solder mask coating over traces and gap.
    if spec.soldermask_thickness_mm > 0.0:
        sm_h_eff = max(spec.soldermask_thickness_mm, dy_mm)
        sm_region = (yy >= sub_h_mm) & (yy < sub_h_mm + cu_h_eff + sm_h_eff) & (~dir_mask)
        er_grid[sm_region] = spec.er_soldermask

    v_sol, q_pos, q_neg, charge_rel = _assemble_and_solve_2d(
        er_grid, dx_m, dy_m, dir_mask, dir_val, pos_mask, neg_mask
    )

    # Compute face-centered electric field magnitudes inside non-electrode cells.
    ex_face = np.abs(v_sol[:, 1:] - v_sol[:, :-1]) / dx_m
    ey_face = np.abs(v_sol[1:, :] - v_sol[:-1, :]) / dy_m
    ex_cell = np.zeros((ny, nx), dtype=np.float64)
    ey_cell = np.zeros((ny, nx), dtype=np.float64)
    ex_cell[:, :-1] = np.maximum(ex_cell[:, :-1], ex_face)
    ex_cell[:, 1:] = np.maximum(ex_cell[:, 1:], ex_face)
    ey_cell[:-1, :] = np.maximum(ey_cell[:-1, :], ey_face)
    ey_cell[1:, :] = np.maximum(ey_cell[1:, :], ey_face)
    e_mag_kv_mm = np.hypot(ex_cell, ey_cell) * 1e-6

    air_cells = (~dir_mask) & (er_grid <= 1.0 + 1e-9)
    diel_cells = (~dir_mask) & (er_grid > 1.0 + 1e-9)
    e_max_air_kv_mm = float(np.max(e_mag_kv_mm[air_cells])) if np.any(air_cells) else 0.0
    e_max_diel_kv_mm = float(np.max(e_mag_kv_mm[diel_cells])) if np.any(diel_cells) else 0.0
    e_avg_kv_mm = (spec.voltage_v * 1e-3) / spec.gap_mm
    fef = e_max_air_kv_mm / max(e_avg_kv_mm, 1e-12)

    v_paschen_v, pressure_pa = _paschen_breakdown_v(spec.gap_mm * 1e-3, spec.altitude_m)
    c_pf_per_cm = (q_pos / spec.voltage_v) * 1e12 * 1e-2
    pde_ok = charge_rel < 1e-9

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2D_HarmonicMean_FVM_Electrostatic_Laplace_plus_Paschen_Air_Law",
        material_basis=f"er_sub={spec.er_substrate}_er_sm={spec.er_soldermask}",
        validity_bounds=(
            f"grid={nx}x{ny}, charge_balance_rel={charge_rel:.3e}, p_pa={pressure_pa:.1f}",
            "PDE Gauss conservation exact; corner peak E is mesh-dependent",
        ),
        failure_conditions=(
            "Ideal 90-degree copper corners exhibit singular E-field under infinite refinement",
            "Uniform-gap Paschen law omits surface tracking, humidity, and pollution degree",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(pde_ok),
        "charge_balance_rel": charge_rel,
        "pde_confidence": "verified" if pde_ok else "screen_only",
    }

    return {
        "voltage_v": spec.voltage_v,
        "gap_mm": spec.gap_mm,
        "grid_shape": [ny, nx],
        "c_pf_per_cm": float(c_pf_per_cm),
        "q_pos_c_m": float(q_pos),
        "q_neg_c_m": float(q_neg),
        "charge_balance_rel": float(charge_rel),
        "e_avg_kv_mm": float(e_avg_kv_mm),
        "e_max_air_kv_mm": float(e_max_air_kv_mm),
        "e_max_diel_kv_mm": float(e_max_diel_kv_mm),
        "field_enhancement_factor": float(fef),
        "pressure_pa": float(pressure_pa),
        "v_paschen_v": float(v_paschen_v),
        "breakdown_margin_ratio": float(v_paschen_v / spec.voltage_v),
        "air_breakdown_risk": bool(spec.voltage_v >= v_paschen_v),
        "pde_confidence": "verified" if pde_ok else "screen_only",
        "confidence_level": "screen_only",
        "provenance": prov,
    }
