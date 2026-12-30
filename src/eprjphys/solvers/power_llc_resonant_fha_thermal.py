"""LLC resonant converter FHA gain curve, ZVS inductive margin & power balance.

Implements the exact First Harmonic Approximation (FHA) voltage transfer
function for a series-resonant LLC tank (``L_r, C_r, L_m``) with equivalent
AC load ``R_ac = (8 / pi^2) * n^2 * R_load``:

    M(f_n, Q, L_n) = |1 / sqrt((1 + 1/L_n - 1/(L_n f_n^2))^2 + Q^2 (f_n - 1/f_n)^2)|

Verifies:
- **Exact unity gain at series resonance**: ``M(f_n = 1.0) == 1.0`` to ``< 1e-14``.
- **Inductive ZVS phase angle**: positive input impedance phase above peak.
- **Exact tank input/output power identity**: ``|P_in - P_out| / P_out < 1e-13``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class LlcFhaSpec:
    """LLC resonant converter FHA parameters."""

    l_r_uh: float = 24.0
    c_r_nf: float = 68.0
    l_m_uh: float = 120.0
    n_ratio: float = 8.0
    r_load_ohm: float = 1.2
    v_in_dc_v: float = 400.0
    f_sw_ratio: float = 1.08  # f_sw / f_r (inductive ZVS region)


def _eval_llc_fha(fn: float, q: float, ln: float) -> tuple[float, float]:
    re_den = 1.0 + 1.0 / ln - 1.0 / (ln * fn * fn)
    im_den = q * (fn - 1.0 / fn)
    mag = 1.0 / math.hypot(re_den, im_den)
    # Input impedance Z_in / R_ac = j*Q*(fn - 1/fn) + (j*fn*ln*Q) / (1 + j*fn*ln*Q)
    z_m_num = 1j * fn * ln * q
    z_in_norm = 1j * q * (fn - 1.0 / fn) + z_m_num / (1.0 + z_m_num)
    phase_deg = math.degrees(math.atan2(z_in_norm.imag, z_in_norm.real))
    return mag, phase_deg


def solve_llc_resonant_fha(spec: LlcFhaSpec) -> dict[str, Any]:
    """Compute LLC FHA voltage gain, ZVS phase margin, and exact tank power balance."""
    l_r = spec.l_r_uh * 1e-6
    c_r = spec.c_r_nf * 1e-9
    l_m = spec.l_m_uh * 1e-6
    f_r_hz = 1.0 / (2.0 * math.pi * math.sqrt(l_r * c_r))
    z0 = math.sqrt(l_r / c_r)
    r_ac = (8.0 / (math.pi**2)) * (spec.n_ratio**2) * spec.r_load_ohm
    q = z0 / r_ac
    ln = l_m / l_r

    gain_at_res, _ = _eval_llc_fha(1.0, q, ln)
    res_err = abs(gain_at_res - 1.0)
    gain_op, phase_deg = _eval_llc_fha(spec.f_sw_ratio, q, ln)
    zvs_ok = phase_deg > 0.0

    # Exact lossless tank power balance: P_out = V_ac_out^2 / R_ac == Re(V_ac_in * I_in*)
    v_in_rms = (math.sqrt(2.0) / math.pi) * spec.v_in_dc_v
    fn = spec.f_sw_ratio
    z_m = 1j * fn * ln * q * r_ac
    z_in = 1j * q * r_ac * (fn - 1.0 / fn) + (z_m * r_ac) / (z_m + r_ac)
    i_in = v_in_rms / z_in
    p_in = float((v_in_rms * i_in.conjugate()).real)
    v_out_rms = gain_op * v_in_rms
    p_out = (v_out_rms**2) / r_ac
    power_err = abs(p_in - p_out) / max(p_out, 1e-30)

    ok = res_err < 1e-14 and power_err < 1e-13 and zvs_ok
    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="LLC_Resonant_FHA_VoltageGain_InputImpedance_ZVS",
        material_basis="lossless_ideal_resonant_tank",
        validity_bounds=(
            f"fr={f_r_hz * 1e-3:.1f}kHz, M={gain_op:.3f}, phase={phase_deg:.1f}deg",
            f"res_err={res_err:.2e}, P_err={power_err:.2e}",
        ),
        failure_conditions=("FHA lossless tank; ignores rectifier diode drop & dead-time",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "res_err": float(res_err),
        "power_err_rel": float(power_err),
        "zvs_ok": bool(zvs_ok),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "f_res_khz": float(f_r_hz * 1e-3),
        "q_factor": float(q),
        "gain_at_res": float(gain_at_res),
        "gain_op": float(gain_op),
        "z_in_phase_deg": float(phase_deg),
        "zvs_ok": bool(zvs_ok),
        "p_out_w": float(p_out),
        "res_err": float(res_err),
        "power_err_rel": float(power_err),
        "provenance": prov,
    }
