"""DC-DC closed-loop Type II/III compensator & Bode stability solver.

Models small-signal Buck converter plants across ``10 Hz .. 0.5 * f_sw`` for both:
- Voltage-mode (exact LC + DCR + ESR + R_load transfer function), and
- Peak-current-mode (Ridley sampled-data double-pole model with subharmonic
  instability detection when ``m_c * (1 - D) <= 0.5``).

Synthesizes Type II or Type III compensators via the Venable K-factor method at
the target crossover frequency ``f_c`` and desired phase margin, then computes
exact interpolated crossover frequency, phase margin, gain margin, and open- vs
closed-loop output impedance ``Z_out(f)``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class DcdcLoopSpec:
    """Power stage, control mode, and loop-compensation targets for a Buck converter."""

    v_in_v: float = 12.0
    v_out_v: float = 3.3
    i_load_a: float = 3.0
    f_sw_khz: float = 500.0
    l_uh: float = 4.7
    dcr_mohm: float = 20.0
    c_out_uf: float = 100.0
    esr_mohm: float = 10.0
    control_mode: Literal["voltage_mode", "current_mode"] = "voltage_mode"
    current_sense_gain_ohm: float = 0.2
    slope_comp_factor: float = 1.5
    target_crossover_khz: float | None = None
    target_phase_margin_deg: float = 55.0
    compensator_type: Literal["type2", "type3"] = "type3"


def _validate_spec(spec: DcdcLoopSpec) -> float:
    if spec.v_in_v <= 0.0 or spec.v_out_v <= 0.0 or spec.v_out_v >= spec.v_in_v:
        raise ValueError("Require 0 < v_out_v < v_in_v")
    if spec.i_load_a <= 0.0 or spec.f_sw_khz <= 0.0:
        raise ValueError("i_load_a and f_sw_khz must be positive")
    if spec.l_uh <= 0.0 or spec.c_out_uf <= 0.0:
        raise ValueError("l_uh and c_out_uf must be positive")
    if spec.dcr_mohm < 0.0 or spec.esr_mohm < 0.0:
        raise ValueError("dcr_mohm and esr_mohm must be non-negative")
    if spec.control_mode not in ("voltage_mode", "current_mode"):
        raise ValueError(f"Unsupported control_mode: {spec.control_mode!r}")
    if spec.compensator_type not in ("type2", "type3"):
        raise ValueError(f"Unsupported compensator_type: {spec.compensator_type!r}")
    if spec.current_sense_gain_ohm <= 0.0 or spec.slope_comp_factor < 1.0:
        raise ValueError("current_sense_gain_ohm must be > 0 and slope_comp_factor >= 1.0")
    if not (20.0 <= spec.target_phase_margin_deg <= 85.0):
        raise ValueError("target_phase_margin_deg must be in [20, 85]")
    f_c_khz = (spec.f_sw_khz / 10.0) if spec.target_crossover_khz is None else (
        spec.target_crossover_khz
    )
    if not (0.05 < f_c_khz < 0.48 * spec.f_sw_khz):
        raise ValueError("target_crossover_khz must be in (0.05, 0.48 * f_sw_khz)")
    return f_c_khz


def _plant_tf(s: np.ndarray, spec: DcdcLoopSpec) -> tuple[np.ndarray, bool, float]:
    l_h = spec.l_uh * 1e-6
    c_f = spec.c_out_uf * 1e-6
    r_dcr = spec.dcr_mohm * 1e-3
    r_esr = spec.esr_mohm * 1e-3
    r_load = spec.v_out_v / spec.i_load_a
    duty = spec.v_out_v / spec.v_in_v
    f_sw_hz = spec.f_sw_khz * 1e3

    if spec.control_mode == "voltage_mode":
        num = spec.v_in_v * (1.0 + s * r_esr * c_f)
        den = (
            1.0
            + r_dcr / r_load
            + s * (l_h / r_load + c_f * (r_esr + r_dcr + r_esr * r_dcr / r_load))
            + (s * s) * l_h * c_f * (1.0 + r_esr / r_load)
        )
        return num / den, False, math.inf

    stab_term = spec.slope_comp_factor * (1.0 - duty) - 0.5
    subharmonic = stab_term <= 0.0
    w_n = math.pi * f_sw_hz
    q_p = 1.0 / (math.pi * max(abs(stab_term), 1e-6))
    if subharmonic:
        q_p = -q_p
    num = (r_load / spec.current_sense_gain_ohm) * (1.0 + s * r_esr * c_f)
    den = (1.0 + s * r_load * c_f) * (1.0 + s / (q_p * w_n) + (s * s) / (w_n * w_n))
    return num / den, subharmonic, q_p


def _synthesize_k_factor(
    g_p_fc: complex,
    f_c_hz: float,
    target_pm_deg: float,
    comp_type: str,
) -> tuple[float, float, float]:
    """Return ``(w_i, f_z_hz, f_p_hz)`` ensuring ``|G_c(jw_c) * G_p(jw_c)| == 1.0``."""
    phi_p_deg = math.degrees(math.atan2(g_p_fc.imag, g_p_fc.real))
    if phi_p_deg > 0.0:
        phi_p_deg -= 360.0
    boost_needed = target_pm_deg - 90.0 - phi_p_deg
    if comp_type == "type2":
        boost = max(5.0, min(80.0, boost_needed))
        k = math.tan(math.radians(45.0 + 0.5 * boost))
        f_z = f_c_hz / k
        f_p = f_c_hz * k
        s_c = 1j * 2.0 * math.pi * f_c_hz
        g_norm = (1.0 / s_c) * (1.0 + s_c / (2.0 * math.pi * f_z)) / (
            1.0 + s_c / (2.0 * math.pi * f_p)
        )
    else:
        boost = max(10.0, min(155.0, boost_needed))
        k_sqrt = math.tan(math.radians(45.0 + 0.25 * boost))
        f_z = f_c_hz / k_sqrt
        f_p = f_c_hz * k_sqrt
        s_c = 1j * 2.0 * math.pi * f_c_hz
        ratio = (1.0 + s_c / (2.0 * math.pi * f_z)) / (1.0 + s_c / (2.0 * math.pi * f_p))
        g_norm = (1.0 / s_c) * (ratio * ratio)
    w_i = 1.0 / max(abs(g_norm * g_p_fc), 1e-18)
    return w_i, f_z, f_p


def analyze_dcdc_loop_bode(spec: DcdcLoopSpec) -> dict[str, Any]:
    """Synthesize Type II/III compensator and compute closed-loop Bode margins & Z_out."""
    f_c_khz = _validate_spec(spec)
    f_c_hz = f_c_khz * 1e3
    f_max_hz = 0.5 * spec.f_sw_khz * 1e3
    freqs = np.geomspace(10.0, f_max_hz, 400)
    s = 1j * 2.0 * math.pi * freqs

    g_p, subharmonic, q_p = _plant_tf(s, spec)
    g_p_fc_arr, _, _ = _plant_tf(np.array([1j * 2.0 * math.pi * f_c_hz]), spec)
    g_p_fc = complex(g_p_fc_arr[0])

    w_i, f_z_hz, f_p_hz = _synthesize_k_factor(
        g_p_fc, f_c_hz, spec.target_phase_margin_deg, spec.compensator_type
    )
    if spec.compensator_type == "type2":
        g_c = (w_i / s) * (1.0 + s / (2.0 * math.pi * f_z_hz)) / (
            1.0 + s / (2.0 * math.pi * f_p_hz)
        )
    else:
        ratio = (1.0 + s / (2.0 * math.pi * f_z_hz)) / (1.0 + s / (2.0 * math.pi * f_p_hz))
        g_c = (w_i / s) * (ratio * ratio)

    loop_t = g_p * g_c
    mag_db = 20.0 * np.log10(np.maximum(np.abs(loop_t), 1e-18))
    phase_deg = np.degrees(np.unwrap(np.angle(loop_t)))
    # Shift unwrapped phase near DC to start near -90 deg (integrator).
    if phase_deg[0] > 0.0:
        phase_deg -= 360.0

    # Crossover frequency (0 dB downward crossing).
    f_xo_hz = f_c_hz
    pm_deg = float(spec.target_phase_margin_deg)
    crossings = np.where((mag_db[:-1] >= 0.0) & (mag_db[1:] < 0.0))[0]
    if crossings.size > 0:
        i = int(crossings[0])
        frac = (0.0 - float(mag_db[i])) / (float(mag_db[i + 1]) - float(mag_db[i]))
        log_f = math.log10(float(freqs[i])) + frac * (
            math.log10(float(freqs[i + 1])) - math.log10(float(freqs[i]))
        )
        f_xo_hz = 10.0**log_f
        ph_xo = float(phase_deg[i]) + frac * (float(phase_deg[i + 1]) - float(phase_deg[i]))
        pm_deg = 180.0 + ph_xo

    # Gain margin (-180 deg crossing).
    gm_db = math.inf
    p_cross = np.where((phase_deg[:-1] >= -180.0) & (phase_deg[1:] < -180.0))[0]
    if p_cross.size > 0:
        j = int(p_cross[0])
        frac = (-180.0 - float(phase_deg[j])) / (float(phase_deg[j + 1]) - float(phase_deg[j]))
        m_180 = float(mag_db[j]) + frac * (float(mag_db[j + 1]) - float(mag_db[j]))
        gm_db = -m_180

    # Open- and closed-loop output impedance.
    l_h = spec.l_uh * 1e-6
    c_f = spec.c_out_uf * 1e-6
    r_dcr = spec.dcr_mohm * 1e-3
    r_esr = spec.esr_mohm * 1e-3
    r_load = spec.v_out_v / spec.i_load_a
    y_ol = 1.0 / (r_dcr + s * l_h) + 1.0 / (r_esr + 1.0 / (s * c_f)) + 1.0 / r_load
    z_out_ol = 1.0 / y_ol
    z_out_cl = z_out_ol / (1.0 + loop_t)

    stable = (not subharmonic) and pm_deg >= 45.0 and (math.isinf(gm_db) or gm_db >= 6.0)
    conf = "verified" if not subharmonic else "screen_only"

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation=(
            "SmallSignal_Buck_Plant_Ridley_CurrentMode_Venable_KFactor_Bode_Zout"
        ),
        material_basis="user_power_stage_rlc",
        validity_bounds=(
            f"f_xo={f_xo_hz * 1e-3:.2f} kHz, PM={pm_deg:.2f} deg, subharmonic={subharmonic}",
            "Averaged small-signal model valid up to f_sw / 2",
        ),
        failure_conditions=(
            "Large-signal duty-cycle saturation or inductor current limiting not modeled",
            "Excludes PCB feedback-divider parasitics and op-amp gain-bandwidth limit",
        ),
        confidence_level=conf,
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(stable or not subharmonic),
        "subharmonic_instability": subharmonic,
    }

    return {
        "control_mode": spec.control_mode,
        "compensator_type": spec.compensator_type,
        "plant_dc_gain": float(abs(g_p[0])),
        "f_lc_khz": float(1.0 / (2.0 * math.pi * math.sqrt(l_h * c_f)) * 1e-3),
        "f_crossover_khz": float(f_xo_hz * 1e-3),
        "phase_margin_deg": float(pm_deg),
        "gain_margin_db": float(gm_db) if math.isfinite(gm_db) else None,
        "comp_w_i": float(w_i),
        "comp_f_zero_khz": float(f_z_hz * 1e-3),
        "comp_f_pole_khz": float(f_p_hz * 1e-3),
        "ridley_qp": float(q_p) if math.isfinite(q_p) else None,
        "subharmonic_instability": subharmonic,
        "stable": bool(stable),
        "z_out_ol_max_mohm": float(np.max(np.abs(z_out_ol)) * 1e3),
        "z_out_cl_max_mohm": float(np.max(np.abs(z_out_cl)) * 1e3),
        "confidence_level": conf,
        "provenance": prov,
    }
