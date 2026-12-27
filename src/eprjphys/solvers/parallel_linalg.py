"""Per-model sparse linear algebra for DC, thermal and port reductions.

The caller owns each cache. Only the independent Krylov columns use threads;
they share a read-only V-cycle, never a mutable factorization or an iterate.
The process-wide PyPardiso entry point is serialized (it owns one MKL handle).
"""

from __future__ import annotations

import multiprocessing as mp
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from contextvars import copy_context
from time import perf_counter
from typing import Any

import numpy as np
from scipy.sparse import coo_matrix, csr_matrix, issparse
from scipy.sparse.linalg import LinearOperator, cg, splu

from eprjphys.core.observability import get_active_timing_collector
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.telemetry import bucket_count, get_telemetry_tracker
from eprjphys.solvers.field_operator import RebuildRequiredError, _solve_local
from eprjphys.solvers.parallel_pool import sweep_threads
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.worker_runner import SolverWorkerError

_PARDISO_LOCK = threading.Lock()
_ACTIVE_SPD_LOCK = threading.Lock()
_ACTIVE_SPD_SOLVES = 0
_NESTED_THREAD_PREFIXES = ("ThreadPoolExecutor-", "spd_", "board-audit", "rail-")
_METHODS = {"auto", "spsolve", "splu", "pardiso", "pyamg", "pcg"}
_MIB = 1024**2


class _ModelStateLock:
    """Reentrant per-model lock; a spawned worker gets its own fresh lock."""

    def __init__(self):
        self._lock = threading.RLock()

    def __enter__(self):
        return self._lock.__enter__()

    def __exit__(self, *exc):
        return self._lock.__exit__(*exc)

    def __reduce__(self):
        return type(self), ()


def _is_nested_pool_context() -> bool:
    """Detect when called inside an outer thread/process pool to prevent oversubscription."""
    if threading.current_thread().name.startswith(_NESTED_THREAD_PREFIXES):
        return True
    return mp.current_process().name != "MainProcess"


@contextmanager
def _stage(event: str, n: int, columns: int, recorded: set[str] | None) -> Iterator[None]:
    """Time every request span; report standalone stages just once per owner."""
    collector = get_active_timing_collector()
    span = collector.start_span(event) if collector else None
    report = recorded is not None and event not in recorded
    start = perf_counter() if report and span is None else 0.0
    failed = True
    try:
        yield
        failed = False
    finally:
        elapsed = span.end(failed=failed) if span else None
        if report:
            recorded.add(event)
            get_telemetry_tracker().track(
                event,
                surface="solver",
                duration_ms=elapsed if elapsed is not None else (perf_counter() - start) * 1e3,
                properties={
                    "nodes_bucket": bucket_count(n),
                    "columns_bucket": bucket_count(columns),
                },
                status="error" if failed else "ok",
                error_code="LINEAR_SOLVE_FAILED" if failed else None,
            )


def _has_positive_offdiag(mat_csr: csr_matrix) -> bool:
    """Count positive stamps outside the diagonal without an O(nnz) COO row array."""
    return np.count_nonzero(mat_csr.data > 0) > np.count_nonzero(mat_csr.diagonal() > 0)


def amg_hierarchy(mat_csr: csr_matrix) -> Any:
    """Mimetic cut cells may be SPD but not M-matrices."""
    import pyamg

    # Only pay for a private numeric snapshot when the optional import succeeds.
    # PyAMG may sort/eliminate zeros, and the caller may mutate A on the next step.
    matrix = mat_csr.copy()
    if _has_positive_offdiag(matrix):
        return pyamg.smoothed_aggregation_solver(matrix)
    return pyamg.ruge_stuben_solver(matrix)


def _extract_3d_stencil_arrays(mat: csr_matrix):
    """Detect a 2D/3D rectangular 5/7-point grid M-matrix (+ optional <=2048 tail DOFs)."""
    n = mat.shape[0]
    if n < 512:
        return None
    diag = mat.diagonal()
    if not np.all(diag > 0.0):
        return None
    counts = np.diff(mat.indptr)
    rows = np.repeat(np.arange(n, dtype=np.int32), counts)
    cols = mat.indices.astype(np.int32, copy=False)
    upper = cols > rows
    if not np.any(upper):
        return None
    ur = rows[upper]
    uc = cols[upper]
    ud = mat.data[upper]
    if np.any(ud > 0.0):
        return None
    diffs = uc - ur
    sample = diffs[:: max(1, (len(diffs) // 16384) | 1)]
    vals, cnts = np.unique(sample, return_counts=True)
    freq = np.sort(vals[cnts >= max(1, len(sample) // 20)])
    if len(freq) < 2 or freq[0] != 1:
        return None
    if len(freq) >= 3:
        nx = int(freq[1])
        stride_z = int(freq[2])
        if nx < 2 or stride_z <= nx or stride_z % nx != 0:
            return None
        ny = stride_z // nx
        nl = n // stride_z
        if nl < 2 or ny < 2:
            return None
    else:
        nx = int(freq[1])
        if nx < 2:
            return None
        ny = n // nx
        if ny < 2:
            return None
        nl = 1
        stride_z = ny * nx

    ng = nl * stride_z
    nt = n - ng
    if nt > 2048:
        return None

    in_grid = uc < ng
    gr = ur[in_grid]
    gd = diffs[in_grid]
    mx = gd == 1
    my = gd == nx
    mz = (gd == stride_z) if nl >= 2 else np.zeros(len(gd), dtype=bool)
    if not bool(np.all(mx | my | mz)):
        return None
    # Verify zero wraparound across X or Y boundaries so Red/Black XY is strictly bipartite.
    if np.any(mx) and bool(np.any((gr[mx] % nx) == (nx - 1))):
        return None
    if nl >= 2 and np.any(my) and bool(np.any(((gr[my] // nx) % ny) == (ny - 1))):
        return None

    gud = ud[in_grid]
    d_main = diag[:ng].reshape(nl, ny, nx).copy()
    d_tail = diag[ng:].copy() if nt else np.empty(0, dtype=np.float64)

    gx = np.zeros((nl, ny, nx - 1), dtype=np.float64)
    if np.any(mx):
        rx = gr[mx]
        lx = rx // stride_z
        rem = rx - lx * stride_z
        yx = rem // nx
        gx[lx, yx, rem - yx * nx] = -gud[mx]

    gy = np.zeros((nl, ny - 1, nx), dtype=np.float64)
    if np.any(my):
        ry = gr[my]
        ly = ry // stride_z
        rem = ry - ly * stride_z
        yy = rem // nx
        gy[ly, yy, rem - yy * nx] = -gud[my]

    gz = np.zeros((max(0, nl - 1), ny, nx), dtype=np.float64)
    if nl >= 2 and np.any(mz):
        rz = gr[mz]
        lz = rz // stride_z
        rem = rz - lz * stride_z
        yz = rem // nx
        gz[lz, yz, rem - yz * nx] = -gud[mz]

    tail_edges = (ur[~in_grid], uc[~in_grid], ud[~in_grid]) if nt else None
    is_diag = rows == cols
    diag_slots = np.flatnonzero(is_diag)
    offdiag_slots = np.flatnonzero(~is_diag)
    return (
        nl,
        ny,
        nx,
        nt,
        d_main,
        gx,
        gy,
        gz,
        d_tail,
        tail_edges,
        diag_slots,
        offdiag_slots,
    )


def _coarsen_xy_2x2(d_main: np.ndarray, gx: np.ndarray, gy: np.ndarray, gz: np.ndarray):
    nl, ny, nx = d_main.shape
    ey = (ny // 2) * 2
    ex = (nx // 2) * 2

    def sum2d(arr: np.ndarray) -> np.ndarray:
        sy = arr[:, 0:ey:2, :] + arr[:, 1:ey:2, :]
        if ny & 1:
            sy = np.concatenate([sy, arr[:, -1:, :]], axis=1)
        sx = sy[:, :, 0:ex:2] + sy[:, :, 1:ex:2]
        if nx & 1:
            sx = np.concatenate([sx, sy[:, :, -1:]], axis=2)
        return sx

    d_c = sum2d(d_main)
    if ex > 0:
        gx_int = gx[:, :, 0:ex:2]
        gx_int_y = gx_int[:, 0:ey:2, :] + gx_int[:, 1:ey:2, :]
        if ny & 1:
            gx_int_y = np.concatenate([gx_int_y, gx_int[:, -1:, :]], axis=1)
        d_c[:, :, : ex // 2] -= 2.0 * gx_int_y
    if ey > 0:
        gy_int = gy[:, 0:ey:2, :]
        gy_int_x = gy_int[:, :, 0:ex:2] + gy_int[:, :, 1:ex:2]
        if nx & 1:
            gy_int_x = np.concatenate([gy_int_x, gy_int[:, :, -1:]], axis=2)
        d_c[:, : ey // 2, :] -= 2.0 * gy_int_x

    gx_cross = gx[:, :, 1::2]
    gx_c = gx_cross[:, 0:ey:2, :] + gx_cross[:, 1:ey:2, :]
    if ny & 1:
        gx_c = np.concatenate([gx_c, gx_cross[:, -1:, :]], axis=1)

    gy_cross = gy[:, 1::2, :]
    gy_c = gy_cross[:, :, 0:ex:2] + gy_cross[:, :, 1:ex:2]
    if nx & 1:
        gy_c = np.concatenate([gy_c, gy_cross[:, :, -1:]], axis=2)

    gz_c = sum2d(gz) if nl >= 2 else gz
    return d_c, gx_c, gy_c, gz_c


def _coarsen_z_2x(d_main: np.ndarray, gx: np.ndarray, gy: np.ndarray, gz: np.ndarray):
    nl = d_main.shape[0]
    ez = (nl // 2) * 2
    d_c = d_main[0:ez:2] + d_main[1:ez:2] - 2.0 * gz[0:ez:2]
    gx_c = gx[0:ez:2] + gx[1:ez:2]
    gy_c = gy[0:ez:2] + gy[1:ez:2]
    if nl & 1:
        d_c = np.concatenate([d_c, d_main[-1:]], axis=0)
        gx_c = np.concatenate([gx_c, gx[-1:]], axis=0)
        gy_c = np.concatenate([gy_c, gy[-1:]], axis=0)
    return d_c, gx_c, gy_c, gz[1::2]


def _stencil_to_csr(
    d_main: np.ndarray, gx: np.ndarray, gy: np.ndarray, gz: np.ndarray
) -> csr_matrix:
    nl, ny, nx = d_main.shape
    n = nl * ny * nx
    idx = np.arange(n, dtype=np.int32).reshape(nl, ny, nx)
    r_list = [idx.ravel()]
    c_list = [idx.ravel()]
    v_list = [d_main.ravel()]
    if nx > 1:
        ux, vx, wx = idx[:, :, :-1].ravel(), idx[:, :, 1:].ravel(), -gx.ravel()
        r_list.extend([ux, vx])
        c_list.extend([vx, ux])
        v_list.extend([wx, wx])
    if ny > 1:
        uy, vy, wy = idx[:, :-1, :].ravel(), idx[:, 1:, :].ravel(), -gy.ravel()
        r_list.extend([uy, vy])
        c_list.extend([vy, uy])
        v_list.extend([wy, wy])
    if nl > 1:
        uz, vz, wz = idx[:-1, :, :].ravel(), idx[1:, :, :].ravel(), -gz.ravel()
        r_list.extend([uz, vz])
        c_list.extend([vz, uz])
        v_list.extend([wz, wz])
    all_r = np.concatenate(r_list)
    all_c = np.concatenate(c_list)
    all_v = np.concatenate(v_list)
    order = np.argsort(all_r, kind="mergesort")
    rs = all_r[order]
    rcnt = np.bincount(rs, minlength=n)
    ptr = np.empty(n + 1, dtype=np.int32)
    ptr[0] = 0
    np.cumsum(rcnt, out=ptr[1:])
    return csr_matrix((all_v[order], all_c[order], ptr), shape=(n, n))


class _ZLineStencilLevel:
    """Contiguous Z-column tridiagonal Thomas damped-Jacobi smoother for coarse 3D levels."""

    def __init__(
        self,
        d_main: np.ndarray,
        gx: np.ndarray,
        gy: np.ndarray,
        gz: np.ndarray,
        omega: float = 0.85,
    ):
        self.nl, self.ny, self.nx = d_main.shape
        self.sz = self.ny * self.nx
        self.mat = _stencil_to_csr(d_main, gx, gy, gz)
        dm = d_main.reshape(self.nl, self.sz)
        if self.nl >= 2:
            oz = -gz.reshape(self.nl - 1, self.sz)
            dp = np.empty((self.nl, self.sz), dtype=np.float64)
            ls = np.empty((self.nl - 1, self.sz), dtype=np.float64)
            dp[0] = np.maximum(dm[0], 1e-30)
            for k in range(self.nl - 1):
                m = oz[k] / dp[k]
                ls[k] = m
                dp[k + 1] = np.maximum(dm[k + 1] - m * oz[k], 1e-30)
            self.ls: np.ndarray | None = ls
            self.widp = omega / dp
        else:
            self.ls = None
            self.widp = omega / np.maximum(dm, 1e-30)

    def apply_z_inv(self, v: np.ndarray) -> np.ndarray:
        out = v.copy()
        ls = self.ls
        if v.ndim == 1:
            y = out.reshape(self.nl, self.sz)
            if ls is not None:
                for k in range(self.nl - 1):
                    y[k + 1] -= ls[k] * y[k]
                y *= self.widp
                for k in range(self.nl - 2, -1, -1):
                    y[k] -= ls[k] * y[k + 1]
            else:
                y *= self.widp
        else:
            m = v.shape[1]
            y = out.reshape(self.nl, self.sz, m)
            if ls is not None:
                for k in range(self.nl - 1):
                    y[k + 1] -= ls[k, :, None] * y[k]
                y *= self.widp[:, :, None]
                for k in range(self.nl - 2, -1, -1):
                    y[k] -= ls[k, :, None] * y[k + 1]
            else:
                y *= self.widp[:, :, None]
        return out


class _Coarse3DMg:
    """Multigrid hierarchy starting at 2x2 coarsened grid (read-only and thread-safe)."""

    def __init__(
        self,
        d_main: np.ndarray,
        gx: np.ndarray,
        gy: np.ndarray,
        gz: np.ndarray,
        min_coarse: int = 3500,
    ):
        self.levels: list[tuple[_ZLineStencilLevel, int, int, int, int]] = []
        cd, cgx, cgy, cgz = d_main, gx, gy, gz
        while cd.size > min_coarse and (cd.shape[1] > 3 or cd.shape[2] > 3):
            lvl = _ZLineStencilLevel(cd, cgx, cgy, cgz, omega=0.85)
            cd, cgx, cgy, cgz = _coarsen_xy_2x2(cd, cgx, cgy, cgz)
            sz_step = 1
            if cd.shape[0] >= 4:
                cd, cgx, cgy, cgz = _coarsen_z_2x(cd, cgx, cgy, cgz)
                sz_step = 2
            self.levels.append((lvl, sz_step, cd.shape[0], cd.shape[1], cd.shape[2]))
        self.coarse_mat = _stencil_to_csr(cd, cgx, cgy, cgz)
        self.coarse_lu = splu(self.coarse_mat.tocsc())
        self._lu_lock = threading.Lock()

    def solve(self, idx: int, b: np.ndarray) -> np.ndarray:
        if idx == len(self.levels):
            with self._lu_lock:
                if b.ndim == 2:
                    return np.ascontiguousarray(self.coarse_lu.solve(np.asfortranarray(b)))
                return self.coarse_lu.solve(b)
        lvl, sz_step, nl_c, ny_c, nx_c = self.levels[idx]
        x = lvl.apply_z_inv(b)
        r = b - lvl.mat @ x
        ey = (lvl.ny // 2) * 2
        ex = (lvl.nx // 2) * 2
        ey_c = lvl.ny // 2
        ex_c = lvl.nx // 2

        if b.ndim == 1:
            r3 = r.reshape(lvl.nl, lvl.ny, lvl.nx)
            if sz_step == 2:
                ez = (lvl.nl // 2) * 2
                rz = r3[0:ez:2] + r3[1:ez:2]
                if lvl.nl & 1:
                    rz = np.concatenate([rz, r3[-1:]], axis=0)
            else:
                rz = r3
            ry = rz[:, 0:ey:2, :] + rz[:, 1:ey:2, :]
            if lvl.ny & 1:
                ry = np.concatenate([ry, rz[:, -1:, :]], axis=1)
            rx = ry[:, :, 0:ex:2] + ry[:, :, 1:ex:2]
            if lvl.nx & 1:
                rx = np.concatenate([rx, ry[:, :, -1:]], axis=2)
            r_c = rx.ravel()

            e_c = self.solve(idx + 1, r_c)
            if idx >= 1 and idx + 1 < len(self.levels):
                a_c = self.levels[idx + 1][0].mat
                e_c = e_c + self.solve(idx + 1, r_c - a_c @ e_c)

            e3 = e_c.reshape(nl_c, ny_c, nx_c)
            if sz_step == 2:
                ez_f = np.empty((lvl.nl, ny_c, nx_c), dtype=np.float64)
                ez_c = lvl.nl // 2
                ez_f[0 : 2 * ez_c : 2] = e3[:ez_c]
                ez_f[1 : 2 * ez_c : 2] = e3[:ez_c]
                if lvl.nl & 1:
                    ez_f[-1] = e3[-1]
            else:
                ez_f = e3

            x3 = x.reshape(lvl.nl, lvl.ny, lvl.nx)
            core = ez_f[:, :ey_c, :ex_c]
            x3[:, 0:ey:2, 0:ex:2] += core
            x3[:, 0:ey:2, 1:ex:2] += core
            x3[:, 1:ey:2, 0:ex:2] += core
            x3[:, 1:ey:2, 1:ex:2] += core
            if lvl.ny & 1:
                x3[:, -1, 0:ex:2] += ez_f[:, -1, :ex_c]
                x3[:, -1, 1:ex:2] += ez_f[:, -1, :ex_c]
            if lvl.nx & 1:
                x3[:, 0:ey:2, -1] += ez_f[:, :ey_c, -1]
                x3[:, 1:ey:2, -1] += ez_f[:, :ey_c, -1]
            if (lvl.ny & 1) and (lvl.nx & 1):
                x3[:, -1, -1] += ez_f[:, -1, -1]
        else:
            m = b.shape[1]
            r4 = r.reshape(lvl.nl, lvl.ny, lvl.nx, m)
            if sz_step == 2:
                ez = (lvl.nl // 2) * 2
                rz = r4[0:ez:2] + r4[1:ez:2]
                if lvl.nl & 1:
                    rz = np.concatenate([rz, r4[-1:]], axis=0)
            else:
                rz = r4
            ry = rz[:, 0:ey:2, :, :] + rz[:, 1:ey:2, :, :]
            if lvl.ny & 1:
                ry = np.concatenate([ry, rz[:, -1:, :, :]], axis=1)
            rx = ry[:, :, 0:ex:2, :] + ry[:, :, 1:ex:2, :]
            if lvl.nx & 1:
                rx = np.concatenate([rx, ry[:, :, -1:, :]], axis=2)
            r_c = rx.reshape(-1, m)

            e_c = self.solve(idx + 1, r_c)
            if idx >= 1 and idx + 1 < len(self.levels):
                a_c = self.levels[idx + 1][0].mat
                e_c = e_c + self.solve(idx + 1, r_c - a_c @ e_c)

            e4 = e_c.reshape(nl_c, ny_c, nx_c, m)
            if sz_step == 2:
                ez_f = np.empty((lvl.nl, ny_c, nx_c, m), dtype=np.float64)
                ez_c = lvl.nl // 2
                ez_f[0 : 2 * ez_c : 2] = e4[:ez_c]
                ez_f[1 : 2 * ez_c : 2] = e4[:ez_c]
                if lvl.nl & 1:
                    ez_f[-1] = e4[-1]
            else:
                ez_f = e4

            x4 = x.reshape(lvl.nl, lvl.ny, lvl.nx, m)
            core = ez_f[:, :ey_c, :ex_c, :]
            x4[:, 0:ey:2, 0:ex:2, :] += core
            x4[:, 0:ey:2, 1:ex:2, :] += core
            x4[:, 1:ey:2, 0:ex:2, :] += core
            x4[:, 1:ey:2, 1:ex:2, :] += core
            if lvl.ny & 1:
                x4[:, -1, 0:ex:2, :] += ez_f[:, -1, :ex_c, :]
                x4[:, -1, 1:ex:2, :] += ez_f[:, -1, :ex_c, :]
            if lvl.nx & 1:
                x4[:, 0:ey:2, -1, :] += ez_f[:, :ey_c, -1, :]
                x4[:, 1:ey:2, -1, :] += ez_f[:, :ey_c, -1, :]
            if (lvl.ny & 1) and (lvl.nx & 1):
                x4[:, -1, -1, :] += ez_f[:, -1, -1, :]

        r = b - lvl.mat @ x
        x += lvl.apply_z_inv(r)
        return x


class _BuiltinSchurStencilHierarchy:
    """Zero-dependency Red-Black Z-Line Schur Complement + 3D Multigrid SPD solver/preconditioner.

    Eliminating Red Z-columns by exact tridiagonal Thomas solve halves the Krylov vector
    dimension and removes 100-1000x vertical PCB stackup anisotropy before PCG begins, while
    still providing an exact full-space SPD LinearOperator across temperature/radiation sweeps.
    """

    def __init__(self, matrix: csr_matrix, st: tuple, alpha: float = 1.3):
        if len(st) == 12:
            (
                nl,
                ny,
                nx,
                nt,
                d_main,
                gx,
                gy,
                gz,
                d_tail,
                tail_edges,
                diag_slots,
                offdiag_slots,
            ) = st
            self._diag_slots = diag_slots
            self._offdiag_slots = offdiag_slots
        else:
            nl, ny, nx, nt, d_main, gx, gy, gz, d_tail, tail_edges = st
            row_counts = np.diff(matrix.indptr)
            row_ids = np.repeat(np.arange(matrix.shape[0], dtype=np.int32), row_counts)
            is_diag = row_ids == matrix.indices
            self._diag_slots = np.flatnonzero(is_diag)
            self._offdiag_slots = np.flatnonzero(~is_diag)
        self._base_data = matrix.data.copy()
        # Slot offsets are meaningful only for the exact same CSR graph.
        self._base_indptr = matrix.indptr.copy()
        self._base_indices = matrix.indices.copy()
        self.nl, self.ny, self.nx, self.nt = nl, ny, nx, nt
        self._base_offdiag = matrix.data[self._offdiag_slots].copy()
        self.alpha = alpha
        self.sz = sz = ny * nx
        self.ng = ng = nl * sz
        self.n = ng + nt

        yy, xx = np.indices((ny, nx), dtype=np.int32)
        is_black_2d = ((yy + xx) & 1) == 1
        self.red_xy = np.flatnonzero(~is_black_2d)
        self.blk_xy = np.flatnonzero(is_black_2d)
        self.nr = nr = len(self.red_xy)
        self.nb = nb = len(self.blk_xy)
        self.n_r_tot = nl * nr
        self.n_b_grid = nl * nb
        self.n_b_tot = self.n_b_grid + nt

        col_local = np.empty(sz, dtype=np.int32)
        col_local[self.red_xy] = np.arange(nr, dtype=np.int32)
        col_local[self.blk_xy] = np.arange(nb, dtype=np.int32)

        dm_2d = d_main.reshape(nl, sz)
        self.dr_diag = np.ascontiguousarray(dm_2d[:, self.red_xy])
        self.db_diag = np.ascontiguousarray(dm_2d[:, self.blk_xy])
        self.d_tail = d_tail
        self.inv_d_tail = (1.0 / np.maximum(d_tail, 1e-30)) if nt else np.empty(0, dtype=np.float64)

        if nl >= 2:
            oz_2d = -gz.reshape(nl - 1, sz)
            self.oz_r: np.ndarray | None = np.ascontiguousarray(oz_2d[:, self.red_xy])
            self.oz_b: np.ndarray | None = np.ascontiguousarray(oz_2d[:, self.blk_xy])
            self.ls_r, self.idp_r = self._factor_z(self.dr_diag, self.oz_r)
            self.ls_b, self.idp_b = self._factor_z(self.db_diag, self.oz_b)
        else:
            self.oz_r = self.oz_b = self.ls_r = self.ls_b = None
            self.idp_r = 1.0 / np.maximum(self.dr_diag, 1e-30)
            self.idp_b = 1.0 / np.maximum(self.db_diag, 1e-30)

        cell_2d = np.arange(sz, dtype=np.int32).reshape(ny, nx)
        l_idx = np.arange(nl, dtype=np.int32)[:, None]
        c_r_parts: list[np.ndarray] = []
        c_b_parts: list[np.ndarray] = []
        c_v_parts: list[np.ndarray] = []

        if nx > 1:
            ux, vx = cell_2d[:, :-1].ravel(), cell_2d[:, 1:].ravel()
            ux_blk = is_black_2d[:, :-1].ravel()
            rx_col = col_local[np.where(ux_blk, vx, ux)]
            bx_col = col_local[np.where(ux_blk, ux, vx)]
            r_x = (l_idx * nr + rx_col[None, :]).ravel()
            b_x = (l_idx * nb + bx_col[None, :]).ravel()
            v_x = -gx.ravel()
            kx = v_x != 0.0
            c_r_parts.append(r_x[kx])
            c_b_parts.append(b_x[kx])
            c_v_parts.append(v_x[kx])

        if ny > 1:
            uy, vy = cell_2d[:-1, :].ravel(), cell_2d[1:, :].ravel()
            uy_blk = is_black_2d[:-1].ravel()
            ry_col = col_local[np.where(uy_blk, vy, uy)]
            by_col = col_local[np.where(uy_blk, uy, vy)]
            r_y = (l_idx * nr + ry_col[None, :]).ravel()
            b_y = (l_idx * nb + by_col[None, :]).ravel()
            v_y = -gy.ravel()
            ky = v_y != 0.0
            c_r_parts.append(r_y[ky])
            c_b_parts.append(b_y[ky])
            c_v_parts.append(v_y[ky])

        self.b_extra_csr: csr_matrix | None = None
        if nt and tail_edges is not None:
            tr, tc, tv = tail_edges
            if len(tr):
                in_g_r = tr < ng
                # 1. Grid-to-tail edges
                if np.any(in_g_r):
                    gr_t = tr[in_g_r]
                    gc_t = tc[in_g_r] - ng + self.n_b_grid
                    gv_t = tv[in_g_r]
                    gl = gr_t // sz
                    g2d = gr_t - gl * sz
                    g_is_blk = is_black_2d.ravel()[g2d]
                    # Red grid -> tail goes into C (Red x Black')
                    if np.any(~g_is_blk):
                        r_loc = gl[~g_is_blk] * nr + col_local[g2d[~g_is_blk]]
                        c_r_parts.append(r_loc)
                        c_b_parts.append(gc_t[~g_is_blk])
                        c_v_parts.append(gv_t[~g_is_blk])
                    # Black grid <-> tail goes into b_extra_csr
                    b_ex_r: list[np.ndarray] = []
                    b_ex_c: list[np.ndarray] = []
                    b_ex_v: list[np.ndarray] = []
                    if np.any(g_is_blk):
                        b_loc = gl[g_is_blk] * nb + col_local[g2d[g_is_blk]]
                        bt_c = gc_t[g_is_blk]
                        bt_v = gv_t[g_is_blk]
                        b_ex_r.extend([b_loc, bt_c])
                        b_ex_c.extend([bt_c, b_loc])
                        b_ex_v.extend([bt_v, bt_v])
                else:
                    b_ex_r, b_ex_c, b_ex_v = [], [], []
                # 2. Tail-to-tail edges
                if np.any(~in_g_r):
                    tt_r = tr[~in_g_r] - ng + self.n_b_grid
                    tt_c = tc[~in_g_r] - ng + self.n_b_grid
                    tt_v = tv[~in_g_r]
                    b_ex_r.extend([tt_r, tt_c])
                    b_ex_c.extend([tt_c, tt_r])
                    b_ex_v.extend([tt_v, tt_v])
                if b_ex_r:
                    self.b_extra_csr = coo_matrix(
                        (
                            np.concatenate(b_ex_v),
                            (np.concatenate(b_ex_r), np.concatenate(b_ex_c)),
                        ),
                        shape=(self.n_b_tot, self.n_b_tot),
                    ).tocsr()

        if c_r_parts:
            all_cr = np.concatenate(c_r_parts)
            all_cb = np.concatenate(c_b_parts)
            all_cv = np.concatenate(c_v_parts)
            order = np.argsort(all_cr, kind="mergesort")
            cr_s = all_cr[order]
            cb_s = all_cb[order]
            cv_s = all_cv[order]
            rcnt = np.bincount(cr_s, minlength=self.n_r_tot)
            c_ptr = np.empty(self.n_r_tot + 1, dtype=np.int32)
            c_ptr[0] = 0
            np.cumsum(rcnt, out=c_ptr[1:])
            self.c_mat = csr_matrix((cv_s, cb_s, c_ptr), shape=(self.n_r_tot, self.n_b_tot))
            self.c_mat.sum_duplicates()
        else:
            self.c_mat = csr_matrix((self.n_r_tot, self.n_b_tot), dtype=np.float64)
        self.ct_mat = self.c_mat.T.tocsr()

        ny_c = (ny + 1) // 2
        nx_c = (nx + 1) // 2
        d_c1, gx_c1, gy_c1, gz_c1 = _coarsen_xy_2x2(d_main, gx, gy, gz)
        if nl >= 4:
            d_c1, gx_c1, gy_c1, gz_c1 = _coarsen_z_2x(d_c1, gx_c1, gy_c1, gz_c1)
            nl_c1 = (nl + 1) // 2
            lz_c1 = (np.arange(nl, dtype=np.int32) // 2)[:, None]
        else:
            nl_c1 = nl
            lz_c1 = l_idx
        by_2d = self.blk_xy // nx
        bx_2d = self.blk_xy - by_2d * nx
        blk_c2d = (by_2d // 2) * nx_c + (bx_2d // 2)
        self.blk_agg = (lz_c1 * (ny_c * nx_c) + blk_c2d[None, :]).ravel()
        self.n_c1 = nl_c1 * ny_c * nx_c

        self.pb_mat = csr_matrix(
            (
                np.ones(self.n_b_grid, dtype=np.float64),
                self.blk_agg,
                np.arange(self.n_b_grid + 1, dtype=np.int32),
            ),
            shape=(self.n_b_grid, self.n_c1),
        )
        self.pbt_mat = self.pb_mat.T.tocsr()
        self.coarse_mg = _Coarse3DMg(d_c1, gx_c1, gy_c1, gz_c1)

    @staticmethod
    def _factor_z(dm: np.ndarray, oz: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        nl, m = dm.shape
        dp = np.empty((nl, m), dtype=np.float64)
        ls = np.empty((nl - 1, m), dtype=np.float64)
        dp[0] = np.maximum(dm[0], 1e-30)
        for k in range(nl - 1):
            mult = oz[k] / dp[k]
            ls[k] = mult
            dp[k + 1] = np.maximum(dm[k + 1] - mult * oz[k], 1e-30)
        return ls, 1.0 / dp

    @staticmethod
    def _solve_z_inplace(y2d: np.ndarray, ls: np.ndarray | None, idp: np.ndarray) -> None:
        if y2d.ndim == 2:
            if ls is not None:
                nl = y2d.shape[0]
                for k in range(nl - 1):
                    y2d[k + 1] -= ls[k] * y2d[k]
                y2d *= idp
                for k in range(nl - 2, -1, -1):
                    y2d[k] -= ls[k] * y2d[k + 1]
            else:
                y2d *= idp
        else:
            if ls is not None:
                nl = y2d.shape[0]
                for k in range(nl - 1):
                    y2d[k + 1] -= ls[k, :, None] * y2d[k]
                y2d *= idp[:, :, None]
                for k in range(nl - 2, -1, -1):
                    y2d[k] -= ls[k, :, None] * y2d[k + 1]
            else:
                y2d *= idp[:, :, None]

    def _same_graph(self, matrix: csr_matrix) -> bool:
        return (
            matrix.shape == (self.n, self.n)
            and np.array_equal(matrix.indptr, self._base_indptr)
            and np.array_equal(matrix.indices, self._base_indices)
        )

    def matches_base(self, matrix: csr_matrix) -> bool:
        return self._same_graph(matrix) and np.array_equal(matrix.data, self._base_data)

    def try_update_diagonal(self, matrix: csr_matrix) -> bool:
        """Fast O(N) exact Schur update when only diagonal boundary/radiation terms changed."""
        if not self._same_graph(matrix):
            return False
        if np.array_equal(matrix.data, self._base_data):
            return True
        if len(self._diag_slots) != self.n or not np.array_equal(
            matrix.data[self._offdiag_slots], self._base_offdiag
        ):
            return False
        new_diag = matrix.data[self._diag_slots]
        if not np.isfinite(new_diag).all() or np.any(new_diag <= 0.0):
            return False
        dm_2d = new_diag[: self.ng].reshape(self.nl, self.sz)
        self.dr_diag = np.ascontiguousarray(dm_2d[:, self.red_xy])
        self.db_diag = np.ascontiguousarray(dm_2d[:, self.blk_xy])
        if self.nl >= 2 and self.oz_r is not None and self.oz_b is not None:
            self.ls_r, self.idp_r = self._factor_z(self.dr_diag, self.oz_r)
            self.ls_b, self.idp_b = self._factor_z(self.db_diag, self.oz_b)
        else:
            self.idp_r = 1.0 / np.maximum(self.dr_diag, 1e-30)
            self.idp_b = 1.0 / np.maximum(self.db_diag, 1e-30)
        if self.nt:
            self.d_tail = new_diag[self.ng :].copy()
            self.inv_d_tail = 1.0 / np.maximum(self.d_tail, 1e-30)
        self._base_data = matrix.data.copy()
        return True

    def schur_matvec(self, x_b: np.ndarray) -> np.ndarray:
        cx = self.c_mat @ x_b
        self._solve_z_inplace(cx.reshape(self.nl, self.nr), self.ls_r, self.idp_r)
        out = np.empty(self.n_b_tot, dtype=np.float64)
        xb_g = x_b[: self.n_b_grid].reshape(self.nl, self.nb)
        out_g = out[: self.n_b_grid].reshape(self.nl, self.nb)
        np.multiply(self.db_diag, xb_g, out=out_g)
        if self.oz_b is not None:
            out_g[:-1] += self.oz_b * xb_g[1:]
            out_g[1:] += self.oz_b * xb_g[:-1]
        if self.nt:
            np.multiply(self.d_tail, x_b[self.n_b_grid :], out=out[self.n_b_grid :])
            if self.b_extra_csr is not None:
                out += self.b_extra_csr @ x_b
        out -= self.ct_mat @ cx
        return out

    def precond_b(self, r_b: np.ndarray) -> np.ndarray:
        x_b = r_b.copy()
        if r_b.ndim == 1:
            self._solve_z_inplace(
                x_b[: self.n_b_grid].reshape(self.nl, self.nb), self.ls_b, self.idp_b
            )
            if self.nt:
                x_b[self.n_b_grid :] *= self.inv_d_tail
            r_c1 = self.pbt_mat @ r_b[: self.n_b_grid]
            e_c1 = self.coarse_mg.solve(0, r_c1)
            if self.alpha != 1.0:
                e_c1 *= self.alpha
            x_b[: self.n_b_grid] += e_c1[self.blk_agg]
            return x_b
        m = r_b.shape[1]
        self._solve_z_inplace(
            x_b[: self.n_b_grid].reshape(self.nl, self.nb, m), self.ls_b, self.idp_b
        )
        if self.nt:
            x_b[self.n_b_grid :] *= self.inv_d_tail[:, None]
        r_c1 = self.pbt_mat @ r_b[: self.n_b_grid]
        e_c1 = self.coarse_mg.solve(0, r_c1)
        if self.alpha != 1.0:
            e_c1 *= self.alpha
        x_b[: self.n_b_grid] += e_c1[self.blk_agg]
        return x_b

    def _solve_one_exact(
        self, matrix: csr_matrix, rhs: np.ndarray, x0: np.ndarray | None, limit: int, rtol: float
    ) -> tuple[np.ndarray, int, float]:
        if not np.any(rhs):
            return np.zeros_like(rhs), 0, 0.0
        if x0 is not None:
            err0 = _relative_error(matrix, x0, rhs)
            if err0 <= rtol:
                return x0.copy(), 0, err0

        b_g = rhs[: self.ng].reshape(self.nl, self.sz)
        b_r = np.ascontiguousarray(b_g[:, self.red_xy]).ravel()
        if self.nt:
            b_b = np.empty(self.n_b_tot, dtype=np.float64)
            b_b[: self.n_b_grid] = np.ascontiguousarray(b_g[:, self.blk_xy]).ravel()
            b_b[self.n_b_grid :] = rhs[self.ng :]
        else:
            b_b = np.ascontiguousarray(b_g[:, self.blk_xy]).ravel()

        dr_inv_br = b_r.copy()
        self._solve_z_inplace(dr_inv_br.reshape(self.nl, self.nr), self.ls_r, self.idp_r)
        rhs_b = b_b - (self.ct_mat @ dr_inv_br)

        x0_b = None
        if x0 is not None:
            x0_g = x0[: self.ng].reshape(self.nl, self.sz)
            if self.nt:
                x0_b = np.empty(self.n_b_tot, dtype=np.float64)
                x0_b[: self.n_b_grid] = np.ascontiguousarray(x0_g[:, self.blk_xy]).ravel()
                x0_b[self.n_b_grid :] = x0[self.ng :]
            else:
                x0_b = np.ascontiguousarray(x0_g[:, self.blk_xy]).ravel()

        # Pre-allocate per-solve scratch buffers so the Krylov loop does zero large allocations.
        out_buf = np.empty(self.n_b_tot, dtype=np.float64)
        out_g = out_buf[: self.n_b_grid].reshape(self.nl, self.nb)
        tmp_z = (
            np.empty((self.nl - 1, self.nb), dtype=np.float64)
            if self.oz_b is not None
            else None
        )
        def local_schur(x_b: np.ndarray) -> np.ndarray:
            cx = self.c_mat @ x_b
            self._solve_z_inplace(cx.reshape(self.nl, self.nr), self.ls_r, self.idp_r)
            xb_g = x_b[: self.n_b_grid].reshape(self.nl, self.nb)
            np.multiply(self.db_diag, xb_g, out=out_g)
            if self.oz_b is not None and tmp_z is not None:
                np.multiply(self.oz_b, xb_g[1:], out=tmp_z)
                out_g[:-1] += tmp_z
                np.multiply(self.oz_b, xb_g[:-1], out=tmp_z)
                out_g[1:] += tmp_z
            if self.nt:
                np.multiply(self.d_tail, x_b[self.n_b_grid :], out=out_buf[self.n_b_grid :])
                if self.b_extra_csr is not None:
                    out_buf[:] += self.b_extra_csr @ x_b
            return out_buf - (self.ct_mat @ cx)

        def local_precond(r_b: np.ndarray) -> np.ndarray:
            out_z = r_b.copy()
            self._solve_z_inplace(
                out_z[: self.n_b_grid].reshape(self.nl, self.nb), self.ls_b, self.idp_b
            )
            if self.nt:
                out_z[self.n_b_grid :] *= self.inv_d_tail
            r_c1 = self.pbt_mat @ r_b[: self.n_b_grid]
            e_c1 = self.coarse_mg.solve(0, r_c1)
            if self.alpha != 1.0:
                e_c1 *= self.alpha
            out_z[: self.n_b_grid] += e_c1[self.blk_agg]
            return out_z

        s_op = LinearOperator((self.n_b_tot, self.n_b_tot), matvec=local_schur, dtype=np.float64)
        m_op = LinearOperator((self.n_b_tot, self.n_b_tot), matvec=local_precond, dtype=np.float64)

        count = 0

        def step(_):
            nonlocal count
            count += 1
            if not (count & 7):
                check_solver_cancelled()

        check_solver_cancelled()
        if not np.any(rhs_b):
            xb_sol = np.zeros(self.n_b_tot, dtype=np.float64)
            info = 0
        else:
            xb_sol, info = cg(
                s_op,
                rhs_b,
                M=m_op,
                x0=x0_b,
                rtol=0.8 * rtol,
                atol=0.0,
                maxiter=limit,
                callback=step,
            )

        xr_sol = b_r - (self.c_mat @ xb_sol)
        self._solve_z_inplace(xr_sol.reshape(self.nl, self.nr), self.ls_r, self.idp_r)

        sol = np.empty(self.n, dtype=np.float64)
        sol_g = sol[: self.ng].reshape(self.nl, self.sz)
        sol_g[:, self.red_xy] = xr_sol.reshape(self.nl, self.nr)
        sol_g[:, self.blk_xy] = xb_sol[: self.n_b_grid].reshape(self.nl, self.nb)
        if self.nt:
            sol[self.ng :] = xb_sol[self.n_b_grid :]

        error = _relative_error(matrix, sol, rhs)
        if info != 0 or not np.isfinite(error) or error > max(1e-10, 10 * rtol):
            raise ArithmeticError("PCG failed true residual or iteration budget.")
        return sol, count, error

    def solve_exact_columns(
        self,
        matrix: csr_matrix,
        rhs: np.ndarray,
        x0: np.ndarray | None,
        limit: int,
        rtol: float,
        workers: int,
    ) -> tuple[np.ndarray, int, float]:
        if rhs.ndim == 1:
            return self._solve_one_exact(matrix, rhs, x0, limit, rtol)

        result = np.empty_like(rhs, order="F")

        def solve_chunk(indices):
            iters, residual = 0, 0.0
            for i in indices:
                check_solver_cancelled()
                guess = x0[:, i] if x0 is not None else None
                sol, count, err = self._solve_one_exact(matrix, rhs[:, i], guess, limit, rtol)
                result[:, i] = sol
                iters, residual = max(iters, count), max(residual, err)
            return iters, residual

        width = rhs.shape[1]
        if workers <= 1 or width <= 1:
            return result, *solve_chunk(range(width))
        eff_workers = min(workers, width)
        with (
            sweep_threads.limit(),
            ThreadPoolExecutor(max_workers=eff_workers, thread_name_prefix="spd") as pool,
        ):
            chunks = np.array_split(np.arange(width), eff_workers)
            futures = [pool.submit(copy_context().run, solve_chunk, c) for c in chunks]
            stats = [f.result() for f in futures]
        return result, max(i for i, _ in stats), max(r for _, r in stats)

    def full_matvec(self, r: np.ndarray) -> np.ndarray:
        """Full-space SPD operator M = U^T diag(D_R^{-1}, M_B) U for drifted-matrix sweeps."""
        rv = np.asarray(r, dtype=np.float64)
        rg = rv[: self.ng].reshape(self.nl, self.sz)
        dr = np.ascontiguousarray(rg[:, self.red_xy])
        self._solve_z_inplace(dr, self.ls_r, self.idp_r)
        if self.nt:
            rb_in = np.empty(self.n_b_tot, dtype=np.float64)
            rb_in[: self.n_b_grid] = np.ascontiguousarray(rg[:, self.blk_xy]).ravel()
            rb_in[self.n_b_grid :] = rv[self.ng :]
        else:
            rb_in = np.ascontiguousarray(rg[:, self.blk_xy]).ravel()
        rb_tilde = rb_in - (self.ct_mat @ dr.ravel())
        zb = self.precond_b(rb_tilde)
        cz = (self.c_mat @ zb).reshape(self.nl, self.nr)
        self._solve_z_inplace(cz, self.ls_r, self.idp_r)
        dr -= cz
        out = np.empty(self.n, dtype=np.float64)
        out_g = out[: self.ng].reshape(self.nl, self.sz)
        out_g[:, self.red_xy] = dr
        out_g[:, self.blk_xy] = zb[: self.n_b_grid].reshape(self.nl, self.nb)
        if self.nt:
            out[self.ng :] = zb[self.n_b_grid :]
        return out

    def aspreconditioner(self, cycle: str = "V") -> LinearOperator:
        return LinearOperator((self.n, self.n), matvec=self.full_matvec, dtype=np.float64)


def _fast_pairwise_csr(mat: csr_matrix, theta: float, seed: int):
    n = mat.shape[0]
    ptr = mat.indptr
    counts = np.diff(ptr)
    rows = np.repeat(np.arange(n, dtype=np.int32), counts)
    cols = mat.indices.astype(np.int32, copy=False)
    vals = mat.data
    off = rows != cols

    strength = np.where(off, np.maximum(-vals, 0.0), 0.0)
    if strength.max(initial=0.0) <= 0.0:
        strength = np.where(off, np.abs(vals), 0.0)

    all_nonempty = bool(np.all(counts > 0))
    if all_nonempty:
        row_max = np.maximum.reduceat(strength, ptr[:-1])
    else:
        row_max = np.zeros(n, dtype=np.float64)
        np.maximum.at(row_max, rows, strength)

    ids = np.arange(n, dtype=np.int32)
    h_node = (
        ((ids.astype(np.uint64) + np.uint64(seed)) * np.uint64(2654435761)) & np.uint64(0xFFFF)
    ).astype(np.float64)
    u_min = np.minimum(rows, cols)
    v_max = np.maximum(rows, cols)
    sym_jitter = 1.0 + 1e-5 * (((h_node[u_min] * 31.0 + h_node[v_max]) % 1024.0) * (1.0 / 1024.0))

    strong = (strength > 0.0) & (strength >= theta * row_max[rows])
    score = np.where(strong, strength * sym_jitter, -1.0)
    if all_nonempty:
        best_score = np.maximum.reduceat(score, ptr[:-1])
    else:
        best_score = np.full(n, -1.0, dtype=np.float64)
        np.maximum.at(best_score, rows, score)

    best = ids.copy()
    bp = np.flatnonzero((score > 0.0) & (score >= best_score[rows] * (1.0 - 1e-14)))
    if len(bp):
        br = rows[bp]
        first = np.ones(len(br), dtype=bool)
        first[1:] = br[1:] != br[:-1]
        best[br[first]] = cols[bp[first]]

    root = np.full(n, -1, dtype=np.int32)
    iso = best == ids
    root[iso] = ids[iso]
    mutual = ~iso & (best[best] == ids)
    root[mutual] = np.minimum(ids[mutual], best[mutual])

    un = root < 0
    if np.any(un):
        u_ids = ids[un]
        tr = root[best[u_ids]]
        ok = tr >= 0
        root[u_ids[ok]] = tr[ok]

    rem = root < 0
    if np.any(rem):
        r_ids = ids[rem]
        pick = h_node[r_ids] >= h_node[best[r_ids]]
        root[r_ids[pick]] = r_ids[pick]
        still = root < 0
        if np.any(still):
            s2 = ids[still]
            tr2 = root[best[s2]]
            root[s2] = np.where(tr2 >= 0, tr2, s2)

    is_rep = np.zeros(n, dtype=bool)
    is_rep[root] = True
    n_c = int(np.count_nonzero(is_rep))
    remap = np.empty(n, dtype=np.int32)
    remap[is_rep] = np.arange(n_c, dtype=np.int32)
    return vals, all_nonempty, remap[root], n_c


class _BuiltinPairwiseHierarchy:
    """General zero-dependency algebraic pairwise-aggregation multigrid preconditioner."""

    def __init__(self, mat: csr_matrix, min_coarse: int = 1200):
        self.n = mat.shape[0]
        self.levels: list[tuple[csr_matrix, np.ndarray, csr_matrix, csr_matrix]] = []
        cur = mat.copy()
        for lvl in range(6):
            n = cur.shape[0]
            if n <= min_coarse:
                break
            vals, all_nonempty, agg1, nc1 = _fast_pairwise_csr(cur, theta=0.04, seed=lvl * 17 + 1)
            if nc1 >= 0.85 * n or nc1 == 0:
                break
            indptr1 = np.arange(n + 1, dtype=np.int32)
            p1 = csr_matrix((np.ones(n, dtype=np.float64), agg1, indptr1), shape=(n, nc1))
            mid = (p1.T @ (cur @ p1)).tocsr()
            mid.sum_duplicates()
            if nc1 > min_coarse:
                _, _, agg2, nc2 = _fast_pairwise_csr(mid, theta=0.04, seed=lvl * 17 + 9)
                if 0 < nc2 < 0.85 * nc1:
                    agg = agg2[agg1]
                    n_c = nc2
                    p2 = csr_matrix(
                        (np.ones(nc1, dtype=np.float64), agg2, np.arange(nc1 + 1, dtype=np.int32)),
                        shape=(nc1, nc2),
                    )
                    nxt = (p2.T @ (mid @ p2)).tocsr()
                    nxt.sum_duplicates()
                    p_full = csr_matrix(
                        (np.ones(n, dtype=np.float64), agg, indptr1), shape=(n, n_c)
                    )
                else:
                    n_c, nxt, p_full = nc1, mid, p1
            else:
                n_c, nxt, p_full = nc1, mid, p1

            diag = np.abs(cur.diagonal())
            if _has_positive_offdiag(cur):
                abs_row = (
                    np.add.reduceat(np.abs(vals), cur.indptr[:-1])
                    if all_nonempty
                    else np.asarray(np.abs(cur).sum(axis=1)).ravel()
                )
                w_d_inv = 0.67 / np.maximum(0.55 * abs_row, np.maximum(diag, 1e-30))
            else:
                w_d_inv = 0.67 / np.maximum(diag, 1e-30)

            self.levels.append((cur, w_d_inv, p_full, p_full.T.tocsr()))
            cur = nxt

        self.coarse_mat = cur
        diag_c = np.abs(cur.diagonal())
        self.coarse_lu = None
        self._lu_lock = threading.Lock()
        if cur.shape[0] > 0 and cur.shape[0] <= max(min_coarse, 2400):
            try:
                self.coarse_lu = splu(cur.tocsc())
            except Exception:
                self.coarse_lu = None
        self.coarse_inv_diag = 1.0 / np.maximum(diag_c, 1e-30)

    def _solve(self, lvl: int, b: np.ndarray) -> np.ndarray:
        if lvl == len(self.levels):
            if self.coarse_lu is not None:
                with self._lu_lock:
                    return self.coarse_lu.solve(b)
            return self.coarse_inv_diag * b
        a, w_d_inv, p_mat, pt_mat = self.levels[lvl]
        x = w_d_inv * b
        r = b - a @ x
        r_c = pt_mat @ r
        e_c = self._solve(lvl + 1, r_c)
        if lvl >= 1 and lvl + 1 < len(self.levels):
            a_c = self.levels[lvl + 1][0]
            e_c = e_c + self._solve(lvl + 1, r_c - a_c @ e_c)
        x += p_mat @ e_c
        r = b - a @ x
        x += w_d_inv * r
        return x

    def aspreconditioner(self, cycle: str = "V") -> LinearOperator:
        return LinearOperator(
            (self.n, self.n),
            matvec=lambda b: self._solve(0, np.asarray(b, dtype=np.float64)),
            dtype=np.float64,
        )


def builtin_spd_hierarchy(mat_csr: csr_matrix) -> Any:
    """Zero-dependency NumPy/SciPy SPD hierarchy when PyAMG / PyPardiso are absent."""
    st = _extract_3d_stencil_arrays(mat_csr)
    if st is not None:
        return _BuiltinSchurStencilHierarchy(mat_csr, st)
    return _BuiltinPairwiseHierarchy(mat_csr)


def rhs_block_size(n: int) -> int:
    """Limit each dense work array to 8 MiB, or up to 64 MiB with host headroom."""
    budget = current_performance_budget()
    mib = 8
    if budget is not None:
        mib = min(64, max(8, min(budget.available_ram_mb, budget.memory_limit_mb) // 32))
    return max(1, min(32, mib * _MIB // (8 * max(n, 1))))


def _workers(n: int, columns: int) -> int:
    budget = current_performance_budget()
    if budget is None or columns <= 1 or _is_nested_pool_context():
        return 1
    with _ACTIVE_SPD_LOCK:
        active = max(1, _ACTIVE_SPD_SOLVES)
    cpu_allowance = max(1, budget.cpu_threads // active)
    # Reserve 3/4 of the host allowance for the graph, hierarchy, mesh and results.
    # Each active Krylov column needs residuals, search directions and V-cycle work.
    room = min(budget.available_ram_mb, budget.memory_limit_mb) * _MIB // 4
    return max(1, min(columns, cpu_allowance, room // (16 * 8 * max(n, 1))))


def _relative_error(matrix, solution, rhs) -> float:
    """Check the true residual, not the recursively updated Krylov residual."""
    if rhs.ndim == 2:
        width = rhs_block_size(len(rhs))
        if rhs.shape[1] > width:
            return max(
                _relative_error(matrix, solution[:, j : j + width], rhs[:, j : j + width])
                for j in range(0, rhs.shape[1], width)
            )
    residual = matrix @ solution - rhs
    scale = np.maximum(np.linalg.norm(rhs, axis=0), 1e-30)
    error = float(np.max(np.linalg.norm(residual, axis=0) / scale, initial=0.0))
    # A Python max() over blocks can otherwise silently ignore a later NaN.
    return error if np.isfinite(error) else float("inf")


def _solve_blocks(solve: Callable, rhs: np.ndarray, block_size: int) -> np.ndarray:
    """Bound staging copies; a complex factor can have real excitation columns."""
    if rhs.ndim == 1 or rhs.shape[1] <= block_size:
        return solve(np.asfortranarray(rhs))
    first = solve(np.asfortranarray(rhs[:, :block_size]))
    result = np.empty(rhs.shape, dtype=first.dtype, order="F")
    result[:, :block_size] = first
    del first
    for start in range(block_size, rhs.shape[1], block_size):
        check_solver_cancelled()
        block = slice(start, start + block_size)
        result[:, block] = solve(np.asfortranarray(rhs[:, block]))
    return result


def _pcg(matrix, rhs, preconditioner, x0, limit, rtol):
    count = 0

    def step(_):
        nonlocal count
        count += 1
        if (count & 7) == 0:
            check_solver_cancelled()

    check_solver_cancelled()
    sol, info = cg(
        matrix, rhs, M=preconditioner, x0=x0, rtol=rtol, atol=0.0, maxiter=limit, callback=step
    )
    error = _relative_error(matrix, sol, rhs)
    if info != 0 or not np.isfinite(error) or error > max(1e-10, 10 * rtol):
        raise ArithmeticError("PCG failed true residual or iteration budget.")
    return sol, count, error


def _pcg_columns(matrix, rhs, preconditioner, x0, limit, rtol, workers):
    if rhs.ndim == 1:
        return _pcg(matrix, rhs, preconditioner, x0, limit, rtol)

    # Workers only write their own contiguous range of columns, in original order.
    result = np.empty_like(rhs, order="F")

    def solve_chunk(indices):
        iters, residual = 0, 0.0
        for i in indices:
            check_solver_cancelled()
            guess = x0[:, i] if x0 is not None else None
            sol, count, err = _pcg(matrix, rhs[:, i], preconditioner, guess, limit, rtol)
            result[:, i] = sol
            iters, residual = max(iters, count), max(residual, err)
        return iters, residual

    width = rhs.shape[1]
    if workers == 1:
        return result, *solve_chunk(range(width))
    with (
        sweep_threads.limit(),
        ThreadPoolExecutor(max_workers=workers, thread_name_prefix="spd") as pool,
    ):
        chunks = np.array_split(np.arange(width), workers)
        futures = [pool.submit(copy_context().run, solve_chunk, c) for c in chunks]
        stats = [f.result() for f in futures]
    return result, max(i for i, _ in stats), max(r for _, r in stats)


class ParallelSpdSolver:
    """One SPD cache per mesh, valid across parameter sweeps and repeated RHS.

    A graph change invalidates every numeric cache. For the same graph use the
    original AMG V-cycle as *M* with the new *A* in PCG. Bound reuse by the
    first solve's convergence cost; on deterioration rebuild once, then fall
    back to a direct solve. Optional native packages are imported on demand.
    """

    def __init__(
        self,
        solver: str = "auto",
        *,
        amg_threshold: int = 4_000,
        rtol: float = 1e-12,
        maxiter: int = 500,
        amg_factory: Callable | None = None,
        lu_factory: Callable | None = None,
        track_stage: bool = True,
    ) -> None:
        if rtol <= 0 or not np.isfinite(rtol) or maxiter < 1:
            raise ValueError("Invalid PCG tolerance or iteration limit.")
        self.solver = solver
        self.amg_threshold = amg_threshold
        self.rtol = rtol
        self.maxiter = maxiter
        self._amg_factory = amg_factory or amg_hierarchy
        self._lu_factory = lu_factory or splu
        self._state_lock = _ModelStateLock()
        self._graph: tuple[np.ndarray, np.ndarray] | None = None
        self._last_sol: np.ndarray | None = None
        self._factored_operator = None
        self._lu = self._preconditioner = None
        self._builtin_hierarchy: Any = None
        self._builtin_preconditioner: LinearOperator | None = None
        self._reuse_limit = maxiter
        self._builtin_reuse_limit = maxiter
        # Existing outer solvers already report a single aggregate stage event.
        self._recorded: set[str] | None = set() if track_stage else None
        self.amg_builds = self.amg_reuses = self.amg_rebuilds = self.lu_builds = 0
        self.pcg_builds = self.pcg_reuses = self.pcg_rebuilds = 0
        self._warmed = False
        self.last_iterations = 0
        self.last_workers = 1
        self.last_method = "trivial"
        self.last_residual = 0.0

    def _bind(self, matrix) -> None:
        ptr, idx = matrix.indptr, matrix.indices
        if self._graph is not None:
            prev_ptr, prev_idx = self._graph
            if (prev_ptr is ptr or np.array_equal(prev_ptr, ptr)) and (
                prev_idx is idx or np.array_equal(prev_idx, idx)
            ):
                return
        # Snapshot externally mutable graphs, not the full matrix or a bytes hash.
        self._graph = (
            ptr.copy() if ptr.flags.writeable else ptr,
            idx.copy() if idx.flags.writeable else idx,
        )
        self._last_sol = self._lu = self._factored_operator = self._preconditioner = None
        self._builtin_hierarchy = self._builtin_preconditioner = None

    def _try_amg(self, matrix, rhs, guess, workers):
        if self._preconditioner is not None:
            if workers > 1 and not self._warmed:
                self._preconditioner.matvec(rhs[:, 0])
                self._warmed = True
            try:
                result = _pcg_columns(
                    matrix, rhs, self._preconditioner, guess, self._reuse_limit, self.rtol, workers
                )
            except ArithmeticError:
                self.amg_rebuilds += 1
                self._preconditioner = None
            else:
                self.amg_reuses += 1
                self._warmed |= result[1] > 0
                return result

        hierarchy = self._amg_factory(matrix)
        self._lu = self._factored_operator = None
        self.amg_builds += 1
        preconditioner = hierarchy.aspreconditioner(cycle="V")
        # Warm the lazily cached coarse inverse once, before concurrent V-cycles.
        if workers > 1:
            preconditioner.matvec(rhs[:, 0])
        result = _pcg_columns(matrix, rhs, preconditioner, guess, self.maxiter, self.rtol, workers)
        self._warmed = workers > 1 or result[1] > 0
        self._preconditioner = preconditioner
        self._reuse_limit = min(self.maxiter, max(16, 2 * result[1] + 4))
        return result

    def _try_builtin_pcg(self, matrix, rhs, guess, workers):
        if self._builtin_hierarchy is not None:
            hier = self._builtin_hierarchy
            try:
                if isinstance(hier, _BuiltinSchurStencilHierarchy) and hier.try_update_diagonal(
                    matrix
                ):
                    result = hier.solve_exact_columns(
                        matrix, rhs, guess, self._builtin_reuse_limit, self.rtol, workers
                    )
                else:
                    if self._builtin_preconditioner is None:
                        self._builtin_preconditioner = hier.aspreconditioner(cycle="V")
                    result = _pcg_columns(
                        matrix,
                        rhs,
                        self._builtin_preconditioner,
                        guess,
                        self._builtin_reuse_limit,
                        self.rtol,
                        workers,
                    )
            except ArithmeticError:
                self.pcg_rebuilds += 1
                self._builtin_hierarchy = self._builtin_preconditioner = None
            else:
                self.pcg_reuses += 1
                return result

        hier = builtin_spd_hierarchy(matrix)
        self._lu = self._factored_operator = self._preconditioner = None
        self.pcg_builds += 1
        if isinstance(hier, _BuiltinSchurStencilHierarchy):
            result = hier.solve_exact_columns(matrix, rhs, guess, self.maxiter, self.rtol, workers)
            precond = None
        else:
            precond = hier.aspreconditioner(cycle="V")
            if workers > 1:
                precond.matvec(rhs[:, 0])
            result = _pcg_columns(matrix, rhs, precond, guess, self.maxiter, self.rtol, workers)
        self._builtin_hierarchy = hier
        self._builtin_preconditioner = precond
        self._builtin_reuse_limit = min(self.maxiter, max(16, 2 * result[1] + 8))
        return result

    def _direct(self, matrix, rhs, guess, immutable, block_size):
        self._preconditioner = None
        self._builtin_hierarchy = self._builtin_preconditioner = None
        if immutable and self._factored_operator is matrix:
            sol = _solve_blocks(self._lu.solve, rhs, block_size)
            error = _relative_error(matrix, sol, rhs)
            if np.isfinite(error) and error < 1e-9:
                return sol, 0, error
        elif self._lu is not None:
            # Preserve the thermal/electro-thermal sweep fast path on drifted matrices.
            precond = LinearOperator(matrix.shape, matvec=self._lu.solve, dtype=np.float64)
            try:
                if rhs.ndim == 1:
                    return _pcg(matrix, rhs, precond, guess, min(25, self.maxiter), self.rtol)
                return _pcg_columns(
                    matrix, rhs, precond, guess, min(25, self.maxiter), self.rtol, 1
                )
            except ArithmeticError:
                pass

        # A is symmetric: its CSR transpose is an O(1) CSC view. Nonsymmetric
        # local saddle systems only enter via an explicit, precomputed factor.
        self._lu = self._factored_operator = None
        check_solver_cancelled()
        self._lu = self._lu_factory(matrix.T)
        self.lu_builds += 1
        self._factored_operator = matrix if immutable else None
        sol = _solve_blocks(self._lu.solve, rhs, block_size)
        error = _relative_error(matrix, sol, rhs)
        if not np.isfinite(error) or error > 1e-8:
            raise ValueError("Direct solution failed residual verification.")
        return sol, 0, error

    def _dispatch(self, matrix, rhs, method, threshold, guess, immutable, block_size):
        perf = method == "auto" and current_performance_budget() is not None
        if method == "pardiso" or perf:
            try:
                from pypardiso import spsolve as pardiso_solve

                def native(block):
                    return np.asarray(pardiso_solve(matrix, block)).reshape(block.shape)

                while not _PARDISO_LOCK.acquire(timeout=0.05):
                    check_solver_cancelled()
                try:
                    check_solver_cancelled()
                    sol = _solve_blocks(native, rhs, block_size)
                finally:
                    _PARDISO_LOCK.release()
                err = _relative_error(matrix, sol, rhs)
                if np.isfinite(err) and err < 1e-9:
                    return "pardiso", (sol, 0, err)
                del sol
            except SolverWorkerError:
                raise
            except Exception:
                # A package can be installed while its native MKL DLL is not.
                pass

        # On an unchanged streamed operator, don't retry an unavailable or
        # failed hierarchy for every block after a successful LU fallback.
        if method == "auto" and immutable and self._factored_operator is matrix:
            return "spsolve", self._direct(matrix, rhs, guess, immutable, block_size)
        if method in {"pcg", "pyamg"} or perf or (method == "auto" and len(rhs) >= threshold):
            workers = _workers(len(rhs), 1 if rhs.ndim == 1 else min(block_size, rhs.shape[1]))
            try:
                result = self._try_amg(matrix, rhs, guess, workers)
            except SolverWorkerError:
                raise
            except Exception:
                self._preconditioner = None
            else:
                self.last_workers = workers
                return "pyamg", result

            if method == "pcg" or (method in {"auto", "pyamg"} and len(rhs) >= threshold):
                try:
                    result = self._try_builtin_pcg(matrix, rhs, guess, workers)
                except SolverWorkerError:
                    raise
                except Exception:
                    self._builtin_hierarchy = self._builtin_preconditioner = None
                else:
                    self.last_workers = workers
                    return "pcg", result
        return "spsolve", self._direct(matrix, rhs, guess, immutable, block_size)

    def _run(self, matrix, rhs, solver, amg_threshold, x0, immutable_operator, block_size):
        check_solver_cancelled()
        method = self.solver if solver is None else solver
        threshold = self.amg_threshold if amg_threshold is None else amg_threshold
        if method not in _METHODS:
            raise ValueError(f"Unsupported solver mode: {method!r}")
        if np.iscomplexobj(matrix) or np.iscomplexobj(rhs):
            raise ValueError("Expected a real SPD operator and real loads.")
        if not isinstance(matrix, csr_matrix) or matrix.dtype != np.float64:
            matrix = csr_matrix(matrix, dtype=np.float64)
        if not matrix.has_canonical_format:
            matrix = matrix.copy()
            matrix.sum_duplicates()
        rhs = np.asarray(rhs, dtype=np.float64)
        n = matrix.shape[0]
        if matrix.shape != (n, n) or rhs.shape[0] != n or not np.isfinite(rhs).all():
            raise ValueError("Invalid SPD dimensions or non-finite load.")
        if not np.isfinite(matrix.data).all():
            raise ValueError("Non-finite operator.")
        width = rhs_block_size(n) if block_size is None else block_size
        if width < 1:
            raise ValueError("block_size must be positive.")
        self._bind(matrix)
        self.last_workers = 1
        if not rhs.size:
            self.last_iterations, self.last_residual, self.last_method = 0, 0.0, "trivial"
            return np.zeros_like(rhs)
        guess = self._last_sol if rhs.ndim == 1 else None
        if x0 is not None and np.shape(x0) == rhs.shape and np.isfinite(x0).all():
            if np.iscomplexobj(x0):
                raise ValueError("Expected a real initial guess.")
            guess = np.asarray(x0, dtype=np.float64)
        event = "solver.parallel_spd" if rhs.ndim == 1 else "solver.parallel_rhs"
        global _ACTIVE_SPD_SOLVES
        with _ACTIVE_SPD_LOCK:
            _ACTIVE_SPD_SOLVES += 1
            concurrent_solves = _ACTIVE_SPD_SOLVES
        blas_guard = (
            sweep_threads.limit()
            if (concurrent_solves > 1 or _is_nested_pool_context())
            else nullcontext()
        )
        try:
            with blas_guard, _stage(event, n, 1 if rhs.ndim == 1 else rhs.shape[1], self._recorded):
                self.last_method, (sol, self.last_iterations, self.last_residual) = self._dispatch(
                    matrix, rhs, method, threshold, guess, immutable_operator, width
                )
        finally:
            with _ACTIVE_SPD_LOCK:
                _ACTIVE_SPD_SOLVES -= 1
        check_solver_cancelled()
        if rhs.ndim == 1:
            self._last_sol = None if immutable_operator else sol.copy()
        return sol

    def solve(
        self,
        mat_csr: csr_matrix,
        rhs: np.ndarray,
        *,
        solver: str | None = None,
        amg_threshold: int | None = None,
        x0: np.ndarray | None = None,
        immutable_operator: bool = False,
    ) -> tuple[np.ndarray, str, float]:
        """Solve a single load; never use the previous matrix for the residual."""
        if np.ndim(rhs) != 1:
            raise ValueError("Expected a vector. Use solve_multi_rhs for columns.")
        with self._state_lock:
            sol = self._run(mat_csr, rhs, solver, amg_threshold, x0, immutable_operator, None)
            return sol, self.last_method, self.last_residual

    def solve_multi_rhs(
        self,
        mat_csr: csr_matrix,
        rhs_matrix: np.ndarray,
        *,
        solver: str | None = None,
        amg_threshold: int | None = None,
        x0: np.ndarray | None = None,
        immutable_operator: bool = False,
        block_size: int | None = None,
    ) -> np.ndarray:
        """Solve a dense n × p set of loads with independent PCG histories."""
        if np.ndim(rhs_matrix) != 2:
            raise ValueError("Expected a two-dimensional RHS block.")
        with self._state_lock:
            return self._run(
                mat_csr, rhs_matrix, solver, amg_threshold, x0, immutable_operator, block_size
            )


def solve_multi_rhs(
    mat_csr: csr_matrix | None,
    rhs_matrix: np.ndarray,
    *,
    solver: str | None = None,
    amg_threshold: int | None = None,
    cache: ParallelSpdSolver | None = None,
    factor: Any = None,
    x0: np.ndarray | None = None,
    immutable_operator: bool = False,
    block_size: int | None = None,
) -> np.ndarray:
    """Batched back substitution or budgeted PCG for independent columns.

    Pass an existing LU for an already factored (possibly indefinite) system.
    In this mode no operator storage, refactorization or SPD assumption is needed.
    Pass a per-mesh cache and immutable_operator=True to stream one fixed system.
    """
    if factor is not None:
        rhs = np.asarray(rhs_matrix, dtype=np.result_type(np.asarray(rhs_matrix), np.float64))
        if rhs.ndim != 2 or rhs.shape[0] != factor.shape[0]:
            raise ValueError("Incompatible factored system and load columns.")
        width = rhs_block_size(len(rhs)) if block_size is None else block_size
        if width < 1:
            raise ValueError("block_size must be positive.")
        if not rhs.size:
            return np.zeros_like(rhs)
        return _solve_blocks(factor.solve, rhs, width)
    if mat_csr is None:
        raise ValueError("An operator or a factor is required.")
    owner = cache if cache is not None else ParallelSpdSolver()
    return owner.solve_multi_rhs(
        mat_csr,
        rhs_matrix,
        solver=solver,
        amg_threshold=amg_threshold,
        x0=x0,
        immutable_operator=immutable_operator,
        block_size=block_size,
    )


class WoodburyUpdater:
    """Exact low-rank corrections with a caller-owned immutable base A and LU.

    Solve A x + U C (V.T x + offset) = b. No inverse of C is needed; removals,
    mixed signs and zero changes are valid. After the k triangular solves the
    dense work costs O(n k² + k³) for one load, with O(n k) response storage.
    """

    def __init__(self, mat_csr: csr_matrix, *, factor=None, min_rcond: float = 1e-12):
        if np.iscomplexobj(mat_csr):
            raise ValueError("Expected a real base operator.")
        self.matrix = csr_matrix(mat_csr, dtype=np.float64, copy=False)
        self.n = self.matrix.shape[0]
        if self.matrix.shape != (self.n, self.n) or not (0 < min_rcond < 1):
            raise ValueError("Expected square base operator and a valid conditioning bound.")
        self.factor = factor if factor is not None else splu(self.matrix.tocsc())
        if self.factor.shape != self.matrix.shape:
            raise ValueError("Factor and base dimensions differ.")
        self.min_rcond = min_rcond
        self._recorded: set[str] = set()

    def _responses(self, u):
        if not issparse(u):
            return solve_multi_rhs(None, u, factor=self.factor)
        # Sparse incidence needs just one dense staging block, not another n × k array.
        u = u.tocsc()
        z = np.empty(u.shape, dtype=np.float64, order="F")
        width = rhs_block_size(self.n)
        for start in range(0, u.shape[1], width):
            block = slice(start, start + width)
            z[:, block] = solve_multi_rhs(None, u[:, block].toarray(order="F"), factor=self.factor)
        return z

    def solve(self, rhs, u, delta=None, v=None, *, base_solution=None, offset=None):
        """Apply U C V.T; C is a scalar, diagonal vector or dense k × k matrix.

        U and V may be dense or sparse n × k matrices. V defaults to U.
        The optional fixed-node voltage drops are the same for every RHS.
        """
        if any(np.iscomplexobj(x) for x in (rhs, u, delta, v, offset, base_solution)):
            raise ValueError("Expected a real update.")
        b = np.asarray(rhs, dtype=np.float64)
        u = u if issparse(u) else np.asarray(u, dtype=np.float64)
        v = u if v is None else v
        v = v if issparse(v) else np.asarray(v, dtype=np.float64)
        if b.ndim not in (1, 2) or b.shape[0] != self.n or not np.isfinite(b).all():
            raise ValueError("Invalid base load.")
        if u.ndim != 2 or u.shape[0] != self.n or u.shape != v.shape:
            raise ValueError("Expected equal n × k update matrices.")
        k = u.shape[1]
        c = np.asarray(1.0 if delta is None else delta, dtype=np.float64)
        if c.ndim == 0:
            c = np.eye(k) * c
        elif c.shape == (k,):
            c = np.diag(c)
        if c.shape != (k, k) or not np.isfinite(c).all():
            raise ValueError("Invalid low-rank coefficient shape.")
        drop = np.zeros(k) if offset is None else np.asarray(offset, dtype=np.float64)
        if drop.shape != (k,) or not np.isfinite(drop).all():
            raise ValueError("Expected k finite fixed endpoint differences.")
        if b.ndim == 2:
            drop = drop[:, None]
        with (
            sweep_threads.limit() if k >= 16 else nullcontext(),
            _stage("solver.woodbury_update", self.n, k, self._recorded),
        ):
            return self._correct(b, u, v, c, drop, base_solution, offset is not None)

    def _correct(self, b, u, v, c, drop, base_solution, has_offset):
        k = u.shape[1]
        if base_solution is None:
            base = _solve_blocks(self.factor.solve, b, rhs_block_size(self.n))
        else:
            base = np.asarray(base_solution, dtype=np.float64)
            if base.shape != b.shape:
                raise ValueError("Incompatible base solution.")
        result = base
        if k:
            z = self._responses(u)
            local = np.eye(k) + c @ (v.T @ z)
            # A 1x1 block has rcond=1 even on near-total cancellation of I.
            if np.linalg.norm(local, 1) < self.min_rcond:
                raise RebuildRequiredError("Nearly singular low-rank correction.")
            reduced = c @ (v.T @ base + drop)
            result = base - z @ _solve_local(local, reduced, self.min_rcond)
        # Check the actual updated equations, including any changed boundary stamp.
        applied = self.matrix @ result
        if k:
            applied += u @ (c @ (v.T @ result + drop))
        scale = np.maximum(np.linalg.norm(b, axis=0), 1e-30)
        if k and has_offset:
            scale = np.maximum(scale, np.linalg.norm(u @ (c @ drop), axis=0))
        error = np.linalg.norm(applied - b, axis=0) / scale
        if not np.isfinite(error).all() or np.any(error > 1e-8):
            raise RebuildRequiredError("Updated system failed residual verification.")
        return result

    def solve_edges(self, rhs, u, v, delta, *, fixed_drop=None, base_solution=None):
        """Update existing DOFs by signed edge conductance changes.

        Use -1 for a clamped endpoint. Supply fixed_drop = phi_fixed(u) -
        phi_fixed(v) with zero substituted for each free endpoint. Adding a
        new unknown (as opposed to an edge) requires an enlarged base system.
        """
        a, b = np.asarray(u), np.asarray(v)
        if a.ndim != 1 or b.shape != a.shape:
            raise ValueError("Incompatible edge endpoints.")
        rows = np.concatenate((a, b))
        if rows.size and (rows.dtype.kind not in "iu" or rows.min() < -1 or rows.max() >= self.n):
            raise ValueError("Invalid reduced edge indices.")
        k = len(a)
        keep = rows >= 0
        cols = np.tile(np.arange(k), 2)
        signs = np.repeat([1.0, -1.0], k)
        incidence = coo_matrix((signs[keep], (rows[keep], cols[keep])), shape=(self.n, k)).tocsc()
        return self.solve(rhs, incidence, delta, offset=fixed_drop, base_solution=base_solution)
