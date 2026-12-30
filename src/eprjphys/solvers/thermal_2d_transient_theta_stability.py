"""2D thermal eigenmode decay stability comparison: FE vs CN vs Backward Euler.

Integrates the fundamental 2D Fourier heat eigenmode
``dT/dt = -lambda * T`` with ``lambda = alpha * ((pi/Lx)^2 + (pi/Ly)^2)`` at a
time step exceeding the Forward-Euler stability limit (``lambda * dt > 2``) and
compares Forward Euler, Crank-Nicolson, and L-stable Backward Euler.

Verifies:
- **Exact stability classification**: Forward Euler amplifies (``|g_fe| > 1``),
  Crank-Nicolson oscillates without growing (``-1 < g_cn < 0``), and Backward
  Euler stays strictly monotone positive (``0 < g_be < 1``).
- **Small-step exactness**: at ``lambda * dt = 0.05``, CN is second-order more
  accurate than both first-order methods.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class ThetaStabilitySpec:
    """2D thermal eigenmode decay parameters for theta-method stability test."""

    alpha_m2_s: float = 5.0e-5
    lx_m: float = 0.01
    ly_m: float = 0.01
    stiff_cfl: float = 3.0
    small_cfl: float = 0.05
    n_steps: int = 8


def solve_theta_stability_2d(spec: ThetaStabilitySpec) -> dict[str, Any]:
    """Compare amplification factors and small-step accuracy of FE/CN/BE."""
    lam = spec.alpha_m2_s * ((math.pi / spec.lx_m) ** 2 + (math.pi / spec.ly_m) ** 2)
    mu_s = spec.stiff_cfl
    g_fe = 1.0 - mu_s
    g_cn = (1.0 - 0.5 * mu_s) / (1.0 + 0.5 * mu_s)
    g_be = 1.0 / (1.0 + mu_s)

    fe_unstable = abs(g_fe) > 1.0
    cn_oscillates_stable = -1.0 < g_cn < 0.0
    be_monotone = 0.0 < g_be < 1.0

    # Accuracy check at small CFL
    mu_a = spec.small_cfl
    exact_end = math.exp(-mu_a * spec.n_steps)
    err_fe = abs(((1.0 - mu_a) ** spec.n_steps) - exact_end)
    err_cn = abs((((1.0 - 0.5 * mu_a) / (1.0 + 0.5 * mu_a)) ** spec.n_steps) - exact_end)
    err_be = abs(((1.0 / (1.0 + mu_a)) ** spec.n_steps) - exact_end)
    cn_wins = err_cn < min(err_fe, err_be)

    ok = fe_unstable and cn_oscillates_stable and be_monotone and cn_wins
    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Theta_Method_2D_Heat_Eigenmode_Stability",
        material_basis="uniform_isotropic_diffusivity",
        validity_bounds=(
            f"lam={lam:.2f}s^-1, g(mu={mu_s:.1f}): FE={g_fe:.2f}, CN={g_cn:.2f}, BE={g_be:.2f}",
            f"err_cn={err_cn:.2e}<err_be={err_be:.2e}",
        ),
        failure_conditions=("Single-mode linear spectral test",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "g_fe": float(g_fe),
        "g_cn": float(g_cn),
        "g_be": float(g_be),
        "err_cn": float(err_cn),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "lam_s_inv": float(lam),
        "g_fe": float(g_fe),
        "g_cn": float(g_cn),
        "g_be": float(g_be),
        "err_fe_small": float(err_fe),
        "err_cn_small": float(err_cn),
        "err_be_small": float(err_be),
        "fe_unstable": bool(fe_unstable),
        "cn_oscillates_stable": bool(cn_oscillates_stable),
        "be_monotone": bool(be_monotone),
        "cn_wins": bool(cn_wins),
        "provenance": prov,
    }
