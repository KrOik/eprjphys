"""2D FVM Laplace current crowding around a 90-degree copper bend vs 45-deg miter.

Solves steady DC conduction ``div(sigma grad(V)) = 0`` on an L-shaped copper
trace corner and compares the sharp 90° inner corner against a 45° chamfered
mitered corner.

Verifies:
- **Exact KCL conservation**: ``|I_in - I_out| / I_in < 1e-12``.
- **Physical corner crowding relief**: chamfered miter lowers peak current
  density crowding relative to the sharp 90° inner corner.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.sparse import csc_matrix
from scipy.sparse.linalg import spsolve

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class CopperBendSpec:
    """Grid and electrical parameters for L-shaped copper bend comparison."""

    n_grid: int = 24
    trace_cells: int = 8
    miter_cells: int = 4
    v_drive_v: float = 0.01
    sigma_s_m: float = 5.8e7
    thickness_m: float = 35e-6


def _solve_bend(spec: CopperBendSpec, *, miter: int) -> tuple[float, float, float]:
    n = spec.n_grid
    w = spec.trace_cells
    # L-shape mask: horizontal bottom arm (y < w) OR vertical left arm (x < w)
    mask = np.zeros((n, n), dtype=bool)
    mask[:w, :] = True
    mask[:, :w] = True
    if miter > 0:
        # Add 45-degree chamfer triangle filling inner corner (x >= w, y >= w, x+y < 2w+miter)
        for y in range(w, n):
            for x in range(w, n):
                if (x - w) + (y - w) < miter:
                    mask[y, x] = True

    active_pts = [(y, x) for y in range(n) for x in range(n) if mask[y, x]]
    id_map = {pt: i for i, pt in enumerate(active_pts)}
    m = len(active_pts)

    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    g = spec.sigma_s_m * spec.thickness_m

    for y, x in active_pts:
        p = id_map[(y, x)]
        diag = 0.0
        for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            ny_, nx_ = y + dy, x + dx
            if (ny_, nx_) in id_map:
                rows.append(p)
                cols.append(id_map[(ny_, nx_)])
                vals.append(-g)
                diag += g
        rows.append(p)
        cols.append(p)
        vals.append(diag)

    k_raw = csc_matrix((vals, (rows, cols)), shape=(m, m))
    src_ids = [id_map[(y, n - 1)] for y in range(w)]  # right end of horizontal arm
    snk_ids = [id_map[(n - 1, x)] for x in range(w)]  # top end of vertical arm
    dir_mask = np.zeros(m, dtype=bool)
    dir_mask[src_ids] = True
    dir_mask[snk_ids] = True
    free = np.flatnonzero(~dir_mask)

    v_bc = np.zeros(m, dtype=np.float64)
    v_bc[src_ids] = spec.v_drive_v
    v_sol = v_bc.copy()
    v_sol[free] = np.asarray(
        spsolve(k_raw[free][:, free].tocsc(), -(k_raw[free] @ v_bc)), dtype=np.float64
    )

    react = k_raw @ v_sol
    i_in = float(np.sum(react[src_ids]))
    i_out = float(-np.sum(react[snk_ids]))
    kcl_err = abs(i_in - i_out) / max(abs(i_in), 1e-30)

    # Max branch current density relative to nominal arm current per cell
    j_nom = abs(i_in) / max(w, 1)
    max_j = 0.0
    for y, x in active_pts:
        p = id_map[(y, x)]
        for dy, dx in ((1, 0), (0, 1)):
            if (y + dy, x + dx) in id_map:
                q = id_map[(y + dy, x + dx)]
                max_j = max(max_j, abs(g * (v_sol[p] - v_sol[q])))
    crowding = max_j / max(j_nom, 1e-30)
    r_ohm = spec.v_drive_v / max(abs(i_in), 1e-30)
    return crowding, r_ohm, kcl_err


def solve_copper_bend_crowding(spec: CopperBendSpec) -> dict[str, Any]:
    """Compare sharp 90-deg vs 45-deg mitered copper bend crowding and resistance."""
    c_sharp, r_sharp, kcl_s = _solve_bend(spec, miter=0)
    c_miter, r_miter, kcl_m = _solve_bend(spec, miter=spec.miter_cells)
    max_kcl = max(kcl_s, kcl_m)
    ok = max_kcl < 1e-12 and c_miter < c_sharp and r_miter < r_sharp

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2D_FVM_Laplace_CopperBend_Crowding_Sharp_vs_Miter",
        material_basis="uniform_copper_sheet_conduction",
        validity_bounds=(
            f"crowd {c_sharp:.2f}x -> {c_miter:.2f}x, KCL={max_kcl:.2e}",
            f"R {r_sharp * 1e3:.3f} -> {r_miter * 1e3:.3f} mOhm",
        ),
        failure_conditions=("Unit-square cells; sharp inner-corner peak is mesh-dependent",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "max_kcl_err": float(max_kcl),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "crowding_sharp": float(c_sharp),
        "crowding_miter": float(c_miter),
        "r_sharp_mohm": float(r_sharp * 1e3),
        "r_miter_mohm": float(r_miter * 1e3),
        "max_kcl_err": float(max_kcl),
        "provenance": prov,
    }
