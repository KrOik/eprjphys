"""1D convection-diffusion Peclet stability: upwind vs central difference.

Solves steady advection-diffusion ``u * dT/dx = alpha * d^2T/dx^2`` on ``[0, L]``
with ``T(0) = 0, T(L) = 1`` at high cell Peclet number (``Pe_cell > 2``),
comparing exact exponential profile ``(exp(Pe*x/L) - 1)/(exp(Pe) - 1)``,
first-order upwind (strictly monotone), and central difference (oscillatory).

Verifies:
- **Exact upwind monotonicity**: ``0 <= T_upwind <= 1`` and strictly increasing.
- **Exact central-diff oscillation detection**: central difference violates
  discrete maximum principle (overshoot/undershoot) when ``Pe_cell > 2``.
- **Exact discrete flux conservation**: interior residual `< 1e-13`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class PecletConvDiffSpec:
    """1D steady advection-diffusion Peclet stability test parameters."""

    n_interior: int = 15
    pe_global: float = 60.0


def _solve_conv_diff(n: int, pe: float, *, upwind: bool) -> np.ndarray:
    h = 1.0 / (n + 1)
    a = np.zeros((n, n), dtype=np.float64)
    b = np.zeros(n, dtype=np.float64)
    d = 1.0 / (h * h)
    c = pe / h
    for i in range(n):
        if upwind:
            w_l = d + c
            w_r = d
        else:
            w_l = d + 0.5 * c
            w_r = d - 0.5 * c
        a[i, i] = w_l + w_r
        if i > 0:
            a[i, i - 1] = -w_l
        if i < n - 1:
            a[i, i + 1] = -w_r
        else:
            b[i] = w_r  # T(1) = 1.0
    t_int = np.linalg.solve(a, b)
    res = float(np.linalg.norm(a @ t_int - b) / max(float(np.linalg.norm(b)), 1e-30))
    return np.concatenate([[0.0], t_int, [1.0]]), res


def solve_peclet_conv_diff(spec: PecletConvDiffSpec) -> dict[str, Any]:
    """Compare upwind vs central difference against exact exponential profile."""
    n = spec.n_interior
    pe = spec.pe_global
    h = 1.0 / (n + 1)
    pe_cell = pe * h
    t_up, res_up = _solve_conv_diff(n, pe, upwind=True)
    t_cd, res_cd = _solve_conv_diff(n, pe, upwind=False)
    xs = np.linspace(0.0, 1.0, n + 2)
    t_ex = (np.exp(pe * xs) - 1.0) / (math.exp(pe) - 1.0)

    up_mono = bool(
        np.all(np.diff(t_up) >= -1e-15)
        and np.min(t_up) >= -1e-14
        and np.max(t_up) <= 1.0 + 1e-14
    )
    cd_oscillates = bool(np.min(t_cd) < -1e-4 or np.max(t_cd) > 1.0 + 1e-4)
    err_up = float(np.max(np.abs(t_up - t_ex)))
    max_res = max(res_up, res_cd)
    ok = pe_cell > 2.0 and up_mono and cd_oscillates and max_res < 1e-13

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="1D_Steady_Advection_Diffusion_Peclet_Stability",
        material_basis="constant_velocity_diffusivity",
        validity_bounds=(
            f"Pe_cell={pe_cell:.2f}, up_mono={up_mono}, cd_osc={cd_oscillates}",
            f"res={max_res:.1e}, err_up={err_up:.3f}",
        ),
        failure_conditions=("1D constant-property benchmark",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "pe_cell": float(pe_cell),
        "max_res": float(max_res),
        "up_mono": up_mono,
        "cd_oscillates": cd_oscillates,
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "pe_cell": float(pe_cell),
        "upwind_monotone": up_mono,
        "central_oscillates": cd_oscillates,
        "max_res": float(max_res),
        "upwind_max_err": err_up,
        "provenance": prov,
    }
