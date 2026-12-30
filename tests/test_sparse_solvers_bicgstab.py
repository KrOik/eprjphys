"""Unit tests for preconditioned BiCGSTAB non-symmetric sparse solver."""

from __future__ import annotations

import numpy as np
import pytest
from scipy import sparse

from eprjphys.solvers.multiphysics_core import bicgstab_solve


def test_bicgstab_advection_diffusion_2d() -> None:
    nx = 16
    n = nx * nx
    # Non-symmetric 2D upwind advection-diffusion operator.
    diff = 1.0
    adv = 0.8
    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    for iy in range(nx):
        for ix in range(nx):
            p = iy * nx + ix
            rows.append(p)
            cols.append(p)
            vals.append(4.0 * diff + adv)
            if ix + 1 < nx:
                rows.append(p)
                cols.append(p + 1)
                vals.append(-diff)
            if ix - 1 >= 0:
                rows.append(p)
                cols.append(p - 1)
                vals.append(-(diff + adv))
            if iy + 1 < nx:
                rows.append(p)
                cols.append(p + nx)
                vals.append(-diff)
            if iy - 1 >= 0:
                rows.append(p)
                cols.append(p - nx)
                vals.append(-diff)
    mat = sparse.csc_matrix((vals, (rows, cols)), shape=(n, n))
    rhs = np.ones(n, dtype=np.float64)
    res = bicgstab_solve(mat, rhs, tol=1e-12, precond="ilu")
    assert res.converged is True
    assert res.rel_residual < 1e-11
    assert res.method_used == "bicgstab"


def test_bicgstab_zero_rhs_and_invalid() -> None:
    mat = sparse.eye(4, format="csc")
    z = bicgstab_solve(mat, np.zeros(4))
    assert z.converged is True and z.rel_residual == 0.0
    with pytest.raises(ValueError, match="tol > 0"):
        bicgstab_solve(mat, np.ones(4), tol=0.0)
