"""Gate-drive loop RLC ringing, damping & Miller parasitic turn-on solver.

Evaluates exact 2nd-order series RLC step response of the MOSFET/IGBT gate
loop (``L_gate``, ``R_g_ext + R_g_int``, ``C_iss``), critical damping gate
resistance, exact analytical overshoot vs closed-form waveform, Miller
``C_gd * dV/dt`` parasitic turn-on bump, and external resistor power loss.

``rlc_confidence`` is ``verified`` (exact analytical 2nd-order step response);
overall risk assessment is tagged ``screen_only``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class GateRingingSpec:
    """Parameters for gate-drive ringing, damping, and Miller turn-on analysis."""

    v_drv_v: float = 12.0
    v_gs_max_v: float = 20.0
    v_gs_th_v: float = 2.5
    l_gate_nh: float = 15.0
    r_g_ext_ohm: float = 2.2
    r_g_int_ohm: float = 1.5
    c_iss_nf: float = 2.5
    c_gd_pf: float = 150.0
    q_g_nc: float = 45.0
    f_sw_khz: float = 100.0
    v_bus_v: float = 48.0
    dv_dt_v_ns: float = 10.0
    r_g_off_ohm: float = 4.7


def analyze_gate_drive_ringing(spec: GateRingingSpec) -> dict[str, Any]:
    """Compute gate-loop damping, exact step response, and Miller turn-on risk."""
    if spec.v_drv_v <= 0.0 or spec.v_gs_max_v <= 0.0 or spec.v_gs_th_v <= 0.0:
        raise ValueError("Gate voltages must be positive")
    if spec.l_gate_nh <= 0.0 or spec.c_iss_nf <= 0.0 or spec.c_gd_pf < 0.0:
        raise ValueError("l_gate_nh and c_iss_nf must be > 0, c_gd_pf >= 0")
    if spec.r_g_ext_ohm < 0.0 or spec.r_g_int_ohm < 0.0 or spec.r_g_off_ohm < 0.0:
        raise ValueError("Gate resistances must be non-negative")
    if spec.r_g_ext_ohm + spec.r_g_int_ohm <= 0.0:
        raise ValueError("Total gate resistance must be positive")
    if spec.f_sw_khz <= 0.0 or spec.q_g_nc < 0.0 or spec.v_bus_v < 0.0 or spec.dv_dt_v_ns < 0.0:
        raise ValueError("Invalid switching or bus parameters")

    l_h = spec.l_gate_nh * 1e-9
    c_iss = spec.c_iss_nf * 1e-9
    c_gd = spec.c_gd_pf * 1e-12
    r_tot = spec.r_g_ext_ohm + spec.r_g_int_ohm
    z_char = math.sqrt(l_h / c_iss)
    w_n = 1.0 / math.sqrt(l_h * c_iss)
    f_ring_mhz = w_n / (2.0 * math.pi) * 1e-6
    zeta = r_tot / (2.0 * z_char)
    r_crit_ext_ohm = max(0.0, 2.0 * z_char - spec.r_g_int_ohm)

    if zeta < 1.0 - 1e-9:
        v_gs_peak_v = spec.v_drv_v * (
            1.0 + math.exp(-math.pi * zeta / math.sqrt(1.0 - zeta * zeta))
        )
        overshoot_pct = 100.0 * (v_gs_peak_v - spec.v_drv_v) / spec.v_drv_v
        regime = "underdamped"
    elif abs(zeta - 1.0) <= 1e-9:
        v_gs_peak_v = spec.v_drv_v
        overshoot_pct = 0.0
        regime = "critical"
    else:
        v_gs_peak_v = spec.v_drv_v
        overshoot_pct = 0.0
        regime = "overdamped"

    # Closed-form 100-sample time-domain waveform over 4 ringing periods.
    t_end = max(4.0 / max(f_ring_mhz * 1e6, 1.0), 8.0 / max(w_n * min(zeta, 1.0), 1.0))
    n_pts = 100
    waveform: list[dict[str, float]] = []
    for k in range(n_pts):
        t = t_end * k / (n_pts - 1)
        if zeta < 1.0 - 1e-9:
            w_d = w_n * math.sqrt(1.0 - zeta * zeta)
            scale = math.exp(-zeta * w_n * t)
            v = spec.v_drv_v * (
                1.0 - scale * (math.cos(w_d * t) + (zeta * w_n / w_d) * math.sin(w_d * t))
            )
        elif abs(zeta - 1.0) <= 1e-9:
            v = spec.v_drv_v * (1.0 - (1.0 + w_n * t) * math.exp(-w_n * t))
        else:
            s_root = math.sqrt(zeta * zeta - 1.0)
            p1 = -w_n * (zeta - s_root)
            p2 = -w_n * (zeta + s_root)
            v = spec.v_drv_v * (1.0 - (p2 * math.exp(p1 * t) - p1 * math.exp(p2 * t)) / (p2 - p1))
        waveform.append({"t_ns": float(t * 1e9), "v_gs_v": float(v)})

    wave_peak_v = max(pt["v_gs_v"] for pt in waveform)
    peak_match_rel = abs(wave_peak_v - v_gs_peak_v) / spec.v_drv_v

    # Miller parasitic turn-on bump during opposing-switch dv/dt.
    if spec.dv_dt_v_ns > 0.0 and spec.v_bus_v > 0.0 and spec.r_g_off_ohm > 0.0:
        dv_dt_v_s = spec.dv_dt_v_ns * 1e9
        t_rise = spec.v_bus_v / dv_dt_v_s
        tau_off = spec.r_g_off_ohm * c_iss
        v_miller_peak_v = spec.r_g_off_ohm * c_gd * dv_dt_v_s * (1.0 - math.exp(-t_rise / tau_off))
    else:
        v_miller_peak_v = 0.0

    miller_margin_v = spec.v_gs_th_v - v_miller_peak_v
    miller_risk = v_miller_peak_v >= 0.8 * spec.v_gs_th_v
    v_gs_margin_v = spec.v_gs_max_v - v_gs_peak_v

    p_drv_total_w = (spec.q_g_nc * 1e-9) * spec.v_drv_v * (spec.f_sw_khz * 1e3)
    p_rg_ext_w = p_drv_total_w * (spec.r_g_ext_ohm / r_tot)

    if v_gs_peak_v > spec.v_gs_max_v or v_miller_peak_v > spec.v_gs_th_v:
        status = "fail"
    elif v_gs_margin_v < 2.0 or miller_risk:
        status = "warn"
    else:
        status = "pass"

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Series_RLC_Step_Response_And_Miller_Cgd_dVdt",
        material_basis="user_fet_and_layout_parameters",
        validity_bounds=(
            f"regime={regime}, zeta={zeta:.3f}, r_crit_ext={r_crit_ext_ohm:.2f} Ohm",
            f"wave_vs_analytic_rel={peak_match_rel:.3e}",
        ),
        failure_conditions=(
            "Constant C_iss/C_gd omits nonlinear Miller plateau voltage dependence",
            "Driver output impedance asymmetry requires separate turn-on/off loop checks",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(peak_match_rel < 0.01),
        "wave_vs_analytic_rel": float(peak_match_rel),
    }

    return {
        "model_basis": "analytical",
        "rlc_confidence": "verified",
        "confidence_level": "screen_only",
        "status": status,
        "regime": regime,
        "zeta": float(zeta),
        "f_ring_mhz": float(f_ring_mhz),
        "r_crit_ext_ohm": float(r_crit_ext_ohm),
        "v_gs_peak_v": float(v_gs_peak_v),
        "overshoot_pct": float(overshoot_pct),
        "v_gs_margin_v": float(v_gs_margin_v),
        "v_miller_peak_v": float(v_miller_peak_v),
        "miller_margin_v": float(miller_margin_v),
        "miller_risk": bool(miller_risk),
        "p_drv_total_w": float(p_drv_total_w),
        "p_rg_ext_w": float(p_rg_ext_w),
        "peak_match_rel": float(peak_match_rel),
        "waveform": waveform,
        "provenance": prov,
    }
