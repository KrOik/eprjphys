"""Garofalo hyperbolic-sine steady-state creep rate model for SAC305 solder.

Evaluates secondary creep strain rate:
    eps_dot = A * [sinh(alpha * sigma)]^n * exp(-Q / (R * T_K))

Verifies:
- **Exact zero-stress zero-creep**: ``sigma == 0`` yields ``eps_dot == 0.0``.
- **Strict monotonicity**: higher shear stress or higher temperature strictly
  accelerates steady-state solder creep rate.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_R_GAS = 8.314462618


@dataclass(frozen=True)
class Sac305CreepSpec:
    """Published SAC305 Garofalo hyperbolic-sine creep parameters (screening)."""

    a_coeff_s_inv: float = 2.7798e5
    alpha_inv_mpa: float = 0.02447
    n_exp: float = 6.41
    q_act_j_mol: float = 54000.0
    sigma_lo_mpa: float = 8.0
    sigma_hi_mpa: float = 20.0
    temp_lo_c: float = 25.0
    temp_hi_c: float = 100.0


def _creep_rate(spec: Sac305CreepSpec, sigma_mpa: float, temp_c: float) -> float:
    t_k = temp_c + 273.15
    return (
        spec.a_coeff_s_inv
        * (math.sinh(spec.alpha_inv_mpa * sigma_mpa) ** spec.n_exp)
        * math.exp(-spec.q_act_j_mol / (_R_GAS * t_k))
    )


def solve_sac305_garofalo_creep(spec: Sac305CreepSpec) -> dict[str, Any]:
    """Evaluate SAC305 creep rate limits, zero-stress check, and monotonicity."""
    r_zero = _creep_rate(spec, 0.0, spec.temp_lo_c)
    r_lo = _creep_rate(spec, spec.sigma_lo_mpa, spec.temp_lo_c)
    r_hi_s = _creep_rate(spec, spec.sigma_hi_mpa, spec.temp_lo_c)
    r_hi_t = _creep_rate(spec, spec.sigma_lo_mpa, spec.temp_hi_c)

    mono_s = r_hi_s > r_lo > 0.0
    mono_t = r_hi_t > r_lo > 0.0
    ok = r_zero == 0.0 and mono_s and mono_t

    prov = PhysicsProvenance(
        model_basis="empirical",
        governing_equation="Garofalo_Sinh_Arrhenius_SAC305_CreepRate",
        material_basis="published_sac305_constitutive_fit",
        validity_bounds=(
            f"rate({spec.sigma_lo_mpa:.0f}MPa,{spec.temp_lo_c:.0f}C)={r_lo:.2e}s^-1",
            f"stress_AF={r_hi_s / r_lo:.1f}x, temp_AF={r_hi_t / r_lo:.1f}x",
        ),
        failure_conditions=("Steady-state secondary creep screening (no primary creep/damage)",),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "zero_stress_rate": float(r_zero),
        "mono_stress": bool(mono_s),
        "mono_temp": bool(mono_t),
    }

    return {
        "model_basis": "empirical",
        "confidence_level": "screen_only",
        "rate_zero_s_inv": float(r_zero),
        "rate_lo_s_inv": float(r_lo),
        "stress_accel": float(r_hi_s / r_lo),
        "temp_accel": float(r_hi_t / r_lo),
        "provenance": prov,
    }
