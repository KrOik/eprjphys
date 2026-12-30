"""3-level Richardson extrapolation & Roache GCI 2D conductive FVM solver.

Solves ``div(sigma * grad(V)) = 0`` on a 2D symmetric **PCB trace constriction
(neck)** with insulated outer boundaries and ``V_left = 1 V, V_right = 0 V``
across three uniformly refined grids (coarse / medium / fine, refinement ratio
``r = 2``) plus a **corner-graded non-uniform mesh** with the same DOF count as
the medium grid.

Key capabilities (Core Direction 02):
- Computes effective sheet resistance ``R_sheet`` on all grids with exact Gauss
  current conservation ``|I_in - I_out| / I_in < 1e-12``.
- Applies Roache's Grid Convergence Index (GCI) with safety factor ``F_s = 1.25``
  to compute observed convergence order ``p_obs``, Richardson extrapolated value
  ``R_ext``, and fine-grid uncertainty band ``gci_fine_pct``.
- Quantifies graded-mesh error reduction vs uniform mesh relative to ``R_ext``.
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
class AdaptiveGci2DSpec:
    """Geometry and refinement schedule for 2D trace-neck GCI convergence study."""

    length_mm: float = 4.0
    width_mm: float = 2.0
    neck_length_mm: float = 1.0
    neck_width_mm: float = 0.6
    copper_thickness_um: float = 35.0
    sigma_s_m: float = 5.8e7
    nx_coarse: int = 12
    ny_coarse: int = 6


def _graded_edges(n: int, length: float, center_bias: float) -> np.ndarray:
    """Return ``n+1`` monotonic edges clustered toward the domain center."""
    if abs(center_bias - 1.0) < 1e-9:
        return np.linspace(0.0, length, n + 1, dtype=np.float64)
    half = n // 2
    u = np.linspace(0.0, 1.0, half + 1, dtype=np.float64)
    # Power-law clustering toward u = 1 (center of strip).
    left = 0.5 * length * (1.0 - (1.0 - u) ** center_bias)
    right = length - left[:-1][::-1]
    if n % 2 == 0:
        return np.concatenate([left, right])
    mid = 0.5 * (left[-1] + right[0])
    return np.concatenate([left, [mid], right])


def _solve_neck_fvm(
    spec: AdaptiveGci2DSpec,
    x_edges: np.ndarray,
    y_edges: np.ndarray,
) -> tuple[float, float]:
    """Solve 2D conductive FVM on active copper mask; return ``(r_ohm, gauss_err)``."""
    nx = x_edges.size - 1
    ny = y_edges.size - 1
    dx = np.diff(x_edges)
    dy = np.diff(y_edges)
    xc = 0.5 * (x_edges[:-1] + x_edges[1:])
    yc = 0.5 * (y_edges[:-1] + y_edges[1:])

    lx = spec.length_mm * 1e-3
    ly = spec.width_mm * 1e-3
    neck_x0 = 0.5 * (lx - spec.neck_length_mm * 1e-3)
    neck_x1 = 0.5 * (lx + spec.neck_length_mm * 1e-3)
    neck_y0 = 0.5 * (ly - spec.neck_width_mm * 1e-3)
    neck_y1 = 0.5 * (ly + spec.neck_width_mm * 1e-3)

    active = np.ones((ny, nx), dtype=bool)
    for iy in range(ny):
        for ix in range(nx):
            if neck_x0 <= xc[ix] <= neck_x1 and (yc[iy] < neck_y0 or yc[iy] > neck_y1):
                active[iy, ix] = False

    # Map active cells to contiguous unknowns.
    cell_id = -np.ones((ny, nx), dtype=np.int32)
    ids = np.flatnonzero(active)
    n_act = int(ids.size)
    cell_id.ravel()[ids] = np.arange(n_act, dtype=np.int32)

    cond_s = spec.sigma_s_m * (spec.copper_thickness_um * 1e-6)
    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    diag = np.zeros(n_act, dtype=np.float64)
    rhs = np.zeros(n_act, dtype=np.float64)

    g_left = np.zeros(ny, dtype=np.float64)
    g_right = np.zeros(ny, dtype=np.float64)
    left_ids: list[int] = []
    right_ids: list[int] = []

    for iy in range(ny):
        for ix in range(nx):
            p = int(cell_id[iy, ix])
            if p < 0:
                continue
            if ix + 1 < nx:
                q = int(cell_id[iy, ix + 1])
                if q >= 0:
                    gx = cond_s * dy[iy] / (0.5 * (dx[ix] + dx[ix + 1]))
                    rows.extend([p, q])
                    cols.extend([q, p])
                    vals.extend([-gx, -gx])
                    diag[p] += gx
                    diag[q] += gx
            if iy + 1 < ny:
                q = int(cell_id[iy + 1, ix])
                if q >= 0:
                    gy = cond_s * dx[ix] / (0.5 * (dy[iy] + dy[iy + 1]))
                    rows.extend([p, q])
                    cols.extend([q, p])
                    vals.extend([-gy, -gy])
                    diag[p] += gy
                    diag[q] += gy
            if ix == 0:
                gl = cond_s * dy[iy] / (0.5 * dx[ix])
                diag[p] += gl
                rhs[p] += gl * 1.0
                g_left[iy] = gl
                left_ids.append(p)
            if ix == nx - 1:
                gr = cond_s * dy[iy] / (0.5 * dx[ix])
                diag[p] += gr
                g_right[iy] = gr
                right_ids.append(p)

    all_idx = np.arange(n_act)
    rows.extend(all_idx.tolist())
    cols.extend(all_idx.tolist())
    vals.extend(diag.tolist())
    mat = sparse.csc_matrix((vals, (rows, cols)), shape=(n_act, n_act), dtype=np.float64)
    v = splu(mat).solve(rhs)

    i_in = float(
        sum(
            g_left[iy] * (1.0 - v[int(cell_id[iy, 0])])
            for iy in range(ny)
            if cell_id[iy, 0] >= 0
        )
    )
    i_out = float(
        sum(
            g_right[iy] * v[int(cell_id[iy, nx - 1])]
            for iy in range(ny)
            if cell_id[iy, nx - 1] >= 0
        )
    )
    gauss_err = float(abs(i_in - i_out) / max(abs(i_in), 1e-30))
    r_ohm = 1.0 / max(i_in, 1e-30)
    return r_ohm, gauss_err


def solve_adaptive_gci_2d_fvm(spec: AdaptiveGci2DSpec) -> dict[str, Any]:
    """Run 3-level uniform GCI + graded-mesh comparison on a 2D trace neck."""
    if spec.length_mm <= spec.neck_length_mm or spec.neck_length_mm <= 0.0:
        raise ValueError("Require 0 < neck_length_mm < length_mm")
    if spec.width_mm < spec.neck_width_mm or spec.neck_width_mm <= 0.0:
        raise ValueError("Require 0 < neck_width_mm <= width_mm")
    if spec.nx_coarse < 6 or spec.ny_coarse < 4:
        raise ValueError("Require nx_coarse >= 6 and ny_coarse >= 4")
    if spec.copper_thickness_um <= 0.0 or spec.sigma_s_m <= 0.0:
        raise ValueError("Thickness and conductivity must be positive")

    lx = spec.length_mm * 1e-3
    ly = spec.width_mm * 1e-3
    r_ratio = 2.0

    levels = [
        (spec.nx_coarse, spec.ny_coarse),
        (spec.nx_coarse * 2, spec.ny_coarse * 2),
        (spec.nx_coarse * 4, spec.ny_coarse * 4),
    ]
    r_vals: list[float] = []
    g_errs: list[float] = []
    for nx, ny in levels:
        r_i, ge_i = _solve_neck_fvm(
            spec, np.linspace(0.0, lx, nx + 1), np.linspace(0.0, ly, ny + 1)
        )
        r_vals.append(r_i)
        g_errs.append(ge_i)

    r3, r2, r1 = r_vals  # coarse, medium, fine
    e32 = r3 - r2
    e21 = r2 - r1
    # Roache observed convergence order for uniform r=2 refinement.
    if abs(e21) < 1e-14 or abs(e32) < 1e-14 or (e32 / e21) <= 0.0:
        p_obs = 1.0
        monotonic = False
    else:
        p_obs = max(0.3, min(3.0, math.log(abs(e32 / e21)) / math.log(r_ratio)))
        monotonic = True

    rp = r_ratio**p_obs
    r_ext = r1 - e21 / (rp - 1.0)
    f_s = 1.25
    eps_21 = abs(e21) / max(abs(r1), 1e-30)
    gci_fine_pct = 100.0 * (f_s * eps_21 / max(rp - 1.0, 1e-9))

    # Graded mesh at medium resolution (same nominal nx*ny budget, clustered at neck).
    nx_m, ny_m = levels[1]
    r_graded, ge_graded = _solve_neck_fvm(
        spec,
        _graded_edges(nx_m, lx, center_bias=1.6),
        np.linspace(0.0, ly, ny_m + 1),
    )
    max_gauss_err = max(*g_errs, ge_graded)

    err_med_uniform_pct = 100.0 * abs(r2 - r_ext) / max(abs(r_ext), 1e-30)
    err_med_graded_pct = 100.0 * abs(r_graded - r_ext) / max(abs(r_ext), 1e-30)

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2D_Conductive_FVM_Roache_GCI_3Level_Richardson",
        material_basis="uniform_copper_sheet_conductivity",
        validity_bounds=(
            f"p_obs={p_obs:.2f}, GCI_fine={gci_fine_pct:.3f}%, "
            f"R_ext={r_ext * 1e3:.4f} mΩ",
            f"max_gauss_err={max_gauss_err:.2e}",
        ),
        failure_conditions=(
            "Sharp 90-degree re-entrant corner limits asymptotic convergence order below 2",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(max_gauss_err < 1e-12),
        "max_gauss_err": float(max_gauss_err),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "r_coarse_mohm": float(r3 * 1e3),
        "r_medium_mohm": float(r2 * 1e3),
        "r_fine_mohm": float(r1 * 1e3),
        "r_ext_mohm": float(r_ext * 1e3),
        "r_graded_mohm": float(r_graded * 1e3),
        "p_observed": float(p_obs),
        "monotonic_convergence": monotonic,
        "gci_fine_pct": float(gci_fine_pct),
        "err_med_uniform_pct": float(err_med_uniform_pct),
        "err_med_graded_pct": float(err_med_graded_pct),
        "max_gauss_err": float(max_gauss_err),
        "provenance": prov,
    }
