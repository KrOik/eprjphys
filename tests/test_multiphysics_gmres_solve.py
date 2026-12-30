"""Tests for restarted GMRES sparse linear solver."""

from __future__ import annotations

import numpy as np
from scipy import sparse

from eprjphys.solvers.multiphysics_core import gmres_solve


def test_gmres_solve_nonsymmetric_advection_diffusion() -> None:
    nx = 14
    n = nx * nx
    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    for iy in range(nx):
        for ix in range(nx):
            p = iy * nx + ix
            rows.append(p)
            cols.append(p)
            vals.append(5.2)
            if ix + 1 < nx:
                rows.append(p)
                cols.append(p + 1)
                vals.append(-0.9)
            if ix - 1 >= 0:
                rows.append(p)
                cols.append(p - 1)
                vals.append(-2.1)
            if iy + 1 < nx:
                rows.append(p)
                cols.append(p + nx)
                vals.append(-1.0)
            if iy - 1 >= 0:
                rows.append(p)
                cols.append(p - nx)
                vals.append(-1.0)
    a_mat = sparse.csc_matrix((vals, (rows, cols)), shape=(n, n))
    b = np.ones(n, dtype=np.float64)
    res = gmres_solve(a_mat, b, tol=1e-12, precond="ilu")
    assert res.converged is True
    assert res.rel_residual < 1e-11
    assert res.method_used == "gmres"
