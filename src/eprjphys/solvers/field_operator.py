"""Conservative two-node stamps shared by electrical and thermal finite volumes."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable

import numpy as np
from scipy.linalg.lapack import get_lapack_funcs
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
    """Fixed, canonical CSC graph of a reciprocal two-terminal network.

    Every free node has a diagonal slot (also for isolated vertices). Precompute
    both directions, including collisions from parallel, reversed and self edges.
    A symmetric stamp has identical CSR and CSC storage; no per-step conversion
    or sort is necessary. The immutable graph is shared, numeric buffers are not.
    """

    def __init__(
        self, u: np.ndarray, v: np.ndarray, free_index: np.ndarray, fixed: np.ndarray
    ) -> None:
        iu, iv = free_index[u], free_index[v]
        self.n = n = int(np.count_nonzero(free_index >= 0))
        self.shape = (n, n)
        interior = (iu >= 0) & (iv >= 0)
        self._interior = slice(None) if interior.all() else interior
        self._num_edges = len(u)
        self.boundary = []
        for i, j, end in ((iu, iv, v), (iv, iu, u)):
            edges = np.flatnonzero((i >= 0) & (j < 0))
            if len(edges):
                self.boundary.append((edges, i[edges], fixed[end[edges]]))

        # Reproduce COO's stable row grouping, then use the same SciPy column
        # sort as CSR.sum_duplicates(). Ties can move in high-degree rows:
        # at kS-scale even a different addition order is visible at 1e-13.
        # Sort *stamp IDs*, not weights, to retain that order across all solves.
        a, b = iu[self._interior], iv[self._interior]
        m = len(a)
        index = np.int32 if n + 2 * m <= np.iinfo(np.int32).max else np.int64
        ids = np.arange(n, dtype=index)
        rows = np.concatenate((ids, a, b), dtype=index)
        ptr = np.empty(n + 1, dtype=index)
        ptr[0] = 0
        np.cumsum(np.bincount(rows, minlength=n), out=ptr[1:])
        order = rows.argsort(kind="stable").astype(index, copy=False)
        del rows
        cols = np.concatenate((ids, b, a), dtype=index)[order]
        pattern = csr_matrix((order, cols, ptr), shape=self.shape, copy=False)
        pattern.sort_indices()
        order, cols = pattern.data, pattern.indices
        first = np.ones(len(cols), dtype=bool)
        first[1:] = cols[1:] != cols[:-1]
        first[ptr[:-1]] = True  # every row contains a diagonal
        slots = np.empty(len(cols), dtype=index)
        self._repeated = None
        if first.all():
            slots[order] = np.arange(len(cols), dtype=index)
            self.indices, self.indptr = cols, ptr
        else:
            canonical = np.cumsum(first, dtype=index) - 1
            slots[order] = canonical
            self.indices = cols[first]
            self.indptr = np.empty_like(ptr)
            self.indptr[:-1] = canonical[ptr[:-1]]
            self.indptr[-1] = len(self.indices)
            # Only repeated slots need a reduction. For CSC target their
            # transposes, since reciprocal sums may differ by a rounding bit.
            repeated = ~first
            repeated[:-1] |= repeated[1:]
            source = order[repeated]
            transpose = np.where(
                source < n, source, np.where(source < n + m, source + m, source - m)
            )
            diag = np.flatnonzero(source < n).astype(index, copy=False)
            self._repeated = (slots[source], slots[transpose], (source - n) % m, diag)
        self.nnz = len(self.indices)
        self.indptr.flags.writeable = self.indices.flags.writeable = False
        self._diag = slots[:n]
        self._uv = slots[n : n + m]
        self._vu = slots[n + m :]
        self._diag_u, self._diag_v = self._diag[a], self._diag[b]

    def assemble_values(
        self, weights: np.ndarray, loads: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray]:
        """Return fresh (CSC data, reduced RHS), retaining the canonical graph."""
        return self._fill(weights, loads, csc=True)

    def _fill(self, weights: np.ndarray, loads: np.ndarray, *, csc: bool):
        if weights.shape != (self._num_edges,) or loads.shape != (self.n,):
            raise ValueError("Expected one weight per edge and one load per free node.")
        rhs = loads.copy()
        data = np.zeros(self.nnz, dtype=weights.dtype)
        interior = weights[self._interior]
        np.add.at(data, self._diag_u, interior)
        np.add.at(data, self._diag_v, interior)
        for edges, ids, voltage in self.boundary:
            g = weights[edges]
            np.add.at(data, self._diag[ids], g)
            np.add.at(rhs, ids, g * voltage)
        if self._repeated is not None:
            forward, transposed, edges, diag = self._repeated
            targets = transposed if csc else forward
            values = -interior[edges]
            values[diag] = data[targets[diag]]  # a self-edge shares its diagonal
        data[self._uv] = data[self._vu] = -interior
        if self._repeated is not None:
            data[targets] = 0
            np.add.at(data, targets, values)
        return data, rhs

    def assemble(self, weights: np.ndarray, loads: np.ndarray) -> tuple[csr_matrix, np.ndarray]:
        """Return the original CSR API using a zero-copy view of the CSC pattern."""
        data, rhs = self._fill(weights, loads, csc=False)
        matrix = csr_matrix((data, self.indices, self.indptr), shape=self.shape, copy=False)
        matrix.has_canonical_format = True
        return matrix, rhs


class AdmittancePattern:
    """Fixed CSC sparsity graph for nodal admittance assembly across frequency sweeps.

    Precomputes the canonical sorted CSC structure ``(indptr, indices)`` and direct
    edge-to-slot scatter indices once per mesh/Dirichlet mask so each frequency point
    only updates ``data`` values without rebuilding COO/CSC graphs.
    """

    def __init__(
        self,
        n: int,
        u: np.ndarray,
        v: np.ndarray,
        fixed: np.ndarray,
        *,
        diagonal_edges: int | None = None,
    ) -> None:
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

        # The optional trailing entries are pure reciprocal cross terms.
        self._u_free_edges = np.flatnonzero(u_free[:diagonal_edges])
        self._v_free_edges = np.flatnonzero(v_free[:diagonal_edges])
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

        diag_slots = _slots(ids, ids)
        self._u_diag_slots = diag_slots[u_arr[self._u_free_edges]]
        self._v_diag_slots = diag_slots[v_arr[self._v_free_edges]]
        self._uv_slots = _slots(bu, bv)
        self._vu_slots = _slots(bv, bu)

        free_ids = np.flatnonzero(~fixed_arr).astype(np.int64)
        fixed_ids = np.flatnonzero(fixed_arr).astype(np.int64)
        self._free_diag_slots = diag_slots[free_ids]
        self._fixed_diag_slots = diag_slots[fixed_ids]
        # Sparse gather performs all repeated additions in one compiled pass.
        # Keep the small/real path cheap for DC and single-point studies.
        self._gather = None
        if len(u_arr) >= 4096:
            rows = np.concatenate(
                (self._u_diag_slots, self._v_diag_slots, self._uv_slots, self._vu_slots)
            )
            cols = np.concatenate(
                (
                    self._u_free_edges,
                    self._v_free_edges,
                    self._both_free_edges,
                    self._both_free_edges,
                )
            )
            signs = np.ones(len(rows), dtype=complex)
            signs[len(self._u_diag_slots) + len(self._v_diag_slots) :] = -1
            self._gather = csr_matrix((signs, (rows, cols)), shape=(self.nnz, len(u_arr)))

    def assemble(self, weights: np.ndarray, *, leakage: float = 0.0) -> csc_matrix:
        """Assemble a CSC matrix with the fixed sparsity graph and new edge weights."""
        if self._gather is not None and weights.dtype == np.complex128:
            data = self._gather @ weights
        else:
            data = np.zeros(self.nnz, dtype=weights.dtype)
            np.add.at(data, self._u_diag_slots, weights[self._u_free_edges])
            np.add.at(data, self._v_diag_slots, weights[self._v_free_edges])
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


def _solve_local(matrix, rhs, min_rcond):
    """Condition estimate and multiple-RHS solution share one local LU."""
    if not np.isfinite(matrix).all():
        raise RebuildRequiredError("Nonfinite local update.")
    getrf, gecon, getrs = get_lapack_funcs(("getrf", "gecon", "getrs"), (matrix, rhs))
    norm = np.linalg.norm(matrix, 1)
    lu, pivots, info = getrf(matrix)
    if info:
        raise RebuildRequiredError("Singular local update.")
    rcond, info = gecon(lu, norm)
    if info or not np.isfinite(rcond) or rcond < min_rcond:
        raise RebuildRequiredError("Ill-conditioned branch update.")
    result, info = getrs(lu, pivots, rhs)
    if info:
        raise RebuildRequiredError("Local branch solve failed.")
    return result


class _SequentialPorts:
    """Bounded column cache and exact bordered updates for a fixed factored lattice.

    T = (I + D Z)^-1 D, Z = B.T A^-1 B. Reuse the longest solved prefix,
    eliminating those branch currents before solving for the appended block.
    No D^-1: open, duplicate and oppositely signed ports are all legitimate.
    """

    def __init__(self, capacity):
        self.capacity = capacity
        self.columns = OrderedDict()
        self.blocks = OrderedDict()
        self.extensions = 0
        self.column_hits = 0

    def update(self, pairs, incidence, delta, drop, solve):
        keys = tuple(zip(pairs, delta.tolist(), strict=True))
        missing = {}
        columns = []
        for i, pair in enumerate(pairs):
            if pair in self.columns:
                self.column_hits += 1
                self.columns.move_to_end(pair)
            else:
                missing.setdefault(pair, i)
            columns.append(self.columns.get(pair))
        if missing:
            selector = list(missing.values())
            responses = solve(incidence[:, selector].toarray(order="F").astype(drop.dtype))
            for pair, col in zip(missing, responses.T, strict=True):
                self.columns[pair] = col.copy()
        w = np.column_stack(
            [self.columns[p] if c is None else c for p, c in zip(pairs, columns, strict=True)]
        )
        while len(self.columns) > self.capacity:
            self.columns.popitem(last=False)
        # Use transpose, not adjoint: complex symmetric reciprocal network.
        z = incidence.T @ w
        k = len(keys)
        p = next((j for j in range(k, 0, -1) if keys[:j] in self.blocks), 0)
        if p == k:
            t = self.blocks[keys]
        else:
            reduced = z[p:, p:]
            if p:
                old = self.blocks[keys[:p]]
                left = old @ z[:p, p:]
                right = z[p:, :p] @ old
                reduced = reduced - z[p:, :p] @ left
                self.extensions += 1
            d = np.diag(delta[p:])
            t = _solve_local(np.eye(k - p) + d @ reduced, d, 1e-10)
            if p:
                t = np.block([[old + left @ t @ right, -left @ t], [-t @ right, t]])
            self.blocks[keys] = t
            while len(self.blocks) > 64:
                self.blocks.popitem(last=False)
        self.blocks.move_to_end(keys)
        return w @ (t @ drop)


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
        self._last_pairs = None
        self._responses: np.ndarray | None = None
        self._ports: np.ndarray | None = None
        self.sequence: _SequentialPorts | None = None

    def enable_sequential(self, cache_bytes: int) -> None:
        """Opt into prefix reuse for a succession of joint, unordered what-if trials."""
        size = self.base.shape[0] * self.base.itemsize
        self.sequence = _SequentialPorts(min(128, cache_bytes // max(size, 1)))

    def evaluate(
        self,
        u: np.ndarray,
        v: np.ndarray,
        delta: np.ndarray,
        offset: np.ndarray | None = None,
        *,
        new_nodes: int = 0,
    ) -> tuple[np.ndarray, float]:
        """Append unloaded nodes n..n+m-1 and eliminate their local KCL block.

        Offsets are fixed voltage drops or per-excitation series EMFs. Negative
        deltas on existing edges are allowed. All edits are relative to base.
        """
        n, k = self.matrix.shape[0], len(u)
        u, v, delta = map(np.asarray, (u, v, delta))
        coupled = delta.ndim == 2
        if (
            u.shape != (k,)
            or v.shape != (k,)
            or delta.shape not in ((k,), (k, k))
            or not np.isfinite(delta).all()
        ):
            raise ValueError("Invalid branch arrays.")
        if coupled and not np.allclose(delta, delta.T, rtol=1e-12, atol=1e-15):
            raise ValueError("Expected a reciprocal branch update.")
        if k and (u.dtype.kind not in "iu" or v.dtype.kind not in "iu"):
            raise ValueError("Expected integer branch endpoints.")
        if not isinstance(new_nodes, (int, np.integer)) or not 0 <= new_nodes <= min(256, k):
            raise RebuildRequiredError("Invalid or oversized new copper block.")
        if k and (min(u.min(), v.min()) < -1 or max(u.max(), v.max()) >= n + new_nodes):
            raise RebuildRequiredError("Invalid branch endpoints.")
        x = self.base
        if not k:
            return self.base, self._check(self.matrix @ x - self.rhs, self.base)
        off = np.asarray(0.0 if offset is None else offset)
        if off.ndim == 1:
            off = off[:, None]
        if (
            off.ndim > 2
            or off.ndim == 2
            and off.shape not in ((k, 1), (k, x.shape[1]))
            or not np.isfinite(off).all()
        ):
            raise ValueError("Invalid branch offset.")

        rows = np.concatenate((u, v))
        cols = np.tile(np.arange(k), 2)
        free = rows >= 0
        signs = np.repeat([1.0, -1.0], k)
        incidence = coo_matrix(
            (signs[free], (rows[free], cols[free])), shape=(n + new_nodes, k)
        ).tocsr()
        b = incidence[:n]
        # For a coupled patch there can be many more changed faces than
        # incident old nodes. Factor B = E T using unique old endpoints,
        # leaving only E.T A^-1 E to extract from the original network.
        ports, transform = b, None
        if k >= 48 and (coupled or new_nodes):
            nodes = np.unique(rows[(rows >= 0) & (rows < n)])
            if 0 < len(nodes) < k:
                transform = b[nodes, :]
                ports = csr_matrix(
                    (np.ones(len(nodes)), (nodes, np.arange(len(nodes)))), (n, len(nodes))
                )
        rank = ports.shape[1]
        # H = C D C.T on the new copper. P = D - D C.T H^-1 C D
        # maps old-end drops to branch currents, including all interior edges.
        if new_nodes:
            c = incidence[n:]
            cd = c @ delta if coupled else c.multiply(delta).toarray()
            h = (c @ cd.T).T
            scale = np.max(np.abs(h), axis=1, keepdims=True)
            if not np.isfinite(scale).all() or np.any(scale == 0):
                raise RebuildRequiredError("Floating or singular new copper block.")
            recovery = _solve_local(h / scale, -cd / scale, 1e-12)

        # Mutual coupling is dense only within a vertical stack, not across
        # the entire patch. Keep the common narrow-stack product sparse.
        weights = csr_matrix(delta) if coupled and k >= 96 else delta

        def admittance(drop):
            return weights @ drop if coupled else weights[:, None] * drop

        def currents(drop):
            if new_nodes:
                drop = drop + c.T @ (recovery @ drop)
            return admittance(drop)

        drop = b.T @ x + off
        dtype = np.result_type(x, delta, off)

        def solve_change(load):
            if np.iscomplexobj(load) and not np.iscomplexobj(self.base):
                return self._solve(load.real) + 1j * self._solve(load.imag)
            return self._solve(load)

        if (
            self.sequence is not None
            and not coupled
            and not new_nodes
            and (k <= min(64, self.sequence.capacity) and drop.dtype == self.base.dtype)
        ):
            pairs = tuple(zip(u.tolist(), v.tolist(), strict=True))
            x = x - self.sequence.update(pairs, b, delta, drop, self._solve)
            residual = self.matrix @ x - self.rhs + b @ currents(b.T @ x + off)
            return x, self._check(residual, x)

        pairs = (new_nodes, rank, u.tobytes(), v.tobytes(), u.dtype, v.dtype)
        if pairs != self._last_pairs:
            selected = getattr(self._solve, "port_matrix", None)
            self._last_pairs = None
            self._ports = selected(ports) if selected is not None and rank <= 192 else None
            self._responses = None
            if self._ports is None and rank <= 64 and n * rank * x.itemsize <= 64 * 1024**2:
                self._responses = self._solve(ports.toarray(order="F").astype(x.dtype, copy=False))
                self._ports = ports.T @ self._responses
            self._last_pairs = pairs
        if self._ports is None:

            def apply(step):
                inc = currents(b.T @ step[:, None])
                return self.matrix @ step + (b @ inc)[:, 0]

            changed = LinearOperator((n, n), matvec=apply, dtype=dtype)
            preconditioner = LinearOperator((n, n), matvec=solve_change, dtype=dtype)
            correction_rhs = -(b @ currents(drop))
            x = x.astype(dtype, copy=True)
            for i in range(x.shape[1]):
                step, info = gmres(
                    changed,
                    correction_rhs[:, i],
                    M=preconditioner,
                    rtol=1e-10,
                    atol=1e-13,
                    restart=24,
                    maxiter=8,
                )
                if info:
                    raise RebuildRequiredError("Iterative branch correction did not converge.")
                x[:, i] += step
        else:
            w = self._responses
            source = currents(drop)
            if transform is None:
                small = np.eye(rank) + currents(self._ports)
            else:
                small = np.eye(rank) + transform @ currents(transform.T @ self._ports)
                source = transform @ source
            amps = _solve_local(small, source, 1e-10)
            correction = (
                solve_change(ports @ amps) if w is None else np.einsum("ik,kj->ij", w, amps)
            )
            x = x - correction

        drop = b.T @ x + off
        voltage = x
        if new_nodes:
            extra = recovery @ drop
            voltage = np.vstack((voltage, extra))
            drop += c.T @ extra
        amps = admittance(drop)
        residual = self.matrix @ x - self.rhs + b @ amps
        if new_nodes:
            residual = np.vstack((residual, c @ amps))
        return voltage, self._check(residual, voltage)

    def _check(self, residual, voltage):
        error = float(
            np.max(
                np.max(np.abs(residual), axis=0) / np.maximum(1.0, np.max(np.abs(self.rhs), axis=0))
            )
        )
        if not np.isfinite(error) or not np.all(np.isfinite(voltage)) or error > 1e-8:
            raise RebuildRequiredError("Updated system failed residual verification.")
        return error
