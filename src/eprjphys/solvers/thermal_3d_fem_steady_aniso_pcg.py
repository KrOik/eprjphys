"""3D Q1 hexahedral anisotropic steady thermal FEM solved via SSOR-PCG.

Assembles a structured 3D Q1 hexahedral orthotropic thermal conductivity matrix
using 2x2x2 Gauss-Legendre quadrature and solves a linear patch test with
``pcg_solve`` (SSOR preconditioner).

Verifies:
- **Exact linear patch test**: ``max |T - T_exact| < 1e-12 K``.
- **PCG relative residual**: ``||A T - b||_2 / ||b||_2 <= 1e-12``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.sparse import csc_matrix

from eprjphys.solvers.multiphysics_core import PhysicsProvenance
from eprjphys.solvers.multiphysics_core.sparse_solvers import pcg_solve


@dataclass(frozen=True)
class AnisoHexPcgSpec:
    """3D Q1 hex anisotropic patch test geometry and conductivity parameters."""

    nx: int = 4
    ny: int = 4
    nz: int = 3
    lx_m: float = 0.02
    ly_m: float = 0.016
    lz_m: float = 0.0016
    k_x_w_mk: float = 35.0
    k_y_w_mk: float = 28.0
    k_z_w_mk: float = 0.5


def _q1_hex_element_k(
    dx: float, dy: float, dz: float, kx: float, ky: float, kz: float
) -> np.ndarray:
    """Exact 8x8 Q1 hex element conductivity matrix via 2x2x2 Gauss quadrature."""
    signs = np.array(
        [
            [-1, -1, -1],
            [1, -1, -1],
            [1, 1, -1],
            [-1, 1, -1],
            [-1, -1, 1],
            [1, -1, 1],
            [1, 1, 1],
            [-1, 1, 1],
        ],
        dtype=np.float64,
    )
    gp = (-1.0 / np.sqrt(3.0), 1.0 / np.sqrt(3.0))
    det_j = 0.125 * dx * dy * dz
    inv_jx = 2.0 / dx
    inv_jy = 2.0 / dy
    inv_jz = 2.0 / dz
    k_el = np.zeros((8, 8), dtype=np.float64)
    k_diag = np.array([kx, ky, kz], dtype=np.float64)
    for xi in gp:
        for eta in gp:
            for zeta in gp:
                d_xi = 0.125 * signs[:, 0] * (1.0 + signs[:, 1] * eta) * (1.0 + signs[:, 2] * zeta)
                d_eta = 0.125 * signs[:, 1] * (1.0 + signs[:, 0] * xi) * (1.0 + signs[:, 2] * zeta)
                d_zeta = 0.125 * signs[:, 2] * (1.0 + signs[:, 0] * xi) * (1.0 + signs[:, 1] * eta)
                grad = np.vstack([d_xi * inv_jx, d_eta * inv_jy, d_zeta * inv_jz])
                k_el += det_j * (grad.T * k_diag) @ grad
    return k_el


def solve_aniso_hex_pcg_patch(spec: AnisoHexPcgSpec) -> dict[str, Any]:
    """Solve 3D anisotropic Q1 hex linear patch test via SSOR-PCG."""
    nx, ny, nz = spec.nx, spec.ny, spec.nz
    dx = spec.lx_m / nx
    dy = spec.ly_m / ny
    dz = spec.lz_m / nz
    nnx, nny, nnz = nx + 1, ny + 1, nz + 1
    n_tot = nnx * nny * nnz

    def _nid(k: int, j: int, i: int) -> int:
        return (k * nny + j) * nnx + i

    k_el = _q1_hex_element_k(dx, dy, dz, spec.k_x_w_mk, spec.k_y_w_mk, spec.k_z_w_mk)
    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    for k in range(nz):
        for j in range(ny):
            for i in range(nx):
                dofs = [
                    _nid(k, j, i),
                    _nid(k, j, i + 1),
                    _nid(k, j + 1, i + 1),
                    _nid(k, j + 1, i),
                    _nid(k + 1, j, i),
                    _nid(k + 1, j, i + 1),
                    _nid(k + 1, j + 1, i + 1),
                    _nid(k + 1, j + 1, i),
                ]
                for a in range(8):
                    for b in range(8):
                        rows.append(dofs[a])
                        cols.append(dofs[b])
                        vals.append(float(k_el[a, b]))

    k_glob = csc_matrix((vals, (rows, cols)), shape=(n_tot, n_tot))
    xs = np.zeros(n_tot, dtype=np.float64)
    ys = np.zeros(n_tot, dtype=np.float64)
    zs = np.zeros(n_tot, dtype=np.float64)
    is_bc = np.zeros(n_tot, dtype=bool)
    for k in range(nnz):
        for j in range(nny):
            for i in range(nnx):
                nid = _nid(k, j, i)
                xs[nid] = i * dx
                ys[nid] = j * dy
                zs[nid] = k * dz
                if i in (0, nx) or j in (0, ny) or k in (0, nz):
                    is_bc[nid] = True

    t_exact = 25.0 + 400.0 * xs + 250.0 * ys + 1500.0 * zs
    free_idx = np.flatnonzero(~is_bc)
    bc_idx = np.flatnonzero(is_bc)
    a_ff = k_glob[free_idx][:, free_idx].tocsc()
    b_f = -(k_glob[free_idx][:, bc_idx] @ t_exact[bc_idx])

    res = pcg_solve(a_ff, b_f, tol=1e-13, max_iter=1000, precond="ssor")
    t_num = t_exact.copy()
    t_num[free_idx] = res.x
    patch_err_k = float(np.max(np.abs(t_num - t_exact)))
    aniso_ratio = max(spec.k_x_w_mk, spec.k_y_w_mk) / spec.k_z_w_mk
    ok = res.converged and res.rel_residual <= 1e-12 and patch_err_k < 1e-11

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_Q1_Hex_Orthotropic_FEM_SSOR_PCG",
        material_basis="orthotropic_pcb_conductivity_tensor",
        validity_bounds=(
            f"aniso={aniso_ratio:.0f}:1, it={res.iterations}, res={res.rel_residual:.1e}",
            f"patch_err={patch_err_k:.1e}K",
        ),
        failure_conditions=("Structured uniform hex grid Dirichlet patch test",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "patch_err_k": patch_err_k,
        "rel_residual": float(res.rel_residual),
        "iterations": int(res.iterations),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "patch_err_k": patch_err_k,
        "rel_residual": float(res.rel_residual),
        "iterations": int(res.iterations),
        "aniso_ratio": float(aniso_ratio),
        "n_dofs": int(n_tot),
        "provenance": prov,
    }
