"""Nonlinear convective + radiative SMT reflow oven transient thermal profile.

Simulates a heavy BGA package and a light 0402 resistor passing through a
4-zone lead-free SAC305 reflow oven (Preheat → Soak → Reflow → Cooling)
with combined forced convection and Stefan–Boltzmann radiation.

Verifies:
- **Exact integral energy balance**: ``|dE - Q_in| / max(|Q_in|, 1) < 1e-10``
  using implicit Backward Euler solved with Newton iteration per step.
- **Physical thermal lag**: ``T_peak(0402) > T_peak(BGA)`` and positive TAL.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_SIGMA_SB = 5.670374419e-8


@dataclass(frozen=True)
class ReflowProfileSpec:
    """SAC305 reflow oven profile and lumped component thermal parameters."""

    t_init_c: float = 25.0
    liquidus_c: float = 217.0
    total_time_s: float = 300.0
    dt_s: float = 1.0
    emissivity: float = 0.82
    h_conv_w_m2k: float = 28.0
    # Heavy BGA lumped body
    bga_c_th_j_k: float = 1.8
    bga_area_m2: float = 5.0e-4
    # Light 0402 resistor lumped body
    r0402_c_th_j_k: float = 0.04
    r0402_area_m2: float = 3.5e-5


def _oven_temp_c(t_s: float) -> float:
    """Piecewise-linear 4-zone lead-free reflow oven air temperature [C]."""
    if t_s < 90.0:
        return 25.0 + (150.0 - 25.0) * (t_s / 90.0)
    if t_s < 180.0:
        return 150.0 + (185.0 - 150.0) * ((t_s - 90.0) / 90.0)
    if t_s < 245.0:
        return 185.0 + (260.0 - 185.0) * ((t_s - 180.0) / 65.0)
    return 260.0 + (80.0 - 260.0) * min((t_s - 245.0) / 55.0, 1.0)


def _integrate_body(
    c_th: float, area: float, spec: ReflowProfileSpec
) -> tuple[np.ndarray, float]:
    n_steps = int(round(spec.total_time_s / spec.dt_s))
    dt = spec.dt_s
    t_hist = np.empty(n_steps + 1, dtype=np.float64)
    t_curr = spec.t_init_c + 273.15
    t_hist[0] = spec.t_init_c
    q_cum_j = 0.0
    rad_coeff = spec.emissivity * _SIGMA_SB * area
    conv_coeff = spec.h_conv_w_m2k * area

    for step in range(1, n_steps + 1):
        t_oven_k = _oven_temp_c(step * dt) + 273.15
        # Backward Euler Newton solve for C/dt*(T - T_prev) - Q(T, T_oven) = 0
        t_new = t_curr
        for _ in range(12):
            q_in = conv_coeff * (t_oven_k - t_new) + rad_coeff * (t_oven_k**4 - t_new**4)
            res = (c_th / dt) * (t_new - t_curr) - q_in
            jac = (c_th / dt) + conv_coeff + 4.0 * rad_coeff * (t_new**3)
            delta = -res / jac
            t_new += delta
            if abs(delta) < 1e-11:
                break
        q_step = conv_coeff * (t_oven_k - t_new) + rad_coeff * (t_oven_k**4 - t_new**4)
        q_cum_j += q_step * dt
        t_curr = t_new
        t_hist[step] = t_curr - 273.15

    de_j = c_th * (t_hist[-1] - t_hist[0])
    e_err = abs(de_j - q_cum_j) / max(abs(q_cum_j), 1.0)
    return t_hist, float(e_err)


def solve_reflow_oven_profile(spec: ReflowProfileSpec) -> dict[str, Any]:
    """Simulate nonlinear convective+radiative SMT reflow profile for BGA vs 0402."""
    if spec.dt_s <= 0.0 or spec.total_time_s <= spec.dt_s:
        raise ValueError("Require total_time_s > dt_s > 0")

    bga_t, bga_err = _integrate_body(spec.bga_c_th_j_k, spec.bga_area_m2, spec)
    r_t, r_err = _integrate_body(spec.r0402_c_th_j_k, spec.r0402_area_m2, spec)

    bga_peak = float(np.max(bga_t))
    r_peak = float(np.max(r_t))
    delta_t_lag = float(np.max(r_t - bga_t))
    bga_tal = float(np.sum(bga_t >= spec.liquidus_c) * spec.dt_s)
    r_tal = float(np.sum(r_t >= spec.liquidus_c) * spec.dt_s)
    max_e_err = max(bga_err, r_err)
    ok = max_e_err < 1e-10 and r_peak > bga_peak and r_tal > 0.0

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="Lumped_Nonlinear_Convection_StefanBoltzmann_Reflow_ODE",
        material_basis="sac305_lumped_bga_and_0402_thermal_mass",
        validity_bounds=(
            f"BGA_pk={bga_peak:.1f}C (TAL={bga_tal:.0f}s), "
            f"0402_pk={r_peak:.1f}C (TAL={r_tal:.0f}s)",
            f"dT_lag={delta_t_lag:.1f}K, E_err={max_e_err:.2e}",
        ),
        failure_conditions=(
            "Lumped thermal bodies; omits local PCB copper plane spreading & shadowing",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "max_energy_err_rel": float(max_e_err),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "screen_only",
        "bga_peak_c": bga_peak,
        "r0402_peak_c": r_peak,
        "max_delta_t_lag_k": delta_t_lag,
        "bga_tal_s": bga_tal,
        "r0402_tal_s": r_tal,
        "max_energy_err_rel": float(max_e_err),
        "provenance": prov,
    }
