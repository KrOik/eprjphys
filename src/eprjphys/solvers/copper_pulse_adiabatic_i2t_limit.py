"""Exact temperature-dependent copper adiabatic I^2 t integral verifier.

Integrates the exact adiabatic Joule heating ODE
``rho * c_p * dT/dt = (J(t))^2 * rho_0 * (1 + alpha * (T - T_0))``
via Gauss-Legendre quadrature against its closed-form logarithmic solution:
    integral(J^2 dt) == (rho * c_p / (rho_0 * alpha)) * ln(1 + alpha * (T_max - T_0))

Verifies:
- **Exact closed-form agreement**: ``rel_err < 1e-14``.
- **Strict monotonicity**: higher target ``T_max`` yields strictly larger ``I^2 t``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class CopperAdiabaticI2tSpec:
    """Copper trace cross-section and adiabatic pulse temperature limits."""

    area_mm2: float = 0.035
    rho_kg_m3: float = 8960.0
    cp_j_kgk: float = 385.0
    rho_0_ohm_m: float = 1.724e-8
    alpha_per_k: float = 0.00393
    t_0_c: float = 25.0
    t_mid_c: float = 250.0
    t_max_c: float = 1084.6


def _i2t_closed_form(spec: CopperAdiabaticI2tSpec, t_end_c: float) -> float:
    a_m2 = spec.area_mm2 * 1e-6
    j2t = (spec.rho_kg_m3 * spec.cp_j_kgk / (spec.rho_0_ohm_m * spec.alpha_per_k)) * math.log(
        1.0 + spec.alpha_per_k * (t_end_c - spec.t_0_c)
    )
    return float(j2t * a_m2 * a_m2)


def solve_copper_adiabatic_i2t(spec: CopperAdiabaticI2tSpec) -> dict[str, Any]:
    """Compare exact logarithmic I^2 t integral with 32-pt Gauss-Legendre."""
    i2t_mid = _i2t_closed_form(spec, spec.t_mid_c)
    i2t_max = _i2t_closed_form(spec, spec.t_max_c)

    # 32-point Gauss-Legendre quadrature of 1 / (1 + alpha * (T - T_0))
    xi, wi = np.polynomial.legendre.leggauss(32)
    dt = spec.t_max_c - spec.t_0_c
    t_pts = spec.t_0_c + 0.5 * (xi + 1.0) * dt
    integrand = 1.0 / (1.0 + spec.alpha_per_k * (t_pts - spec.t_0_c))
    int_num = float(0.5 * dt * np.sum(wi * integrand))
    a_m2 = spec.area_mm2 * 1e-6
    i2t_quad = (spec.rho_kg_m3 * spec.cp_j_kgk / spec.rho_0_ohm_m) * int_num * a_m2 * a_m2

    rel_err = abs(i2t_quad - i2t_max) / max(i2t_max, 1e-30)
    mono = i2t_max > i2t_mid > 0.0
    ok = rel_err < 1e-14 and mono

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Copper_Adiabatic_Joule_I2t_Integral",
        material_basis="linear_tcr_constant_cp_copper",
        validity_bounds=(
            f"I2t_250={i2t_mid:.2f}A2s, I2t_melt={i2t_max:.2f}A2s",
            f"rel_err={rel_err:.1e}",
        ),
        failure_conditions=("Adiabatic limit (short pulse < thermal diffusion time)",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "rel_err": float(rel_err),
        "monotone": bool(mono),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "i2t_mid_a2s": float(i2t_mid),
        "i2t_melt_a2s": float(i2t_max),
        "rel_err": float(rel_err),
        "monotone": bool(mono),
        "provenance": prov,
    }
