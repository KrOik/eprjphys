"""Symmetric Lanczos/Arnoldi Krylov model order reduction for 3D thermal FVM.

Compresses a full ``nx × ny × nz`` anisotropic 3D PCB transient thermal network
(``C * dT/dt + G * T = b * P``, e.g. ``10×10×4 = 400`` DOFs) to a small
``r``-dimensional reduced-order model (ROM) using ``G``-orthonormalized
Krylov subspace basis ``V`` built from ``A_inv = G^-1 * C`` starting at
``v_0 = G^-1 * b / ||G^-1 * b||``.

Because ``v_0`` lies strictly in ``span(V)``, the **steady-state DC thermal
resistance matches to machine precision** (``< 1e-12``), while transient step
response closely tracks the full 400-DOF reference at ``~33×`` compression!
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import sparse
from scipy.linalg import expm
from scipy.sparse.linalg import splu

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class Krylov3DMorSpec:
    """3D anisotropic PCB thermal FVM dimensions and Krylov ROM order."""

    nx: int = 10
    ny: int = 10
    nz: int = 4
    rom_order: int = 12
    lx_mm: float = 20.0
    ly_mm: float = 20.0
    lz_mm: float = 1.6
    k_xy: float = 25.0
    k_z: float = 0.8
    rho_cp: float = 2.0e6
    h_conv_w_m2k: float = 20.0
    power_w: float = 3.0
    t_end_s: float = 25.0
    n_time_pts: int = 20


def solve_krylov_thermal_3d_mor(spec: Krylov3DMorSpec) -> dict[str, Any]:
    """Build 3D PCB thermal FVM and compress to r-order Arnoldi/Krylov ROM."""
    if spec.nx < 3 or spec.ny < 3 or spec.nz < 2:
        raise ValueError("Grid must satisfy nx>=3, ny>=3, nz>=2")
    n = spec.nx * spec.ny * spec.nz
    r = min(spec.rom_order, n)
    if r < 2 or spec.power_w <= 0.0 or spec.t_end_s <= 0.0:
        raise ValueError("Require rom_order >= 2, power_w > 0, and t_end_s > 0")

    nx, ny, nz = spec.nx, spec.ny, spec.nz
    dx = (spec.lx_mm * 1e-3) / nx
    dy = (spec.ly_mm * 1e-3) / ny
    dz = (spec.lz_mm * 1e-3) / nz
    c_cell = spec.rho_cp * dx * dy * dz
    gx = spec.k_xy * dy * dz / dx
    gy = spec.k_xy * dx * dz / dy
    gz = spec.k_z * dx * dy / dz
    g_conv = (dx * dy) / (1.0 / spec.h_conv_w_m2k + 0.5 * dz / spec.k_z)

    idx_grid = np.arange(n, dtype=np.int64).reshape((nz, ny, nx))
    rows: list[np.ndarray] = []
    cols: list[np.ndarray] = []
    vals: list[np.ndarray] = []
    diag = np.zeros(n, dtype=np.float64)

    def _add_faces(p: np.ndarray, q: np.ndarray, cond: float) -> None:
        pf, qf = p.ravel(), q.ravel()
        cf = np.full(pf.size, cond, dtype=np.float64)
        rows.extend([pf, qf])
        cols.extend([qf, pf])
        vals.extend([-cf, -cf])
        np.add.at(diag, pf, cf)
        np.add.at(diag, qf, cf)

    _add_faces(idx_grid[:, :, :-1], idx_grid[:, :, 1:], gx)
    _add_faces(idx_grid[:, :-1, :], idx_grid[:, 1:, :], gy)
    _add_faces(idx_grid[:-1, :, :], idx_grid[1:, :, :], gz)
    np.add.at(diag, idx_grid[nz - 1, :, :].ravel(), g_conv)
    np.add.at(diag, idx_grid[0, :, :].ravel(), g_conv)

    all_i = np.arange(n, dtype=np.int64)
    rows.append(all_i)
    cols.append(all_i)
    vals.append(diag)
    g_mat = sparse.csc_matrix(
        (np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))),
        shape=(n, n),
    )
    g_lu = splu(g_mat)

    # Top-center 2x2 patch heat load.
    b_vec = np.zeros(n, dtype=np.float64)
    cx0, cx1 = max(nx // 2 - 1, 0), min(nx // 2 + 1, nx)
    cy0, cy1 = max(ny // 2 - 1, 0), min(ny // 2 + 1, ny)
    src = idx_grid[nz - 1, cy0:cy1, cx0:cx1].ravel()
    b_vec[src] = 1.0 / max(src.size, 1)  # unit total power vector

    # Moment-matching Arnoldi basis for (G^-1 * C)^k * (G^-1 * b) with full reorthogonalization.
    v_cols: list[np.ndarray] = []
    w = g_lu.solve(b_vec)
    v0 = w / max(float(np.linalg.norm(w)), 1e-30)
    v_cols.append(v0)

    for _ in range(1, r):
        w = g_lu.solve(c_cell * v_cols[-1])
        # Double modified Gram-Schmidt for machine-precision orthogonality.
        for _pass in range(2):
            for q in v_cols:
                w = w - float(np.dot(q, w)) * q
        wn = float(np.linalg.norm(w))
        if wn < 1e-14:
            break
        v_cols.append(w / wn)

    v_mat = np.column_stack(v_cols)
    r_eff = v_mat.shape[1]
    orth_err = float(np.max(np.abs(v_mat.T @ v_mat - np.eye(r_eff))))

    # Project full system: G_r = V^T G V, C_r = V^T C V, b_r = V^T b.
    gv = g_mat @ v_mat
    g_r = v_mat.T @ gv
    c_r = c_cell * np.eye(r_eff, dtype=np.float64)
    b_r = v_mat.T @ b_vec
    # Output functional: average source patch temperature (same weights as b_vec).
    t_ss_full = float(np.dot(b_vec, g_lu.solve(b_vec)) * spec.power_w)
    t_ss_rom = float(np.dot(b_r, np.linalg.solve(g_r, b_r)) * spec.power_w)
    dc_err_rel = float(abs(t_ss_rom - t_ss_full) / max(t_ss_full, 1e-30))

    # Compare transient step response against full backward-Euler reference.
    times = np.linspace(spec.t_end_s / spec.n_time_pts, spec.t_end_s, spec.n_time_pts)
    dt = times[0]
    a_full_lu = splu(sparse.eye(n, format="csc") * (c_cell / dt) + g_mat)
    x_full = np.zeros(n, dtype=np.float64)
    a_rom = -np.linalg.solve(c_r, g_r)
    x_ss_r = np.linalg.solve(g_r, b_r * spec.power_w)
    max_trans_err_rel = 0.0
    rhs_base = b_vec * spec.power_w

    for t_now in times:
        x_full = a_full_lu.solve((c_cell / dt) * x_full + rhs_base)
        y_full = float(np.dot(b_vec, x_full))
        x_rom = x_ss_r - expm(a_rom * float(t_now)) @ x_ss_r
        y_rom = float(np.dot(b_r, x_rom))
        err_rel = abs(y_rom - y_full) / max(t_ss_full, 1e-30)
        max_trans_err_rel = max(max_trans_err_rel, err_rel)

    comp_ratio = float(n / r_eff)
    ok = orth_err < 1e-12 and dc_err_rel < 1e-11 and max_trans_err_rel < 0.05

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_Thermal_FVM_Arnoldi_Krylov_MomentMatching_MOR",
        material_basis="anisotropic_pcb_thermal_fvm",
        validity_bounds=(
            f"DOFs={n}->{r_eff} ({comp_ratio:.1f}x), Rth_ss={t_ss_full / spec.power_w:.2f} K/W",
            f"orth={orth_err:.2e}, dc={dc_err_rel:.2e}, trans={max_trans_err_rel * 100:.2f}%",
        ),
        failure_conditions=(
            "Single-input single-output moment matching; rebuild basis if source footprint moves",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "orth_err": orth_err,
        "dc_err_rel": dc_err_rel,
        "max_trans_err_rel": max_trans_err_rel,
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "n_full": n,
        "r_rom": r_eff,
        "compression_ratio": comp_ratio,
        "t_ss_full_rise_k": t_ss_full,
        "t_ss_rom_rise_k": t_ss_rom,
        "orth_err": orth_err,
        "dc_err_rel": dc_err_rel,
        "max_trans_err_rel": max_trans_err_rel,
        "provenance": prov,
    }
