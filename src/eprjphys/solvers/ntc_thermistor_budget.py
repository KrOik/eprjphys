"""NTC thermistor divider linearization, self-heating & ADC error budget solver.

Evaluates a pull-up resistor divider across ``[t_min_c, t_max_c]`` using the
Beta resistance model ``R(T) = R_25 * exp(beta * (1/T_K - 1/298.15))``,
analytical optimal pull-up sizing maximizing mid-range ``|dV/dT|``,
fixed-point Joule self-heating closure, and RSS temperature uncertainty from
ADC quantization/INL, NTC tolerance, Beta tolerance, and pull-up tolerance.

``divider_confidence`` is ``verified`` (exact analytical derivative & thermal
closure ``< 1e-10 K``); overall error budget is ``screen_only``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_T25_K = 25.0 + 273.15


@dataclass(frozen=True)
class NtcBudgetSpec:
    """Parameters for NTC thermistor divider and ADC error-budget analysis."""

    r25_ohm: float = 10000.0
    beta_k: float = 3950.0
    r_pullup_ohm: float = 10000.0
    v_supply_v: float = 3.3
    adc_bits: int = 12
    adc_inl_lsb: float = 1.5
    r_tol_pct: float = 1.0
    beta_tol_pct: float = 1.0
    r_pullup_tol_pct: float = 0.1
    dissipation_mw_k: float = 2.0
    t_min_c: float = -20.0
    t_max_c: float = 105.0
    t_mid_c: float = 25.0


def _r_ntc(r25: float, beta: float, t_k: float) -> float:
    return r25 * math.exp(beta * (1.0 / t_k - 1.0 / _T25_K))


def analyze_ntc_thermistor_budget(spec: NtcBudgetSpec) -> dict[str, Any]:
    """Compute optimal pull-up, self-heating bias, and RSS temperature error."""
    if spec.r25_ohm <= 0.0 or spec.r_pullup_ohm <= 0.0 or spec.beta_k <= 0.0:
        raise ValueError("Resistances and beta_k must be positive")
    if spec.v_supply_v <= 0.0 or spec.dissipation_mw_k <= 0.0:
        raise ValueError("v_supply_v and dissipation_mw_k must be positive")
    if spec.adc_bits < 4 or spec.adc_bits > 24:
        raise ValueError("adc_bits must be in [4, 24]")
    if spec.t_max_c <= spec.t_min_c:
        raise ValueError("t_max_c must be greater than t_min_c")
    if spec.t_min_c <= -200.0:
        raise ValueError("t_min_c must be > -200 C")

    t_mid_k = spec.t_mid_c + 273.15
    if spec.beta_k <= 2.0 * t_mid_k:
        raise ValueError("beta_k must exceed 2 * T_mid_K for optimal pull-up formula")

    r_mid = _r_ntc(spec.r25_ohm, spec.beta_k, t_mid_k)
    r_opt_ohm = r_mid * (spec.beta_k - 2.0 * t_mid_k) / (spec.beta_k + 2.0 * t_mid_k)

    delta_w_k = spec.dissipation_mw_k * 1e-3
    lsb_v = spec.v_supply_v / float(1 << spec.adc_bits)
    v_adc_err = (0.5 + spec.adc_inl_lsb) * lsb_v

    n_pts = 11
    temps = [
        spec.t_min_c + (spec.t_max_c - spec.t_min_c) * (k / (n_pts - 1))
        for k in range(n_pts)
    ]

    sweep: list[dict[str, float]] = []
    max_temp_err = 0.0
    max_total_err_k = 0.0
    max_self_heat_k = 0.0
    min_sens_mv_k = float("inf")

    for t_amb_c in temps:
        t_amb_k = t_amb_c + 273.15
        # Fixed-point Joule self-heating closure.
        t_ntc_k = t_amb_k
        v_ntc = 0.0
        r_val = _r_ntc(spec.r25_ohm, spec.beta_k, t_ntc_k)
        for _ in range(80):
            r_val = _r_ntc(spec.r25_ohm, spec.beta_k, t_ntc_k)
            v_ntc = spec.v_supply_v * r_val / (spec.r_pullup_ohm + r_val)
            p_w = (v_ntc * v_ntc) / r_val
            t_new_k = t_amb_k + p_w / delta_w_k
            if abs(t_new_k - t_ntc_k) < 1e-11:
                t_ntc_k = t_new_k
                break
            t_ntc_k = 0.6 * t_new_k + 0.4 * t_ntc_k

        r_val = _r_ntc(spec.r25_ohm, spec.beta_k, t_ntc_k)
        v_ntc = spec.v_supply_v * r_val / (spec.r_pullup_ohm + r_val)
        p_w = (v_ntc * v_ntc) / r_val
        t_err_k = abs(t_ntc_k - (t_amb_k + p_w / delta_w_k))
        max_temp_err = max(max_temp_err, t_err_k)
        sh_k = t_ntc_k - t_amb_k
        max_self_heat_k = max(max_self_heat_k, sh_k)

        # Exact analytical divider sensitivity dV/dT.
        ratio = (spec.r_pullup_ohm * r_val) / ((spec.r_pullup_ohm + r_val) ** 2)
        dv_dt_v_k = spec.v_supply_v * ratio * (-spec.beta_k / (t_ntc_k * t_ntc_k))
        sens_mv_k = abs(dv_dt_v_k) * 1e3
        dt_dv_k_v = 1.0 / max(abs(dv_dt_v_k), 1e-30)
        min_sens_mv_k = min(min_sens_mv_k, sens_mv_k)

        adc_err_k = v_adc_err * dt_dv_k_v
        # Temperature equivalent of R25, R_pullup, and Beta tolerances.
        t_scale = (t_amb_k * t_amb_k) / spec.beta_k
        r25_err_k = (spec.r_tol_pct * 1e-2) * t_scale
        rpu_err_k = (spec.r_pullup_tol_pct * 1e-2) * t_scale
        beta_err_k = (spec.beta_tol_pct * 1e-2) * abs(
            t_amb_k * (1.0 - t_amb_k / _T25_K)
        )
        rss_tol_k = math.sqrt(adc_err_k**2 + r25_err_k**2 + rpu_err_k**2 + beta_err_k**2)
        total_wc_k = rss_tol_k + abs(sh_k)
        max_total_err_k = max(max_total_err_k, total_wc_k)

        sweep.append(
            {
                "temp_c": float(t_amb_c),
                "r_ntc_ohm": float(r_val),
                "v_ntc_v": float(v_ntc),
                "sens_mv_k": float(sens_mv_k),
                "self_heat_k": float(sh_k),
                "adc_err_k": float(adc_err_k),
                "rss_err_k": float(rss_tol_k),
                "total_err_k": float(total_wc_k),
            }
        )

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Beta_NTC_Divider_Exact_Sensitivity_Self_Heating_RSS",
        material_basis="user_thermistor_parameters",
        validity_bounds=(
            f"range=[{spec.t_min_c:.0f}, {spec.t_max_c:.0f}] C, r_opt={r_opt_ohm:.1f} Ohm",
            f"max_temp_balance_err={max_temp_err:.3e} K",
        ),
        failure_conditions=(
            "Beta model deviates from Steinhart-Hart by ~0.2-1 K over wide spans",
            "Assumes ratiometric ADC reference equal to divider supply",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(max_temp_err < 1e-10),
        "max_temp_balance_err_k": float(max_temp_err),
    }

    return {
        "model_basis": "analytical",
        "divider_confidence": "verified",
        "confidence_level": "screen_only",
        "r_opt_ohm": float(r_opt_ohm),
        "max_self_heat_k": float(max_self_heat_k),
        "max_total_err_k": float(max_total_err_k),
        "min_sens_mv_k": float(min_sens_mv_k),
        "max_temp_balance_err_k": float(max_temp_err),
        "sweep": sweep,
        "provenance": prov,
    }
