"""Unconditionally stable Redheffer star-product 2-port S-parameter cascade.

Cascades a high-speed PCB channel chain directly in scattering parameters
(immune to exponential overflow in long/lossy lines that afflicts ABCD):
``trace_1 (lossy RLGC) -> shunt via cap (C_via) -> series pkg L (L_pkg) ->
trace_2 (lossy RLGC)``.

Verifies exact passivity (``max_sv <= 1 + 1e-12``), reciprocity
(``|S12 - S21| < 1e-12``), lossless unitarity (``< 1e-12`` when lossless), and
exact identity match against a single continuous line when discontinuity
parasitics are zero (``< 1e-12``).
"""

from __future__ import annotations

import cmath
import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_C0 = 299_792_458.0
_LN10 = math.log(10.0)


@dataclass(frozen=True)
class RedhefferChannelSpec:
    """Parameters for a 4-stage cascaded high-speed PCB channel."""

    z0_ohm: float = 50.0
    len1_mm: float = 40.0
    len2_mm: float = 40.0
    er_eff: float = 3.6
    alpha_db_per_m_at_1ghz: float = 4.0
    c_via_pf: float = 0.3
    l_pkg_nh: float = 0.5
    f_max_ghz: float = 20.0
    n_freqs: int = 41


def _redheffer_star(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Exact 2-port Redheffer star product A (*) B."""
    d1 = 1.0 - b[0, 0] * a[1, 1]
    d2 = 1.0 - a[1, 1] * b[0, 0]
    s11 = a[0, 0] + (a[0, 1] * b[0, 0] * a[1, 0]) / d1
    s12 = (a[0, 1] * b[0, 1]) / d1
    s21 = (b[1, 0] * a[1, 0]) / d2
    s22 = b[1, 1] + (b[1, 0] * a[1, 1] * b[0, 1]) / d2
    return np.array([[s11, s12], [s21, s22]], dtype=np.complex128)


def _line_s(length_m: float, f_hz: float, er_eff: float, alpha_1g_db_m: float) -> np.ndarray:
    alpha_np = (alpha_1g_db_m * math.sqrt(max(f_hz * 1e-9, 0.0))) * (_LN10 / 20.0)
    beta = 2.0 * math.pi * f_hz * math.sqrt(er_eff) / _C0
    t = cmath.exp(-complex(alpha_np, beta) * length_m)
    return np.array([[0.0j, t], [t, 0.0j]], dtype=np.complex128)


def _shunt_c_s(f_hz: float, c_f: float, z0: float) -> np.ndarray:
    yc = complex(0.0, 2.0 * math.pi * f_hz * c_f)
    den = 2.0 + yc * z0
    s11 = (-yc * z0) / den
    s21 = 2.0 / den
    return np.array([[s11, s21], [s21, s11]], dtype=np.complex128)


def _series_l_s(f_hz: float, l_h: float, z0: float) -> np.ndarray:
    zl = complex(0.0, 2.0 * math.pi * f_hz * l_h)
    den = 2.0 * z0 + zl
    s11 = zl / den
    s21 = (2.0 * z0) / den
    return np.array([[s11, s21], [s21, s11]], dtype=np.complex128)


def solve_redheffer_cascade(spec: RedhefferChannelSpec) -> dict[str, Any]:
    """Compute Redheffer star-product channel S-parameters & invariants."""
    if spec.z0_ohm <= 0.0 or spec.len1_mm < 0.0 or spec.len2_mm < 0.0 or spec.er_eff < 1.0:
        raise ValueError("Invalid line impedance, length, or permittivity")
    if spec.c_via_pf < 0.0 or spec.l_pkg_nh < 0.0 or spec.f_max_ghz <= 0.0 or spec.n_freqs < 5:
        raise ValueError("Invalid parasitic or frequency sweep parameters")

    l1 = spec.len1_mm * 1e-3
    l2 = spec.len2_mm * 1e-3
    c_f = spec.c_via_pf * 1e-12
    l_h = spec.l_pkg_nh * 1e-9
    freqs_ghz = np.linspace(0.1, spec.f_max_ghz, int(spec.n_freqs))

    eye2 = np.eye(2, dtype=np.complex128)
    max_sv = 0.0
    max_recip = 0.0
    max_unitarity = 0.0
    zero_par_err = 0.0
    is_lossless = spec.alpha_db_per_m_at_1ghz == 0.0
    zero_par = (spec.c_via_pf == 0.0) and (spec.l_pkg_nh == 0.0)

    il_max_db = 0.0
    worst_rl_db = 999.0
    sweep: list[dict[str, float]] = []

    for fg in freqs_ghz:
        f_hz = float(fg) * 1e9
        s = _line_s(l1, f_hz, spec.er_eff, spec.alpha_db_per_m_at_1ghz)
        s = _redheffer_star(s, _shunt_c_s(f_hz, c_f, spec.z0_ohm))
        s = _redheffer_star(s, _series_l_s(f_hz, l_h, spec.z0_ohm))
        s = _redheffer_star(s, _line_s(l2, f_hz, spec.er_eff, spec.alpha_db_per_m_at_1ghz))

        sv = float(np.max(np.linalg.svd(s, compute_uv=False)))
        recip = float(abs(s[0, 1] - s[1, 0]))
        uni = float(np.max(np.abs(s.conj().T @ s - eye2)))
        max_sv = max(max_sv, sv)
        max_recip = max(max_recip, recip)
        max_unitarity = max(max_unitarity, uni)

        if zero_par:
            s_ref = _line_s(l1 + l2, f_hz, spec.er_eff, spec.alpha_db_per_m_at_1ghz)
            zero_par_err = max(zero_par_err, float(np.max(np.abs(s - s_ref))))

        il_db = -20.0 * math.log10(max(abs(s[1, 0]), 1e-15))
        rl_db = -20.0 * math.log10(max(abs(s[0, 0]), 1e-15))
        il_max_db = il_db
        worst_rl_db = min(worst_rl_db, rl_db)
        sweep.append({"freq_ghz": float(fg), "s11_db": float(-rl_db), "s21_db": float(-il_db)})

    passed = (
        max_sv <= 1.0 + 1e-12
        and max_recip < 1e-12
        and (not is_lossless or max_unitarity < 1e-12)
        and (not zero_par or zero_par_err < 1e-12)
    )
    conf = "verified" if passed else "screen_only"
    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Redheffer_StarProduct_2Port_S_Parameter_Cascade",
        material_basis="lossy_sqrt_f_skin_lines_plus_lumped_parasitics",
        validity_bounds=(
            f"IL@fmax={il_max_db:.2f} dB, worst_RL={worst_rl_db:.1f} dB",
            f"max_sv={max_sv:.6f}, recip={max_recip:.2e}",
        ),
        failure_conditions=(
            "Uses sqrt(f) conductor-loss scaling; excludes frequency-dependent dielectric tan(d)",
        ),
        confidence_level=conf,
    ).to_dict()
    prov["conservation"] = {
        "passed": passed,
        "max_sv": float(max_sv),
        "max_recip": float(max_recip),
        "max_unitarity_err": float(max_unitarity),
        "zero_par_err": float(zero_par_err),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": conf,
        "il_fmax_db": float(il_max_db),
        "worst_rl_db": float(worst_rl_db),
        "max_sv": float(max_sv),
        "max_recip": float(max_recip),
        "max_unitarity_err": float(max_unitarity),
        "zero_par_err": float(zero_par_err),
        "sweep": sweep,
        "provenance": prov,
    }
