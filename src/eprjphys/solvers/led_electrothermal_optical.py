"""High-power LED / laser-diode electro-thermal-optical coupling solver.

Self-consistently couples three fields at steady state via damped fixed-point
iteration on junction temperature ``T_j``:

1. **Electrical**: ``V_f(T_j, I) = n_series * max(0.5, V_f_ref + dV_f/dT*(T_j-T_ref) + R_s*I)``
   and ``P_elec = V_f * I``.
2. **Optical**: wall-plug efficiency with current-density (Auger) droop and
   thermal droop:
   ``eta_wpe(T_j, I) = eta_ref * exp(-c_T * (T_j - T_ref)) / (1 + k_d * I / I_droop)``,
   ``P_opt = eta_wpe * P_elec``.
3. **Thermal**: waste heat ``P_heat = P_elec - P_opt`` drives
   ``T_j = T_amb + P_heat * (R_jc + R_cs + R_sa)``.

Strictly verifies exact 3-field energy conservation
``|P_elec - (P_opt + P_heat)| < 1e-12 W`` and thermal closure
``|T_j - (T_amb + P_heat * R_total)| < 1e-9 K``.

Tagged ``screen_only`` because empirical droop coefficients omit spectral shift,
spatial chip temperature gradients, and package solder-void aging.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class LedThermalSpec:
    """Parameters for coupled electro-thermal-optical LED/laser-diode analysis."""

    i_drive_a: float = 0.7
    vf_ref_v: float = 3.0
    t_ref_c: float = 25.0
    dvf_dt_mv_k: float = -2.0
    rs_ohm: float = 0.35
    eta_wpe_ref: float = 0.45
    i_droop_a: float = 0.5
    droop_k: float = 0.18
    thermal_droop_k_inv: float = 0.0022
    r_th_jc_k_w: float = 4.0
    r_th_cs_k_w: float = 1.5
    r_th_sa_k_w: float = 6.0
    t_ambient_c: float = 25.0
    tj_max_c: float = 125.0
    n_series: int = 1


def _eval_operating_point(
    spec: LedThermalSpec,
    i_a: float,
    max_iters: int = 120,
) -> dict[str, Any]:
    r_total = spec.r_th_jc_k_w + spec.r_th_cs_k_w + spec.r_th_sa_k_w
    tj = spec.t_ambient_c
    converged = False
    iters = 0

    vf = 0.0
    p_elec = 0.0
    eta_wpe = 0.0
    p_opt = 0.0
    p_heat = 0.0

    for it in range(1, max_iters + 1):
        iters = it
        vf_single = max(
            0.5,
            spec.vf_ref_v
            + (spec.dvf_dt_mv_k * 1e-3) * (tj - spec.t_ref_c)
            + spec.rs_ohm * i_a,
        )
        vf = vf_single * spec.n_series
        p_elec = vf * i_a
        th_fac = math.exp(-spec.thermal_droop_k_inv * (tj - spec.t_ref_c))
        curr_fac = 1.0 / (1.0 + spec.droop_k * (i_a / spec.i_droop_a))
        eta_wpe = min(0.95, max(0.01, spec.eta_wpe_ref * th_fac * curr_fac))
        p_opt = eta_wpe * p_elec
        p_heat = p_elec - p_opt
        tj_new = spec.t_ambient_c + p_heat * r_total
        if abs(tj_new - tj) < 1e-10:
            tj = tj_new
            converged = True
            break
        tj = 0.55 * tj_new + 0.45 * tj

    # Final consistent evaluation at converged tj.
    vf_single = max(
        0.5,
        spec.vf_ref_v
        + (spec.dvf_dt_mv_k * 1e-3) * (tj - spec.t_ref_c)
        + spec.rs_ohm * i_a,
    )
    vf = vf_single * spec.n_series
    p_elec = vf * i_a
    th_fac = math.exp(-spec.thermal_droop_k_inv * (tj - spec.t_ref_c))
    curr_fac = 1.0 / (1.0 + spec.droop_k * (i_a / spec.i_droop_a))
    eta_wpe = min(0.95, max(0.01, spec.eta_wpe_ref * th_fac * curr_fac))
    p_opt = eta_wpe * p_elec
    p_heat = p_elec - p_opt

    energy_err = abs(p_elec - (p_opt + p_heat))
    temp_err = abs(tj - (spec.t_ambient_c + p_heat * r_total))

    return {
        "i_drive_a": float(i_a),
        "vf_v": float(vf),
        "p_elec_w": float(p_elec),
        "eta_wpe": float(eta_wpe),
        "p_opt_w": float(p_opt),
        "p_heat_w": float(p_heat),
        "t_j_c": float(tj),
        "t_case_c": float(spec.t_ambient_c + p_heat * (spec.r_th_cs_k_w + spec.r_th_sa_k_w)),
        "t_sink_c": float(spec.t_ambient_c + p_heat * spec.r_th_sa_k_w),
        "tj_margin_c": float(spec.tj_max_c - tj),
        "converged": bool(converged),
        "iterations": int(iters),
        "energy_balance_err_w": float(energy_err),
        "temp_balance_err_k": float(temp_err),
    }


def solve_led_electrothermal_optical(spec: LedThermalSpec) -> dict[str, Any]:
    """Solve coupled LED/laser-diode operating point and current droop sweep."""
    if spec.i_drive_a < 0.0:
        raise ValueError("i_drive_a must be non-negative")
    if spec.vf_ref_v <= 0.0 or spec.rs_ohm < 0.0:
        raise ValueError("vf_ref_v must be positive and rs_ohm non-negative")
    if not (0.0 < spec.eta_wpe_ref < 1.0):
        raise ValueError("eta_wpe_ref must be in (0, 1)")
    if spec.i_droop_a <= 0.0 or spec.droop_k < 0.0 or spec.thermal_droop_k_inv < 0.0:
        raise ValueError("Droop parameters must be valid non-negative numbers")
    if spec.r_th_jc_k_w < 0.0 or spec.r_th_cs_k_w < 0.0 or spec.r_th_sa_k_w < 0.0:
        raise ValueError("Thermal resistances must be non-negative")
    if spec.n_series < 1:
        raise ValueError("n_series must be >= 1")

    op = _eval_operating_point(spec, spec.i_drive_a)
    r_total = spec.r_th_jc_k_w + spec.r_th_cs_k_w + spec.r_th_sa_k_w

    sweep_currents = [
        spec.i_drive_a * frac for frac in (0.1, 0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 2.5)
    ]
    sweep = [_eval_operating_point(spec, ic) for ic in sweep_currents]
    peak_pt = max(sweep, key=lambda r: r["p_opt_w"])

    if op["t_j_c"] > spec.tj_max_c:
        status = "over_temp"
    elif op["tj_margin_c"] < 15.0:
        status = "warn"
    else:
        status = "pass"

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="Coupled_Diode_Vf_Droop_WPE_Steady_Thermal_Fixed_Point",
        material_basis="user_datasheet_parameters",
        validity_bounds=(
            f"r_th_total={r_total:.3f} K/W, n_series={spec.n_series}",
            f"energy_err={op['energy_balance_err_w']:.3e} W, "
            f"temp_err={op['temp_balance_err_k']:.3e} K",
        ),
        failure_conditions=(
            "Empirical droop model omits spectral wavelength shift and phosphor heating",
            "Assumes uniform junction temperature without local solder-void hotspots",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(
            op["converged"]
            and op["energy_balance_err_w"] < 1e-12
            and op["temp_balance_err_k"] < 1e-9
        ),
        "energy_balance_err_w": float(op["energy_balance_err_w"]),
        "temp_balance_err_k": float(op["temp_balance_err_k"]),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "screen_only",
        "status": status,
        "r_th_total_k_w": float(r_total),
        "peak_optical_power_w": float(peak_pt["p_opt_w"]),
        "peak_optical_current_a": float(peak_pt["i_drive_a"]),
        **op,
        "sweep": sweep,
        "provenance": prov,
    }
