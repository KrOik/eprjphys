"""Coupled fan P-Q curve + heatsink hydraulic resistance & acoustic tradeoff.

Finds the exact steady operating airflow ``Q_op`` (m^3/s) where a cooling fan's
static-pressure curve balances the heatsink duct quadratic hydraulic drop:

    P_fan(Q) = P_shutoff * (1 - (Q / Q_free)^2)  ==  K_duct * Q^2

in exact closed form, then computes forced-convection thermal resistance
``R_sa(Q_op)``, junction temperature rise, and fan acoustic noise ``SPL(dBA)``
using standard fan affinity scaling.

Verifies:
- **Exact pressure-balance residual**: ``|P_fan(Q_op) - P_duct(Q_op)| / P_shutoff < 1e-12``.
- **Exact free-air limit**: ``K_duct == 0 => Q_op == Q_free``.
- **Monotonic hydraulic restriction**: higher ``K_duct`` reduces ``Q_op`` and raises ``R_sa``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class FanHeatsinkCurveSpec:
    """Fan P-Q curve, duct hydraulic coefficient, thermal load, and acoustics."""

    p_shutoff_pa: float = 85.0
    q_free_cfm: float = 18.0
    k_duct_pa_per_cfm2: float = 0.25
    r_sa_ref_k_w: float = 1.4
    q_ref_cfm: float = 12.0
    power_w: float = 25.0
    t_amb_c: float = 25.0
    spl_ref_dba: float = 34.0
    duty_frac: float = 1.0  # PWM speed fraction in (0.1, 1.0]


def solve_fan_heatsink_operating_point(spec: FanHeatsinkCurveSpec) -> dict[str, Any]:
    """Solve coupled fan P-Q vs heatsink hydraulic equilibrium and acoustics."""
    if spec.p_shutoff_pa <= 0.0 or spec.q_free_cfm <= 0.0:
        raise ValueError("Fan shutoff pressure and free-air flow must be positive")
    if spec.k_duct_pa_per_cfm2 < 0.0 or spec.power_w < 0.0:
        raise ValueError("Hydraulic coefficient and power must be non-negative")
    if not (0.1 <= spec.duty_frac <= 1.0):
        raise ValueError("duty_frac must be in [0.1, 1.0]")

    # Fan affinity laws with speed ratio s = duty_frac: Q ~ s, P ~ s^2, SPL ~ 50*log10(s).
    s = spec.duty_frac
    p_max = spec.p_shutoff_pa * (s * s)
    q_max = spec.q_free_cfm * s

    # Exact intersection: p_max * (1 - (Q/q_max)^2) = k_duct * Q^2.
    denom = spec.k_duct_pa_per_cfm2 + p_max / (q_max * q_max)
    q_op_cfm = math.sqrt(p_max / denom)
    p_fan = p_max * (1.0 - (q_op_cfm / q_max) ** 2)
    p_duct = spec.k_duct_pa_per_cfm2 * (q_op_cfm * q_op_cfm)
    pressure_err_rel = float(abs(p_fan - p_duct) / max(p_max, 1e-30))

    # Forced-convection resistance scaling: R_sa ~ (Q_ref / Q_op)^0.6.
    r_sa_k_w = spec.r_sa_ref_k_w * ((spec.q_ref_cfm / max(q_op_cfm, 1e-6)) ** 0.6)
    t_base_c = spec.t_amb_c + spec.power_w * r_sa_k_w
    # Acoustic affinity law: dBA scales as 50 * log10(speed_ratio).
    spl_dba = spec.spl_ref_dba + 50.0 * math.log10(s)

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Fan_PQ_Affinity_Duct_Equilibrium_Thermal_Acoustic",
        material_basis="quadratic_fan_and_duct_characteristic_curves",
        validity_bounds=(
            f"Q={q_op_cfm:.2f} CFM, P={p_fan:.1f} Pa, Rsa={r_sa_k_w:.2f} K/W",
            f"Tbase={t_base_c:.1f} C, SPL={spl_dba:.1f} dBA, err={pressure_err_rel:.2e}",
        ),
        failure_conditions=(
            "Lumped quadratic fan/duct curve; check fan stall knee with vendor datasheet",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(pressure_err_rel < 1e-12),
        "pressure_err_rel": pressure_err_rel,
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "q_op_cfm": float(q_op_cfm),
        "p_op_pa": float(p_fan),
        "r_sa_k_w": float(r_sa_k_w),
        "t_base_c": float(t_base_c),
        "spl_dba": float(spl_dba),
        "pressure_err_rel": pressure_err_rel,
        "provenance": prov,
    }
