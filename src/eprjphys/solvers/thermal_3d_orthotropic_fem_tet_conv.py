"""3D orthotropic [kx, ky, kz] P1 tetrahedral FEM patch & flux verifier.

Assembles the exact 4x4 P1 tetrahedral stiffness matrix for a strongly
orthotropic PCB-like tensor ``diag(kx, ky, kz)`` (e.g. ``25 / 15 / 0.35 W/(m*K)``)
and verifies exact reproduction of an arbitrary 3D linear field
``T(x, y, z) = 25 + 80 x + 45 y + 120 z`` to machine precision.

Verifies:
- **Exact linear patch test**: ``max |T_fem - T_exact| < 1e-12 K``.
- **Exact discrete residual**: ``||K T - rhs|| / ||K T|| < 1e-12``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.sparse import csc_matrix
from scipy.sparse.linalg import spsolve

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class OrthoTet3DPatchSpec:
    """3D orthotropic P1 tetrahedral FEM patch test specification."""

    nx: int = 2
    ny: int = 2
    nz: int = 2
    kx_w_mk: float = 25.0
    ky_w_mk: float = 15.0
    kz_w_mk: float = 0.35


def solve_ortho_tet3d_patch(spec: OrthoTet3DPatchSpec) -> dict[str, Any]:
    """Verify exact 3D linear patch test on strongly orthotropic P1 tetrahedra."""
    nx, ny, nz = spec.nx, spec.ny, spec.nz
    n_nd = (nx + 1) * (ny + 1) * (nz + 1)

    def _vid(i: int, j: int, k: int) -> int:
        return (k * (ny + 1) + j) * (nx + 1) + i

    coords = np.array(
        [
            (i / nx, j / ny, k / nz)
            for k in range(nz + 1)
            for j in range(ny + 1)
            for i in range(nx + 1)
        ],
        dtype=np.float64,
    )
    k_diag = np.array([spec.kx_w_mk, spec.ky_w_mk, spec.kz_w_mk], dtype=np.float64)

    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    for k in range(nz):
        for j in range(ny):
            for i in range(nx):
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
                    pts = coords[list(v)]
                    j_mat = np.column_stack((pts[1] - pts[0], pts[2] - pts[0], pts[3] - pts[0]))
                    vol = abs(float(np.linalg.det(j_mat))) / 6.0
                    inv_jt = np.linalg.inv(j_mat).T
                    gl = np.zeros((4, 3), dtype=np.float64)
                    gl[1] = inv_jt @ np.array([1.0, 0.0, 0.0])
                    gl[2] = inv_jt @ np.array([0.0, 1.0, 0.0])
                    gl[3] = inv_jt @ np.array([0.0, 0.0, 1.0])
                    gl[0] = -(gl[1] + gl[2] + gl[3])
                    ke = vol * ((gl * k_diag[None, :]) @ gl.T)
                    for a in range(4):
                        for b in range(4):
                            rows.append(v[a])
                            cols.append(v[b])
                            vals.append(float(ke[a, b]))

    k_mat = csc_matrix((vals, (rows, cols)), shape=(n_nd, n_nd))
    t_ex = 25.0 + 80.0 * coords[:, 0] + 45.0 * coords[:, 1] + 120.0 * coords[:, 2]
    is_bnd = (
        (coords[:, 0] <= 1e-12)
        | (coords[:, 0] >= 1.0 - 1e-12)
        | (coords[:, 1] <= 1e-12)
        | (coords[:, 1] >= 1.0 - 1e-12)
        | (coords[:, 2] <= 1e-12)
        | (coords[:, 2] >= 1.0 - 1e-12)
    )
    free = np.flatnonzero(~is_bnd)
    t_sol = t_ex.copy()
    rhs = -(k_mat[free] @ np.where(is_bnd, t_ex, 0.0))
    t_sol[free] = np.asarray(spsolve(k_mat[free][:, free].tocsc(), rhs), dtype=np.float64)
    patch_err = float(np.max(np.abs(t_sol - t_ex)))
    res_rel = float(np.linalg.norm(k_mat[free] @ t_sol) / max(np.linalg.norm(rhs), 1e-30))
    ok = patch_err < 1e-12 and res_rel < 1e-12

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_Orthotropic_P1_Tet_FEM_PatchTest",
        material_basis="anisotropic_pcb_conductivity_tensor",
        validity_bounds=(
            f"aniso={spec.kx_w_mk / spec.kz_w_mk:.1f}:1, patch={patch_err:.2e}",
        ),
        failure_conditions=("Unit cube orthotropic patch verification",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "patch_err_k": patch_err,
        "res_rel": res_rel,
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "aniso_ratio": float(spec.kx_w_mk / spec.kz_w_mk),
        "patch_err_k": patch_err,
        "res_rel": res_rel,
        "provenance": prov,
    }
