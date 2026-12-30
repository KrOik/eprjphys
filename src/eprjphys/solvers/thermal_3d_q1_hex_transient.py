"""3D Q1 hexahedral transient anisotropic thermal FEM (Crank-Nicolson).

Extends the 8-node trilinear hexahedral (``Q1``) thermal stiffness matrix to
adiabatic transient heat conduction ``C * dT/dt + K * T = q`` using lumped
nodal heat capacity ``C_i = sum_{e∋i} (rho*c_p * V_e / 8)`` and unconditionally
stable Crank–Nicolson stepping with reused sparse ``splu`` factorization.

Verifies:
- **Exact discrete global energy conservation**: ``< 1e-12``.
- **Exact uniform volumetric heating limit**: ``dT == P*t / C_tot`` (`< 1e-12`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import splu

from eprjphys.solvers.multiphysics_core import PhysicsProvenance
from eprjphys.solvers.thermal_3d_q1_hex_fem import _hex_thermal_ke


@dataclass(frozen=True)
class Q1HexTransientSpec:
    """3D Q1 hexahedral transient thermal FEM settings."""

    nx: int = 4
    ny: int = 4
    nz: int = 3
    lx_mm: float = 10.0
    ly_mm: float = 10.0
    lz_mm: float = 1.6
    k_x: float = 18.0
    k_y: float = 12.0
    k_z: float = 0.8
    rho_cp: float = 2.0e6
    power_w: float = 3.0
    t_end_s: float = 4.0
    n_steps: int = 25
    uniform_check: bool = True


def solve_thermal_3d_q1_hex_transient(spec: Q1HexTransientSpec) -> dict[str, Any]:
    """Advance adiabatic 3D Q1 hex transient thermal FEM via Crank-Nicolson."""
    if spec.nx < 2 or spec.ny < 2 or spec.nz < 2 or spec.n_steps < 2:
        raise ValueError("Grid >= 2x2x2 and n_steps >= 2 required")
    if spec.t_end_s <= 0.0 or spec.power_w < 0.0 or spec.rho_cp <= 0.0:
        raise ValueError("Positive t_end_s/rho_cp and non-negative power_w required")

    nx, ny, nz = spec.nx, spec.ny, spec.nz
    nnx, nny, nnz = nx + 1, ny + 1, nz + 1
    n_nodes = nnx * nny * nnz
    dx = (spec.lx_mm * 1e-3) / nx
    dy = (spec.ly_mm * 1e-3) / ny
    dz = (spec.lz_mm * 1e-3) / nz
    ke = _hex_thermal_ke(dx, dy, dz, (spec.k_x, spec.k_y, spec.k_z))
    c_share = spec.rho_cp * dx * dy * dz / 8.0

    def nid(ix: int, iy: int, iz: int) -> int:
        return (iz * nny + iy) * nnx + ix

    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    c_lumped = np.zeros(n_nodes, dtype=np.float64)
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
                    c_lumped[conn[a]] += c_share
                    for b in range(8):
                        rows.append(conn[a])
                        cols.append(conn[b])
                        vals.append(float(ke[a, b]))

    k_mat = sparse.csc_matrix((vals, (rows, cols)), shape=(n_nodes, n_nodes))
    c_mat = sparse.diags(c_lumped, 0, format="csc")

    if spec.uniform_check:
        q_vec = spec.power_w * (c_lumped / float(np.sum(c_lumped)))
    else:
        q_vec = np.zeros(n_nodes, dtype=np.float64)
        q_vec[nid(nx // 2, ny // 2, nz)] = spec.power_w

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
        governing_equation="3D_Q1_Hex_Transient_CrankNicolson_FEM",
        material_basis="orthotropic_pcb_constant_heat_capacity",
        validity_bounds=(
            f"nodes={n_nodes}, dT_max={float(np.max(temp)):.2f} K",
            f"E_err={energy_err_rel:.2e}",
        ),
        failure_conditions=(
            "Adiabatic boundary; excludes convection and radiation",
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
        "dt_max_k": float(np.max(temp)),
        "energy_err_rel": energy_err_rel,
        "uni_err_rel": uni_err_rel,
        "provenance": prov,
    }
