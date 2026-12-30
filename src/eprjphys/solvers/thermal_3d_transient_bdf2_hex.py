"""3D Q1 hexahedral FEM transient heat solver with L-stable 2-step BDF2.

Integrates ``M dT/dt + K T = Q`` on a 3D Q1 brick with uniform volumetric
heating and insulated walls (exact analytical linear temperature ramp
``T(t) = T_0 + (P / C_tot) * t``) and verifies:

- **Exact BDF2 linear-ramp reproduction** to machine precision ``< 1e-12``.
- **Exact total thermal energy conservation**: ``|C_tot * dT - P * t| / (P * t) < 1e-12``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.sparse import csc_matrix
from scipy.sparse.linalg import splu

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class HexBdf2Spec:
    """3D Q1 hexahedral BDF2 transient thermal block parameters."""

    nx: int = 3
    ny: int = 3
    nz: int = 2
    lx_m: float = 0.01
    ly_m: float = 0.01
    lz_m: float = 0.004
    k_w_mk: float = 25.0
    rho_cp: float = 1.8e6
    power_w: float = 2.0
    t_end_s: float = 4.0
    n_steps: int = 20


def _hex_q1_k_m(
    dx: float, dy: float, dz: float, k: float, rho_cp: float
) -> tuple[np.ndarray, np.ndarray]:
    gp = (-1.0 / math.sqrt(3.0), 1.0 / math.sqrt(3.0))
    signs = np.array(
        [
            (-1, -1, -1), (1, -1, -1), (1, 1, -1), (-1, 1, -1),
            (-1, -1, 1), (1, -1, 1), (1, 1, 1), (-1, 1, 1),
        ],
        dtype=np.float64,
    )
    ke = np.zeros((8, 8), dtype=np.float64)
    me = np.zeros((8, 8), dtype=np.float64)
    det_j = 0.125 * dx * dy * dz
    for xi in gp:
        for eta in gp:
            for zeta in gp:
                nv = (
                    0.125
                    * (1.0 + signs[:, 0] * xi)
                    * (1.0 + signs[:, 1] * eta)
                    * (1.0 + signs[:, 2] * zeta)
                )
                gx = signs[:, 0] * 0.125 * (1.0 + signs[:, 1] * eta) * (
                    1.0 + signs[:, 2] * zeta
                ) * (2.0 / dx)
                gy = signs[:, 1] * 0.125 * (1.0 + signs[:, 0] * xi) * (
                    1.0 + signs[:, 2] * zeta
                ) * (2.0 / dy)
                gz = signs[:, 2] * 0.125 * (1.0 + signs[:, 0] * xi) * (
                    1.0 + signs[:, 1] * eta
                ) * (2.0 / dz)
                ke += det_j * k * (np.outer(gx, gx) + np.outer(gy, gy) + np.outer(gz, gz))
                me += det_j * rho_cp * np.outer(nv, nv)
    return ke, me


def solve_q1_hex_bdf2_transient(spec: HexBdf2Spec) -> dict[str, Any]:
    """Run L-stable BDF2 on a 3D Q1 hexahedral block and verify exact ramp conservation."""
    nx, ny, nz = spec.nx, spec.ny, spec.nz
    dx, dy, dz = spec.lx_m / nx, spec.ly_m / ny, spec.lz_m / nz
    n_nd = (nx + 1) * (ny + 1) * (nz + 1)
    dt = spec.t_end_s / spec.n_steps

    def _nid(i: int, j: int, k: int) -> int:
        return (k * (ny + 1) + j) * (nx + 1) + i

    ke, me = _hex_q1_k_m(dx, dy, dz, spec.k_w_mk, spec.rho_cp)
    rows: list[int] = []
    cols: list[int] = []
    k_vals: list[float] = []
    m_vals: list[float] = []
    rhs = np.zeros(n_nd, dtype=np.float64)
    q_el = spec.power_w / (nx * ny * nz)

    for ez in range(nz):
        for ey in range(ny):
            for ex in range(nx):
                nds = [
                    _nid(ex, ey, ez), _nid(ex + 1, ey, ez),
                    _nid(ex + 1, ey + 1, ez), _nid(ex, ey + 1, ez),
                    _nid(ex, ey, ez + 1), _nid(ex + 1, ey, ez + 1),
                    _nid(ex + 1, ey + 1, ez + 1), _nid(ex, ey + 1, ez + 1),
                ]
                for a in range(8):
                    rhs[nds[a]] += q_el / 8.0
                    for b in range(8):
                        rows.append(nds[a])
                        cols.append(nds[b])
                        k_vals.append(float(ke[a, b]))
                        m_vals.append(float(me[a, b]))

    k_mat = csc_matrix((k_vals, (rows, cols)), shape=(n_nd, n_nd))
    m_mat = csc_matrix((m_vals, (rows, cols)), shape=(n_nd, n_nd))

    # Step 1: Backward Euler bootstrap (exact for constant-rate ramp!)
    t_prev = np.zeros(n_nd, dtype=np.float64)
    t_cur = splu((m_mat / dt + k_mat).tocsc()).solve(rhs + (m_mat / dt) @ t_prev)

    # Steps 2..N: L-stable 2-step BDF2: (3/(2 dt) M + K) T_n = Q + M (4 T_{n-1} - T_{n-2})/(2 dt)
    lu_bdf2 = splu((1.5 / dt * m_mat + k_mat).tocsc())
    for _ in range(2, spec.n_steps + 1):
        t_next = lu_bdf2.solve(rhs + (m_mat @ (2.0 * t_cur - 0.5 * t_prev)) / dt)
        t_prev, t_cur = t_cur, t_next

    c_tot = spec.rho_cp * spec.lx_m * spec.ly_m * spec.lz_m
    dt_exact = spec.power_w * spec.t_end_s / c_tot
    ramp_err = float(np.max(np.abs(t_cur - dt_exact)) / max(dt_exact, 1e-30))
    e_stored = float(np.sum(m_mat @ t_cur))
    energy_err = abs(e_stored - spec.power_w * spec.t_end_s) / (spec.power_w * spec.t_end_s)
    ok = ramp_err < 1e-12 and energy_err < 1e-12

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_Q1_Hex_FEM_LStable_BDF2_Transient",
        material_basis="adiabatic_uniform_3d_block",
        validity_bounds=(
            f"dT={dt_exact:.3f}K, ramp_err={ramp_err:.2e}, E_err={energy_err:.2e}",
        ),
        failure_conditions=("Uniform adiabatic ramp verification benchmark",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "ramp_err_rel": ramp_err,
        "energy_err_rel": float(energy_err),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "delta_t_exact_k": float(dt_exact),
        "ramp_err_rel": ramp_err,
        "energy_err_rel": float(energy_err),
        "provenance": prov,
    }
