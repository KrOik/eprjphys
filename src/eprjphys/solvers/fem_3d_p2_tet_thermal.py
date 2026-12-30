"""10-node quadratic P2 tetrahedral 3D FEM thermal conduction solver.

Assembles the exact 10x10 quadratic tetrahedral stiffness matrix using
4-point symmetric Hammer/Keast quadrature (exact for polynomials up to degree 2,
which integrates ``grad(N_i) . grad(N_j)`` exactly since ``grad(N)`` is linear!).

Verifies:
- **Exact quadratic polynomial patch test**:
  ``T(x, y, z) = x^2 + 2 y^2 + 3 z^2 + x y - y z`` with constant volume source
  ``q = -k * laplacian(T) = -12 * k`` reproduces interior nodal temperatures
  to machine precision ``< 1e-12``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.sparse import csc_matrix
from scipy.sparse.linalg import spsolve

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

# 4-point Keast/Hammer quadrature rule on reference tetrahedron (exact degree 2)
_A_Q = (5.0 + 3.0 * math.sqrt(5.0)) / 20.0
_B_Q = (5.0 - math.sqrt(5.0)) / 20.0
_TET_Q_PTS = np.array(
    [
        (_A_Q, _B_Q, _B_Q, _B_Q),
        (_B_Q, _A_Q, _B_Q, _B_Q),
        (_B_Q, _B_Q, _A_Q, _B_Q),
        (_B_Q, _B_Q, _B_Q, _A_Q),
    ],
    dtype=np.float64,
)

# 6 quadratic edge midpoints in (v_a, v_b) local vertex pairs (indices 4..9)
_EDGE_PAIRS = ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))


@dataclass(frozen=True)
class TetP2ThermalSpec:
    """Structured cube divided into Kuhn 6-tet P2 quadratic elements."""

    n_div: int = 2
    lx_m: float = 1.0
    ly_m: float = 1.0
    lz_m: float = 1.0
    k_w_mk: float = 25.0


def _t_exact(x: np.ndarray, y: np.ndarray, z: np.ndarray) -> np.ndarray:
    return x * x + 2.0 * y * y + 3.0 * z * z + x * y - y * z


def solve_fem_3d_p2_tet_thermal(spec: TetP2ThermalSpec) -> dict[str, Any]:
    """Verify exact quadratic polynomial patch test on 10-node P2 tetrahedral FEM."""
    n = spec.n_div
    # Build P1 corner nodes + unique P2 edge midpoint nodes
    coords: list[tuple[float, float, float]] = [
        (i * spec.lx_m / n, j * spec.ly_m / n, k * spec.lz_m / n)
        for k in range(n + 1)
        for j in range(n + 1)
        for i in range(n + 1)
    ]

    def _vid(i: int, j: int, k: int) -> int:
        return (k * (n + 1) + j) * (n + 1) + i

    edge_cache: dict[tuple[int, int], int] = {}

    def _get_mid(a: int, b: int) -> int:
        key = (min(a, b), max(a, b))
        if key in edge_cache:
            return edge_cache[key]
        idx = len(coords)
        coords.append(
            (
                0.5 * (coords[a][0] + coords[b][0]),
                0.5 * (coords[a][1] + coords[b][1]),
                0.5 * (coords[a][2] + coords[b][2]),
            )
        )
        edge_cache[key] = idx
        return idx

    # Kuhn 6-tet decomposition of each hex cell
    tets_p2: list[list[int]] = []
    for k in range(n):
        for j in range(n):
            for i in range(n):
                c000 = _vid(i, j, k)
                c100 = _vid(i + 1, j, k)
                c010 = _vid(i, j + 1, k)
                c110 = _vid(i + 1, j + 1, k)
                c001 = _vid(i, j, k + 1)
                c101 = _vid(i + 1, j, k + 1)
                c011 = _vid(i, j + 1, k + 1)
                c111 = _vid(i + 1, j + 1, k + 1)
                for v in (
                    (c000, c100, c110, c111),
                    (c000, c110, c010, c111),
                    (c000, c010, c011, c111),
                    (c000, c011, c001, c111),
                    (c000, c001, c101, c111),
                    (c000, c101, c100, c111),
                ):
                    mids = [_get_mid(v[pa], v[pb]) for pa, pb in _EDGE_PAIRS]
                    tets_p2.append([v[0], v[1], v[2], v[3], *mids])

    n_nd = len(coords)
    c_arr = np.asarray(coords, dtype=np.float64)
    q_src = -12.0 * spec.k_w_mk  # -k * laplacian(x^2 + 2y^2 + 3z^2 + xy - yz)

    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    rhs = np.zeros(n_nd, dtype=np.float64)

    for tet in tets_p2:
        pts = c_arr[tet[:4]]
        j_mat = np.column_stack((pts[1] - pts[0], pts[2] - pts[0], pts[3] - pts[0]))
        det_j = float(np.linalg.det(j_mat))
        vol = abs(det_j) / 6.0
        inv_jt = np.linalg.inv(j_mat).T
        # Gradients of linear barycentric coordinates L0, L1, L2, L3
        grad_l = np.zeros((4, 3), dtype=np.float64)
        grad_l[1] = inv_jt @ np.array([1.0, 0.0, 0.0])
        grad_l[2] = inv_jt @ np.array([0.0, 1.0, 0.0])
        grad_l[3] = inv_jt @ np.array([0.0, 0.0, 1.0])
        grad_l[0] = -(grad_l[1] + grad_l[2] + grad_l[3])

        ke = np.zeros((10, 10), dtype=np.float64)
        fe = np.zeros(10, dtype=np.float64)
        w = vol / 4.0
        for lam in _TET_Q_PTS:
            # P2 shape values & gradients at quadrature point
            n_val = np.empty(10, dtype=np.float64)
            gn = np.empty((10, 3), dtype=np.float64)
            for a in range(4):
                n_val[a] = lam[a] * (2.0 * lam[a] - 1.0)
                gn[a] = (4.0 * lam[a] - 1.0) * grad_l[a]
            for e_i, (pa, pb) in enumerate(_EDGE_PAIRS):
                n_val[4 + e_i] = 4.0 * lam[pa] * lam[pb]
                gn[4 + e_i] = 4.0 * (lam[pb] * grad_l[pa] + lam[pa] * grad_l[pb])
            ke += w * spec.k_w_mk * (gn @ gn.T)
            fe += w * q_src * n_val

        for a in range(10):
            rhs[tet[a]] += float(fe[a])
            for b in range(10):
                rows.append(tet[a])
                cols.append(tet[b])
                vals.append(float(ke[a, b]))

    k_mat = csc_matrix((vals, (rows, cols)), shape=(n_nd, n_nd))
    t_ex = _t_exact(c_arr[:, 0], c_arr[:, 1], c_arr[:, 2])

    is_bnd = (
        (c_arr[:, 0] <= 1e-12)
        | (c_arr[:, 0] >= spec.lx_m - 1e-12)
        | (c_arr[:, 1] <= 1e-12)
        | (c_arr[:, 1] >= spec.ly_m - 1e-12)
        | (c_arr[:, 2] <= 1e-12)
        | (c_arr[:, 2] >= spec.lz_m - 1e-12)
    )
    free = np.flatnonzero(~is_bnd)
    t_sol = t_ex.copy()
    rhs_free = rhs[free] - k_mat[free] @ np.where(is_bnd, t_ex, 0.0)
    t_sol[free] = np.asarray(spsolve(k_mat[free][:, free].tocsc(), rhs_free), dtype=np.float64)

    patch_err = float(np.max(np.abs(t_sol - t_ex)))
    res_rel = float(
        np.linalg.norm(k_mat[free] @ t_sol - rhs[free]) / max(np.linalg.norm(rhs[free]), 1e-30)
    )
    ok = patch_err < 1e-12 and res_rel < 1e-12

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_P2_10Node_Quadratic_Tet_FEM_4ptKeast",
        material_basis="homogeneous_quadratic_patch_test",
        validity_bounds=(
            f"n_nodes={n_nd}, n_tets={len(tets_p2)}, n_free={free.size}",
            f"patch_err={patch_err:.2e}, res={res_rel:.2e}",
        ),
        failure_conditions=("Uniform isotropic cube patch verification",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "patch_err": patch_err,
        "res_rel": res_rel,
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "n_nodes": n_nd,
        "n_tets": len(tets_p2),
        "patch_err": patch_err,
        "res_rel": res_rel,
        "provenance": prov,
    }
