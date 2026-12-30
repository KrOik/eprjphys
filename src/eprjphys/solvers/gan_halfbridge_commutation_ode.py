"""Nonlinear GaN/SiC half-bridge switching commutation ODE solver.

Integrates the coupled power-loop inductance ``L_loop``, stray loop resistance
``R_loop``, and voltage-dependent output capacitance
``C_oss(V_ds) = C_0 / sqrt(1 + V_ds / V_0)`` during a hard turn-off transient
using ``scipy.integrate.solve_ivp`` (``Radau`` implicit stiff solver):

    dI_L / dt   = (V_bus - V_ds - R_loop * I_L) / L_loop
    dV_ds / dt  = (I_L - I_ch(t)) / C_oss(V_ds)

Computes exact drain voltage overshoot (V), peak ``dV/dt`` (V/ns), ringing
frequency, and verifies the exact **inductive-to-capacitive energy balance**
``E_source + E_L0 + E_C0 == E_L_end + E_C_end + E_R_loss + E_ch_loss``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.integrate import solve_ivp

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class GanCommutationSpec:
    """Parameters for a GaN/SiC half-bridge turn-off commutation event."""

    v_bus_v: float = 400.0
    i_load_a: float = 15.0
    l_loop_nh: float = 8.0
    r_loop_ohm: float = 0.8
    c_oss_400v_pf: float = 80.0
    v_ref_coss_v: float = 400.0
    t_fall_ns: float = 4.0
    v_ds_rating_v: float = 650.0


def _c_oss_f(v_ds: float, c_0: float, v_knee: float) -> float:
    return c_0 / math.sqrt(1.0 + max(v_ds, 0.0) / v_knee)


def _e_coss_j(v_ds: float, c_0: float, v_knee: float) -> float:
    """Exact integral int_0^{V} v * C_0 / sqrt(1 + v/V_k) dv."""
    v = max(v_ds, 0.0)
    u = 1.0 + v / v_knee
    # Let u = 1 + v/v_k => v = v_k*(u-1), dv = v_k*du
    # int (u-1)/sqrt(u) du = (2/3)*u^(3/2) - 2*u^(1/2) evaluated from 1 to u.
    return c_0 * (v_knee**2) * ((2.0 / 3.0) * (u**1.5) - 2.0 * (u**0.5) + (4.0 / 3.0))


def solve_gan_commutation_ode(spec: GanCommutationSpec) -> dict[str, Any]:
    """Integrate nonlinear GaN/SiC turn-off commutation & energy ledger."""
    if spec.v_bus_v <= 0.0 or spec.i_load_a <= 0.0 or spec.l_loop_nh <= 0.0:
        raise ValueError("v_bus_v, i_load_a, and l_loop_nh must be positive")
    if spec.c_oss_400v_pf <= 0.0 or spec.t_fall_ns <= 0.0 or spec.r_loop_ohm < 0.0:
        raise ValueError("Invalid Coss, fall time, or loop resistance")

    l_h = spec.l_loop_nh * 1e-9
    v_knee = 25.0
    c_400 = spec.c_oss_400v_pf * 1e-12
    c_0 = c_400 * math.sqrt(1.0 + spec.v_ref_coss_v / v_knee)
    t_f = spec.t_fall_ns * 1e-9
    t_end = max(t_f * 10.0, 40.0e-9)

    def _i_ch(t_s: float) -> float:
        if t_s <= 0.0:
            return spec.i_load_a
        if t_s >= t_f:
            return 0.0
        return spec.i_load_a * (1.0 - t_s / t_f)

    def _rhs(t_s: float, y: np.ndarray) -> np.ndarray:
        i_l, v_ds, _e_src, _e_r, _e_ch = y
        ic = _i_ch(t_s)
        c_v = _c_oss_f(float(v_ds), c_0, v_knee)
        di_dt = (spec.v_bus_v - v_ds - spec.r_loop_ohm * i_l) / l_h
        dv_dt = (i_l - ic) / c_v
        return np.array(
            [di_dt, dv_dt, spec.v_bus_v * i_l, spec.r_loop_ohm * i_l * i_l, max(v_ds, 0.0) * ic]
        )

    y0 = np.array([spec.i_load_a, 0.0, 0.0, 0.0, 0.0], dtype=np.float64)
    sol = solve_ivp(
        _rhs,
        (0.0, t_end),
        y0,
        method="Radau",
        rtol=1e-8,
        atol=1e-10,
        max_step=t_end / 150.0,
    )
    if not sol.success:
        raise RuntimeError(f"GaN commutation ODE failed: {sol.message}")

    i_arr = sol.y[0]
    v_arr = sol.y[1]
    e_src = float(sol.y[2, -1])
    e_r = float(sol.y[3, -1])
    e_ch = float(sol.y[4, -1])

    e_l0 = 0.5 * l_h * (spec.i_load_a**2)
    e_l_end = 0.5 * l_h * float(i_arr[-1] ** 2)
    e_c_end = _e_coss_j(float(v_arr[-1]), c_0, v_knee)
    e_in = e_src + e_l0
    e_out = e_l_end + e_c_end + e_r + e_ch
    energy_err_rel = abs(e_in - e_out) / max(abs(e_in), 1e-30)

    v_peak_v = float(np.max(v_arr))
    overshoot_v = max(0.0, v_peak_v - spec.v_bus_v)
    dv_dt_max_v_ns = float(np.max(np.abs(np.diff(v_arr) / np.diff(sol.t)))) * 1e-9
    f_ring_mhz = 1.0 / (2.0 * math.pi * math.sqrt(l_h * c_400)) * 1e-6
    util_pct = 100.0 * v_peak_v / spec.v_ds_rating_v

    if util_pct <= 80.0:
        status = "pass"
    elif util_pct <= 95.0:
        status = "warn"
    else:
        status = "over_voltage"

    conf = "verified" if energy_err_rel < 1e-5 else "screen_only"
    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="Nonlinear_GaN_HalfBridge_Commutation_Radau_ODE",
        material_basis="voltage_dependent_coss_and_power_loop_RL",
        validity_bounds=(
            f"V_pk={v_peak_v:.1f} V (+{overshoot_v:.1f} V), dV/dt={dv_dt_max_v_ns:.1f} V/ns",
            f"f_ring={f_ring_mhz:.1f} MHz, energy_err={energy_err_rel:.2e}",
        ),
        failure_conditions=(
            "Linear channel current ramp approximates gate-charge Miller plateau dynamics",
        ),
        confidence_level=conf,
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(energy_err_rel < 1e-5),
        "energy_err_rel": float(energy_err_rel),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": conf,
        "status": status,
        "v_peak_v": float(v_peak_v),
        "overshoot_v": float(overshoot_v),
        "rating_util_pct": float(util_pct),
        "dv_dt_max_v_ns": float(dv_dt_max_v_ns),
        "f_ring_mhz": float(f_ring_mhz),
        "e_off_uj": float((e_ch + e_r) * 1e6),
        "energy_err_rel": float(energy_err_rel),
        "provenance": prov,
    }
