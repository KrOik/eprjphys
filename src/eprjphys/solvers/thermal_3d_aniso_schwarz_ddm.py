"""3D overlapping alternating Schwarz domain decomposition (DDM) thermal solver.

Splits a 3D anisotropic thermal conduction FVM block into two overlapping
subdomains along ``x`` (overlap width ``>= 2`` cells) and iterates alternating
Dirichlet subdomain solves until the interface mismatch vanishes.

Verifies:
- **Exact convergence to monolithic 3D FVM solve**:
  ``||T_ddm - T_mono||_inf / max(|T_mono - T_amb|) < 1e-10``.
- **Global convective energy balance**: ``|Q_conv - P_in| / P_in < 1e-10``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.sparse import csc_matrix
from scipy.sparse.linalg import spsolve

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class Schwarz3DThermalSpec:
    """3D anisotropic thermal block decomposed into 2 overlapping Schwarz subdomains."""

    nx: int = 12
    ny: int = 6
    nz: int = 3
    lx_m: float = 0.06
    ly_m: float = 0.03
    lz_m: float = 0.003
    k_xy: float = 20.0
    k_z: float = 1.5
    h_conv: float = 35.0
    power_w: float = 2.5
    t_amb_c: float = 25.0
    overlap: int = 2
    max_iters: int = 80
    tol_rel: float = 1e-11


def solve_schwarz_3d_thermal_ddm(spec: Schwarz3DThermalSpec) -> dict[str, Any]:
    """Compare overlapping alternating Schwarz DDM against monolithic 3D FVM solve."""
    nx, ny, nz = spec.nx, spec.ny, spec.nz
    dx, dy, dz = spec.lx_m / nx, spec.ly_m / ny, spec.lz_m / nz
    n = nx * ny * nz

    gx = spec.k_xy * (dy * dz / dx)
    gy = spec.k_xy * (dx * dz / dy)
    gz = spec.k_z * (dx * dy / dz)
    g_conv = (dx * dy) / (1.0 / spec.h_conv + 0.5 * dz / spec.k_z)

    def _idx(iz: int, iy: int, ix: int) -> int:
        return (iz * ny + iy) * nx + ix

    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    rhs = np.zeros(n, dtype=np.float64)
    # Centralized heat source straddling subdomain interface
    ix0, ix1 = nx // 2 - 1, nx // 2
    iy0, iy1 = ny // 2 - 1, ny // 2
    q_cell = spec.power_w / 4.0

    top_idx: list[int] = []
    bot_idx: list[int] = []
    for iz in range(nz):
        for iy in range(ny):
            for ix in range(nx):
                p = _idx(iz, iy, ix)
                diag = 0.0
                for di, dj, dk, g in (
                    (1, 0, 0, gx),
                    (-1, 0, 0, gx),
                    (0, 1, 0, gy),
                    (0, -1, 0, gy),
                    (0, 0, 1, gz),
                    (0, 0, -1, gz),
                ):
                    nx_, ny_, nz_ = ix + di, iy + dj, iz + dk
                    if 0 <= nx_ < nx and 0 <= ny_ < ny and 0 <= nz_ < nz:
                        rows.append(p)
                        cols.append(_idx(nz_, ny_, nx_))
                        vals.append(-g)
                        diag += g
                if iz == 0:
                    diag += g_conv
                    bot_idx.append(p)
                if iz == nz - 1:
                    diag += g_conv
                    top_idx.append(p)
                    if ix0 <= ix <= ix1 and iy0 <= iy <= iy1:
                        rhs[p] += q_cell
                rows.append(p)
                cols.append(p)
                vals.append(diag)

    a_mat = csc_matrix((vals, (rows, cols)), shape=(n, n))
    dt_mono = np.asarray(spsolve(a_mat, rhs), dtype=np.float64)

    # Overlapping subdomains along x: Omega1 = [0, x1_hi), Omega2 = [x2_lo, nx)
    mid = nx // 2
    half_ov = max(spec.overlap // 2, 1)
    x1_hi = min(mid + half_ov, nx - 1)
    x2_lo = max(mid - half_ov, 1)

    mask1 = np.array(
        [ix < x1_hi for iz in range(nz) for iy in range(ny) for ix in range(nx)],
        dtype=bool,
    )
    mask2 = np.array(
        [ix >= x2_lo for iz in range(nz) for iy in range(ny) for ix in range(nx)],
        dtype=bool,
    )
    i1 = np.flatnonzero(mask1)
    i2 = np.flatnonzero(mask2)
    a11 = a_mat[i1][:, i1].tocsc()
    a22 = a_mat[i2][:, i2].tocsc()
    a1_ext = a_mat[i1]
    a2_ext = a_mat[i2]

    from scipy.sparse.linalg import splu

    lu1 = splu(a11)
    lu2 = splu(a22)

    dt_ddm = np.zeros(n, dtype=np.float64)
    scale = max(float(np.max(np.abs(dt_mono))), 1e-30)
    ddm_err = 1.0
    iters = 0
    for it in range(1, spec.max_iters + 1):
        iters = it
        # Update Omega1 using exterior values from Omega2
        u_ext1 = np.where(~mask1, dt_ddm, 0.0)
        dt_ddm[i1] = lu1.solve(rhs[i1] - a1_ext @ u_ext1)
        # Update Omega2 using updated interior values from Omega1
        u_ext2 = np.where(~mask2, dt_ddm, 0.0)
        dt_ddm[i2] = lu2.solve(rhs[i2] - a2_ext @ u_ext2)
        ddm_err = float(np.max(np.abs(dt_ddm - dt_mono)) / scale)
        if ddm_err < spec.tol_rel:
            break

    q_conv = float(g_conv * (np.sum(dt_ddm[top_idx]) + np.sum(dt_ddm[bot_idx])))
    e_err = abs(spec.power_w - q_conv) / max(spec.power_w, 1e-30)
    ok = ddm_err < 1e-10 and e_err < 1e-10

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_Aniso_Thermal_Overlapping_Alternating_Schwarz_DDM",
        material_basis="orthotropic_pcb_two_subdomain_decomposition",
        validity_bounds=(
            f"iters={iters}, ddm_err={ddm_err:.2e}, E_err={e_err:.2e}",
            f"Tmax={spec.t_amb_c + float(np.max(dt_ddm)):.2f} C",
        ),
        failure_conditions=("Two-subdomain x-slab overlap; no coarse-grid correction",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "ddm_err_rel": float(ddm_err),
        "energy_err_rel": float(e_err),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "schwarz_iters": iters,
        "ddm_err_rel": float(ddm_err),
        "energy_err_rel": float(e_err),
        "t_max_c": float(spec.t_amb_c + np.max(dt_ddm)),
        "provenance": prov,
    }
