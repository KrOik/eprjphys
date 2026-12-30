"""IEC 60751 PT100/PT1000 RTD Callendar-Van Dusen & lead-compensation solver.

Evaluates exact Callendar-Van Dusen forward resistance ``R(T)`` and inverse
temperature ``T(R)`` (closed-form quadratic for ``T >= 0 C``, Newton-Raphson for
``-200 C <= T < 0 C`` to round-trip error ``< 1e-10 K``). Compares 2-wire,
3-wire, and 4-wire Kelvin lead errors, excitation Joule self-heating, and RSS
ADC/tolerance error budget.

``cvd_confidence`` is ``verified``; overall measurement budget is ``screen_only``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_A = 3.9083e-3
_B = -5.775e-7
_C = -4.183e-12


@dataclass(frozen=True)
class RtdPt100Spec:
    """Parameters for an IEC 60751 PT100/PT1000 RTD measurement channel."""

    r0_ohm: float = 100.0
    temp_c: float = 100.0
    wiring: str = "3wire"
    r_lead_ohm: float = 0.5
    lead_mismatch_pct: float = 2.0
    i_exc_ma: float = 1.0
    self_heat_mw_per_k: float = 2.0
    adc_bits: int = 16
    r_ref_tol_pct: float = 0.05
    rtd_class: str = "A"


def _cvd_r(t_c: float, r0: float) -> float:
    if t_c >= 0.0:
        return r0 * (1.0 + _A * t_c + _B * (t_c**2))
    return r0 * (1.0 + _A * t_c + _B * (t_c**2) + _C * (t_c - 100.0) * (t_c**3))


def _cvd_inv_t(r_ohm: float, r0: float) -> float:
    if r_ohm >= r0:
        disc = max(_A * _A - 4.0 * _B * (1.0 - r_ohm / r0), 0.0)
        return (-_A + math.sqrt(disc)) / (2.0 * _B)
    # Below 0 C: Newton-Raphson initialized from linear slope.
    t = (r_ohm / r0 - 1.0) / _A
    for _ in range(30):
        f = _cvd_r(t, r0) - r_ohm
        df = r0 * (_A + 2.0 * _B * t + _C * (4.0 * (t**3) - 300.0 * (t**2)))
        step = f / df
        t -= step
        if abs(step) < 1e-13:
            break
    return t


def analyze_rtd_pt100(spec: RtdPt100Spec) -> dict[str, Any]:
    """Compute RTD resistance, lead compensation errors, self-heating & budget."""
    if spec.r0_ohm <= 0.0 or not (-200.0 <= spec.temp_c <= 850.0):
        raise ValueError("r0_ohm must be > 0 and temp_c within [-200, 850] C")
    if spec.wiring not in ("2wire", "3wire", "4wire"):
        raise ValueError("wiring must be '2wire', '3wire', or '4wire'")
    if spec.r_lead_ohm < 0.0 or spec.i_exc_ma <= 0.0 or spec.self_heat_mw_per_k <= 0.0:
        raise ValueError("Invalid lead resistance, excitation current, or self-heating coeff")
    if spec.rtd_class not in ("AA", "A", "B"):
        raise ValueError("rtd_class must be 'AA', 'A', or 'B'")

    r_exact = _cvd_r(spec.temp_c, spec.r0_ohm)
    t_roundtrip = _cvd_inv_t(r_exact, spec.r0_ohm)
    roundtrip_err_k = abs(t_roundtrip - spec.temp_c)

    # Local sensitivity dR/dT (Ohm/K).
    dr_dt = (
        spec.r0_ohm * (_A + 2.0 * _B * spec.temp_c)
        if spec.temp_c >= 0.0
        else spec.r0_ohm
        * (_A + 2.0 * _B * spec.temp_c + _C * (4.0 * (spec.temp_c**3) - 300.0 * (spec.temp_c**2)))
    )

    err_2wire_c = (2.0 * spec.r_lead_ohm) / dr_dt
    err_3wire_c = (spec.r_lead_ohm * (spec.lead_mismatch_pct * 0.01)) / dr_dt
    err_4wire_c = 0.0
    lead_err_c = {"2wire": err_2wire_c, "3wire": err_3wire_c, "4wire": err_4wire_c}[spec.wiring]

    # Excitation Joule self-heating.
    i_a = spec.i_exc_ma * 1e-3
    p_self_mw = (i_a**2) * r_exact * 1e3
    dt_self_heat_c = p_self_mw / spec.self_heat_mw_per_k

    # IEC 60751 class tolerance.
    abs_t = abs(spec.temp_c)
    if spec.rtd_class == "AA":
        class_tol_c = 0.10 + 0.0017 * abs_t
    elif spec.rtd_class == "A":
        class_tol_c = 0.15 + 0.002 * abs_t
    else:
        class_tol_c = 0.30 + 0.005 * abs_t

    ref_err_c = (r_exact * (spec.r_ref_tol_pct * 0.01)) / dr_dt
    adc_err_c = (r_exact / max(2**spec.adc_bits, 1)) / dr_dt
    rss_err_c = math.hypot(lead_err_c, dt_self_heat_c, class_tol_c, ref_err_c, adc_err_c)

    if rss_err_c <= 0.5:
        status = "pass"
    elif rss_err_c <= 2.0:
        status = "warn"
    else:
        status = "high_err"

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="IEC60751_Callendar_Van_Dusen_Lead_And_SelfHeat",
        material_basis="platinum_rtd_alpha_3850ppm",
        validity_bounds=(
            f"R={r_exact:.3f} Ohm, dR/dT={dr_dt:.4f} Ohm/K, RSS={rss_err_c:.3f} C",
            f"roundtrip_err={roundtrip_err_k:.3e} K",
        ),
        failure_conditions=(
            "Assumes matched dual current sources in 3-wire topology",
            "Excludes cable Seebeck thermoelectric EMF and EMI rectification offset",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(roundtrip_err_k < 1e-10),
        "roundtrip_err_k": float(roundtrip_err_k),
    }

    return {
        "model_basis": "analytical",
        "cvd_confidence": "verified",
        "confidence_level": "screen_only",
        "status": status,
        "r_exact_ohm": float(r_exact),
        "dr_dt_ohm_per_k": float(dr_dt),
        "lead_err_c": float(lead_err_c),
        "err_2wire_c": float(err_2wire_c),
        "err_3wire_c": float(err_3wire_c),
        "err_4wire_c": float(err_4wire_c),
        "p_self_mw": float(p_self_mw),
        "dt_self_heat_c": float(dt_self_heat_c),
        "class_tol_c": float(class_tol_c),
        "ref_err_c": float(ref_err_c),
        "rss_err_c": float(rss_err_c),
        "roundtrip_err_k": float(roundtrip_err_k),
        "provenance": prov,
    }
