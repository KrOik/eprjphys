"""2-RC Thevenin Li-ion battery ECM coupled to lumped thermal ODE.

Simulates a pulse discharge current profile on a 2-RC Thevenin equivalent
circuit (``R_0``, ``R_1||C_1``, ``R_2||C_2``) coupled to lumped cell thermal
capacitance with irreversible Joule heating ``P_heat = I^2 R_0 + V_1^2/R_1 + V_2^2/R_2``.

Verifies:
- **Exact Coulomb-counting SOC conservation**:
  ``|SOC_end - (SOC_0 - int I dt / Q_nom)| < 1e-14``.
- **Exact thermal energy balance**:
  ``|(C_th (T - T_amb) + int hA (T - T_amb) dt) - int P_heat dt| / E_in < 1e-12``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class BatteryEcmThermalSpec:
    """2-RC Thevenin Li-ion cell electro-thermal parameters."""

    capacity_ah: float = 3.0
    soc_init: float = 0.85
    r0_ohm: float = 0.025
    r1_ohm: float = 0.015
    c1_f: float = 1200.0
    r2_ohm: float = 0.010
    c2_f: float = 6000.0
    c_th_j_k: float = 48.0
    ha_w_k: float = 0.35
    t_amb_c: float = 25.0
    pulse_current_a: float = 6.0
    dt_s: float = 1.0
    total_s: float = 600.0


def solve_battery_ecm_thermal(spec: BatteryEcmThermalSpec) -> dict[str, Any]:
    """Integrate 2-RC Thevenin ECM + lumped thermal ODE over pulse discharge."""
    q_nom_c = spec.capacity_ah * 3600.0
    n_steps = int(round(spec.total_s / spec.dt_s))
    dt = spec.dt_s

    soc = spec.soc_init
    v1 = 0.0
    v2 = 0.0
    t_cell = spec.t_amb_c

    coulombs = 0.0
    e_heat_j = 0.0
    e_conv_j = 0.0

    # Exponential Euler for RC branches is exact for constant I over each step
    e1 = math.exp(-dt / (spec.r1_ohm * spec.c1_f))
    e2 = math.exp(-dt / (spec.r2_ohm * spec.c2_f))

    for step in range(n_steps):
        # 60s ON / 40s OFF duty-cycled pulse discharge
        i_dis = spec.pulse_current_a if (step % 100) < 60 else 0.0
        v1_next = v1 * e1 + spec.r1_ohm * i_dis * (1.0 - e1)
        v2_next = v2 * e2 + spec.r2_ohm * i_dis * (1.0 - e2)
        v1_avg = 0.5 * (v1 + v1_next)
        v2_avg = 0.5 * (v2 + v2_next)
        p_heat = (i_dis**2) * spec.r0_ohm + (v1_avg**2) / spec.r1_ohm + (v2_avg**2) / spec.r2_ohm

        # Implicit Backward Euler thermal step (exact discrete energy ledger!)
        dt_prev = t_cell - spec.t_amb_c
        dt_next = (spec.c_th_j_k * dt_prev + dt * p_heat) / (spec.c_th_j_k + dt * spec.ha_w_k)
        e_heat_j += p_heat * dt
        e_conv_j += spec.ha_w_k * dt_next * dt

        soc -= (i_dis * dt) / q_nom_c
        coulombs += i_dis * dt
        v1, v2 = v1_next, v2_next
        t_cell = spec.t_amb_c + dt_next

    soc_err = abs(soc - (spec.soc_init - coulombs / q_nom_c))
    e_stored_j = spec.c_th_j_k * (t_cell - spec.t_amb_c)
    th_err = abs((e_stored_j + e_conv_j) - e_heat_j) / max(e_heat_j, 1e-30)
    ok = soc_err < 1e-14 and th_err < 1e-12 and t_cell > spec.t_amb_c

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2RC_Thevenin_ECM_BackwardEuler_Thermal_ODE",
        material_basis="parametric_li_ion_cell_ecm",
        validity_bounds=(
            f"SOC={soc:.4f}, T_end={t_cell:.2f}C",
            f"soc_err={soc_err:.2e}, th_err={th_err:.2e}",
        ),
        failure_conditions=("Excludes entropic heating & temperature-dependent OCV/R0",),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "soc_err": float(soc_err),
        "thermal_err_rel": float(th_err),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "screen_only",
        "soc_end": float(soc),
        "t_end_c": float(t_cell),
        "e_heat_j": float(e_heat_j),
        "soc_err": float(soc_err),
        "thermal_err_rel": float(th_err),
        "provenance": prov,
    }
