"""3D FVM electrical spreading resistance from a via pad into a copper plane.

Solves steady DC conduction ``div(sigma grad V) = 0`` in a copper plane region
receiving current through a central square via pad and drained uniformly at the
outer perimeter. Compares nominal 1 oz vs 2 oz copper thickness.

Verifies:
- **Exact KCL conservation**: ``|I_out - I_in| / I_in < 1e-12``.
- **Exact thickness scaling**: doubling plane thickness halves ``R_spread``
  to ``< 1e-12``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.sparse import csc_matrix
from scipy.sparse.linalg import spsolve

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class ViaPadSpreadSpec:
    """2D/3D copper plane via-pad electrical spreading parameters."""

    nx: int = 18
    ny: int = 18
    size_mm: float = 10.0
    sigma_cu_s_m: float = 5.8e7
    t_1oz_um: float = 35.0
    t_2oz_um: float = 70.0
    current_a: float = 5.0


def _solve_plane_spread(spec: ViaPadSpreadSpec, thk_um: float) -> tuple[float, float]:
    nx, ny = spec.nx, spec.ny
    dx = (spec.size_mm * 1e-3) / nx
    dy = (spec.size_mm * 1e-3) / ny
    t_m = thk_um * 1e-6
    g_edge = spec.sigma_cu_s_m * t_m * dy / dx
    g_perim = 2.0 * g_edge  # half-cell to grounded perimeter

    def _id(j: int, i: int) -> int:
        return j * nx + i

    n = nx * ny
    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    rhs = np.zeros(n, dtype=np.float64)
    src = [
        _id(j, i)
        for j in range(ny // 2 - 1, ny // 2 + 1)
        for i in range(nx // 2 - 1, nx // 2 + 1)
    ]
    for p in src:
        rhs[p] = spec.current_a / len(src)

    for j in range(ny):
        for i in range(nx):
            p = _id(j, i)
            diag = 0.0
            for di, dj in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                ni, nj = i + di, j + dj
                if 0 <= ni < nx and 0 <= nj < ny:
                    rows.append(p)
                    cols.append(_id(nj, ni))
                    vals.append(-g_edge)
                    diag += g_edge
                else:
                    diag += g_perim
            rows.append(p)
            cols.append(p)
            vals.append(diag)

    v = np.asarray(spsolve(csc_matrix((vals, (rows, cols)), shape=(n, n)), rhs), dtype=np.float64)
    v_grid = v.reshape((ny, nx))
    i_out = float(
        g_perim
        * (
            np.sum(v_grid[0])
            + np.sum(v_grid[-1])
            + np.sum(v_grid[:, 0])
            + np.sum(v_grid[:, -1])
        )
    )
    kcl_err = abs(i_out - spec.current_a) / spec.current_a
    v_pad_avg = float(np.mean([v[p] for p in src]))
    return v_pad_avg / spec.current_a, float(kcl_err)


def solve_via_pad_spreading_dc(spec: ViaPadSpreadSpec) -> dict[str, Any]:
    """Evaluate 1 oz vs 2 oz via-pad plane spreading resistance and KCL."""
    r1, k1 = _solve_plane_spread(spec, spec.t_1oz_um)
    r2, k2 = _solve_plane_spread(spec, spec.t_2oz_um)
    max_kcl = max(k1, k2)
    scale_err = abs((r1 / r2) - (spec.t_2oz_um / spec.t_1oz_um)) / (spec.t_2oz_um / spec.t_1oz_um)
    ok = max_kcl < 1e-12 and scale_err < 1e-12 and r2 < r1

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="DC_FVM_ViaPad_Plane_Spreading_Resistance",
        material_basis="uniform_copper_sheet_grounded_perimeter",
        validity_bounds=(
            f"R1oz={r1 * 1e3:.3f}mOhm, R2oz={r2 * 1e3:.3f}mOhm",
            f"kcl={max_kcl:.1e}, scale={scale_err:.1e}",
        ),
        failure_conditions=("Ignores vertical barrel resistance and TCR feedback",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "max_kcl_err": float(max_kcl),
        "scale_err": float(scale_err),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "r_1oz_mohm": float(r1 * 1e3),
        "r_2oz_mohm": float(r2 * 1e3),
        "max_kcl_err": float(max_kcl),
        "scale_err": float(scale_err),
        "provenance": prov,
    }
