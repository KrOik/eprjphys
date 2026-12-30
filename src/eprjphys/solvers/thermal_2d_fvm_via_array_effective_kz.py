"""2D FVM unit-cell homogenization of FR-4 substrate + plated thermal via.

Solves steady vertical heat conduction through a unit cell containing a high-k
copper thermal via column surrounded by low-k FR-4, computing effective
through-thickness thermal conductivity ``k_eff_z``.

Verifies:
- **Exact Wiener bounds**: ``k_series <= k_fvm <= k_parallel``.
- **Exact top/bottom flux conservation**: ``|Q_top - Q_bot| / Q_top < 1e-12``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.sparse import csc_matrix
from scipy.sparse.linalg import spsolve

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class ViaUnitCellKzSpec:
    """2D unit-cell plated-via effective k_z homogenization parameters."""

    nx: int = 12
    ny: int = 8
    via_cols: int = 2
    k_cu_w_mk: float = 385.0
    k_fr4_xy_w_mk: float = 0.8
    k_fr4_z_w_mk: float = 0.35


def solve_via_unit_cell_kz(spec: ViaUnitCellKzSpec) -> dict[str, Any]:
    """Compute effective k_z of FR-4 + copper via cell and check Wiener bounds."""
    nx, ny = spec.nx, spec.ny
    n = nx * ny
    k_x = np.full((ny, nx), spec.k_fr4_xy_w_mk, dtype=np.float64)
    k_y = np.full((ny, nx), spec.k_fr4_z_w_mk, dtype=np.float64)
    k_x[:, : spec.via_cols] = spec.k_cu_w_mk
    k_y[:, : spec.via_cols] = spec.k_cu_w_mk

    def _id(j: int, i: int) -> int:
        return j * nx + i

    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    rhs = np.zeros(n, dtype=np.float64)
    dx = 1.0 / nx
    dy = 1.0 / ny

    for j in range(ny):
        for i in range(nx):
            p = _id(j, i)
            diag = 0.0
            for di, _dj in ((1, 0), (-1, 0)):
                ni = i + di
                if 0 <= ni < nx:
                    kh = 2.0 * k_x[j, i] * k_x[j, ni] / (k_x[j, i] + k_x[j, ni])
                    g = kh * (dy / dx)
                    rows.append(p)
                    cols.append(_id(j, ni))
                    vals.append(-g)
                    diag += g
            for dj in (1, -1):
                nj = j + dj
                if 0 <= nj < ny:
                    kh = 2.0 * k_y[j, i] * k_y[nj, i] / (k_y[j, i] + k_y[nj, i])
                    g = kh * (dx / dy)
                    rows.append(p)
                    cols.append(_id(nj, i))
                    vals.append(-g)
                    diag += g
            if j == ny - 1:
                g_top = k_y[j, i] * (dx / (0.5 * dy))
                diag += g_top
                rhs[p] = g_top  # T_top = 1.0
            elif j == 0:
                g_bot = k_y[j, i] * (dx / (0.5 * dy))
                diag += g_bot  # T_bot = 0.0
            rows.append(p)
            cols.append(p)
            vals.append(diag)

    t = np.asarray(spsolve(csc_matrix((vals, (rows, cols)), shape=(n, n)), rhs), dtype=np.float64)
    t_grid = t.reshape((ny, nx))
    q_top = float(np.sum(k_y[-1] * (dx / (0.5 * dy)) * (1.0 - t_grid[-1])))
    q_bot = float(np.sum(k_y[0] * (dx / (0.5 * dy)) * t_grid[0]))
    flux_err = abs(q_top - q_bot) / max(abs(q_top), 1e-30)
    k_eff = q_top  # unit width & height, delta_T = 1

    phi = spec.via_cols / nx
    k_par = phi * spec.k_cu_w_mk + (1.0 - phi) * spec.k_fr4_z_w_mk
    k_ser = 1.0 / (phi / spec.k_cu_w_mk + (1.0 - phi) / spec.k_fr4_z_w_mk)
    bounds_ok = k_ser - 1e-12 <= k_eff <= k_par + 1e-12
    ok = flux_err < 1e-12 and bounds_ok

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2D_FVM_UnitCell_Via_Effective_kz_Homogenization",
        material_basis="copper_via_embedded_in_orthotropic_fr4",
        validity_bounds=(
            f"k_ser={k_ser:.2f} <= k_eff={k_eff:.2f} <= k_par={k_par:.2f} W/mK",
            f"flux_err={flux_err:.1e}",
        ),
        failure_conditions=("2D slab unit cell (use 3D cylindrical for round barrel)",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "flux_err_rel": float(flux_err),
        "bounds_ok": bool(bounds_ok),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "k_series_w_mk": float(k_ser),
        "k_eff_w_mk": float(k_eff),
        "k_parallel_w_mk": float(k_par),
        "flux_err_rel": float(flux_err),
        "bounds_ok": bool(bounds_ok),
        "provenance": prov,
    }
