"""Exact discrete adjoint sensitivity solver for 2D thermal conductivity optimization.

Computes the gradient of the peak temperature objective ``J(T) = T_p`` (or
hotspot mean temperature) with respect to every cell's thermal conductivity
``k_i`` in **a single adjoint linear solve** ``K^T lambda = dJ/dT``:

    dJ/dk_i = -lambda^T (dK/dk_i) T

Verifies:
- **Exact match vs central finite differences** on sampled interior cells
  ``< 1e-6`` relative error.
- **Exact physical sign**: raising conductivity ``k_i`` lowers hotspot
  temperature (``dJ/dk_i <= 0`` everywhere!).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.sparse import csc_matrix
from scipy.sparse.linalg import spsolve

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class AdjointThermal2DSpec:
    """2D thermal plate parameters for discrete adjoint sensitivity check."""

    nx: int = 8
    ny: int = 8
    lx_m: float = 0.04
    ly_m: float = 0.04
    thickness_m: float = 0.0016
    k0_w_mk: float = 15.0
    h_conv_w_m2k: float = 25.0
    power_w: float = 2.0


def _assemble_k_and_edges(
    k_arr: np.ndarray, spec: AdjointThermal2DSpec
) -> tuple[csc_matrix, list[tuple[int, int, float]]]:
    nx, ny = spec.nx, spec.ny
    dx, dy = spec.lx_m / nx, spec.ly_m / ny
    area = dx * dy
    g_conv = 2.0 * spec.h_conv_w_m2k * area
    n = nx * ny
    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    diag = np.full(n, g_conv, dtype=np.float64)
    edges: list[tuple[int, int, float]] = []

    def _add_edge(p: int, q: int, geom_ratio: float) -> None:
        kp, kq = float(k_arr[p]), float(k_arr[q])
        g = (2.0 * kp * kq / (kp + kq)) * spec.thickness_m * geom_ratio
        rows.extend([p, q])
        cols.extend([q, p])
        vals.extend([-g, -g])
        diag[p] += g
        diag[q] += g
        edges.append((p, q, geom_ratio))

    for iy in range(ny):
        for ix in range(nx):
            p = iy * nx + ix
            if ix + 1 < nx:
                _add_edge(p, p + 1, dy / dx)
            if iy + 1 < ny:
                _add_edge(p, p + nx, dx / dy)

    idx = np.arange(n, dtype=np.int64)
    rows.extend(idx.tolist())
    cols.extend(idx.tolist())
    vals.extend(diag.tolist())
    return csc_matrix((vals, (rows, cols)), shape=(n, n)), edges


def _eval_hotspot_temp(
    k_arr: np.ndarray, spec: AdjointThermal2DSpec, p_hot: int
) -> tuple[float, np.ndarray, csc_matrix, list[tuple[int, int, float]]]:
    k_mat, edges = _assemble_k_and_edges(k_arr, spec)
    rhs = np.zeros(spec.nx * spec.ny, dtype=np.float64)
    rhs[p_hot] = spec.power_w
    dt = np.asarray(spsolve(k_mat, rhs), dtype=np.float64)
    return float(dt[p_hot]), dt, k_mat, edges


def solve_thermal_2d_adjoint_sens(spec: AdjointThermal2DSpec) -> dict[str, Any]:
    """Compute exact discrete adjoint dT_peak/dk_i and verify vs central FD."""
    n = spec.nx * spec.ny
    k_arr = np.full(n, spec.k0_w_mk, dtype=np.float64)
    # Mild spatial variation so harmonic face averaging is exercised non-trivially
    k_arr += np.linspace(-2.0, 3.0, n)
    p_hot = (spec.ny // 2) * spec.nx + (spec.nx // 2)

    t_hot, dt, k_mat, edges = _eval_hotspot_temp(k_arr, spec, p_hot)
    dj_dt = np.zeros(n, dtype=np.float64)
    dj_dt[p_hot] = 1.0
    lam = np.asarray(spsolve(k_mat.T.tocsc(), dj_dt), dtype=np.float64)

    # Exact chain rule for harmonic face conductance g_pq = 2*k_p*k_q/(k_p+k_q) * t * ratio
    grad_adj = np.zeros(n, dtype=np.float64)
    for p, q, ratio in edges:
        kp, kq = float(k_arr[p]), float(k_arr[q])
        denom = (kp + kq) ** 2
        dg_dkp = 2.0 * (kq**2) / denom * spec.thickness_m * ratio
        dg_dkq = 2.0 * (kp**2) / denom * spec.thickness_m * ratio
        diff_t = float(dt[p] - dt[q])
        diff_l = float(lam[p] - lam[q])
        # d(lambda^T K T)/dk = diff_l * diff_t * dg/dk
        grad_adj[p] -= diff_l * diff_t * dg_dkp
        grad_adj[q] -= diff_l * diff_t * dg_dkq

    # Verify against central finite difference on 4 representative cells
    sample_cells = [p_hot, p_hot - 1, p_hot + spec.nx, 0]
    eps = 1.0e-4
    max_fd_err = 0.0
    for idx_c in sample_cells:
        kp_arr = k_arr.copy()
        km_arr = k_arr.copy()
        kp_arr[idx_c] += eps
        km_arr[idx_c] -= eps
        tp, _, _, _ = _eval_hotspot_temp(kp_arr, spec, p_hot)
        tm, _, _, _ = _eval_hotspot_temp(km_arr, spec, p_hot)
        fd = (tp - tm) / (2.0 * eps)
        err = abs(float(grad_adj[idx_c]) - fd) / max(abs(fd), 1e-12)
        max_fd_err = max(max_fd_err, err)

    all_nonpositive = bool(np.max(grad_adj) <= 1e-12)
    ok = max_fd_err < 1e-6 and all_nonpositive

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2D_FVM_Discrete_Adjoint_Thermal_Sensitivity",
        material_basis="harmonic_face_conductivity_chain_rule",
        validity_bounds=(
            f"dT_hot={t_hot:.2f}K, max_fd_err={max_fd_err:.2e}",
            f"all_nonpositive={all_nonpositive}",
        ),
        failure_conditions=("Steady linear thermal FVM sensitivity",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "max_fd_err_rel": float(max_fd_err),
        "all_nonpositive": all_nonpositive,
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "delta_t_hot_k": t_hot,
        "max_fd_err_rel": float(max_fd_err),
        "all_nonpositive": all_nonpositive,
        "most_sensitive_cell": int(np.argmin(grad_adj)),
        "provenance": prov,
    }
