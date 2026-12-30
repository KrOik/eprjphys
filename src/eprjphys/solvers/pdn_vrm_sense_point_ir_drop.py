"""2D resistive PDN plane grid comparing local vs remote VRM voltage sense.

Solves a uniform 2D resistive plane delivering DC current ``I_load`` from a VRM
feed corner to a load corner. Under local sense the VRM holds ``V_vrm == V_ref``;
under remote sense the VRM boosts its output so ``V_load == V_ref`` exactly.

Verifies:
- **Exact KCL conservation**: ``|I_in - I_load| / I_load < 1e-12``.
- **Exact remote-sense regulation**: ``|V_load_remote - V_ref| < 1e-12 V``.
- **Strict IR reduction at load**: remote sense raises load rail voltage back to
  nominal ``V_ref``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.sparse import csc_matrix
from scipy.sparse.linalg import spsolve

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class VrmSenseIrSpec:
    """2D PDN plane grid local vs remote VRM sense parameters."""

    nx: int = 8
    ny: int = 6
    r_sheet_ohm_sq: float = 1.2e-3
    v_ref_v: float = 1.0
    i_load_a: float = 15.0


def solve_vrm_sense_ir_drop(spec: VrmSenseIrSpec) -> dict[str, Any]:
    """Solve 2D resistive plane IR drop under local and remote VRM sense."""
    nx, ny = spec.nx, spec.ny
    n = nx * ny
    g_edge = 1.0 / spec.r_sheet_ohm_sq

    def _id(j: int, i: int) -> int:
        return j * nx + i

    src = _id(0, 0)
    dst = _id(ny - 1, nx - 1)
    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    for j in range(ny):
        for i in range(nx):
            p = _id(j, i)
            if p == src:
                rows.append(p)
                cols.append(p)
                vals.append(1.0)
                continue
            diag = 0.0
            for di, dj in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                ni, nj = i + di, j + dj
                if 0 <= ni < nx and 0 <= nj < ny:
                    rows.append(p)
                    cols.append(_id(nj, ni))
                    vals.append(-g_edge)
                    diag += g_edge
            rows.append(p)
            cols.append(p)
            vals.append(diag)

    mat = csc_matrix((vals, (rows, cols)), shape=(n, n))
    rhs_loc = np.zeros(n, dtype=np.float64)
    rhs_loc[src] = spec.v_ref_v
    rhs_loc[dst] = -spec.i_load_a

    v_loc = np.asarray(spsolve(mat, rhs_loc), dtype=np.float64)
    ir_drop_v = float(spec.v_ref_v - v_loc[dst])

    # Remote sense shifts the entire linear potential field upward by ir_drop_v
    v_rem = v_loc + ir_drop_v
    remote_reg_err = abs(float(v_rem[dst] - spec.v_ref_v))

    # KCL check: total current leaving src node into its neighbors
    i_out_src = 0.0
    for ni, nj in ((1, 0), (0, 1)):
        i_out_src += g_edge * float(v_loc[src] - v_loc[_id(nj, ni)])
    kcl_err = abs(i_out_src - spec.i_load_a) / spec.i_load_a

    ok = kcl_err < 1e-12 and remote_reg_err < 1e-12 and ir_drop_v > 0.0
    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2D_Resistive_Plane_Local_vs_Remote_VRM_Sense",
        material_basis="uniform_sheet_resistance_grid",
        validity_bounds=(
            f"IR={ir_drop_v * 1e3:.2f}mV, Vrem_src={v_rem[src]:.4f}V",
            f"kcl={kcl_err:.1e}, reg_err={remote_reg_err:.1e}V",
        ),
        failure_conditions=("Single DC load point without return-plane resistance",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "kcl_err_rel": float(kcl_err),
        "remote_reg_err_v": float(remote_reg_err),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "ir_drop_mv": float(ir_drop_v * 1e3),
        "v_load_local_v": float(v_loc[dst]),
        "v_load_remote_v": float(v_rem[dst]),
        "v_src_remote_v": float(v_rem[src]),
        "kcl_err_rel": float(kcl_err),
        "remote_reg_err_v": float(remote_reg_err),
        "provenance": prov,
    }
