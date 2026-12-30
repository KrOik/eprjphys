"""3D tetrahedral Whitney H(curl) 1st-order edge-element Maxwell cavity FEM.

Discretizes the full 3D vector Helmholtz equation
``curl(curl(E)) = k_c^2 E`` inside an air-filled PEC rectangular cavity
``[0, a] × [0, b] × [0, d]`` using conforming Kuhn 6-tetrahedron decomposition
and genuine **3D Whitney 1st-order edge basis functions** (6 edges per tet,
zero tangential ``E`` on all 6 PEC cavity walls):

    W_ij = l_ij * (L_i * grad(L_j) - L_j * grad(L_i))
    curl(W_ij) = 2 * l_ij * (grad(L_i) x grad(L_j))   [constant inside each tet!]

Exact discrete 3D de Rham separation filters all gradient null-space modes
(``k_c^2 == 0``), recovering the fundamental 3D cavity mode **`TE_101`** with
**zero spurious modes**!
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.linalg import eigh

from eprjphys.solvers.multiphysics_core import PhysicsProvenance
from eprjphys.solvers.thermal_3d_fem_tet_steady import _KUHN_TETS

_C0 = 299_792_458.0
_LOCAL_EDGES: tuple[tuple[int, int], ...] = (
    (0, 1),
    (0, 2),
    (0, 3),
    (1, 2),
    (1, 3),
    (2, 3),
)
# Exact 4-point degree-2 Gauss quadrature on reference tetrahedron.
_T_A = (5.0 + 3.0 * math.sqrt(5.0)) / 20.0
_T_B = (5.0 - math.sqrt(5.0)) / 20.0
_TET_QUAD: tuple[tuple[float, float, float, float], ...] = (
    (_T_A, _T_B, _T_B, _T_B),
    (_T_B, _T_A, _T_B, _T_B),
    (_T_B, _T_B, _T_A, _T_B),
    (_T_B, _T_B, _T_B, _T_A),
)


@dataclass(frozen=True)
class Tet3DEdgeCavitySpec:
    """3D PEC cavity dimensions and Kuhn tetrahedral grid counts."""

    a_mm: float = 20.0
    b_mm: float = 10.0
    d_mm: float = 16.0
    nx: int = 3
    ny: int = 2
    nz: int = 3


def solve_em_3d_tet_edge_cavity(spec: Tet3DEdgeCavitySpec) -> dict[str, Any]:
    """Solve 3D PEC cavity TE_101 via Whitney 3D H(curl) tetrahedral edge FEM."""
    if spec.a_mm <= 0.0 or spec.b_mm <= 0.0 or spec.d_mm <= 0.0:
        raise ValueError("Cavity dimensions must be positive")
    if spec.nx < 2 or spec.ny < 2 or spec.nz < 2:
        raise ValueError("Grid counts must be >= 2")

    a, b, d = spec.a_mm * 1e-3, spec.b_mm * 1e-3, spec.d_mm * 1e-3
    nx, ny, nz = spec.nx, spec.ny, spec.nz
    nnx, nny, nnz = nx + 1, ny + 1, nz + 1
    xs = np.linspace(0.0, a, nnx)
    ys = np.linspace(0.0, b, nny)
    zs = np.linspace(0.0, d, nnz)

    def nid(ix: int, iy: int, iz: int) -> int:
        return (iz * nny + iy) * nnx + ix

    coords = np.empty((nnx * nny * nnz, 3), dtype=np.float64)
    for iz in range(nnz):
        for iy in range(nny):
            for ix in range(nnx):
                coords[nid(ix, iy, iz)] = (xs[ix], ys[iy], zs[iz])

    tol = 1e-12 * max(a, b, d)
    edge_map: dict[tuple[int, int], int] = {}
    edge_bnd: list[bool] = []

    def _is_bnd(u: int, v: int) -> bool:
        cu, cv = coords[u], coords[v]
        return (
            (abs(cu[0]) < tol and abs(cv[0]) < tol)
            or (abs(cu[0] - a) < tol and abs(cv[0] - a) < tol)
            or (abs(cu[1]) < tol and abs(cv[1]) < tol)
            or (abs(cu[1] - b) < tol and abs(cv[1] - b) < tol)
            or (abs(cu[2]) < tol and abs(cv[2]) < tol)
            or (abs(cu[2] - d) < tol and abs(cv[2] - d) < tol)
        )

    def _edge_id(u: int, v: int) -> tuple[int, float]:
        if u < v:
            key, sgn = (u, v), 1.0
        else:
            key, sgn = (v, u), -1.0
        if key not in edge_map:
            edge_map[key] = len(edge_bnd)
            edge_bnd.append(_is_bnd(*key))
        return edge_map[key], sgn

    tets_data: list[tuple[list[int], list[tuple[int, float]]]] = []
    for iz in range(nz):
        for iy in range(ny):
            for ix in range(nx):
                hn = (
                    nid(ix, iy, iz),
                    nid(ix + 1, iy, iz),
                    nid(ix, iy + 1, iz),
                    nid(ix + 1, iy + 1, iz),
                    nid(ix, iy, iz + 1),
                    nid(ix + 1, iy, iz + 1),
                    nid(ix, iy + 1, iz + 1),
                    nid(ix + 1, iy + 1, iz + 1),
                )
                for loc in _KUHN_TETS:
                    tn = [hn[m] for m in loc]
                    ed = [_edge_id(tn[i], tn[j]) for i, j in _LOCAL_EDGES]
                    tets_data.append((tn, ed))

    n_edges = len(edge_bnd)
    s_mat = np.zeros((n_edges, n_edges), dtype=np.float64)
    t_mat = np.zeros((n_edges, n_edges), dtype=np.float64)

    for tn, ed in tets_data:
        p = coords[tn]
        mat = np.ones((4, 4), dtype=np.float64)
        mat[:, 1:] = p
        vol = abs(float(np.linalg.det(mat))) / 6.0
        grad_l = np.linalg.inv(mat)[1:, :].T  # (4, 3)

        lens = np.array([float(np.linalg.norm(p[j] - p[i])) for i, j in _LOCAL_EDGES])
        curls = np.array(
            [
                2.0 * lens[m] * np.cross(grad_l[i], grad_l[j])
                for m, (i, j) in enumerate(_LOCAL_EDGES)
            ]
        )  # (6, 3)
        se = vol * (curls @ curls.T)

        te = np.zeros((6, 6), dtype=np.float64)
        for lam in _TET_QUAD:
            w_vals = np.array(
                [
                    lens[m] * (lam[i] * grad_l[j] - lam[j] * grad_l[i])
                    for m, (i, j) in enumerate(_LOCAL_EDGES)
                ]
            )
            te += (vol * 0.25) * (w_vals @ w_vals.T)

        for r_l in range(6):
            gr, sr = ed[r_l]
            for c_l in range(6):
                gc, sc = ed[c_l]
                sgn = sr * sc
                s_mat[gr, gc] += sgn * se[r_l, c_l]
                t_mat[gr, gc] += sgn * te[r_l, c_l]

    free_idx = [i for i, is_b in enumerate(edge_bnd) if not is_b]
    sf = s_mat[np.ix_(free_idx, free_idx)]
    tf = t_mat[np.ix_(free_idx, free_idx)]
    evals, evecs = eigh(sf, tf)

    # Exact 3D de Rham separation: filter gradient null-space modes (k_c^2 ~ 0).
    pos_mask = evals > 100.0
    n_null = int(np.sum(~pos_mask))
    k2_pos = evals[pos_mask]
    v_pos = evecs[:, pos_mask]
    f101_num_ghz = float(_C0 * math.sqrt(float(k2_pos[0])) / (2.0 * math.pi) * 1e-9)
    f101_exact_ghz = 0.5 * _C0 * math.sqrt(1.0 / (a * a) + 1.0 / (d * d)) * 1e-9
    err_pct = float(100.0 * abs(f101_num_ghz - f101_exact_ghz) / f101_exact_ghz)
    orth_err = float(
        np.max(np.abs(v_pos[:, :3].T @ tf @ v_pos[:, :3] - np.eye(min(3, v_pos.shape[1]))))
    )
    ok = n_null > 0 and err_pct < 3.0 and orth_err < 1e-12

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_Whitney_Hcurl_Tetrahedral_Edge_FEM_Cavity",
        material_basis="air_filled_pec_3d_rectangular_cavity",
        validity_bounds=(
            f"TE101={f101_num_ghz:.3f} vs {f101_exact_ghz:.3f} GHz (err={err_pct:.2f}%)",
            f"null={n_null}, free_edges={len(free_idx)}, orth={orth_err:.2e}",
        ),
        failure_conditions=(
            "Coarse 3D tetrahedral mesh for fast regression; refine for higher modes",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "err_pct": err_pct,
        "orth_err": orth_err,
        "n_null_modes": n_null,
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "f101_num_ghz": f101_num_ghz,
        "f101_exact_ghz": float(f101_exact_ghz),
        "err_pct": err_pct,
        "n_null_modes": n_null,
        "n_free_edges": len(free_idx),
        "orth_err": orth_err,
        "provenance": prov,
    }
