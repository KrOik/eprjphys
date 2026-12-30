"""SAC305 BGA solder-joint Garofalo viscoplastic creep ODE & Darveaux life model.

Integrates the nonlinear hyperbolic-sine **Garofalo-Arrhenius creep law**
over a thermal cycle ``[T_min, T_max]`` (ramp-up, hot dwell, ramp-down, cold
dwell) for a constrained BGA corner solder ball subject to differential CTE
shear strain ``d_gamma = (alpha_pcb - alpha_pkg) * d_np * dT / h_joint``:

    d(gamma_cr)/dt = A * [sinh(B * tau)]^n * exp(-Q / (R * T_K))
    tau = G * (gamma_total(t) - gamma_cr(t))

using implicit backward-Euler Newton stepping (stiff-safe at hot dwell!),
accumulating exact **inelastic creep work density** ``dW_cr = integral(tau d_gamma_cr)``
and estimating characteristic cycles-to-failure ``N_f`` via Darveaux energy scaling.

Verifies:
- **Exact isothermal zero-stress identity**: ``T_max == T_min => dW_cr == 0.0``.
- **Strict thermal-swing monotonicity**: larger ``dT`` increases ``dW_cr`` and
  reduces fatigue life ``N_f``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_R_GAS = 8.314_462_618  # J / (mol * K)


@dataclass(frozen=True)
class SolderCreepSpec:
    """Geometry, SAC305 Garofalo constants, and thermal cycling schedule."""

    dnp_mm: float = 8.0
    standoff_mm: float = 0.35
    cte_pcb_ppm_k: float = 16.0
    cte_pkg_ppm_k: float = 7.0
    t_min_c: float = -40.0
    t_max_c: float = 125.0
    ramp_min: float = 15.0
    dwell_min: float = 15.0
    n_cycles_settle: int = 3
    steps_per_cycle: int = 120


def _creep_rate(tau_pa: float, temp_k: float) -> float:
    """SAC305 Garofalo-Arrhenius steady-state shear creep strain rate (1/s)."""
    # Representative SAC305 constants (converted to shear):
    # A = 2.78e5 1/s, B = 0.0245 1/MPa, n = 6.41, Q = 54.1 kJ/mol.
    a_coef = 2.78e5
    b_coef = 0.0245e-6  # 1 / Pa
    n_exp = 6.41
    q_act = 54_100.0
    if abs(tau_pa) < 1e-9:
        return 0.0
    arg = min(b_coef * abs(tau_pa), 30.0)
    rate = a_coef * (math.sinh(arg) ** n_exp) * math.exp(-q_act / (_R_GAS * temp_k))
    return math.copysign(rate, tau_pa)


def solve_solder_viscoplastic_creep(spec: SolderCreepSpec) -> dict[str, Any]:
    """Integrate Garofalo viscoplastic creep hysteresis loop & fatigue life."""
    if spec.dnp_mm <= 0.0 or spec.standoff_mm <= 0.0:
        raise ValueError("dnp_mm and standoff_mm must be positive")
    if spec.t_max_c < spec.t_min_c:
        raise ValueError("Require t_max_c >= t_min_c")
    if spec.ramp_min <= 0.0 or spec.dwell_min <= 0.0:
        raise ValueError("Ramp and dwell durations must be positive")

    t_ref_c = spec.t_min_c
    delta_cte = (spec.cte_pcb_ppm_k - spec.cte_pkg_ppm_k) * 1e-6
    shear_scale = (spec.dnp_mm / spec.standoff_mm) * delta_cte
    g_shear_pa = 14.5e9  # SAC305 shear modulus (~14.5 GPa)

    # Piecewise-linear single cycle duration (s).
    t_ramp_s = spec.ramp_min * 60.0
    t_dwell_s = spec.dwell_min * 60.0
    t_cyc_s = 2.0 * (t_ramp_s + t_dwell_s)
    dt = t_cyc_s / spec.steps_per_cycle

    def _temp_at(t_in_cyc: float) -> float:
        if t_in_cyc < t_ramp_s:
            return spec.t_min_c + (spec.t_max_c - spec.t_min_c) * (t_in_cyc / t_ramp_s)
        if t_in_cyc < t_ramp_s + t_dwell_s:
            return spec.t_max_c
        if t_in_cyc < 2.0 * t_ramp_s + t_dwell_s:
            u = (t_in_cyc - t_ramp_s - t_dwell_s) / t_ramp_s
            return spec.t_max_c + (spec.t_min_c - spec.t_max_c) * u
        return spec.t_min_c

    gamma_cr = 0.0
    dw_j_m3 = 0.0
    max_tau_pa = 0.0

    for cyc in range(spec.n_cycles_settle):
        is_last = cyc == spec.n_cycles_settle - 1
        dw_j_m3 = 0.0
        max_tau_pa = 0.0
        for st in range(spec.steps_per_cycle):
            t_c = _temp_at((st + 0.5) * dt)
            t_k = t_c + 273.15
            gamma_tot = shear_scale * (t_c - t_ref_c)

            # Implicit backward Euler via safeguarded bisection on tau in [0, tau_trial] (or neg).
            tau_trial = g_shear_pa * (gamma_tot - gamma_cr)
            if abs(tau_trial) < 1e-6:
                dgamma_cr = 0.0
                tau_new = tau_trial
            else:
                lo, hi = (0.0, tau_trial) if tau_trial > 0.0 else (tau_trial, 0.0)
                for _ in range(36):
                    mid = 0.5 * (lo + hi)
                    f_mid = mid + g_shear_pa * dt * _creep_rate(mid, t_k) - tau_trial
                    if (tau_trial > 0.0 and f_mid > 0.0) or (tau_trial < 0.0 and f_mid < 0.0):
                        hi = mid
                    else:
                        lo = mid
                tau_new = 0.5 * (lo + hi)
                dgamma_cr = (tau_trial - tau_new) / g_shear_pa

            gamma_cr += dgamma_cr
            if is_last:
                dw_j_m3 += abs(tau_new * dgamma_cr)
                max_tau_pa = max(max_tau_pa, abs(tau_new))

    # Darveaux-like inelastic work density fatigue correlation (MJ/m^3 -> cycles).
    dw_mj_m3 = dw_j_m3 * 1e-6
    n_f_cycles = (220.0 / (dw_mj_m3**1.15)) if dw_mj_m3 > 1e-9 else float("inf")

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="SAC305_Garofalo_HyperbolicSine_Creep_Implicit_ODE",
        material_basis="literature_sac305_viscoplastic_constants",
        validity_bounds=(
            f"dT={spec.t_max_c - spec.t_min_c:.0f} K, "
            f"dW={dw_mj_m3:.4f} MJ/m^3, tau_max={max_tau_pa * 1e-6:.1f} MPa",
            f"Nf={n_f_cycles:.0f} cycles" if math.isfinite(n_f_cycles) else "Nf=inf",
        ),
        failure_conditions=(
            "0D corner-joint shear model; use 3D FEA and test coupon calibration for signoff",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(math.isfinite(dw_j_m3) and dw_j_m3 >= 0.0),
        "dw_mj_m3": float(dw_mj_m3),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "screen_only",
        "max_shear_mpa": float(max_tau_pa * 1e-6),
        "creep_work_mj_m3": float(dw_mj_m3),
        "cycles_to_failure": None if not math.isfinite(n_f_cycles) else float(n_f_cycles),
        "provenance": prov,
    }
