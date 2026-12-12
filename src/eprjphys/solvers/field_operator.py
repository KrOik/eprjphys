"""Conservative two-node stamps shared by electrical and thermal finite volumes."""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
from scipy.sparse import coo_matrix, csc_matrix, csr_matrix
from scipy.sparse.linalg import LinearOperator, gmres, splu


def branch_terms(
    n: int, u: np.ndarray, v: np.ndarray, weights: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Return diagonal and off-diagonal COO triples for real or complex branches."""
    diag = np.zeros(n, dtype=weights.dtype)
    np.add.at(diag, u, weights)
    np.add.at(diag, v, weights)
    return diag, np.concatenate((u, v)), np.concatenate((v, u)), -np.tile(weights, 2)


class DirichletPattern:
    """Eliminate fixed potentials once, including branches with only one free end."""

    def __init__(
        self, u: np.ndarray, v: np.ndarray, free_index: np.ndarray, fixed: np.ndarray
    ) -> None:
        iu, iv = free_index[u], free_index[v]
        self.n = int(np.count_nonzero(free_index >= 0))
        self.interior = (iu >= 0) & (iv >= 0)
        self.uu, self.vv = iu[self.interior], iv[self.interior]
        self.boundary = []
        for i, j, end in ((iu, iv, v), (iv, iu, u)):
            mask = (i >= 0) & (j < 0)
            self.boundary.append((mask, i[mask], fixed[end[mask]]))
        ids = np.arange(self.n)
        self.rows = np.concatenate((ids, self.uu, self.vv))
        self.cols = np.concatenate((ids, self.vv, self.uu))

    def assemble(self, weights: np.ndarray, loads: np.ndarray) -> tuple[csr_matrix, np.ndarray]:
        rhs = loads.copy()
        diag = np.zeros(self.n, dtype=weights.dtype)
        interior = weights[self.interior]
        np.add.at(diag, self.uu, interior)
        np.add.at(diag, self.vv, interior)
        for mask, ids, voltage in self.boundary:
            g = weights[mask]
            np.add.at(diag, ids, g)
            np.add.at(rhs, ids, g * voltage)
        values = np.concatenate((diag, -interior, -interior))
        matrix = coo_matrix((values, (self.rows, self.cols)), shape=(self.n, self.n))
        return matrix.tocsr(), rhs


class AdmittancePattern:
    """Fixed CSC sparsity graph for nodal admittance assembly across frequency sweeps.

    Precomputes the canonical sorted CSC structure ``(indptr, indices)`` and direct
    edge-to-slot scatter indices once per mesh/Dirichlet mask so each frequency point
    only updates ``data`` values without rebuilding COO/CSC graphs.
    """

    def __init__(self, n: int, u: np.ndarray, v: np.ndarray, fixed: np.ndarray) -> None:
        self.n = int(n)
        self.shape = (self.n, self.n)
        u_arr = np.asarray(u, dtype=np.int64)
        v_arr = np.asarray(v, dtype=np.int64)
        fixed_arr = np.asarray(fixed, dtype=bool)
        self.fixed = fixed_arr

        non_self = u_arr != v_arr
        u_free = non_self & ~fixed_arr[u_arr]
        v_free = non_self & ~fixed_arr[v_arr]
        both_free = u_free & v_free

        self._u_free_edges = np.flatnonzero(u_free)
        self._v_free_edges = np.flatnonzero(v_free)
        self._both_free_edges = np.flatnonzero(both_free)

        ids = np.arange(self.n, dtype=np.int64)
        bu = u_arr[self._both_free_edges]
        bv = v_arr[self._both_free_edges]
        rows = np.concatenate((ids, bu, bv))
        cols = np.concatenate((ids, bv, bu))

        template = csc_matrix(
            (np.ones(len(rows), dtype=np.int8), (rows, cols)),
            shape=self.shape,
        )
        template.sum_duplicates()
        template.sort_indices()
        self.indptr = template.indptr
        self.indices = template.indices
        self.nnz = int(len(self.indices))

        # Strictly ascending (col, row) keys in sorted CSC order enable O(E log nnz) lookup.
        csc_cols = np.repeat(ids, np.diff(self.indptr))
        csc_keys = csc_cols * self.n + self.indices.astype(np.int64)

        def _slots(r: np.ndarray, c: np.ndarray) -> np.ndarray:
            if len(r) == 0:
                return np.empty(0, dtype=np.int64)
            return np.searchsorted(csc_keys, c * self.n + r)

        self._u_diag_slots = _slots(u_arr[self._u_free_edges], u_arr[self._u_free_edges])
        self._v_diag_slots = _slots(v_arr[self._v_free_edges], v_arr[self._v_free_edges])
        self._uv_slots = _slots(bu, bv)
        self._vu_slots = _slots(bv, bu)

        free_ids = np.flatnonzero(~fixed_arr).astype(np.int64)
        fixed_ids = np.flatnonzero(fixed_arr).astype(np.int64)
        self._free_diag_slots = _slots(free_ids, free_ids)
        self._fixed_diag_slots = _slots(fixed_ids, fixed_ids)

    def assemble(self, weights: np.ndarray, *, leakage: float = 0.0) -> csc_matrix:
        """Assemble a CSC matrix with the fixed sparsity graph and new edge weights."""
        data = np.zeros(self.nnz, dtype=weights.dtype)
        if len(self._u_free_edges):
            np.add.at(data, self._u_diag_slots, weights[self._u_free_edges])
        if len(self._v_free_edges):
            np.add.at(data, self._v_diag_slots, weights[self._v_free_edges])
        if len(self._both_free_edges):
            w_both = -weights[self._both_free_edges]
            np.add.at(data, self._uv_slots, w_both)
            np.add.at(data, self._vu_slots, w_both)
        if leakage:
            data[self._free_diag_slots] += leakage
        if len(self._fixed_diag_slots):
            data[self._fixed_diag_slots] = 1.0
        return csc_matrix((data, self.indices, self.indptr), shape=self.shape, copy=False)


class RebuildRequiredError(ValueError):
    """The requested edit is outside the available linear response model."""


class BranchResponse:
    """Exact independent what-ifs about one factored, fixed-boundary linear system.

    Branch endpoints use reduced indices (-1 for a fixed node). For nonzero
    Dirichlet data the caller supplies the fixed contribution to the branch drop.
    """

    def __init__(self, matrix, rhs, *, inverse: Callable | None = None, base=None) -> None:
        self.matrix = matrix.tocsc()
        self.rhs = rhs.reshape(matrix.shape[0], -1)
        self._solve = inverse if inverse is not None else splu(self.matrix).solve
        self.base = self._solve(self.rhs) if base is None else base
        if not np.all(np.isfinite(self.base)):
            raise RebuildRequiredError("The baseline solve is not finite.")
        self.base.setflags(write=False)
        self._last_pairs: tuple[tuple[int, int], ...] = ()
        self._responses: np.ndarray | None = None

    def evaluate(
        self, u: np.ndarray, v: np.ndarray, delta: np.ndarray, offset: np.ndarray | None = None
    ) -> tuple[np.ndarray, float]:
        n, k = self.matrix.shape[0], len(u)
        large = k > 64 or n * k * self.base.itemsize > 64 * 1024**2
        if not np.all(np.isfinite(delta)):
            raise ValueError("Nonfinite branch admittance.")
        if np.any(u >= n) or np.any(v >= n) or np.any(u < -1) or np.any(v < -1):
            raise RebuildRequiredError("Invalid branch endpoints.")
        u_free, v_free = u >= 0, v >= 0

        def differences(x: np.ndarray) -> np.ndarray:
            return x[u] * u_free[:, None] - x[v] * v_free[:, None]

        def scatter(x: np.ndarray, branch: np.ndarray) -> None:
            np.add.at(x, u[u_free], branch[u_free])
            np.add.at(x, v[v_free], -branch[v_free])

        x = self.base
        if large:
            # Solve only the correction, with the original LU as preconditioner.
            # This avoids allocating a dense response column per barrel contact.
            indices = np.arange(k)
            rows = np.concatenate((u[u_free], v[v_free]))
            cols = np.concatenate((indices[u_free], indices[v_free]))
            signs = np.concatenate((np.ones(u_free.sum()), -np.ones(v_free.sum())))
            incidence = coo_matrix((signs, (rows, cols)), shape=(n, k)).tocsr()
            changed = self.matrix + incidence.multiply(delta) @ incidence.T
            preconditioner = LinearOperator((n, n), matvec=self._solve, dtype=x.dtype)
            drop = differences(x)
            if offset is not None:
                drop += offset[:, None]
            correction_rhs = -(incidence @ (delta[:, None] * drop))
            x = self.base.copy()
            for i in range(x.shape[1]):
                step, info = gmres(
                    changed,
                    correction_rhs[:, i],
                    M=preconditioner,
                    rtol=1.0e-10,
                    atol=1.0e-13,
                    restart=24,
                    maxiter=8,
                )
                if info:
                    raise RebuildRequiredError("Iterative branch correction did not converge.")
                x[:, i] += step
        elif k:
            pairs = tuple(zip(u.tolist(), v.tolist(), strict=True))
            if pairs != self._last_pairs:
                # W = A^-1 B. Cache only the most recent candidate footprint.
                incidence = np.zeros((n, k), dtype=x.dtype)
                scatter(incidence, np.eye(k, dtype=x.dtype))
                self._responses = self._solve(incidence)
                self._last_pairs = pairs
            w = self._responses
            assert w is not None
            small = np.eye(k) + delta[:, None] * differences(w)
            if not np.isfinite(small).all() or np.linalg.cond(small) > 1e10:
                raise RebuildRequiredError("Ill-conditioned branch update.")
            drop = differences(x)
            if offset is not None:
                drop += offset[:, None]
            currents = np.linalg.solve(small, delta[:, None] * drop)
            x = x - w @ currents

        residual = self.matrix @ x - self.rhs
        if k:
            drop = differences(x)
            if offset is not None:
                drop += offset[:, None]
            scatter(residual, delta[:, None] * drop)
        error = float(
            np.max(
                np.max(np.abs(residual), axis=0) / np.maximum(1.0, np.max(np.abs(self.rhs), axis=0))
            )
        )
        if not np.isfinite(error) or not np.all(np.isfinite(x)) or error > 1e-8:
            raise RebuildRequiredError("Updated system failed residual verification.")
        return x, error
