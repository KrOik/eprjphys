"""Unified sparse linear solver framework for 2D/3D PCB multiphysics PDEs.

Provides:
- ``pcg_solve``: Preconditioned Conjugate Gradient (Jacobi, SSOR, or ILU
  preconditioner) for symmetric positive definite (SPD) FVM/FEM matrices with
  explicit residual norm tracking ``||A x - b||_2 / ||b||_2``.
- ``solve_sparse_system``: Automatic dispatcher selecting direct ``splu`` for
  small/medium systems (``n <= direct_threshold``) and preconditioned iterative
  solvers (``pcg`` for SPD, ``gmres`` for non-symmetric) for larger systems,
  returning both solution vector and structured solver telemetry.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import LinearOperator, gmres, spilu, splu


@dataclass(frozen=True)
class SparseSolveResult:
    """Solution vector and convergence telemetry from a sparse linear solve."""

    x: np.ndarray
    method_used: str
    precond_used: str
    iterations: int
    rel_residual: float
    converged: bool
    solve_ms: float


def _build_preconditioner(
    a_csc: sparse.csc_matrix,
    precond: Literal["jacobi", "ssor", "ilu"],
) -> tuple[LinearOperator, str]:
    n = a_csc.shape[0]
    if precond == "ilu":
        try:
            ilu = spilu(a_csc, drop_tol=1e-4, fill_factor=10.0)
            return LinearOperator((n, n), matvec=ilu.solve, dtype=np.float64), "ilu"
        except RuntimeError:
            precond = "jacobi"

    diag = a_csc.diagonal().astype(np.float64)
    safe_diag = np.where(np.abs(diag) > 1e-300, diag, 1.0)
    if precond == "ssor":
        # Symmetric Gauss-Seidel (omega = 1.0) via lower/upper triangular factors.
        lower = sparse.tril(a_csc, format="csr")
        upper = sparse.triu(a_csc, format="csr")
        from scipy.sparse.linalg import spsolve_triangular

        def _ssor(v: np.ndarray) -> np.ndarray:
            # Exact symmetric Gauss-Seidel: M^{-1} = L^{-T} * D * L^{-1} (SPD for SPD A).
            y = spsolve_triangular(lower, v, lower=True, unit_diagonal=False)
            return spsolve_triangular(upper, safe_diag * y, lower=False, unit_diagonal=False)

        return LinearOperator((n, n), matvec=_ssor, dtype=np.float64), "ssor"

    inv_d = 1.0 / safe_diag
    return LinearOperator((n, n), matvec=lambda v: inv_d * v, dtype=np.float64), "jacobi"


def pcg_solve(
    a_mat: sparse.spmatrix,
    b_vec: np.ndarray,
    *,
    tol: float = 1e-12,
    max_iter: int = 2000,
    precond: Literal["jacobi", "ssor", "ilu"] = "ssor",
) -> SparseSolveResult:
    """Solve SPD sparse system ``A x = b`` via Preconditioned Conjugate Gradient."""
    if tol <= 0.0 or max_iter < 1:
        raise ValueError("Require tol > 0 and max_iter >= 1")
    a_csc = a_mat.tocsc()
    n = a_csc.shape[0]
    b = np.asarray(b_vec, dtype=np.float64).ravel()
    if a_csc.shape != (n, n) or b.size != n:
        raise ValueError("Matrix must be square and match rhs length")

    t0 = time.perf_counter()
    b_norm = float(np.linalg.norm(b))
    if b_norm == 0.0:
        return SparseSolveResult(
            x=np.zeros(n, dtype=np.float64),
            method_used="pcg",
            precond_used="none",
            iterations=0,
            rel_residual=0.0,
            converged=True,
            solve_ms=(time.perf_counter() - t0) * 1e3,
        )

    # Conjugate Gradient strictly requires a symmetric positive-definite preconditioner.
    pcg_precond: Literal["jacobi", "ssor", "ilu"] = "ssor" if precond == "ilu" else precond
    m_op, p_used = _build_preconditioner(a_csc, pcg_precond)
    x = np.zeros(n, dtype=np.float64)
    r = b.copy()
    z = np.asarray(m_op.matvec(r), dtype=np.float64)
    p = z.copy()
    rz_old = float(np.dot(r, z))
    iters = 0
    rel_res = float(np.linalg.norm(r) / b_norm)

    for it in range(1, max_iter + 1):
        iters = it
        ap = a_csc @ p
        pap = float(np.dot(p, ap))
        if pap <= 0.0:
            break
        alpha = rz_old / pap
        x = x + alpha * p
        r = r - alpha * ap
        rel_res = float(np.linalg.norm(r) / b_norm)
        if rel_res <= tol:
            break
        z = np.asarray(m_op.matvec(r), dtype=np.float64)
        rz_new = float(np.dot(r, z))
        if abs(rz_old) < 1e-300:
            break
        beta = rz_new / rz_old
        p = z + beta * p
        rz_old = rz_new

    # True residual verification against original matrix.
    true_res = float(np.linalg.norm(a_csc @ x - b) / b_norm)
    return SparseSolveResult(
        x=x,
        method_used="pcg",
        precond_used=p_used,
        iterations=iters,
        rel_residual=true_res,
        converged=bool(true_res <= tol * 10.0),
        solve_ms=(time.perf_counter() - t0) * 1e3,
    )


def solve_sparse_system(
    a_mat: sparse.spmatrix,
    b_vec: np.ndarray,
    *,
    method: Literal["auto", "splu", "pcg", "gmres"] = "auto",
    spd: bool = True,
    tol: float = 1e-12,
    direct_threshold: int = 4000,
    precond: Literal["jacobi", "ssor", "ilu"] = "ssor",
) -> SparseSolveResult:
    """Dispatch sparse solve to ``splu``, ``pcg``, or ``gmres`` with residual check."""
    a_csc = a_mat.tocsc()
    n = a_csc.shape[0]
    b = np.asarray(b_vec, dtype=np.float64).ravel()
    b_norm = float(np.linalg.norm(b))
    if b_norm == 0.0:
        return SparseSolveResult(
            x=np.zeros(n, dtype=np.float64),
            method_used="trivial_zero",
            precond_used="none",
            iterations=0,
            rel_residual=0.0,
            converged=True,
            solve_ms=0.0,
        )

    chosen = method
    if method == "auto":
        chosen = "splu" if n <= direct_threshold else ("pcg" if spd else "gmres")

    if chosen == "pcg":
        res = pcg_solve(a_csc, b, tol=tol, precond=precond)
        if res.converged:
            return res
        # Robust fallback to direct LU if iterative solve stalls on severe contrast.
        chosen = "splu"

    t0 = time.perf_counter()
    if chosen == "gmres":
        m_op, p_used = _build_preconditioner(a_csc, precond)
        it_box = [0]

        def _cb(_rk: Any) -> None:
            it_box[0] += 1

        x, info = gmres(
            a_csc,
            b,
            M=m_op,
            rtol=tol,
            atol=0.0,
            maxiter=2000,
            callback=_cb,
            callback_type="pr_norm",
        )
        true_res = float(np.linalg.norm(a_csc @ x - b) / b_norm)
        if info == 0 and true_res <= tol * 10.0:
            return SparseSolveResult(
                x=np.asarray(x, dtype=np.float64),
                method_used="gmres",
                precond_used=p_used,
                iterations=it_box[0],
                rel_residual=true_res,
                converged=True,
                solve_ms=(time.perf_counter() - t0) * 1e3,
            )

    x = splu(a_csc).solve(b)
    true_res = float(np.linalg.norm(a_csc @ x - b) / b_norm)
    return SparseSolveResult(
        x=np.asarray(x, dtype=np.float64),
        method_used="splu",
        precond_used="none",
        iterations=1,
        rel_residual=true_res,
        converged=bool(np.all(np.isfinite(x))),
        solve_ms=(time.perf_counter() - t0) * 1e3,
    )


def bicgstab_solve(
    a_mat: sparse.spmatrix,
    b_vec: np.ndarray,
    *,
    tol: float = 1e-12,
    max_iter: int = 2000,
    precond: Literal["jacobi", "ssor", "ilu"] = "ilu",
) -> SparseSolveResult:
    """Solve general non-symmetric sparse system ``A x = b`` via preconditioned BiCGSTAB."""
    if tol <= 0.0 or max_iter < 1:
        raise ValueError("Require tol > 0 and max_iter >= 1")
    from scipy.sparse.linalg import bicgstab

    a_csc = a_mat.tocsc()
    n = a_csc.shape[0]
    b = np.asarray(b_vec, dtype=np.float64).ravel()
    if a_csc.shape != (n, n) or b.size != n:
        raise ValueError("Matrix must be square and match rhs length")

    t0 = time.perf_counter()
    b_norm = float(np.linalg.norm(b))
    if b_norm == 0.0:
        return SparseSolveResult(
            x=np.zeros(n, dtype=np.float64),
            method_used="bicgstab",
            precond_used="none",
            iterations=0,
            rel_residual=0.0,
            converged=True,
            solve_ms=(time.perf_counter() - t0) * 1e3,
        )

    m_op, p_used = _build_preconditioner(a_csc, precond)
    it_box = [0]

    def _cb(_xk: Any) -> None:
        it_box[0] += 1

    x, info = bicgstab(a_csc, b, M=m_op, rtol=tol, atol=0.0, maxiter=max_iter, callback=_cb)
    x_arr = np.asarray(x, dtype=np.float64)
    true_res = float(np.linalg.norm(a_csc @ x_arr - b) / b_norm)
    return SparseSolveResult(
        x=x_arr,
        method_used="bicgstab",
        precond_used=p_used,
        iterations=it_box[0],
        rel_residual=true_res,
        converged=bool(info == 0 and true_res <= tol * 10.0),
        solve_ms=(time.perf_counter() - t0) * 1e3,
    )


def gmres_solve(
    a_mat: sparse.spmatrix,
    b_vec: np.ndarray,
    *,
    tol: float = 1e-12,
    restart: int = 30,
    max_iter: int = 500,
    precond: Literal["jacobi", "ssor", "ilu"] = "ilu",
) -> SparseSolveResult:
    """Solve general non-symmetric sparse system ``A x = b`` via restarted GMRES."""
    if tol <= 0.0 or restart < 2 or max_iter < 1:
        raise ValueError("Require tol > 0, restart >= 2, and max_iter >= 1")
    a_csc = a_mat.tocsc()
    n = a_csc.shape[0]
    b = np.asarray(b_vec, dtype=np.float64).ravel()
    if a_csc.shape != (n, n) or b.size != n:
        raise ValueError("Matrix must be square and match rhs length")

    t0 = time.perf_counter()
    b_norm = float(np.linalg.norm(b))
    if b_norm == 0.0:
        return SparseSolveResult(
            x=np.zeros(n, dtype=np.float64),
            method_used="gmres",
            precond_used="none",
            iterations=0,
            rel_residual=0.0,
            converged=True,
            solve_ms=(time.perf_counter() - t0) * 1e3,
        )

    m_op, p_used = _build_preconditioner(a_csc, precond)
    it_box = [0]

    def _cb(_rk: Any) -> None:
        it_box[0] += 1

    x, info = gmres(
        a_csc,
        b,
        M=m_op,
        rtol=tol,
        atol=0.0,
        restart=restart,
        maxiter=max_iter,
        callback=_cb,
        callback_type="pr_norm",
    )
    x_arr = np.asarray(x, dtype=np.float64)
    true_res = float(np.linalg.norm(a_csc @ x_arr - b) / b_norm)
    return SparseSolveResult(
        x=x_arr,
        method_used="gmres",
        precond_used=p_used,
        iterations=it_box[0],
        rel_residual=true_res,
        converged=bool(info == 0 and true_res <= tol * 10.0),
        solve_ms=(time.perf_counter() - t0) * 1e3,
    )
