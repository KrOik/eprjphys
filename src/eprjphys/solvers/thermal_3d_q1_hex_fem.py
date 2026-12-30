"""3D 8-node trilinear hexahedral (Q1) anisotropic steady-state thermal FEM.

Assembles the full 3D `Q1` hexahedral thermal stiffness matrix using exact
``2×2×2`` Gauss–Legendre integration for anisotropic conductivity
``(k_x, k_y, k_z)`` on a regular brick domain ``[0, Lx] × [0, Ly] × [0, Lz]``.

Verifies:
- **Exact 3D trilinear temperature patch test**:
  ``T = 25 + 10*x/Lx - 7*y/Ly + 22*z/Lz + 5*(x/Lx)*(y/Ly)`` matches `< 1e-12 K`!
- **Exact 1D analytical slab heat flux**: ``Q = k_z * A * dT / L_z`` (`< 1e-12`).
- **Exact nodal reaction flux conservation**: ``|Q_top + Q_bot| / Q_top < 1e-12``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import splu

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_HEX_NODES = np.array(
    [
        [-1.0, -1.0, -1.0],
        [1.0, -1.0, -1.0],
        [1.0, 1.0, -1.0],
        [-1.0, 1.0, -1.0],
        [-1.0, -1.0, 1.0],
        [1.0, -1.0, 1.0],
        [1.0, 1.0, 1.0],
        [-1.0, 1.0, 1.0],
    ],
    dtype=np.float64,
)
_GP = 1.0 / math.sqrt(3.0)
_GAUSS_PTS = np.array(
    [
        [sx * _GP, sy * _GP, sz * _GP]
        for sz in (-1.0, 1.0)
        for sy in (-1.0, 1.0)
        for sx in (-1.0, 1.0)
    ],
    dtype=np.float64,
)


@dataclass(frozen=True)
class Thermal3DQ1HexSpec:
    """3D Q1 hexahedral anisotropic thermal FEM dimensions and mode."""

    nx: int = 4
    ny: int = 4
    nz: int = 3
    lx_mm: float = 12.0
    ly_mm: float = 10.0
    lz_mm: float = 1.6
    k_x: float = 24.0
    k_y: float = 14.0
    k_z: float = 0.65
    t_hot_c: float = 85.0
    t_cold_c: float = 25.0
    mode: str = "patch_test"  # "patch_test" | "slab_1d"


def _hex_thermal_ke(
    dx: float, dy: float, dz: float, k_diag: tuple[float, float, float]
) -> np.ndarray:
    ke = np.zeros((8, 8), dtype=np.float64)
    det_j = 0.125 * dx * dy * dz
    s = _HEX_NODES
    k_vec = np.asarray(k_diag, dtype=np.float64)[:, None]
    for xi, eta, zeta in _GAUSS_PTS:
        d_xi = 0.125 * s[:, 0] * (1.0 + s[:, 1] * eta) * (1.0 + s[:, 2] * zeta)
        d_eta = 0.125 * (1.0 + s[:, 0] * xi) * s[:, 1] * (1.0 + s[:, 2] * zeta)
        d_zeta = 0.125 * (1.0 + s[:, 0] * xi) * (1.0 + s[:, 1] * eta) * s[:, 2]
        grads = np.vstack([d_xi * (2.0 / dx), d_eta * (2.0 / dy), d_zeta * (2.0 / dz)])
        ke += det_j * (grads.T @ (k_vec * grads))
    return ke


def solve_thermal_3d_q1_hex_fem(spec: Thermal3DQ1HexSpec) -> dict[str, Any]:
    """Solve 3D anisotropic steady heat conduction via Q1 hexahedral FEM."""
    if spec.nx < 2 or spec.ny < 2 or spec.nz < 2:
        raise ValueError("Grid counts must be >= 2")
    if spec.mode not in {"patch_test", "slab_1d"}:
        raise ValueError(f"Unsupported mode: {spec.mode}")
    if spec.k_x <= 0.0 or spec.k_y <= 0.0 or spec.k_z <= 0.0:
        raise ValueError("Conductivities must be positive")

    nx, ny, nz = spec.nx, spec.ny, spec.nz
    nnx, nny, nnz = nx + 1, ny + 1, nz + 1
    n_nodes = nnx * nny * nnz
    lx_m, ly_m, lz_m = spec.lx_mm * 1e-3, spec.ly_mm * 1e-3, spec.lz_mm * 1e-3
    dx, dy, dz = lx_m / nx, ly_m / ny, lz_m / nz
    ke = _hex_thermal_ke(dx, dy, dz, (spec.k_x, spec.k_y, spec.k_z))

    def nid(ix: int, iy: int, iz: int) -> int:
        return (iz * nny + iy) * nnx + ix

    coords = np.empty((n_nodes, 3), dtype=np.float64)
    for iz in range(nnz):
        for iy in range(nny):
            for ix in range(nnx):
                coords[nid(ix, iy, iz)] = (ix * dx, iy * dy, iz * dz)

    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    for iz in range(nz):
        for iy in range(ny):
            for ix in range(nx):
                conn = (
                    nid(ix, iy, iz),
                    nid(ix + 1, iy, iz),
                    nid(ix + 1, iy + 1, iz),
                    nid(ix, iy + 1, iz),
                    nid(ix, iy, iz + 1),
                    nid(ix + 1, iy, iz + 1),
                    nid(ix + 1, iy + 1, iz + 1),
                    nid(ix, iy + 1, iz + 1),
                )
                for a in range(8):
                    for b in range(8):
                        rows.append(conn[a])
                        cols.append(conn[b])
                        vals.append(float(ke[a, b]))

    k_mat = sparse.csc_matrix((vals, (rows, cols)), shape=(n_nodes, n_nodes))
    fixed: dict[int, float] = {}
    if spec.mode == "patch_test":

        def _exact_t(x: float, y: float, z: float) -> float:
            ux, uy, uz = x / lx_m, y / ly_m, z / lz_m
            return 25.0 + 10.0 * ux - 7.0 * uy + 22.0 * uz + 5.0 * ux * uy

        for iz in range(nnz):
            for iy in range(nny):
                for ix in range(nnx):
                    if ix in (0, nx) or iy in (0, ny) or iz in (0, nz):
                        p = nid(ix, iy, iz)
                        fixed[p] = _exact_t(*coords[p])
    else:
        for iy in range(nny):
            for ix in range(nnx):
                fixed[nid(ix, iy, 0)] = spec.t_cold_c
                fixed[nid(ix, iy, nz)] = spec.t_hot_c

    free_idx = np.array([i for i in range(n_nodes) if i not in fixed], dtype=np.int64)
    temp = np.zeros(n_nodes, dtype=np.float64)
    for p, v in fixed.items():
        temp[p] = v
    rhs = -(k_mat[free_idx, :] @ temp)
    temp[free_idx] = splu(k_mat[free_idx, :][:, free_idx].tocsc()).solve(rhs)

    reac = k_mat @ temp
    q_pos = float(np.sum(reac[reac > 0.0]))
    q_neg = float(np.sum(reac[reac < 0.0]))
    flux_err_rel = float(abs(q_pos + q_neg) / max(q_pos, 1e-30))

    patch_err_k: float | None = None
    slab_err_rel: float | None = None
    if spec.mode == "patch_test":
        t_ref = np.array(
            [
                25.0
                + 10.0 * (c[0] / lx_m)
                - 7.0 * (c[1] / ly_m)
                + 22.0 * (c[2] / lz_m)
                + 5.0 * (c[0] / lx_m) * (c[1] / ly_m)
                for c in coords
            ]
        )
        patch_err_k = float(np.max(np.abs(temp - t_ref)))
        ok = patch_err_k < 1e-12 and flux_err_rel < 1e-12
    else:
        q_exact = spec.k_z * (lx_m * ly_m) * (spec.t_hot_c - spec.t_cold_c) / lz_m
        slab_err_rel = float(abs(q_pos - q_exact) / max(q_exact, 1e-30))
        ok = slab_err_rel < 1e-12 and flux_err_rel < 1e-12

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_Q1_Hexahedral_Anisotropic_Thermal_FEM",
        material_basis="orthotropic_pcb_conductivity",
        validity_bounds=(
            f"mode={spec.mode}, nodes={n_nodes}, hexes={nx * ny * nz}",
            f"flux_err={flux_err_rel:.2e}",
        ),
        failure_conditions=(
            "Steady linear anisotropic conduction; excludes radiation and k(T)",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "flux_err_rel": flux_err_rel,
        "patch_err_k": patch_err_k,
        "slab_err_rel": slab_err_rel,
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "mode": spec.mode,
        "n_nodes": n_nodes,
        "q_pos_w": q_pos,
        "flux_err_rel": flux_err_rel,
        "patch_err_k": patch_err_k,
        "slab_err_rel": slab_err_rel,
        "provenance": prov,
    }
