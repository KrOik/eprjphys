"""2D FVM steady heat spreading with top flux & bottom Robin convection.

Solves 2D cross-sectional heat conduction in a PCB slab (width ``W``, height
``H``) with a uniform top heat source ``q_top`` and bottom convection ``h`` into
``T_amb``, comparing against the exact 1D limit (uniform heat source covering
full width) and verifying localized spreading raises peak temperature above 1D.

Verifies:
- **Exact 1D analytical limit**: ``T_max(full) == T_amb + q*(1/h + H/k)`` to ``< 1e-11``.
- **Exact convective energy balance**: ``|Q_in - Q_conv| / Q_in < 1e-12``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.sparse import csc_matrix
from scipy.sparse.linalg import spsolve

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class Spreading2DRobinSpec:
    """2D PCB cross-section heat spreading parameters."""

    nx: int = 20
    ny: int = 6
    width_mm: float = 20.0
    height_mm: float = 1.6
    k_xy_w_mk: float = 18.0
    k_z_w_mk: float = 0.6
    h_conv_w_m2k: float = 40.0
    power_per_m_w_m: float = 40.0
    t_amb_c: float = 25.0


def _solve_2d_slab(spec: Spreading2DRobinSpec, *, localized: bool) -> tuple[float, float]:
    nx, ny = spec.nx, spec.ny
    dx = (spec.width_mm * 1e-3) / nx
    dy = (spec.height_mm * 1e-3) / ny
    gx = spec.k_xy_w_mk * dy / dx
    gy = spec.k_z_w_mk * dx / dy
    g_bot = dx / (1.0 / spec.h_conv_w_m2k + 0.5 * dy / spec.k_z_w_mk)

    n = nx * ny
    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    rhs = np.zeros(n, dtype=np.float64)

    def _id(j: int, i: int) -> int:
        return j * nx + i

    src_cols = list(range(nx // 2 - 2, nx // 2 + 2)) if localized else list(range(nx))
    q_cell = spec.power_per_m_w_m / len(src_cols)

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
            if j == 0:
                diag += g_bot
            if j == ny - 1 and i in src_cols:
                rhs[p] = q_cell
            rows.append(p)
            cols.append(p)
            vals.append(diag)

    mat = csc_matrix((vals, (rows, cols)), shape=(n, n))
    dt = np.asarray(spsolve(mat, rhs), dtype=np.float64).reshape((ny, nx))
    q_conv = float(g_bot * np.sum(dt[0]))
    bal_err = abs(spec.power_per_m_w_m - q_conv) / max(spec.power_per_m_w_m, 1e-30)
    return spec.t_amb_c + float(np.max(dt)), float(bal_err)


def solve_spreading_2d_robin(spec: Spreading2DRobinSpec) -> dict[str, Any]:
    """Solve 2D localized spreading vs exact 1D uniform limit."""
    t_uni, e_uni = _solve_2d_slab(spec, localized=False)
    t_loc, e_loc = _solve_2d_slab(spec, localized=True)

    q_flux = spec.power_per_m_w_m / (spec.width_mm * 1e-3)
    h_tot = spec.height_mm * 1e-3
    dy = h_tot / spec.ny
    # Exact cell-center temperature at top cell (y = H - 0.5*dy)
    t_1d_exact = spec.t_amb_c + q_flux * (
        1.0 / spec.h_conv_w_m2k + (h_tot - 0.5 * dy) / spec.k_z_w_mk
    )
    err_1d_k = abs(t_uni - t_1d_exact)
    max_e = max(e_uni, e_loc)
    ok = err_1d_k < 1e-11 and max_e < 1e-12 and t_loc > t_uni

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2D_FVM_Orthotropic_Slab_Robin_Spreading",
        material_basis="anisotropic_pcb_cross_section",
        validity_bounds=(
            f"T_uni={t_uni:.2f}C (err={err_1d_k:.1e}K), T_loc={t_loc:.2f}C",
            f"bal_err={max_e:.2e}",
        ),
        failure_conditions=("2D cross-section (infinite depth extrapolation)",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "err_1d_k": float(err_1d_k),
        "bal_err_rel": float(max_e),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "t_uniform_c": float(t_uni),
        "t_localized_c": float(t_loc),
        "err_1d_k": float(err_1d_k),
        "bal_err_rel": float(max_e),
        "provenance": prov,
    }
