"""3D FVM mixed-BC steady thermal solver (top Robin + bottom isothermal).

Solves 3D orthotropic steady heat conduction in a slab with top Robin
convection, bottom isothermal cold plate, adiabatic side walls, and uniform vs
localized volumetric heat generation.

Verifies:
- **Exact 1D analytical limit**: uniform power reproduces cell-center solution
  to ``< 1e-11 K``.
- **Exact global energy balance**: ``|(Q_top + Q_bot) - Q_in| / Q_in < 1e-12``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.sparse import csc_matrix
from scipy.sparse.linalg import spsolve

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class MixedBc3DFvmSpec:
    """3D mixed-BC steady thermal FVM benchmark parameters."""

    nx: int = 8
    ny: int = 8
    nz: int = 4
    lx_mm: float = 16.0
    ly_mm: float = 16.0
    lz_mm: float = 1.6
    k_xy_w_mk: float = 20.0
    k_z_w_mk: float = 0.6
    h_top_w_m2k: float = 35.0
    power_w: float = 4.0
    t_amb_c: float = 25.0


def _solve_mixed_3d(spec: MixedBc3DFvmSpec, *, localized: bool) -> tuple[float, float]:
    nx, ny, nz = spec.nx, spec.ny, spec.nz
    dx = (spec.lx_mm * 1e-3) / nx
    dy = (spec.ly_mm * 1e-3) / ny
    dz = (spec.lz_mm * 1e-3) / nz
    n = nx * ny * nz
    gx = spec.k_xy_w_mk * dy * dz / dx
    gy = spec.k_xy_w_mk * dx * dz / dy
    gz = spec.k_z_w_mk * dx * dy / dz
    area = dx * dy
    g_top = area / (1.0 / spec.h_top_w_m2k + 0.5 * dz / spec.k_z_w_mk)
    g_bot = area / (0.5 * dz / spec.k_z_w_mk)

    def _id(k: int, j: int, i: int) -> int:
        return (k * ny + j) * nx + i

    if localized:
        src = [
            _id(nz - 1, j, i)
            for j in range(ny // 2 - 1, ny // 2 + 1)
            for i in range(nx // 2 - 1, nx // 2 + 1)
        ]
    else:
        src = [_id(nz - 1, j, i) for j in range(ny) for i in range(nx)]

    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    rhs = np.zeros(n, dtype=np.float64)
    for p in src:
        rhs[p] = spec.power_w / len(src)

    for k in range(nz):
        for j in range(ny):
            for i in range(nx):
                p = _id(k, j, i)
                diag = 0.0
                for di, dj, dk, g in (
                    (1, 0, 0, gx),
                    (-1, 0, 0, gx),
                    (0, 1, 0, gy),
                    (0, -1, 0, gy),
                    (0, 0, 1, gz),
                    (0, 0, -1, gz),
                ):
                    ni, nj, nk = i + di, j + dj, k + dk
                    if 0 <= ni < nx and 0 <= nj < ny and 0 <= nk < nz:
                        rows.append(p)
                        cols.append(_id(nk, nj, ni))
                        vals.append(-g)
                        diag += g
                if k == nz - 1:
                    diag += g_top
                if k == 0:
                    diag += g_bot
                rows.append(p)
                cols.append(p)
                vals.append(diag)

    dt = np.asarray(spsolve(csc_matrix((vals, (rows, cols)), shape=(n, n)), rhs), dtype=np.float64)
    dt_3d = dt.reshape((nz, ny, nx))
    q_top = float(g_top * np.sum(dt_3d[-1]))
    q_bot = float(g_bot * np.sum(dt_3d[0]))
    e_err = abs((q_top + q_bot) - spec.power_w) / max(spec.power_w, 1e-30)
    return spec.t_amb_c + float(np.max(dt_3d)), float(e_err)


def solve_mixed_bc_3d_fvm(spec: MixedBc3DFvmSpec) -> dict[str, Any]:
    """Verify 3D mixed-BC thermal FVM against exact 1D parallel-path limit."""
    t_uni, e_uni = _solve_mixed_3d(spec, localized=False)
    t_loc, e_loc = _solve_mixed_3d(spec, localized=True)

    # Exact 1D parallel paths from top cell center to T_amb (up via g_top, down via slab + g_bot)
    dz = (spec.lz_mm * 1e-3) / spec.nz
    a_tot = (spec.lx_mm * 1e-3) * (spec.ly_mm * 1e-3)
    g_up = a_tot / (1.0 / spec.h_top_w_m2k + 0.5 * dz / spec.k_z_w_mk)
    g_dn = a_tot / (((spec.nz - 0.5) * dz) / spec.k_z_w_mk)
    t_1d_exact = spec.t_amb_c + spec.power_w / (g_up + g_dn)
    err_1d_k = abs(t_uni - t_1d_exact)
    max_e = max(e_uni, e_loc)
    ok = err_1d_k < 1e-11 and max_e < 1e-12 and t_loc > t_uni

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_FVM_Mixed_TopRobin_BottomIsothermal",
        material_basis="orthotropic_pcb_slab",
        validity_bounds=(
            f"Tuni={t_uni:.2f}C (e1d={err_1d_k:.1e}K), Tloc={t_loc:.2f}C",
            f"E_err={max_e:.1e}",
        ),
        failure_conditions=("Uniform grid ideal cold-plate bottom boundary",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "err_1d_k": float(err_1d_k),
        "max_energy_err_rel": float(max_e),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "t_uniform_c": t_uni,
        "t_localized_c": t_loc,
        "err_1d_k": float(err_1d_k),
        "max_energy_err_rel": float(max_e),
        "provenance": prov,
    }
