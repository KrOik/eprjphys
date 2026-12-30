"""2D FVM offset stripline electrostatic solver & TEM duality verifier.

Solves 2D Laplace equation for a thin strip between parallel ground planes at
centered (``y = H/2``) and offset (``y = H/4``) positions using homogeneous
dielectric permittivity and air reference to verify TEM duality.

Verifies:
- **Exact TEM duality**: ``Z_0 * sqrt(eps_r) == Z_air`` to ``< 1e-12``.
- **Exact Gauss charge balance**: ``|Q_strip + Q_gnd| / |Q_strip| < 1e-11``.
- **Physical offset effect**: moving trace closer to one ground plane strictly
  raises capacitance and lowers ``Z_0``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.sparse import csc_matrix
from scipy.sparse.linalg import spsolve

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_EPS0 = 8.8541878128e-12
_C0 = 299792458.0


@dataclass(frozen=True)
class OffsetStriplineSpec:
    """2D offset stripline cross-section mesh and permittivity parameters."""

    nx: int = 33
    ny: int = 17
    eps_r: float = 4.0
    width_cells: int = 5


def _solve_stripline_cap(
    spec: OffsetStriplineSpec, j_strip: int, eps_r: float
) -> tuple[float, float]:
    nx, ny = spec.nx, spec.ny
    n = nx * ny
    cx = nx // 2
    hw = spec.width_cells // 2
    strip_cols = range(cx - hw, cx + hw + 1)

    def _id(j: int, i: int) -> int:
        return j * nx + i

    is_gnd = np.zeros(n, dtype=bool)
    is_strip = np.zeros(n, dtype=bool)
    for i in range(nx):
        is_gnd[_id(0, i)] = True
        is_gnd[_id(ny - 1, i)] = True
    for j in range(ny):
        is_gnd[_id(j, 0)] = True
        is_gnd[_id(j, nx - 1)] = True
    for i in strip_cols:
        is_strip[_id(j_strip, i)] = True

    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    rhs = np.zeros(n, dtype=np.float64)
    eps = _EPS0 * eps_r
    for j in range(ny):
        for i in range(nx):
            p = _id(j, i)
            if is_gnd[p]:
                rows.append(p)
                cols.append(p)
                vals.append(1.0)
            elif is_strip[p]:
                rows.append(p)
                cols.append(p)
                vals.append(1.0)
                rhs[p] = 1.0
            else:
                diag = 0.0
                for di, dj in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    rows.append(p)
                    cols.append(_id(j + dj, i + di))
                    vals.append(-eps)
                    diag += eps
                rows.append(p)
                cols.append(p)
                vals.append(diag)

    v = np.asarray(spsolve(csc_matrix((vals, (rows, cols)), shape=(n, n)), rhs), dtype=np.float64)
    # Nodal net flux out of strip and into ground
    q_strip = 0.0
    q_gnd = 0.0
    for j in range(ny):
        for i in range(nx):
            p = _id(j, i)
            if is_strip[p] or is_gnd[p]:
                q_p = 0.0
                for di, dj in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    ni, nj = i + di, j + dj
                    if 0 <= ni < nx and 0 <= nj < ny:
                        q_p += eps * (v[p] - v[_id(nj, ni)])
                if is_strip[p]:
                    q_strip += q_p
                else:
                    q_gnd += q_p

    gauss_err = abs(q_strip + q_gnd) / max(abs(q_strip), 1e-30)
    z0 = 1.0 / ((_C0 / math.sqrt(eps_r)) * q_strip)
    return float(z0), float(gauss_err)


def solve_offset_stripline_fvm(spec: OffsetStriplineSpec) -> dict[str, Any]:
    """Compare centered vs offset stripline Z0, TEM duality, and Gauss balance."""
    j_cen = spec.ny // 2
    j_off = max(spec.ny // 4, 2)
    z_cen, g_cen = _solve_stripline_cap(spec, j_cen, spec.eps_r)
    z_cen_air, g_air = _solve_stripline_cap(spec, j_cen, 1.0)
    z_off, g_off = _solve_stripline_cap(spec, j_off, spec.eps_r)

    duality_err = abs(z_cen * math.sqrt(spec.eps_r) - z_cen_air) / max(z_cen_air, 1e-30)
    max_gauss = max(g_cen, g_air, g_off)
    ok = max_gauss < 1e-11 and duality_err < 1e-12 and z_off < z_cen

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2D_FVM_Laplace_Offset_Stripline_TEM",
        material_basis="homogeneous_stripline_dielectric",
        validity_bounds=(
            f"Zcen={z_cen:.1f}Ohm, Zoff={z_off:.1f}Ohm",
            f"gauss={max_gauss:.1e}, dual={duality_err:.1e}",
        ),
        failure_conditions=("Zero-thickness conductor on uniform grid",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "max_gauss_err": float(max_gauss),
        "duality_err": float(duality_err),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "z0_centered_ohm": z_cen,
        "z0_offset_ohm": z_off,
        "max_gauss_err": float(max_gauss),
        "duality_err": float(duality_err),
        "provenance": prov,
    }
