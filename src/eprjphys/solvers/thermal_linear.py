"""Sparse linear algebra for layered thermal grids and reciprocal heat ports."""

from __future__ import annotations

import numpy as np
import psutil
from scipy.sparse.linalg import splu

from eprjphys.solvers.progressive_hooks import check_solver_cancelled

MIB = 1024**2


def port_panel_width(nodes: int, count: int) -> int:
    """Reserve space for CG and V-cycle vectors as well as the cached operator."""
    workspace = min(320 * MIB, psutil.virtual_memory().available // 4)
    return max(1, min(count, workspace // (12 * 8 * nodes)))


def direct_fits(model, n: int) -> bool:
    # A separator contains every layer and split island along a grid line.
    # Only use geometric elimination on the full, shallow, rectangular lattice.
    if (
        n != model.n_total
        or n > 110_000
        or model.n_layers > 4
        or len(model.junction_specs) > 64
        or len(model.sec_all_nodes) > model.n_grid // 3
    ):
        return False
    estimate = n * (2200 + 1000 * model.n_layers)
    return estimate < min(720 * MIB, psutil.virtual_memory().available // 2)


class GridFactor:
    """Symmetric geometric nested dissection, keeping each split cell together.

    A junction can span a separator, so eliminate those few global nodes last.
    SuperLU's numeric factor is exact at assembly and a preconditioner thereafter.
    """

    def __init__(self, model, matrix):
        cells = np.empty(model.n_total, dtype=np.int32)
        cells[: model.n_grid] = np.arange(model.n_grid) % (model.nx * model.ny)
        cells[model.n_grid :] = -1
        cells[model.sec_all_nodes] = model.sec_all_cells
        y, x = np.divmod(cells, model.nx)

        chunks: list[np.ndarray] = []

        def emit_order(ids: np.ndarray) -> None:
            if len(ids) == 0:
                return
            xx, yy = x[ids], y[ids]
            x_lo, x_hi = int(xx.min()), int(xx.max())
            y_lo, y_hi = int(yy.min()), int(yy.max())
            if (x_hi - x_lo) >= (y_hi - y_lo):
                axis, lo, hi = xx, x_lo, x_hi
            else:
                axis, lo, hi = yy, y_lo, y_hi
            if hi - lo <= 4:
                chunks.append(ids[np.argsort(cells[ids])])
                return
            mid = (lo + hi) // 2
            emit_order(ids[axis < mid])
            emit_order(ids[axis > mid])
            sep = ids[axis == mid]
            if len(sep):
                chunks.append(sep)

        emit_order(np.flatnonzero(cells >= 0))
        neg = np.flatnonzero(cells < 0)
        if len(neg):
            chunks.append(neg)
        p = self.order = np.concatenate(chunks) if chunks else np.empty(0, dtype=np.int64)
        self.inverse = np.argsort(p)
        self.lu = splu(
            matrix[p][:, p].tocsc(),
            permc_spec="NATURAL",
            diag_pivot_thresh=0.0,
            options={"SymmetricMode": True},
        )
        self.nnz = self.lu.nnz

    def solve(self, b):
        return self.lu.solve(np.asfortranarray(b[self.order]))[self.inverse]


def amg_block_preconditioner(hierarchy):
    """Apply a symmetric V-cycle to entire panels without LinearOperator's column loop."""
    levels = hierarchy.levels
    coarse = splu(levels[-1].A.tocsc())
    # Thermal conductances form a diagonally dominant M-matrix. Bound the
    # spectral radius on each Galerkin level even for irregular coarse rows.
    weights = [
        (1.35 / np.asarray(abs(level.A).sum(axis=1)).reshape(-1, 1)) for level in levels[:-1]
    ]

    def cycle(b, i=0):
        if i == len(weights):
            return coarse.solve(np.asfortranarray(b))
        level = levels[i]
        w = weights[i]
        x = w * b
        x += w * (b - level.A @ x)
        x += level.P @ cycle(level.R @ (b - level.A @ x), i + 1)
        for _ in range(2):
            x += w * (b - level.A @ x)
        return x

    return cycle


def _dots(a, b):
    return np.einsum("ij,ij->j", a, b)


def solve_panel(matrix, b, apply, initial=None):
    """Batched PCG with independent step lengths (also handles coincident ports).

    A reused factor is never assumed exact. Check the true residual of every
    column, including zero injections left by Dirichlet elimination.
    """
    x = np.zeros_like(b) if initial is None else initial.copy()
    r = b.copy() if initial is None else b - matrix @ x
    tolerance2 = np.maximum(1.0e-24, 1.0e-14 * _dots(b, b))
    p = rho = None
    for _ in range(400):
        check_solver_cancelled()
        active = _dots(r, r) > tolerance2
        if not np.any(active):
            r = b - matrix @ x
            if np.all(_dots(r, r) <= tolerance2):
                return x
            p = rho = None
            continue
        z = apply(r)
        new = _dots(r, z)
        if not np.all(np.isfinite(new)) or np.any(new[active] <= 0):
            break
        if p is None:
            p = z
        else:
            p *= np.divide(new, rho, out=np.zeros_like(new), where=active & (rho > 0))
            p += z
        rho = new
        ap = matrix @ p
        den = _dots(p, ap)
        if np.any(den[active] <= 0):
            break
        alpha = np.divide(rho, den, out=np.zeros_like(rho), where=active)
        x += p * alpha
        r -= ap * alpha
    raise RuntimeError("Thermal multi-RHS solve did not meet the residual tolerance")
