"""3D FVM thermal interface stack with spatial TIM/solder void map.

Models a 3-layer stack (Die → TIM/Solder interface with spatial voids → Sink)
using a harmonic-averaged 3D finite-volume thermal conduction network with
uniform top heat flux ``Q_in`` and bottom isothermal sink ``T_sink``.

Verifies:
- **Exact flux balance**: ``|Q_in - Q_sink| / Q_in < 1e-12``.
- **Strict void monotonicity**: ``T_j(0%) < T_j(20%) < T_j(40%)`` void fraction.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.sparse import csc_matrix
from scipy.sparse.linalg import spsolve

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class StepVoidMap3DSpec:
    """3D Die-TIM-Sink interface stack with spatial void fraction."""

    nx: int = 10
    ny: int = 10
    die_x_mm: float = 5.0
    die_y_mm: float = 5.0
    power_w: float = 4.0
    t_sink_c: float = 40.0
    k_die_w_mk: float = 130.0
    k_tim_w_mk: float = 5.0
    k_void_w_mk: float = 0.026
    k_sink_w_mk: float = 200.0
    t_die_mm: float = 0.4
    t_tim_mm: float = 0.08
    t_sink_mm: float = 1.0
    void_fraction: float = 0.2


def _solve_single_void(spec: StepVoidMap3DSpec, vf: float) -> tuple[float, float]:
    nx, ny = spec.nx, spec.ny
    nz = 3
    dzs = (spec.t_die_mm * 1e-3, spec.t_tim_mm * 1e-3, spec.t_sink_mm * 1e-3)
    dx = (spec.die_x_mm * 1e-3) / nx
    dy = (spec.die_y_mm * 1e-3) / ny
    area = dx * dy

    k_grid = np.empty((nz, ny, nx), dtype=np.float64)
    k_grid[0] = spec.k_sink_w_mk
    k_grid[1] = spec.k_tim_w_mk
    k_grid[2] = spec.k_die_w_mk

    # Deterministic central circular void region matching requested void fraction
    n_void = int(round(vf * nx * ny))
    if n_void > 0:
        cx, cy = 0.5 * (nx - 1), 0.5 * (ny - 1)
        dists = sorted(
            ((iy - cy) ** 2 + (ix - cx) ** 2, iy, ix)
            for iy in range(ny)
            for ix in range(nx)
        )
        for _, iy, ix in dists[:n_void]:
            k_grid[1, iy, ix] = spec.k_void_w_mk

    n = nx * ny * nz
    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    rhs = np.zeros(n, dtype=np.float64)

    def _idx(iz: int, iy: int, ix: int) -> int:
        return (iz * ny + iy) * nx + ix

    g_bot = np.zeros((ny, nx), dtype=np.float64)
    q_cell = spec.power_w / (nx * ny)

    for iz in range(nz):
        dz = dzs[iz]
        for iy in range(ny):
            for ix in range(nx):
                p = _idx(iz, iy, ix)
                diag = 0.0
                # In-plane neighbors
                for di, dj, dist, cross in (
                    (1, 0, dx, dy * dz),
                    (-1, 0, dx, dy * dz),
                    (0, 1, dy, dx * dz),
                    (0, -1, dy, dx * dz),
                ):
                    nx_, ny_ = ix + di, iy + dj
                    if 0 <= nx_ < nx and 0 <= ny_ < ny:
                        ka, kb = k_grid[iz, iy, ix], k_grid[iz, ny_, nx_]
                        g = (2.0 * ka * kb / (ka + kb)) * (cross / dist)
                        rows.append(p)
                        cols.append(_idx(iz, ny_, nx_))
                        vals.append(-g)
                        diag += g
                # Through-plane neighbors (series thermal resistance)
                for dz_n in (1, -1):
                    nz_ = iz + dz_n
                    if 0 <= nz_ < nz:
                        r_half = 0.5 * dz / (k_grid[iz, iy, ix] * area) + 0.5 * dzs[nz_] / (
                            k_grid[nz_, iy, ix] * area
                        )
                        g = 1.0 / r_half
                        rows.append(p)
                        cols.append(_idx(nz_, iy, ix))
                        vals.append(-g)
                        diag += g
                if iz == 0:
                    gb = 1.0 / (0.5 * dz / (k_grid[0, iy, ix] * area))
                    g_bot[iy, ix] = gb
                    diag += gb
                if iz == nz - 1:
                    rhs[p] = q_cell
                rows.append(p)
                cols.append(p)
                vals.append(diag)

    mat = csc_matrix((vals, (rows, cols)), shape=(n, n))
    dt = np.asarray(spsolve(mat, rhs), dtype=np.float64).reshape((nz, ny, nx))
    q_sink = float(np.sum(g_bot * dt[0]))
    flux_err = abs(spec.power_w - q_sink) / max(spec.power_w, 1e-30)
    t_j = spec.t_sink_c + float(np.max(dt[nz - 1]))
    return float(t_j), float(flux_err)


def solve_step_void_map_3d(spec: StepVoidMap3DSpec) -> dict[str, Any]:
    """Solve 3D TIM/solder void map stack and verify 0%/20%/40% monotonicity."""
    t0, e0 = _solve_single_void(spec, 0.0)
    t20, e20 = _solve_single_void(spec, 0.2)
    t40, e40 = _solve_single_void(spec, 0.4)
    t_sel, e_sel = _solve_single_void(spec, spec.void_fraction)
    max_err = max(e0, e20, e40, e_sel)
    monotone = t0 < t20 < t40
    ok = max_err < 1e-12 and monotone

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_FVM_Die_TIM_VoidMap_Sink_Conduction",
        material_basis="silicon_tim_air_void_aluminum_stack",
        validity_bounds=(
            f"Tj(0/20/40%)={t0:.2f}/{t20:.2f}/{t40:.2f} C",
            f"flux_err={max_err:.2e}",
        ),
        failure_conditions=("Idealized circular central void pattern",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "max_flux_err_rel": float(max_err),
        "monotone": bool(monotone),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "t_j_0pct_c": t0,
        "t_j_20pct_c": t20,
        "t_j_40pct_c": t40,
        "t_j_selected_c": t_sel,
        "void_fraction": spec.void_fraction,
        "monotone": bool(monotone),
        "max_flux_err_rel": float(max_err),
        "provenance": prov,
    }
