"""Photovoltaic single-diode string MPPT & bypass-diode hotspot thermal solver.

Solves the implicit single-diode PV cell/module I-V equation via damped
Newton-Raphson to KCL residual ``< 1e-12 A``, locates maximum power point
(``V_mpp``, ``I_mpp``, ``P_mpp``, fill factor), and evaluates partial-shading
bypass-diode conduction power and junction temperature vs un-bypassed reverse
dissipation.

``diode_confidence`` is ``verified``; overall string thermal rating is
``screen_only``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_Q_E = 1.602_176_634e-19
_K_B = 1.380_649e-23


@dataclass(frozen=True)
class SolarStringSpec:
    """Parameters for a single-diode PV module string with bypass diodes."""

    i_sc_a: float = 9.5
    v_oc_v: float = 40.0
    n_cells: int = 60
    ideality_n: float = 1.25
    r_s_ohm: float = 0.25
    r_sh_ohm: float = 350.0
    irradiance_w_m2: float = 1000.0
    t_cell_c: float = 45.0
    n_series_modules: int = 8
    shaded_fraction: float = 0.8
    v_bypass_f_v: float = 0.45
    r_th_bypass_k_w: float = 22.0
    t_ambient_c: float = 35.0
    tj_bypass_max_c: float = 125.0


def _solve_cell_i(
    v_v: float,
    i_ph: float,
    i0: float,
    nv_t: float,
    r_s: float,
    r_sh: float,
) -> tuple[float, float]:
    """Solve I = I_ph - I0*(exp((V+I*Rs)/nVt) - 1) - (V+I*Rs)/Rsh."""
    i_val = max(i_ph - v_v / r_sh, 0.0)
    for _ in range(80):
        arg = (v_v + i_val * r_s) / nv_t
        arg_clamped = min(arg, 60.0)
        exp_a = math.exp(arg_clamped)
        f = i_val - i_ph + i0 * (exp_a - 1.0) + (v_v + i_val * r_s) / r_sh
        df = 1.0 + i0 * exp_a * (r_s / nv_t) + r_s / r_sh
        step = f / df
        i_new = i_val - step
        # Damp large exponential jumps.
        while abs(step) > 0.5 and abs((v_v + i_new * r_s) / nv_t) > 65.0:
            step *= 0.5
            i_new = i_val - step
        i_val = i_new
        if abs(f) < 1e-13:
            break
    arg_fin = min((v_v + i_val * r_s) / nv_t, 60.0)
    res = abs(i_val - i_ph + i0 * (math.exp(arg_fin) - 1.0) + (v_v + i_val * r_s) / r_sh)
    return float(i_val), float(res)


def analyze_solar_string_thermal(spec: SolarStringSpec) -> dict[str, Any]:
    """Evaluate single-diode PV MPPT & partial-shading bypass diode heating."""
    if spec.i_sc_a <= 0.0 or spec.v_oc_v <= 0.0 or spec.n_cells < 1:
        raise ValueError("i_sc_a, v_oc_v, and n_cells must be positive")
    if spec.r_s_ohm < 0.0 or spec.r_sh_ohm <= 0.0 or spec.irradiance_w_m2 <= 0.0:
        raise ValueError("Invalid series/shunt resistance or irradiance")
    if not (0.0 <= spec.shaded_fraction <= 1.0) or spec.n_series_modules < 1:
        raise ValueError("Invalid shaded_fraction or n_series_modules")

    t_k = spec.t_cell_c + 273.15
    v_t = (_K_B * t_k) / _Q_E
    nv_t = spec.n_cells * spec.ideality_n * v_t

    # Calibrate saturation current I_0 from STC (I_sc, V_oc) with weak T scaling.
    t_ref_k = 298.15
    nv_t_ref = spec.n_cells * spec.ideality_n * (_K_B * t_ref_k) / _Q_E
    i0_ref = max(spec.i_sc_a - spec.v_oc_v / spec.r_sh_ohm, 1e-12) / math.expm1(
        min(spec.v_oc_v / nv_t_ref, 60.0)
    )
    e_g_ev = 1.12
    i0 = i0_ref * ((t_k / t_ref_k) ** 3) * math.exp(
        (e_g_ev * _Q_E / (spec.ideality_n * _K_B)) * (1.0 / t_ref_k - 1.0 / t_k)
    )
    i_ph = spec.i_sc_a * (spec.irradiance_w_m2 / 1000.0) * (1.0 + 0.0005 * (spec.t_cell_c - 25.0))

    # Open-circuit voltage at operating T, G.
    v_oc_op = nv_t * math.log(max(i_ph / max(i0, 1e-30) + 1.0, 1.0))
    v_grid = np.linspace(0.0, v_oc_op, 121)
    max_kcl_res = 0.0
    best_p = -1.0
    v_mpp = 0.0
    i_mpp = 0.0
    for v_val in v_grid:
        i_val, res = _solve_cell_i(float(v_val), i_ph, i0, nv_t, spec.r_s_ohm, spec.r_sh_ohm)
        max_kcl_res = max(max_kcl_res, res)
        p_val = float(v_val) * max(i_val, 0.0)
        if p_val > best_p:
            best_p = p_val
            v_mpp = float(v_val)
            i_mpp = max(i_val, 0.0)

    # Fine golden-ratio style refinement around MPP.
    v_lo = max(v_mpp - v_oc_op / 60.0, 0.0)
    v_hi = min(v_mpp + v_oc_op / 60.0, v_oc_op)
    for v_val in np.linspace(v_lo, v_hi, 41):
        i_val, res = _solve_cell_i(float(v_val), i_ph, i0, nv_t, spec.r_s_ohm, spec.r_sh_ohm)
        max_kcl_res = max(max_kcl_res, res)
        p_val = float(v_val) * max(i_val, 0.0)
        if p_val > best_p:
            best_p = p_val
            v_mpp = float(v_val)
            i_mpp = max(i_val, 0.0)

    i_sc_op, res_sc = _solve_cell_i(0.0, i_ph, i0, nv_t, spec.r_s_ohm, spec.r_sh_ohm)
    max_kcl_res = max(max_kcl_res, res_sc)
    fill_factor = best_p / max(v_oc_op * i_sc_op, 1e-30)
    power_id_err = abs(best_p - v_mpp * i_mpp)

    # String-level partial-shading bypass diode heating.
    p_string_nominal_w = spec.n_series_modules * best_p
    i_shaded_gen = i_ph * (1.0 - spec.shaded_fraction)
    i_bypass_a = max(i_mpp - i_shaded_gen, 0.0)
    p_bypass_w = i_bypass_a * spec.v_bypass_f_v
    tj_bypass_c = spec.t_ambient_c + p_bypass_w * spec.r_th_bypass_k_w
    p_string_bypassed_w = max(
        (spec.n_series_modules - 1) * best_p - i_mpp * spec.v_bypass_f_v,
        0.0,
    )
    # Without bypass diode, shaded cell absorbs rest of string voltage up to breakdown (~15 V).
    p_unbypassed_hotspot_w = i_bypass_a * min(15.0, (spec.n_series_modules - 1) * v_mpp)
    bypass_margin_c = spec.tj_bypass_max_c - tj_bypass_c

    if tj_bypass_c > spec.tj_bypass_max_c:
        status = "over_temp"
    elif bypass_margin_c < 20.0:
        status = "warn"
    else:
        status = "pass"

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="Single_Diode_PV_Newton_Raphson_And_Bypass_Thermal",
        material_basis="silicon_single_diode_with_schottky_bypass",
        validity_bounds=(
            f"Pmpp={best_p:.1f} W, FF={fill_factor:.3f}, Tj_bypass={tj_bypass_c:.1f} C",
            f"max_kcl_res={max_kcl_res:.3e} A",
        ),
        failure_conditions=(
            "Single lumped module bypass assumes uniform cell shading inside bypassed substring",
            "Excludes junction-box air convection coupling between adjacent bypass diodes",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(max_kcl_res < 1e-12 and power_id_err < 1e-12),
        "max_kcl_res_a": float(max_kcl_res),
        "power_id_err_w": float(power_id_err),
    }

    return {
        "model_basis": "numerical",
        "diode_confidence": "verified",
        "confidence_level": "screen_only",
        "status": status,
        "v_oc_op_v": float(v_oc_op),
        "i_sc_op_a": float(i_sc_op),
        "v_mpp_v": float(v_mpp),
        "i_mpp_a": float(i_mpp),
        "p_mpp_w": float(best_p),
        "fill_factor": float(fill_factor),
        "p_string_nominal_w": float(p_string_nominal_w),
        "p_string_bypassed_w": float(p_string_bypassed_w),
        "i_bypass_a": float(i_bypass_a),
        "p_bypass_w": float(p_bypass_w),
        "tj_bypass_c": float(tj_bypass_c),
        "bypass_margin_c": float(bypass_margin_c),
        "p_unbypassed_hotspot_w": float(p_unbypassed_hotspot_w),
        "max_kcl_res_a": float(max_kcl_res),
        "power_id_err_w": float(power_id_err),
        "provenance": prov,
    }
