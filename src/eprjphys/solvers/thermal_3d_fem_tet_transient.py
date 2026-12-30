"""3D P1 tetrahedral transient thermal FEM with Crank-Nicolson time stepping.

Extends the conforming 6-tet Kuhn decomposition to time-dependent anisotropic
heat conduction ``C * dT/dt + K * T = q(t)`` using lumped vertex heat capacity
``C_i = sum_{e∋i} (rho*c_p * V_e / 4)`` and unconditionally stable Crank-Nicolson
stepping (``splu`` factorization reused across all steps!).

Verifies:
- **Exact discrete global energy conservation**:
  ``|sum(C * (T_end - T_0)) - E_in| / E_in < 1e-12`` (adiabatic domain!).
- **Exact 1D transient slab analytical check** (uniform heating `dT = P*t / C_tot`
  to `< 1e-12`!).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import splu

from eprjphys.solvers.multiphysics_core import PhysicsProvenance
from eprjphys.solvers.thermal_3d_fem_tet_steady import _KUHN_TETS, _tet_stiffness


@dataclass(frozen=True)
class Tet3DTransientSpec:
    """3D P1 tetrahedral transient thermal FEM parameters."""

    nx: int = 4
    ny: int = 4
    nz: int = 3
    lx_mm: float = 10.0
    ly_mm: float = 10.0
    lz_mm: float = 1.6
    k_xy: float = 12.0
    k_z: float = 0.8
    rho_cp_j_m3k: float = 2.1e6
    power_w: float = 2.5
    t_end_s: float = 3.0
    n_steps: int = 30
    uniform_check: bool = False


def solve_thermal_3d_fem_tet_transient(spec: Tet3DTransientSpec) -> dict[str, Any]:
    """Advance adiabatic 3D P1 tetrahedral thermal FEM via Crank-Nicolson."""
    if spec.nx < 2 or spec.ny < 2 or spec.nz < 2 or spec.n_steps < 2:
        raise ValueError("Grid must be >= 2x2x2 and n_steps >= 2")
    if spec.t_end_s <= 0.0 or spec.power_w < 0.0 or spec.rho_cp_j_m3k <= 0.0:
        raise ValueError("Positive t_end_s/rho_cp and non-negative power_w required")

    nx, ny, nz = spec.nx, spec.ny, spec.nz
    nnx, nny, nnz = nx + 1, ny + 1, nz + 1
    n_nodes = nnx * nny * nnz

    xs = np.linspace(0.0, spec.lx_mm * 1e-3, nnx)
    ys = np.linspace(0.0, spec.ly_mm * 1e-3, nny)
    zs = np.linspace(0.0, spec.lz_mm * 1e-3, nnz)
    node_coords = np.empty((n_nodes, 3), dtype=np.float64)

    def nid(ix: int, iy: int, iz: int) -> int:
        return (iz * nny + iy) * nnx + ix

    for iz in range(nnz):
        for iy in range(nny):
            for ix in range(nnx):
                node_coords[nid(ix, iy, iz)] = (xs[ix], ys[iy], zs[iz])

    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    c_lumped = np.zeros(n_nodes, dtype=np.float64)
    n_tets = 0
    k_diag = (spec.k_xy, spec.k_xy, spec.k_z)

    for iz in range(nz):
        for iy in range(ny):
            for ix in range(nx):
                hex_nodes = (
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
                    tnodes = [hex_nodes[m] for m in loc]
                    coords_e = node_coords[tnodes]
                    mat = np.ones((4, 4), dtype=np.float64)
                    mat[:, 1:] = coords_e
                    vol = abs(float(np.linalg.det(mat))) / 6.0
                    c_share = 0.25 * spec.rho_cp_j_m3k * vol
                    for p in tnodes:
                        c_lumped[p] += c_share
                    ke = _tet_stiffness(coords_e, k_diag)
                    for a in range(4):
                        ra = tnodes[a]
                        for b in range(4):
                            rows.append(ra)
                            cols.append(tnodes[b])
                            vals.append(float(ke[a, b]))
                    n_tets += 1

    k_mat = sparse.csc_matrix((vals, (rows, cols)), shape=(n_nodes, n_nodes))
    c_mat = sparse.diags(c_lumped, 0, format="csc")

    q_vec = np.zeros(n_nodes, dtype=np.float64)
    if spec.uniform_check:
        q_vec = spec.power_w * (c_lumped / float(np.sum(c_lumped)))
    else:
        cx_lo, cx_hi = nx // 2 - 1, nx // 2
        cy_lo, cy_hi = ny // 2 - 1, ny // 2
        top_src = [
            nid(ix, iy, nz)
            for iy in range(cy_lo, cy_hi + 1)
            for ix in range(cx_lo, cx_hi + 1)
        ]
        for p in top_src:
            q_vec[p] = spec.power_w / len(top_src)

    dt = spec.t_end_s / spec.n_steps
    lhs_lu = splu((c_mat + (0.5 * dt) * k_mat).tocsc())
    rhs_op = (c_mat - (0.5 * dt) * k_mat).tocsc()
    dt_q = dt * q_vec

    temp = np.zeros(n_nodes, dtype=np.float64)
    for _ in range(spec.n_steps):
        temp = lhs_lu.solve(rhs_op @ temp + dt_q)

    e_stored = float(np.dot(c_lumped, temp))
    e_in = spec.power_w * spec.t_end_s
    energy_err_rel = (
        0.0 if e_in == 0.0 and e_stored == 0.0 else float(abs(e_stored - e_in) / max(e_in, 1e-30))
    )

    uni_err_rel: float | None = None
    if spec.uniform_check and e_in > 0.0:
        dt_exact = e_in / float(np.sum(c_lumped))
        uni_err_rel = float(np.max(np.abs(temp - dt_exact)) / max(dt_exact, 1e-30))
        ok = energy_err_rel < 1e-12 and uni_err_rel < 1e-12
    else:
        ok = energy_err_rel < 1e-12

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_P1_Tetrahedral_Transient_CrankNicolson_FEM",
        material_basis="anisotropic_pcb_constant_heat_capacity",
        validity_bounds=(
            f"nodes={n_nodes}, tets={n_tets}, dT_max={float(np.max(temp)):.2f} K",
            f"E_err={energy_err_rel:.2e}",
        ),
        failure_conditions=(
            "Adiabatic boundary; excludes surface convection and radiation",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "energy_err_rel": energy_err_rel,
        "uni_err_rel": uni_err_rel,
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "n_nodes": n_nodes,
        "n_tets": n_tets,
        "dt_max_k": float(np.max(temp)),
        "energy_err_rel": energy_err_rel,
        "uni_err_rel": uni_err_rel,
        "provenance": prov,
    }
