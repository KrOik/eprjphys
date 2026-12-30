"""Unit tests for unified sparse linear solver framework (PCG/GMRES/splu)."""

from __future__ import annotations

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import splu

from eprjphys.solvers.multiphysics_core.sparse_solvers import (
    pcg_solve,
    solve_sparse_system,
)


def _build_3d_high_contrast_spd(
    nx: int = 8, ny: int = 8, nz: int = 4
) -> tuple[sparse.csc_matrix, np.ndarray]:
    n = nx * ny * nz
    diag = np.full(n, 1e-2, dtype=np.float64)
    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []

    def idx(iz: int, iy: int, ix: int) -> int:
        return (iz * ny + iy) * nx + ix

    k_arr = np.full((nz, ny, nx), 0.35, dtype=np.float64)
    k_arr[-1, :, :] = 350.0  # 1000:1 Cu/FR-4 contrast!

    for iz in range(nz):
        for iy in range(ny):
            for ix in range(nx):
                p = idx(iz, iy, ix)
                for di, dj, dk in ((0, 0, 1), (0, 1, 0), (1, 0, 0)):
                    nz_i, ny_i, nx_i = iz + di, iy + dj, ix + dk
                    if nz_i < nz and ny_i < ny and nx_i < nx:
                        q = idx(nz_i, ny_i, nx_i)
                        ka, kb = k_arr[iz, iy, ix], k_arr[nz_i, ny_i, nx_i]
                        g = 2.0 * ka * kb / (ka + kb)
                        rows.extend([p, q])
                        cols.extend([q, p])
                        vals.extend([-g, -g])
                        diag[p] += g
                        diag[q] += g

    all_i = np.arange(n)
    rows.extend(all_i.tolist())
    cols.extend(all_i.tolist())
    vals.extend(diag.tolist())
    a = sparse.csc_matrix((vals, (rows, cols)), shape=(n, n), dtype=np.float64)
    b = np.zeros(n, dtype=np.float64)
    b[idx(nz - 1, ny // 2, nx // 2)] = 5.0
    return a, b


def test_pcg_matches_splu_on_high_contrast_3d() -> None:
    a, b = _build_3d_high_contrast_spd()
    x_ref = splu(a).solve(b)
    res = pcg_solve(a, b, tol=1e-12, precond="ilu")
    assert res.converged is True
    assert res.rel_residual < 1e-11
    rel_err = float(np.linalg.norm(res.x - x_ref) / np.linalg.norm(x_ref))
    assert rel_err < 1e-10


def test_solve_sparse_system_auto_and_gmres() -> None:
    a, b = _build_3d_high_contrast_spd()
    r_auto = solve_sparse_system(a, b, method="auto", direct_threshold=500)
    assert r_auto.converged is True and r_auto.method_used == "splu"
    r_gmres = solve_sparse_system(a, b, method="gmres", spd=False, tol=1e-11, precond="ilu")
    assert r_gmres.converged is True and r_gmres.rel_residual < 1e-10
    r_zero = solve_sparse_system(a, np.zeros_like(b))
    assert r_zero.converged is True and float(np.linalg.norm(r_zero.x)) == 0.0
