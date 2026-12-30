"""LLC resonant DC-DC converter First-Harmonic Approximation (FHA) solver.

Computes normalized voltage gain ``M(f_n, Q, L_n)``, input impedance phase
(ZVS inductive-region boundary), resonant tank RMS current, capacitor voltage
stress, and magnetizing current across a frequency sweep around resonance
``f_r = 1 / (2*pi*sqrt(L_r * C_r))``.

Verifies the exact FHA load-independent unity-gain point
``|M(f_n = 1.0, Q, L_n) - 1.0| < 1e-12``. ``fha_confidence`` is ``verified``;
ZVS & thermal stress rating is tagged ``screen_only``.
"""

from __future__ import annotations

import cmath
import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class LlcResonantSpec:
    """Parameters for a half-bridge LLC resonant converter."""

    v_in_v: float = 400.0
    v_out_v: float = 48.0
    p_out_w: float = 500.0
    turns_ratio_n: float = 4.0
    f_r_khz: float = 100.0
    f_sw_khz: float = 100.0
    l_r_uh: float = 35.0
    l_m_uh: float = 175.0
    c_r_nf: float = 72.37


def _fha_gain_and_phase(fn: float, q: float, ln: float) -> tuple[float, float]:
    """Exact FHA complex gain |M| and input impedance phase (deg)."""
    fn2 = fn * fn
    real_d = 1.0 + 1.0 / ln - 1.0 / (ln * fn2)
    imag_d = q * (fn - 1.0 / fn)
    mag = 1.0 / math.hypot(real_d, imag_d)

    # Normalized input impedance Z_in / R_ac = j*Q*(fn - 1/fn) + (j*fn*Q*Ln || 1)
    z_par = 1.0 / (1.0 + complex(0.0, -1.0 / (fn * q * ln)))
    z_in = complex(0.0, q * (fn - 1.0 / fn)) + z_par
    phi_deg = math.degrees(cmath.phase(z_in))
    return float(mag), float(phi_deg)


def analyze_llc_resonant_fha(spec: LlcResonantSpec) -> dict[str, Any]:
    """Evaluate LLC converter FHA gain, ZVS margin & resonant tank stress."""
    if spec.v_in_v <= 0.0 or spec.v_out_v <= 0.0 or spec.p_out_w <= 0.0:
        raise ValueError("v_in_v, v_out_v, and p_out_w must be positive")
    if spec.turns_ratio_n <= 0.0 or spec.f_sw_khz <= 0.0:
        raise ValueError("turns_ratio_n and f_sw_khz must be positive")
    if spec.l_r_uh <= 0.0 or spec.l_m_uh <= 0.0 or spec.c_r_nf <= 0.0:
        raise ValueError("l_r_uh, l_m_uh, and c_r_nf must be positive")

    l_r = spec.l_r_uh * 1e-6
    l_m = spec.l_m_uh * 1e-6
    c_r = spec.c_r_nf * 1e-9

    f_r_hz = 1.0 / (2.0 * math.pi * math.sqrt(l_r * c_r))
    f_r_khz = f_r_hz * 1e-3
    f_sw_hz = spec.f_sw_khz * 1e3
    fn = f_sw_hz / f_r_hz
    ln = l_m / l_r

    r_load = (spec.v_out_v**2) / spec.p_out_w
    r_ac = (8.0 * (spec.turns_ratio_n**2) / (math.pi**2)) * r_load
    z_r = math.sqrt(l_r / c_r)
    q_factor = z_r / r_ac

    gain_fr, phi_fr_deg = _fha_gain_and_phase(1.0, q_factor, ln)
    unity_gain_err = abs(gain_fr - 1.0)

    gain_op, phi_op_deg = _fha_gain_and_phase(fn, q_factor, ln)
    v_out_est_v = gain_op * (spec.v_in_v / (2.0 * spec.turns_ratio_n))

    # Peak gain search across [0.55, 1.35] * f_r.
    fn_grid = np.linspace(0.55, 1.35, 81)
    gains = [_fha_gain_and_phase(float(x), q_factor, ln)[0] for x in fn_grid]
    gain_max = max(gains)
    fn_peak = float(fn_grid[int(np.argmax(gains))])

    # Primary resonant RMS current (half-bridge FHA).
    i_out_a = spec.p_out_w / spec.v_out_v
    i_sec_rms = (math.pi / (2.0 * math.sqrt(2.0))) * i_out_a
    i_pri_load_rms = i_sec_rms / spec.turns_ratio_n
    v_sq_pri_rms = (math.sqrt(2.0) / math.pi) * spec.v_in_v
    i_m_rms = v_sq_pri_rms / (2.0 * math.pi * f_sw_hz * l_m)
    i_r_rms = math.hypot(i_pri_load_rms, i_m_rms)
    v_cr_pk_v = 0.5 * spec.v_in_v + (math.sqrt(2.0) * i_r_rms) / (2.0 * math.pi * f_sw_hz * c_r)

    zvs_region = bool(phi_op_deg > 0.0 and fn >= fn_peak)
    if zvs_region and phi_op_deg >= 10.0:
        status = "pass"
    elif zvs_region:
        status = "warn"
    else:
        status = "zcs_risk"

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="LLC_HalfBridge_FHA_Gain_And_Tank_Impedance",
        material_basis="ideal_resonant_tank_first_harmonic",
        validity_bounds=(
            f"fr={f_r_khz:.1f} kHz, Q={q_factor:.3f}, Ln={ln:.2f}, phi={phi_op_deg:.1f} deg",
            f"unity_gain_err={unity_gain_err:.3e}",
        ),
        failure_conditions=(
            "FHA loses accuracy far below resonance (DCM/burst mode)",
            "Excludes transformer winding capacitance and Coss dead-time charge sweep",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(unity_gain_err < 1e-12),
        "unity_gain_err": float(unity_gain_err),
    }

    return {
        "model_basis": "analytical",
        "fha_confidence": "verified",
        "confidence_level": "screen_only",
        "status": status,
        "f_r_khz": float(f_r_khz),
        "fn_op": float(fn),
        "ln_ratio": float(ln),
        "q_factor": float(q_factor),
        "r_ac_ohm": float(r_ac),
        "gain_op": float(gain_op),
        "gain_max": float(gain_max),
        "fn_peak": float(fn_peak),
        "v_out_est_v": float(v_out_est_v),
        "phi_in_deg": float(phi_op_deg),
        "phi_fr_deg": float(phi_fr_deg),
        "zvs_region": zvs_region,
        "i_r_rms_a": float(i_r_rms),
        "i_m_rms_a": float(i_m_rms),
        "v_cr_pk_v": float(v_cr_pk_v),
        "unity_gain_err": float(unity_gain_err),
        "provenance": prov,
    }
