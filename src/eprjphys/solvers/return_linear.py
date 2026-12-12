"""Constrained potentials and direct factorization for multi-plane return networks."""

from __future__ import annotations

import numpy as np
from scipy.sparse import bmat, csr_matrix
from scipy.sparse.csgraph import connected_components
from scipy.sparse.linalg import splu

from eprjphys.solvers.field_operator import AdmittancePattern


class ReturnPattern(AdmittancePattern):
    """Separate conductor gradients from their capacitively constrained DC offsets.

    The stamp vector starts with conductive edges, then physical capacitors.
    Remaining signed mutual stamps couple *gradients*, never component offsets.
    """

    def __init__(self, n, u, v, fixed, conductors, caps):
        super().__init__(n, u, v, fixed)
        self.conductors = conductors
        self.edge_count = len(u)
        self.modes = None
        self.floating = np.zeros(n, bool)
        self.gauges = 0

        def components(edges):
            graph = csr_matrix((np.ones(len(edges), np.int8), (u[edges], v[edges])), (n, n))
            count, labels = connected_components(graph, directed=False)
            referenced = np.zeros(count, bool)
            referenced[labels[fixed]] = True
            return labels, ~referenced[labels]

        conductive = np.arange(conductors)
        labels, isolated = components(conductive)
        if not isolated.any():
            return
        # Disconnected from every physical reference even with AC capacitors.
        live = conductors + np.flatnonzero(caps)
        groups, self.floating = components(np.r_[conductive, live])
        _, first = np.unique(groups[self.floating], return_index=True)
        gauges = np.flatnonzero(self.floating)[first]
        self.gauges = len(gauges)
        self.unbalanced = self._indicators(groups, self.floating)
        # Drop one local DoF per isolated conductor. Its potential is the
        # component common mode, except for one gauge per truly floating group.
        _, first = np.unique(labels[isolated], return_index=True)
        local = np.ones(n, bool)
        local[np.flatnonzero(isolated)[first]] = False
        self.local = local
        include = isolated & ~np.isin(labels, labels[gauges])
        self.modes = self._indicators(labels, include)
        self.live = live
        rows = np.arange(len(live))
        ends = np.r_[u[live], v[live]]
        signs = np.r_[np.ones(len(live)), -np.ones(len(live))]
        self.incidence = csr_matrix(
            (signs * ~fixed[ends], (np.tile(rows, 2), ends)), shape=(len(live), n)
        )
        self.cross = self.incidence @ self.modes

    @staticmethod
    def _indicators(labels, keep):
        ids = np.flatnonzero(keep)
        unique, columns = np.unique(labels[ids], return_inverse=True)
        return csr_matrix((np.ones(len(ids)), (ids, columns)), shape=(len(labels), len(unique)))

    def project(self, matrix, weights):
        if self.modes is None:
            return matrix
        # Build the common-mode rows from capacitor stamps alone. Summing
        # assembled copper rows would lose omega*C to cancellation at low f.
        block = matrix[self.local, :][:, self.local]
        if not self.modes.shape[1]:
            return block
        weighted = self.cross.multiply(weights[self.live, None])
        side = self.incidence.T @ weighted
        mixed = side.tocsr()[self.local]
        return bmat([[block, mixed], [mixed.T, self.cross.T @ weighted]], format="csc")

    def restrict(self, rhs):
        if self.modes is None:
            return rhs
        if self.gauges:
            modes = self.unbalanced
            total = modes.T @ rhs
            rhs = rhs - modes @ (total / np.asarray(modes.sum(axis=0)).ravel()[:, None])
        return np.vstack((rhs[self.local], self.modes.T @ rhs))

    def recover(self, solution):
        if self.modes is None:
            return solution, solution
        local = np.zeros((self.n, solution.shape[1]), dtype=solution.dtype)
        size = np.count_nonzero(self.local)
        local[self.local] = solution[:size]
        voltage = local + self.modes @ solution[size:]
        return voltage, local

    def residual(self, matrix, weights, rhs, voltage, local):
        if self.modes is None:
            return float(np.max(np.abs(matrix @ voltage - rhs)))
        error = matrix @ local - rhs
        if len(self.live):
            common = self.incidence @ (voltage - local)
            error += self.incidence.T @ (weights[self.live, None] * common)
        worst = np.max(np.abs(error))
        if self.gauges:
            worst = max(worst, np.max(np.abs(self.unbalanced.T @ rhs)))
        return float(worst)


class ScaledLU:
    """Symmetric, frequency-local equilibration. No physical shunts."""

    def __init__(self, matrix, *, prefer_symmetric=False):
        d = np.abs(matrix.diagonal())
        self.scale = 1.0 / np.sqrt(np.where(d > 0, d, 1.0))
        a = matrix.tocsc(copy=True)
        a.data *= self.scale[a.indices] * np.repeat(self.scale, np.diff(a.indptr))
        a.eliminate_zeros()
        # Favor matched row/column pivots only for port extraction. The
        # reciprocal factors and the final physical KCL are checked separately.
        options = (
            {"diag_pivot_thresh": 0.1, "options": {"SymmetricMode": True}}
            if prefer_symmetric
            else {}
        )
        self.lu = splu(a, permc_spec="MMD_AT_PLUS_A", **options)

    def solve(self, rhs):
        scale = self.scale if rhs.ndim == 1 else self.scale[:, None]
        return scale * self.lu.solve(scale * rhs)


def preview_inverse(pattern, matrix, weights):
    """Apply the constrained inverse in original node order for branch updates."""
    factor = ScaledLU(pattern.project(matrix, weights))

    def solve(rhs):
        b = rhs.reshape(pattern.n, -1)
        v, _ = pattern.recover(factor.solve(pattern.restrict(b)))
        return v.reshape(rhs.shape)

    return solve
