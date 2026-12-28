"""Component coordinates and residual-controlled block Krylov sweeps for return networks."""

from __future__ import annotations

import numpy as np
from scipy.linalg import solve_triangular
from scipy.sparse import csc_matrix, csr_matrix, hstack
from scipy.sparse.csgraph import connected_components, reverse_cuthill_mckee
from scipy.sparse.linalg import LinearOperator, gmres, splu

from eprjphys.solvers.field_operator import AdmittancePattern, RebuildRequiredError
from eprjphys.solvers.parallel_pool import sweep_threads
from eprjphys.solvers.progressive_hooks import check_solver_cancelled


class ReturnPattern(AdmittancePattern):
    """Separate conductor gradients from their capacitively constrained DC offsets.

    The stamp vector starts with conductive edges, then physical capacitors.
    Remaining signed mutual stamps couple *gradients*, never component offsets.
    """

    def __init__(self, n, u, v, fixed, conductors, caps):
        # A mutual pair couples two edges on distinct layers. Its four
        # signed stamps cancel exactly at each endpoint diagonal. Omitting
        # those additions avoids rounding small physical capacitances away.
        super().__init__(n, u, v, fixed, diagonal_edges=conductors + len(caps))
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
        self._prepare_projection()

    def _prepare_projection(self):
        """Index the projected CSC graph once. Keep capacitor stamps in edge order."""
        # Keep the exact assembled copper entries for the local-local block.
        slots = csc_matrix((np.arange(self.nnz), self.indices, self.indptr), self.shape)
        block = slots[self.local, :][:, self.local]
        n_local = block.shape[0]
        size = n_local + self.modes.shape[1]
        col = np.repeat(np.arange(n_local), np.diff(block.indptr))
        local_keys = col * size + block.indices

        # Each capacitor contributes an outer product of its signed incidence
        # in local and common coordinates. Only columns in the common block
        # and the transpose of the mixed block are missing from 'block'.
        cross = self.incidence @ self.modes
        cross.eliminate_zeros()
        left = hstack((self.incidence[:, self.local], cross), format="csr")
        left.eliminate_zeros()
        width = np.diff(cross.indptr)
        counts = np.diff(left.indptr) * width
        edge = np.repeat(np.arange(len(counts)), counts)
        offset = np.arange(len(edge)) - (np.cumsum(counts) - counts)[edge]
        i = left.indptr[edge] + offset // width[edge]
        j = cross.indptr[edge] + offset % width[edge]
        row = left.indices[i].astype(np.int64)
        col = n_local + cross.indices[j].astype(np.int64)
        mixed = row < n_local
        cap_keys = np.r_[col * size + row, row[mixed] * size + col[mixed]]
        signs = left.data[i] * cross.data[j]
        self._cap_signs = np.r_[signs, signs[mixed]]
        self._cap_edges = self.live[np.r_[edge, edge[mixed]]]

        keys, inverse = np.unique(np.r_[local_keys, cap_keys], return_inverse=True)
        self._block_source = block.data
        self._block_slots = inverse[: block.nnz]
        self._cap_slots = inverse[block.nnz :]
        self._rows = (keys % size).astype(self.indices.dtype)
        self._ptr = np.searchsorted(keys, np.arange(size + 1) * size).astype(self.indptr.dtype)

        # Pre-index the common-mode tail rows in CSR order so KrylovSweep checks
        # |a[-count:, :]| @ |x| in O(nnz_tail) without slicing an O(N + nnz) CSC matrix.
        count = self.modes.shape[1]
        tail_mask = self._rows >= n_local
        tail_slots = np.flatnonzero(tail_mask)
        tail_rows = (self._rows[tail_mask] - n_local).astype(np.int64)
        tail_cols = (keys[tail_mask] // size).astype(self.indices.dtype)
        order = np.argsort(tail_rows * size + tail_cols, kind="mergesort")
        self._tail_csr_slots = tail_slots[order]
        self._tail_csr_indices = tail_cols[order]
        t_cnt = np.bincount(tail_rows[order], minlength=count)
        t_ptr = np.empty(count + 1, dtype=self.indptr.dtype)
        t_ptr[0] = 0
        np.cumsum(t_cnt, out=t_ptr[1:])
        self._tail_csr_indptr = t_ptr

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
        data = np.zeros(len(self._rows), dtype=matrix.dtype)
        data[self._block_slots] = matrix.data[self._block_source]
        np.add.at(data, self._cap_slots, self._cap_signs * weights[self._cap_edges])
        size = len(self._ptr) - 1
        out = csc_matrix((data, self._rows, self._ptr), shape=(size, size), copy=False)
        out.has_canonical_format = True
        return out

    def tail_abs_product(self, projected_matrix: csc_matrix, abs_x: np.ndarray) -> np.ndarray:
        """Compute ``abs(a[-count:, :]) @ abs_x`` in O(nnz_tail) without CSC row slicing."""
        count = self.modes.shape[1]
        tail_abs = csr_matrix(
            (
                np.abs(projected_matrix.data[self._tail_csr_slots]),
                self._tail_csr_indices,
                self._tail_csr_indptr,
            ),
            shape=(count, projected_matrix.shape[0]),
            copy=False,
        )
        return tail_abs @ abs_x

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
        if isinstance(matrix, csc_matrix) and matrix.has_canonical_format:
            col_scale = np.repeat(self.scale, np.diff(matrix.indptr))
            data = matrix.data * (self.scale[matrix.indices] * col_scale)
            if np.all(data):
                a = csc_matrix(
                    (data, matrix.indices, matrix.indptr), shape=matrix.shape, copy=False
                )
                a.has_canonical_format = True
            else:
                a = csc_matrix(
                    (data, matrix.indices.copy(), matrix.indptr.copy()),
                    shape=matrix.shape,
                    copy=False,
                )
                a.has_canonical_format = True
                a.eliminate_zeros()
        else:
            a = matrix.tocsc(copy=True)
            a.data *= self.scale[a.indices] * np.repeat(self.scale, np.diff(a.indptr))
            a.eliminate_zeros()
        # Large reciprocal sheets have thousands of near-equal diagonal
        # candidates. Unrestricted row swaps can make the LU nearly dense.
        # Allow off-diagonal pivots for weak diagonals; retain the original
        # factorization as a fallback. Physical residuals are checked separately.
        if prefer_symmetric or a.shape[0] >= 2000:
            try:
                self.lu = splu(
                    a,
                    permc_spec="MMD_AT_PLUS_A",
                    diag_pivot_thresh=0.1,
                    options={"SymmetricMode": True},
                )
                return
            except RuntimeError:
                pass
        self.lu = splu(a, permc_spec="MMD_AT_PLUS_A")

    def solve(self, rhs):
        scale = self.scale if rhs.ndim == 1 else self.scale[:, None]
        return scale * self.lu.solve(scale * rhs)


class _LocalInverse:
    """Evaluate B.T A^-1 B from the elimination tree of a reciprocal network.

    For P S A S P.T = L D L.T, only ancestors of edited rows contribute to
    Z = L^-1 P S B. Return Z.T D^-1 Z and do one global solve for the final
    field correction. This uses transpose, not conjugate transpose.
    """

    def __init__(self, factor, order=None):
        self.factor = factor
        self.order = order
        self.scale = factor.scale
        lu = factor.lu
        self.perm = lu.perm_r
        self.lower = lu.L
        self.diagonal = lu.U.diagonal()
        self.lower.sort_indices()
        # SuperLU can pivot independently or retain a nonsymmetric pattern.
        # Use the generic inverse if a reciprocal factor cannot be verified.
        self.valid = np.array_equal(self.perm, lu.perm_c) and (
            abs(lu.U - self.lower.T.multiply(self.diagonal[:, None])).max() < 1e-11
        )
        if order is not None:
            # Compose the graph ordering with SuperLU's pivot permutation.
            # Keep B and the recovered field in the original node numbering.
            self.undo = np.empty_like(order)
            self.undo[order] = np.arange(len(order))
            self.perm = self.perm[self.undo]
            self.scale = self.scale[self.undo]
        self.parent = np.full(len(self.perm), -1)
        cols = np.flatnonzero(np.diff(self.lower.indptr) > 1)
        self.parent[cols] = self.lower.indices[self.lower.indptr[cols] + 1]

    def __call__(self, rhs):
        if self.order is not None:
            return self.factor.solve(rhs[self.order])[self.undo]
        return self.factor.solve(rhs)

    def port_matrix(self, incidence):
        if not self.valid or incidence.shape[1] < 4:
            return None
        b = incidence.tocoo()
        reached = set()
        for node in self.perm[b.row]:
            while node >= 0 and node not in reached:
                reached.add(node)
                node = self.parent[node]
        if not reached or len(reached) > 1400:
            return None
        ids = np.array(sorted(reached))
        columns = self.lower[:, ids]
        lower = columns[ids, :]
        if columns.nnz != lower.nnz:
            return None
        z = np.zeros((len(ids), b.shape[1]), dtype=self.diagonal.dtype, order="F")
        z[np.searchsorted(ids, self.perm[b.row]), b.col] = self.scale[b.row] * b.data
        z = solve_triangular(
            lower.toarray(), z, lower=True, unit_diagonal=True, check_finite=False, overwrite_b=True
        )
        return z.T @ (z / self.diagonal[ids, None])


def local_inverse(matrix):
    """Factor a reciprocal, grounded network for repeated local edits."""
    if matrix.shape[0] >= 4096 and np.iscomplexobj(matrix.data):
        # Keep neighboring layers close before minimum degree breaks ties.
        # A smaller reach makes the first multi-port extraction cheaper.
        order = reverse_cuthill_mckee(matrix, symmetric_mode=True)
        matrix = matrix[order, :][:, order].tocsc()
        return _LocalInverse(ScaledLU(matrix, prefer_symmetric=True), order)
    return _LocalInverse(ScaledLU(matrix, prefer_symmetric=True))


def preview_inverse(pattern, matrix, weights):
    """Apply the constrained inverse in original node order for branch updates."""
    if pattern.modes is None and pattern.n >= 4096:
        return local_inverse(matrix)
    factor = ScaledLU(pattern.project(matrix, weights))

    def solve(rhs):
        b = rhs.reshape(pattern.n, -1)
        v, _ = pattern.recover(factor.solve(pattern.restrict(b)))
        return v.reshape(rhs.shape)

    return solve


def seeded_preview_inverse(pattern, matrix, weights, seed, real_seed):
    """Solve new branch RHSs using the same anchor as the baseline.

    Keep one projected matrix per point only when floating modes require it.
    BranchResponse caches the resulting columns across successive slider edits.
    """
    a = pattern.project(matrix, weights)

    def precondition(x):
        if real_seed:
            return seed.solve(x.real) + 1j * seed.solve(x.imag)
        return seed.solve(x)

    pre = LinearOperator(a.shape, matvec=precondition, dtype=complex)

    def verified(x, b, loads):
        # A small preconditioned residual (or info == 0) does not guarantee
        # that the original node currents, including floating modes, balance.
        if not np.isfinite(x).all():
            return None
        residual = np.max(np.abs(a @ x - b))
        if not np.isfinite(residual) or residual > 1e-8:
            return None
        voltage, local = pattern.recover(x)
        kcl = pattern.residual(matrix, weights, loads, voltage, local)
        if not np.isfinite(kcl) or kcl > 1e-8 or not np.isfinite(voltage).all():
            return None
        return voltage

    def solve(rhs):
        loads = rhs.reshape(pattern.n, -1)
        b = pattern.restrict(loads)
        x = np.empty_like(b, dtype=complex)
        for i, col in enumerate(b.T):
            check_solver_cancelled()
            x[:, i], info = gmres(a, col, M=pre, restart=30, maxiter=2, rtol=2e-12, atol=1e-14)
            if info or not np.isfinite(x[:, i]).all():
                break
        else:
            voltage = verified(x, b, loads)
            if voltage is not None:
                return voltage.reshape(rhs.shape)

        # The baseline anchor may poorly condition a different branch load.
        # Refactor just this point for all columns, without artificial shunts.
        check_solver_cancelled()
        try:
            factor = ScaledLU(a)
            x = factor.solve(b)
            voltage = verified(x, b, loads)
            if voltage is None and np.isfinite(x).all():
                x += factor.solve(b - a @ x)
                voltage = verified(x, b, loads)
        except RuntimeError as exc:
            raise RebuildRequiredError("Singular branch system.") from exc
        if voltage is None:
            raise RebuildRequiredError("Branch solve failed residual verification.")
        return voltage.reshape(rhs.shape)

    return solve


class _AffineProjection:
    """Group equal CSC slots and update Q.T @ stamp @ Q as Q grows.

    The full residual is checked at every frequency. If a projection misses
    tolerance repeatedly, verify the stamp grouping before further expansion.
    """

    def __init__(self, limit):
        self.limit = limit
        self.groups = None
        self.attempts = 0

    def coefficients(self, matrix):
        if self.groups is not None:
            return matrix.data[self.representatives]
        if self.attempts >= 3:
            return None
        self.attempts += 1
        scale = np.max(np.abs(matrix.data))
        keys = np.round(matrix.data / scale, 14)
        _, first, groups = np.unique(keys, return_index=True, return_inverse=True)
        factors = matrix.data[first]
        if len(factors) > 40:
            self.attempts = 3
            return None
        self.representatives = first
        self.groups = groups.astype(np.int32)
        self.stamps = []
        self.reduced = np.zeros((len(first), self.limit, self.limit))
        self.done = 0
        cols = np.repeat(np.arange(matrix.shape[0]), np.diff(matrix.indptr))
        for i in range(len(first)):
            ids = np.flatnonzero(self.groups == i)
            r, c = matrix.indices[ids], cols[ids]
            if len(ids) < matrix.shape[0] // 4:
                self.stamps.append((r, c, None))
            else:
                stamp = csr_matrix((np.ones(len(ids)), (r, c)), shape=matrix.shape)
                self.stamps.append((None, None, stamp))
        return factors

    def project(self, q, factors):
        k, old = q.shape[1], self.done
        if old < k:
            added = np.ascontiguousarray(q[:, old:])
            for i, (r, c, stamp) in enumerate(self.stamps):
                part = q[r].T @ added[c] if stamp is None else q.T @ (stamp @ added)
                self.reduced[i, :k, old:k] = part
                self.reduced[i, old:k, :old] = part[:old].T
            self.done = k
        return np.einsum("i,ijk->jk", factors, self.reduced[:, :k, :k])


def _extend_projection(matrix, q, previous):
    """Within one frequency, add only new Galerkin columns and their transpose."""
    old = 0 if previous is None else len(previous)
    applied = np.ascontiguousarray(matrix @ q[:, old:], dtype=np.complex128)
    part = (q.T @ applied.view(np.float64)).view(np.complex128)
    if not old:
        return part
    block = np.empty((q.shape[1], q.shape[1]), complex)
    block[:old, :old] = previous
    block[:, old:] = part
    block[old:, :old] = part[:old].T
    return block


class KrylovSweep:
    """Multipoint Galerkin reduction enriched by preconditioned full residuals.

    Grounded conductors start with a real seed. Capacitive islands instead
    use complex shift-and-invert directions at separated positive frequencies.
    The full residual uses the physical skin, mutual and source terms.
    """

    def __init__(self, pattern: ReturnPattern, *, tolerance: float = 1e-9):
        self.pattern = pattern
        self.tolerance = tolerance
        self.seed = None
        self.rank = 0
        self.max_rank = 0
        self.anchors = []
        self._shifts = []
        self.fallbacks = []
        self.reduced = 0
        self._consecutive_fallbacks = 0
        # Switch off projection once it keeps failing: every miss pays for the
        # Galerkin enrichment and a fresh LU anyway. Exact direct solves remain.
        self.direct_only = False

    def _allocate(self, n):
        grounded = self.pattern.modes is None
        limit = min(64 if grounded else 144, n, (32 * 1024**2) // (8 * n))
        self.basis = np.empty((n, limit), order="F")
        self.common = 0
        self._reserve_common_modes()
        self.affine = _AffineProjection(limit) if grounded else None

    def _start(self, weights, freq):
        p = self.pattern
        seed = np.zeros(p.edge_count)
        seed[: p.conductors] = np.abs(weights[: p.conductors])
        a = p.assemble(seed)
        self.seed = ScaledLU(a)
        self.real_seed = True
        self._allocate(a.shape[0])
        self.anchors.append(freq)
        return a

    def _reserve_common_modes(self):
        # A neutral island can have finite voltage but virtually zero current.
        # Retain its scalar KCL equation even below the absolute current tolerance.
        modes = self.pattern.modes
        if modes is None or not 0 < modes.shape[1] <= self.basis.shape[1] // 2:
            return
        count = modes.shape[1]
        self.common = count
        self.basis[:, :count] = 0
        self.basis[-count:, :count] = np.eye(count)
        self.rank = count
        self.max_rank = max(self.max_rank, count)

    def solve_dc(self, weights, rhs):
        """Use the DC GND block of the AC seed, with unexcited auxiliary conductors."""
        if self.pattern.modes is not None or self.seed is not None:
            raise ValueError("The conductive seed must be grounded and initialized at DC.")
        a = self._start(weights, 0.0)
        loads = np.zeros((self.pattern.n, rhs.shape[1]))
        loads[: len(rhs)] = rhs.real
        dc = self.seed.solve(loads)
        self._extend(dc)
        return dc[: len(rhs)].astype(complex), float(np.max(np.abs(a @ dc - loads)))

    def _extend(self, directions):
        initial = self.rank
        if self.common:
            # Common voltages can exceed the gradient by 10+ orders of
            # magnitude. Remove their known span before testing independence.
            directions = directions.copy()
            directions[-self.common :] = 0
        for part in (directions.real, directions.imag):
            for vec in part.T:
                if self.rank >= self.basis.shape[1]:
                    return self.rank > initial
                norm = np.linalg.norm(vec)
                if norm == 0:
                    continue
                q = vec / norm
                basis = self.basis[:, : self.rank]
                for _ in range(2):
                    q -= basis @ (basis.T @ q)
                length = np.linalg.norm(q)
                if length > 1e-9:
                    self.basis[:, self.rank] = q / length
                    self.rank += 1
                    self.max_rank = max(self.max_rank, self.rank)
        return self.rank > initial

    def solve(self, matrix, rhs, weights, freq):
        with sweep_threads.limit():
            return self._solve_limited(matrix, rhs, weights, freq)

    def _solve_limited(self, matrix, rhs, weights, freq):
        p = self.pattern
        a, b = p.project(matrix, weights), p.restrict(rhs)
        if p.gauges and np.max(np.abs(p.unbalanced.T @ rhs)) > self.tolerance:
            # The projected RHS can vanish for an incompatible excitation.
            # Preserve its original balance error without trying to enrich it.
            x = ScaledLU(a).solve(b)
            self.fallbacks.append(freq)
            voltage, local = p.recover(x)
            return voltage, local, p.residual(matrix, weights, rhs, voltage, local)
        if self.direct_only:
            check_solver_cancelled()
            exact = ScaledLU(a).solve(b)
            self.fallbacks.append(freq)
            voltage, local = p.recover(exact)
            return voltage, local, p.residual(matrix, weights, rhs, voltage, local)
        if p.modes is not None:
            # The caller visits low, middle and high AC samples first. A real
            # conductive seed is singular for these independent copper islands.
            if len(self._shifts) < 3 and freq not in self.anchors:
                if self.seed is None:
                    self._allocate(a.shape[0])
                self.seed, self.real_seed = ScaledLU(a), False
                self._shifts.append((freq, self.seed))
                self.anchors.append(freq)
                x = self.seed.solve(b)
                self._extend(x)
                voltage, local = p.recover(x)
                return voltage, local, p.residual(matrix, weights, rhs, voltage, local)
            self.seed = min(self._shifts, key=lambda pair: abs(np.log(pair[0] / freq)))[1]
        elif self.seed is None:
            self._start(weights, freq)
        residual = b
        # Unit injection columns are very sparse except for the Norton terms.
        # Project their support only, without casting the full basis to complex.
        rows = np.flatnonzero(np.any(b != 0, axis=1))
        if not len(rows):
            zero = np.zeros_like(rhs)
            return zero, zero, p.residual(matrix, weights, rhs, zero, zero)
        factors = self.affine.coefficients(a) if self.affine else None
        reduced = None
        for iteration in range(6 if p.modes is not None else 9):
            check_solver_cancelled()
            if self.rank:
                q = self.basis[:, : self.rank]
                try:
                    reduced = (
                        self.affine.project(q, factors)
                        if factors is not None
                        else _extend_projection(a, q, reduced)
                    )
                    projected_rhs = q[rows].T @ b[rows]
                    if p.modes is not None:
                        # Equilibrate the small solve too, as the common-mode
                        # entries vanish with omega while the sheet terms do not.
                        d = np.abs(reduced.diagonal())
                        scale = 1.0 / np.sqrt(np.where(d > 0, d, 1.0))
                        coeff = scale[:, None] * np.linalg.solve(
                            scale[:, None] * reduced * scale, scale[:, None] * projected_rhs
                        )
                    else:
                        coeff = np.linalg.solve(reduced, projected_rhs)
                except np.linalg.LinAlgError:
                    break
                # Lift both quadratures in one real matrix product.
                pair = np.ascontiguousarray(coeff, dtype=np.complex128).view(np.float64)
                x = (q @ pair).view(np.complex128)
                residual = b - a @ x
                if np.max(np.abs(residual)) <= self.tolerance:
                    if p.modes is not None and p.modes.shape[1]:
                        count = p.modes.shape[1]
                        # For many islands ensure an unresolved O(omega*C)
                        # mode cannot pass solely because its current is small.
                        size = p.tail_abs_product(a, np.abs(x)) + np.abs(b[-count:])
                        if np.any(np.abs(residual[-count:]) > 1e-8 * size):
                            break
                    voltage, local = p.recover(x)
                    err = (
                        p.residual(matrix, weights, rhs, voltage, local)
                        if p.modes is not None
                        else float(np.max(np.abs(residual)))
                    )
                    if err <= self.tolerance:
                        self.reduced += 1
                        self._consecutive_fallbacks = 0
                        return voltage, local, err
                    break
                if iteration == 2 and factors is not None:
                    mismatch = np.max(np.abs(factors[self.affine.groups] - a.data))
                    if mismatch > 2e-14 * np.max(np.abs(factors)):
                        reduced = None
                        self.affine.groups = None
                        factors = self.affine.coefficients(a)
                        continue
            if self.rank >= self.basis.shape[1]:
                break
            if self.real_seed:
                dirs = self.seed.solve(np.hstack((residual.real, residual.imag)))
            else:
                dirs = self.seed.solve(residual)
            if not self._extend(dirs):
                break
        # A difficult pole may need a new expansion point. Never accept a
        # reduced answer on the basis of a small projected residual alone.
        check_solver_cancelled()
        factor = ScaledLU(a)
        exact = factor.solve(b)
        self.fallbacks.append(freq)
        self._consecutive_fallbacks += 1
        if self._consecutive_fallbacks >= 4 or (
            len(self.fallbacks) >= 4 and len(self.fallbacks) > 2 * self.reduced
        ):
            self.direct_only = True
        if len(self.anchors) < 4:
            self.anchors.append(freq)
        self.seed, self.real_seed = factor, False
        if self.direct_only:
            # Later samples never project again. Free the accumulated complex
            # LU factors before the direct batch starts. The what-if preview
            # still needs the current seed as its inverse preconditioner.
            self._shifts.clear()
            self.basis = self.affine = None
            self.rank = 0
            voltage, local = p.recover(exact)
            return voltage, local, p.residual(matrix, weights, rhs, voltage, local)
        if p.modes is not None:
            if len(self._shifts) < 6:
                self._shifts.append((freq, factor))
            else:
                # Replace the non-endpoint shift closest in log-frequency so mid-band
                # preconditioning stays accurate without growing memory unboundedly.
                mid_idx = min(
                    range(3, len(self._shifts)),
                    key=lambda idx: abs(np.log(self._shifts[idx][0] / freq)),
                )
                self._shifts[mid_idx] = (freq, factor)
        if self.rank + 2 * b.shape[1] > self.basis.shape[1]:
            # Restart at a verified solution, not a full basis that can never grow.
            self.rank = 0
            self._reserve_common_modes()
            if self.affine:
                self.affine.done = 0
        self._extend(exact)
        voltage, local = p.recover(exact)
        return voltage, local, p.residual(matrix, weights, rhs, voltage, local)


def peak_samples(frequencies, loops, remaining):
    """Probe flanks of local maxima and inductive-to-capacitive phase flips."""
    order = np.argsort(frequencies)
    f = np.asarray(frequencies)[order]
    mask = f > 0
    f, z = f[mask], loops[order][mask]
    candidates = {}
    for column in z.T:
        mag = np.abs(column)
        for i in range(len(f) - 1):
            left = f[i]
            right = f[i + 1]
            if right / left < 1.0001:
                continue
            # Peaks may lie wholly between two coarse samples. Im(1/Z)
            # changes sign at parallel resonance, even if neither endpoint is high.
            if column[i].imag > 0 > column[i + 1].imag:
                yl, yr = (1 / column[i : i + 2]).imag
                fraction = np.clip(-yl / (yr - yl), 0.1, 0.9)
                sample = left + fraction * (right - left)
                score = 2.0 + np.log(right / left)
            elif (i and mag[i] > max(mag[i - 1], mag[i + 1])) or (
                i + 2 < len(f) and mag[i + 1] > max(mag[i], mag[i + 2])
            ):
                sample = np.sqrt(left * right)
                score = np.log(right / left)
            else:
                continue
            candidates[float(sample)] = max(candidates.get(sample, 0), float(score))
    return sorted(candidates, key=candidates.get, reverse=True)[: min(2, remaining)]
