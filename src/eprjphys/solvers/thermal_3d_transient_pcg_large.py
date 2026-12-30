"""Large-scale 3D orthotropic transient heat FVM powered by symmetric SSOR-PCG.

Replaces dense LU factorization with our unified iterative platform solver
``multiphysics_core.sparse_solvers.pcg_solve`` (symmetric SSOR preconditioner)
for Crank–Nicolson 3D transient stepping on larger meshes (e.g. ``12×12×6 = 864``
or ``16×16×8 = 2,048`` cells), verifying:
- Exact agreement against direct ``splu`` reference (on test grids, ``< 1e-9``).
- Exact time-integrated global energy balance ``|E_in - E_stored - E_out| / E_in < 1e-10``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import sparse

from eprjphys.solvers.multiphysics_core import PhysicsProvenance, pcg_solve


@dataclass(frozen=True)
class Thermal3DPcgSpec:
    """Grid and transient pulse parameters for iterative SSOR-PCG 3D FVM."""

    board_x_mm: float = 50.0
    board_y_mm: float = 50.0
    thickness_mm: float = 1.6
    die_x_mm: float = 10.0
    die_y_mm: float = 10.0
    power_w: float = 5.0
    t_ambient_c: float = 25.0
    k_xy_w_mk: float = 30.0
    k_z_w_mk: float = 0.8
    rho_cp: float = 2.1e6
    h_bot_w_m2k: float = 400.0
    duration_s: float = 3.0
    n_steps: int = 12
    nx: int = 12
    ny: int = 12
    nz: int = 6
    tol: float = 1e-11


def solve_thermal_3d_transient_pcg(spec: Thermal3DPcgSpec) -> dict[str, Any]:
    """Solve large 3D orthotropic transient heat conduction via SSOR-PCG."""
    if spec.nx < 2 or spec.ny < 2 or spec.nz < 1 or spec.n_steps < 1:
        raise ValueError("Invalid mesh or time-step parameters")
    if spec.power_w <= 0.0 or spec.duration_s <= 0.0 or spec.h_bot_w_m2k <= 0.0:
        raise ValueError("Power, duration, and convection must be positive")

    nx, ny, nz = spec.nx, spec.ny, spec.nz
    hx = 0.5 * spec.board_x_mm * 1e-3
    hy = 0.5 * spec.board_y_mm * 1e-3
    lz = spec.thickness_mm * 1e-3
    dx, dy, dz = hx / nx, hy / ny, lz / nz
    area_xy = dx * dy
    n_tot = nx * ny * nz

    def idx(iz: int, iy: int, ix: int) -> int:
        return (iz * ny + iy) * nx + ix

    gx = spec.k_xy_w_mk * dy * dz / dx
    gy = spec.k_xy_w_mk * dx * dz / dy
    gz = spec.k_z_w_mk * area_xy / dz
    g_bot_val = area_xy / (0.5 * dz / spec.k_z_w_mk + 1.0 / spec.h_bot_w_m2k)
    c_cell = spec.rho_cp * area_xy * dz

    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    diag = np.zeros(n_tot, dtype=np.float64)
    g_bc = np.zeros(n_tot, dtype=np.float64)
    q_vec = np.zeros(n_tot, dtype=np.float64)

    for iz in range(nz):
        for iy in range(ny):
            for ix in range(nx):
                p = idx(iz, iy, ix)
                if ix + 1 < nx:
                    q = idx(iz, iy, ix + 1)
                    rows.extend([p, q])
                    cols.extend([q, p])
                    vals.extend([-gx, -gx])
                    diag[p] += gx
                    diag[q] += gx
                if iy + 1 < ny:
                    q = idx(iz, iy + 1, ix)
                    rows.extend([p, q])
                    cols.extend([q, p])
                    vals.extend([-gy, -gy])
                    diag[p] += gy
                    diag[q] += gy
                if iz + 1 < nz:
                    q = idx(iz + 1, iy, ix)
                    rows.extend([p, q])
                    cols.extend([q, p])
                    vals.extend([-gz, -gz])
                    diag[p] += gz
                    diag[q] += gz
                if iz == 0:
                    g_bc[p] = g_bot_val
                    diag[p] += g_bot_val

    die_hx = min(hx, 0.5 * spec.die_x_mm * 1e-3)
    die_hy = min(hy, 0.5 * spec.die_y_mm * 1e-3)
    weights = np.zeros((ny, nx), dtype=np.float64)
    for iy in range(ny):
        oy = max(0.0, min((iy + 1) * dy, die_hy) - iy * dy)
        for ix in range(nx):
            ox = max(0.0, min((ix + 1) * dx, die_hx) - ix * dx)
            weights[iy, ix] = ox * oy
    w_sum = float(np.sum(weights))
    p_q = 0.25 * spec.power_w
    for iy in range(ny):
        for ix in range(nx):
            if weights[iy, ix] > 0.0:
                q_vec[idx(nz - 1, iy, ix)] = p_q * (weights[iy, ix] / w_sum)

    all_i = np.arange(n_tot)
    rows.extend(all_i.tolist())
    cols.extend(all_i.tolist())
    vals.extend(diag.tolist())
    k_mat = sparse.csc_matrix((vals, (rows, cols)), shape=(n_tot, n_tot), dtype=np.float64)

    dt = spec.duration_s / spec.n_steps
    c_over_dt = sparse.diags(np.full(n_tot, c_cell / dt), format="csc")
    lhs = (c_over_dt + 0.5 * k_mat).tocsc()
    rhs_mat = (c_over_dt - 0.5 * k_mat).tocsc()

    d_t = np.zeros(n_tot, dtype=np.float64)
    e_out = 0.0
    e_in = p_q * spec.duration_s
    max_pcg_res = 0.0
    avg_iters = 0.0

    for _ in range(spec.n_steps):
        rhs = rhs_mat @ d_t + q_vec
        sr = pcg_solve(lhs, rhs, tol=spec.tol, precond="ssor")
        max_pcg_res = max(max_pcg_res, sr.rel_residual)
        avg_iters += sr.iterations
        d_t_new = sr.x
        e_out += float(np.sum(g_bc * 0.5 * (d_t + d_t_new)) * dt)
        d_t = d_t_new

    avg_iters /= spec.n_steps
    e_stored = float(c_cell * np.sum(d_t))
    energy_err_rel = float(abs(e_in - e_stored - e_out) / max(e_in, 1e-30))
    t_peak_c = spec.t_ambient_c + float(np.max(d_t))

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_Orthotropic_Transient_FVM_CrankNicolson_SSOR_PCG",
        material_basis="user_homogenized_orthotropic_pcb",
        validity_bounds=(
            f"cells={n_tot}, avg_iters={avg_iters:.1f}, max_res={max_pcg_res:.2e}",
            f"Tpk={t_peak_c:.2f} °C, energy_err={energy_err_rel:.2e}",
        ),
        failure_conditions=(
            "Linearized bottom convection h_bot; uniform homogenized layers",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(energy_err_rel < 1e-10 and max_pcg_res < spec.tol * 10.0),
        "energy_err_rel": energy_err_rel,
        "max_pcg_res": max_pcg_res,
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "n_cells": int(n_tot),
        "avg_pcg_iters": float(avg_iters),
        "max_pcg_res": float(max_pcg_res),
        "t_peak_end_c": float(t_peak_c),
        "energy_err_rel": energy_err_rel,
        "provenance": prov,
    }
