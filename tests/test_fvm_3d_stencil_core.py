"""Tests for reusable vectorized 3D orthotropic FVM diffusion stencil core."""

from __future__ import annotations

import numpy as np

from eprjphys.solvers.multiphysics_core import (
    assemble_structured_3d_fvm_diffusion,
    pcg_solve,
)


def test_fvm_3d_stencil_symmetry_1d_exact_and_balance() -> None:
    nz, ny, nx = 4, 5, 6
    dx, dy, dz = 2e-3, 2e-3, 0.4e-3
    k_xy = np.full((nz, ny, nx), 22.0, dtype=np.float64)
    k_z = np.full((nz, ny, nx), 0.6, dtype=np.float64)
    h_bot = 35.0
    mat, g_top, g_bot = assemble_structured_3d_fvm_diffusion(
        k_xy, k_z, dx, dy, dz, h_top=0.0, h_bot=h_bot
    )

    sym_err = float(np.max(np.abs((mat - mat.T).data))) if (mat - mat.T).nnz else 0.0
    assert sym_err < 1e-15
    assert float(np.max(np.abs(g_top))) == 0.0

    q_total = 3.0
    rhs = np.zeros(nx * ny * nz, dtype=np.float64)
    top_slice = np.arange((nz - 1) * ny * nx, nz * ny * nx)
    rhs[top_slice] = q_total / top_slice.size

    res = pcg_solve(mat, rhs, tol=1e-12, max_iter=500, precond="ssor")
    assert res.converged is True
    dt = res.x.reshape((nz, ny, nx))

    q_flux = q_total / (nx * dx * ny * dy)
    dt_top_exact = q_flux * (1.0 / h_bot + (nz * dz - 0.5 * dz) / 0.6)
    err_1d_k = float(np.max(np.abs(dt[-1] - dt_top_exact)))
    assert err_1d_k / dt_top_exact < 1e-11

    q_conv = float(np.sum(g_bot * dt[0]))
    bal_err = abs(q_total - q_conv) / q_total
    assert bal_err < 1e-12
