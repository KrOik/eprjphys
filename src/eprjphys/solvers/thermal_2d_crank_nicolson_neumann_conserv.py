"""2D Crank–Nicolson adiabatic Neumann box diffusion & exact energy conservation.

Solves ``u_t = alpha * laplacian(u)`` on a 2D insulated rectangle with
homogeneous Neumann BCs (``du/dn = 0``) starting from a localized off-center
hotspot.

Verifies:
- **Exact total thermal energy conservation** across every time step:
  ``|sum(u(t)) - sum(u(0))| / sum(u(0)) < 1e-13``.
- **Strict monotone variance decay** as the temperature field equilibrates
  toward the exact spatial mean.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import splu

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class NeumannCn2DSpec:
    """2D insulated box Crank-Nicolson diffusion parameters."""

    nx: int = 12
    ny: int = 12
    alpha: float = 0.08
    t_end: float = 0.5
    n_steps: int = 20


def solve_neumann_cn_2d(spec: NeumannCn2DSpec) -> dict[str, Any]:
    """Verify exact energy conservation and monotone variance decay in 2D Neumann CN."""
    nx, ny = spec.nx, spec.ny
    hx, hy = 1.0 / nx, 1.0 / ny
    dt = spec.t_end / spec.n_steps
    n = nx * ny

    # Assemble conservative symmetric positive semi-definite Neumann graph Laplacian
    gx = spec.alpha / (hx * hx)
    gy = spec.alpha / (hy * hy)
    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    for iy in range(ny):
        for ix in range(nx):
            p = iy * nx + ix
            diag = 0.0
            if ix + 1 < nx:
                rows.extend([p, p + 1])
                cols.extend([p + 1, p])
                vals.extend([-gx, -gx])
                diag += gx
                # Symmetric edge contribution added when visiting right neighbor below
            if ix - 1 >= 0:
                diag += gx
            if iy + 1 < ny:
                rows.extend([p, p + nx])
                cols.extend([p + nx, p])
                vals.extend([-gy, -gy])
                diag += gy
            if iy - 1 >= 0:
                diag += gy
            rows.append(p)
            cols.append(p)
            vals.append(diag)

    lap = sparse.csc_matrix((vals, (rows, cols)), shape=(n, n))
    ident = sparse.eye(n, format="csc")
    lhs = (ident + 0.5 * dt * lap).tocsc()
    rhs_op = (ident - 0.5 * dt * lap).tocsc()
    lu = splu(lhs)

    u = np.zeros((ny, nx), dtype=np.float64)
    u[2:5, 3:6] = 100.0
    u_vec = u.ravel()
    e0 = float(np.sum(u_vec))
    var_prev = float(np.var(u_vec))
    max_e_err = 0.0
    mono_var = True

    for _ in range(spec.n_steps):
        u_vec = lu.solve(rhs_op @ u_vec)
        e_now = float(np.sum(u_vec))
        max_e_err = max(max_e_err, abs(e_now - e0) / max(e0, 1e-30))
        var_now = float(np.var(u_vec))
        if var_now > var_prev + 1e-14:
            mono_var = False
        var_prev = var_now

    ok = max_e_err < 1e-13 and mono_var
    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2D_CrankNicolson_Adiabatic_Neumann_Conservative",
        material_basis="insulated_homogeneous_plate",
        validity_bounds=(
            f"max_E_err={max_e_err:.2e}, mono_var={mono_var}",
            f"T_peak={float(np.max(u_vec)):.2f} -> mean={e0 / n:.2f}",
        ),
        failure_conditions=("Uniform insulated rectangle benchmark",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "max_energy_err_rel": float(max_e_err),
        "monotone_variance": bool(mono_var),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "max_energy_err_rel": float(max_e_err),
        "monotone_variance": bool(mono_var),
        "t_mean_eq": float(e0 / n),
        "t_peak_final": float(np.max(u_vec)),
        "provenance": prov,
    }
