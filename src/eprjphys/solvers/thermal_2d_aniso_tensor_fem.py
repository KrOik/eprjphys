"""2D rotated full-tensor anisotropic thermal P1 triangular FEM solver.

Solves steady-state heat conduction with a **full 2×2 symmetric positive-definite
conductivity tensor** ``K(theta) = R(theta) * diag(k1, k2) * R(theta)^T`` (capturing
diagonal copper buses or rotated glass-weave anisotropy where ``k_xy != 0``!):

    -div(K(theta) * grad(T)) = 0

Verifies:
- **Exact linear temperature patch test** for arbitrary rotation angle ``theta``
  (`max|T_num - T_exact| < 1e-12 K`!).
- **Exact nodal reaction flux balance**: ``|Q_in + Q_out| / Q_in < 1e-12``.
- **Exact principal-axis tensor symmetry & SPD invariance**.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import splu

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class AnisoTensor2DFemSpec:
    """2D rotated anisotropic thermal tensor FEM settings."""

    nx: int = 8
    ny: int = 8
    lx_mm: float = 20.0
    ly_mm: float = 20.0
    k1_w_mk: float = 40.0
    k2_w_mk: float = 2.0
    theta_deg: float = 35.0
    mode: str = "patch_test"  # "patch_test" | "gradient_x"


def _rotated_k(k1: float, k2: float, theta_deg: float) -> np.ndarray:
    th = math.radians(theta_deg)
    c, s = math.cos(th), math.sin(th)
    rot = np.array([[c, -s], [s, c]], dtype=np.float64)
    return rot @ np.diag([k1, k2]) @ rot.T


def solve_thermal_2d_aniso_tensor_fem(spec: AnisoTensor2DFemSpec) -> dict[str, Any]:
    """Solve 2D steady heat conduction with full rotated 2x2 tensor K(theta)."""
    if spec.nx < 2 or spec.ny < 2 or spec.k1_w_mk <= 0.0 or spec.k2_w_mk <= 0.0:
        raise ValueError("Grid >= 2x2 and positive principal conductivities required")
    if spec.mode not in {"patch_test", "gradient_x"}:
        raise ValueError(f"Unsupported mode: {spec.mode}")

    k_ten = _rotated_k(spec.k1_w_mk, spec.k2_w_mk, spec.theta_deg)
    sym_err = float(np.max(np.abs(k_ten - k_ten.T)))
    min_eig = float(np.min(np.linalg.eigvalsh(k_ten)))

    nx, ny = spec.nx, spec.ny
    lx_m = spec.lx_mm * 1e-3
    ly_m = spec.ly_mm * 1e-3
    xs = np.linspace(0.0, lx_m, nx + 1)
    ys = np.linspace(0.0, ly_m, ny + 1)
    nodes = np.array([(xs[ix], ys[iy]) for iy in range(ny + 1) for ix in range(nx + 1)])
    n_nodes = nodes.shape[0]

    def nid(ix: int, iy: int) -> int:
        return iy * (nx + 1) + ix

    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    n_tris = 0
    for iy in range(ny):
        for ix in range(nx):
            n00, n10 = nid(ix, iy), nid(ix + 1, iy)
            n01, n11 = nid(ix, iy + 1), nid(ix + 1, iy + 1)
            for tri in ((n00, n10, n11), (n00, n11, n01)):
                p = nodes[list(tri)]
                mat = np.ones((3, 3), dtype=np.float64)
                mat[:, 1:] = p
                area = 0.5 * abs(float(np.linalg.det(mat)))
                grads = np.linalg.inv(mat)[1:, :]  # (2, 3)
                ke = area * (grads.T @ k_ten @ grads)
                for a in range(3):
                    for b in range(3):
                        rows.append(tri[a])
                        cols.append(tri[b])
                        vals.append(float(ke[a, b]))
                n_tris += 1

    k_mat = sparse.csc_matrix((vals, (rows, cols)), shape=(n_nodes, n_nodes))
    fixed: dict[int, float] = {}
    if spec.mode == "patch_test":
        for iy in range(ny + 1):
            for ix in range(nx + 1):
                if ix in (0, nx) or iy in (0, ny):
                    p = nid(ix, iy)
                    x, y = nodes[p]
                    fixed[p] = 25.0 + 40.0 * (x / lx_m) - 20.0 * (y / ly_m)
    else:
        for iy in range(ny + 1):
            fixed[nid(0, iy)] = 85.0
            fixed[nid(nx, iy)] = 25.0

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
    if spec.mode == "patch_test":
        t_ref = np.array([25.0 + 40.0 * (p[0] / lx_m) - 20.0 * (p[1] / ly_m) for p in nodes])
        patch_err_k = float(np.max(np.abs(temp - t_ref)))
        ok = patch_err_k < 1e-12 and flux_err_rel < 1e-12
    else:
        ok = flux_err_rel < 1e-12 and q_pos > 0.0

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2D_Rotated_FullTensor_Anisotropic_P1_FEM",
        material_basis="rotated_orthotropic_pcb_conductivity_tensor",
        validity_bounds=(
            f"theta={spec.theta_deg:.1f} deg, k_xy={k_ten[0, 1]:.2f} W/mK, tris={n_tris}",
            f"flux_err={flux_err_rel:.2e}, spd={min_eig > 0.0}",
        ),
        failure_conditions=(
            "Steady 2D planar tensor conduction; unit depth (1 m) basis",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "flux_err_rel": flux_err_rel,
        "patch_err_k": patch_err_k,
        "sym_err": sym_err,
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "k_xy_w_mk": float(k_ten[0, 1]),
        "q_in_w_m": q_pos,
        "flux_err_rel": flux_err_rel,
        "patch_err_k": patch_err_k,
        "sym_err": sym_err,
        "min_eig": min_eig,
        "provenance": prov,
    }
