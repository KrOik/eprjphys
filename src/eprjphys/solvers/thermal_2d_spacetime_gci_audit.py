"""Joint spatial & temporal Richardson/GCI convergence audit on 2D heat PDE.

Solves ``u_t = alpha * laplacian(u)`` on the unit square with homogeneous
Dirichlet BCs and exact eigenfunction initial condition
``u(x, y, 0) = sin(pi x) sin(pi y)`` using Crank–Nicolson time stepping.

Exact solution: ``u(x, y, t) = exp(-2 * alpha * pi^2 * t) * sin(pi x) sin(pi y)``.

Verifies:
- **Spatial observed order** ``p_space ≈ 2.0`` across 3 mesh levels.
- **Temporal observed order** ``p_time ≈ 2.0`` across 3 time-step levels.
- **Roache GCI fine** ``< 1.0%`` on the finest grid/time level.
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
class SpacetimeGci2DSpec:
    """2D Crank–Nicolson heat equation parameters for joint GCI verification."""

    alpha: float = 0.05
    t_end: float = 0.5
    space_grids: tuple[int, int, int] = (8, 16, 32)
    space_steps: int = 80
    time_steps: tuple[int, int, int] = (4, 8, 16)
    time_grid: int = 32


def _run_cn_2d(
    n_int: int, n_t: int, alpha: float, t_end: float, *, semi_discrete: bool = False
) -> float:
    h = 1.0 / (n_int + 1)
    dt = t_end / n_t
    m = n_int * n_int

    xs = np.linspace(h, 1.0 - h, n_int)
    xg, yg = np.meshgrid(xs, xs, indexing="xy")
    u = (np.sin(math.pi * xg) * np.sin(math.pi * yg)).ravel()

    # 1D discrete negative Laplacian
    e = np.ones(n_int, dtype=np.float64)
    lap1d = sparse.diags([-e[:-1], 2.0 * e, -e[:-1]], offsets=[-1, 0, 1], format="csc") / (h * h)
    ident1 = sparse.eye(n_int, format="csc")
    neg_lap = sparse.kron(ident1, lap1d, format="csc") + sparse.kron(lap1d, ident1, format="csc")
    ident = sparse.eye(m, format="csc")

    r = 0.5 * alpha * dt
    lhs = (ident + r * neg_lap).tocsc()
    rhs_op = (ident - r * neg_lap).tocsc()
    lu = splu(lhs)

    for _ in range(n_t):
        u = lu.solve(rhs_op @ u)

    if semi_discrete:
        # Exact semi-discrete eigenvalue of 5-point Laplacian decouples time error from space error
        lam_h = 8.0 * (math.sin(0.5 * math.pi * h) ** 2) / (h * h)
        decay = math.exp(-alpha * lam_h * t_end)
    else:
        decay = math.exp(-2.0 * alpha * (math.pi**2) * t_end)
    u_ex = decay * (np.sin(math.pi * xg) * np.sin(math.pi * yg)).ravel()
    return float(np.max(np.abs(u - u_ex)))


def solve_spacetime_gci_2d(spec: SpacetimeGci2DSpec) -> dict[str, Any]:
    """Compute observed spatial/temporal convergence orders and Roache GCI."""
    s_errs = [_run_cn_2d(n, spec.space_steps, spec.alpha, spec.t_end) for n in spec.space_grids]
    t_errs = [
        _run_cn_2d(spec.time_grid, nt, spec.alpha, spec.t_end, semi_discrete=True)
        for nt in spec.time_steps
    ]

    p_space = math.log(s_errs[0] / max(s_errs[1], 1e-30)) / math.log(2.0)
    p_space_fine = math.log(s_errs[1] / max(s_errs[2], 1e-30)) / math.log(2.0)
    p_time = math.log(t_errs[0] / max(t_errs[1], 1e-30)) / math.log(2.0)
    p_time_fine = math.log(t_errs[1] / max(t_errs[2], 1e-30)) / math.log(2.0)

    # Roache GCI (Fs=1.25, r=2) expressed as percentage of peak exact amplitude
    amp_peak = math.exp(-2.0 * spec.alpha * (math.pi**2) * spec.t_end)
    gci_space_pct = (
        100.0 * 1.25 * (abs(s_errs[1] - s_errs[2]) / amp_peak) / (2.0**p_space_fine - 1.0)
    )
    gci_time_pct = 100.0 * 1.25 * (abs(t_errs[1] - t_errs[2]) / amp_peak) / (2.0**p_time_fine - 1.0)

    ok = (
        1.85 < p_space_fine < 2.2
        and 1.85 < p_time_fine < 2.2
        and gci_space_pct < 1.0
        and gci_time_pct < 1.0
    )
    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2D_Heat_CrankNicolson_Joint_Spacetime_Richardson_GCI",
        material_basis="unit_square_exact_eigenfunction_benchmark",
        validity_bounds=(
            f"p_space={p_space_fine:.2f}, p_time={p_time_fine:.2f}",
            f"GCI_s={gci_space_pct:.3f}%, GCI_t={gci_time_pct:.3f}%",
        ),
        failure_conditions=("Homogeneous constant-diffusivity Dirichlet benchmark",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "p_space": float(p_space_fine),
        "p_time": float(p_time_fine),
        "gci_space_pct": float(gci_space_pct),
        "gci_time_pct": float(gci_time_pct),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "space_errors": s_errs,
        "time_errors": t_errs,
        "p_space": float(p_space_fine),
        "p_space_coarse": float(p_space),
        "p_time": float(p_time_fine),
        "p_time_coarse": float(p_time),
        "gci_space_pct": float(gci_space_pct),
        "gci_time_pct": float(gci_time_pct),
        "provenance": prov,
    }
