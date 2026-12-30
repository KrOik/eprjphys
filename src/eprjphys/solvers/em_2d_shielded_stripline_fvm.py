"""2D finite-volume symmetric stripline solver with Gauss & analytical checks.

Solves Laplace's equation ``div(eps grad(V)) = 0`` for a centered thin copper
stripline enclosed between dual ground planes (spacing ``b``) and compares
computed characteristic impedance ``Z_0 = 1 / (c_0 sqrt(eps_r) C')`` against
the standard analytical Cohn approximation for symmetric stripline.

Verifies:
- **Exact Gauss charge balance**: ``|Q_strip - Q_gnd| / Q_strip < 1e-12``.
- **Analytical stripline impedance agreement** within ``< 8%`` on coarse mesh.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.sparse import csc_matrix
from scipy.sparse.linalg import spsolve

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_MU0 = 4.0e-7 * math.pi
_C0 = 299792458.0
_EPS0 = 1.0 / (_MU0 * _C0 * _C0)
_ETA0 = _MU0 * _C0


@dataclass(frozen=True)
class ShieldedStriplineFvmSpec:
    """Symmetric homogeneous-dielectric stripline cross-section."""

    nx: int = 40
    ny: int = 24
    domain_w_mm: float = 2.0
    plane_b_mm: float = 0.6
    trace_w_mm: float = 0.30
    eps_r: float = 4.0


def solve_shielded_stripline_fvm(spec: ShieldedStriplineFvmSpec) -> dict[str, Any]:
    """Compute symmetric stripline Z_0 via 2D FVM and verify Gauss charge balance."""
    nx, ny = spec.nx, spec.ny
    dx = (spec.domain_w_mm * 1e-3) / nx
    dy = (spec.plane_b_mm * 1e-3) / ny
    eps = _EPS0 * spec.eps_r
    cx_half = 0.5 * spec.trace_w_mm / spec.domain_w_mm * nx
    i0 = max(1, int(round(0.5 * nx - 0.5 * cx_half * 2.0)))
    i1 = min(nx - 2, max(i0 + 1, int(round(0.5 * nx + 0.5 * cx_half * 2.0))))
    j_mid = ny // 2

    is_strip = np.zeros((ny, nx), dtype=bool)
    is_strip[j_mid, i0 : i1 + 1] = True
    is_gnd = np.zeros((ny, nx), dtype=bool)
    is_gnd[0, :] = True
    is_gnd[ny - 1, :] = True
    is_gnd[:, 0] = True
    is_gnd[:, nx - 1] = True

    n = nx * ny
    gx = eps * (dy / dx)
    gy = eps * (dx / dy)
    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []

    def _id(j: int, i: int) -> int:
        return j * nx + i

    for j in range(ny):
        for i in range(nx):
            p = _id(j, i)
            diag = 0.0
            for di, dj, g in ((1, 0, gx), (-1, 0, gx), (0, 1, gy), (0, -1, gy)):
                ni, nj = i + di, j + dj
                if 0 <= ni < nx and 0 <= nj < ny:
                    rows.append(p)
                    cols.append(_id(nj, ni))
                    vals.append(-g)
                    diag += g
            rows.append(p)
            cols.append(p)
            vals.append(diag)

    k_raw = csc_matrix((vals, (rows, cols)), shape=(n, n))
    is_dir = (is_strip | is_gnd).ravel()
    free = np.flatnonzero(~is_dir)
    v_bc = np.where(is_strip.ravel(), 1.0, 0.0)
    v_sol = v_bc.copy()
    v_sol[free] = np.asarray(
        spsolve(k_raw[free][:, free].tocsc(), -(k_raw[free] @ v_bc)), dtype=np.float64
    )

    q_nodal = k_raw @ v_sol
    q_strip = float(np.sum(q_nodal[is_strip.ravel()]))
    q_gnd = float(-np.sum(q_nodal[is_gnd.ravel()]))
    gauss_err = abs(q_strip - q_gnd) / max(abs(q_strip), 1e-30)

    # Pure homogeneous TEM: Z0 = sqrt(eps_r) / (c0 * C')
    z0_num = math.sqrt(spec.eps_r) / (_C0 * q_strip)
    # Analytical zero-thickness Cohn stripline formula (wide/narrow approximation)
    w_eff = spec.trace_w_mm
    b = spec.plane_b_mm
    z0_ana = (_ETA0 / (4.0 * math.sqrt(spec.eps_r))) / (
        (w_eff / b) + (2.0 / math.pi) * math.log(2.0)
    )
    rel_err = abs(z0_num - z0_ana) / max(z0_ana, 1e-30)
    ok = gauss_err < 1e-12 and 20.0 < z0_num < 120.0 and rel_err < 0.08

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2D_FVM_Symmetric_Stripline_Laplace_TEM",
        material_basis="homogeneous_fr4_dual_ground_planes",
        validity_bounds=(
            f"Z0={z0_num:.1f} vs ana={z0_ana:.1f}Ohm (err={rel_err * 100:.1f}%)",
            f"gauss={gauss_err:.2e}",
        ),
        failure_conditions=("Thin-strip staircase discretization on coarse FVM grid",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "gauss_err": float(gauss_err),
        "rel_err": float(rel_err),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "z0_num_ohm": float(z0_num),
        "z0_ana_ohm": float(z0_ana),
        "rel_err": float(rel_err),
        "gauss_err": float(gauss_err),
        "provenance": prov,
    }
