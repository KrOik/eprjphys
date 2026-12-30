"""Exact Foster-to-Cauer RC thermal ladder synthesis (Stieltjes continued fraction).

Converts a multi-pole Foster thermal impedance network
``Z_th(s) = sum_i R_i / (1 + s * tau_i)`` into its physically grounded
**Cauer RC ladder** (nodes represent physical package/board/heatsink layers
with grounded thermal capacitances ``C_k``) using exact arbitrary-precision
rational Stieltjes continued-fraction expansion (``fractions.Fraction``) so
there is zero floating-point catastrophic cancellation!

Key verification (Core Directions 01, 07):
- Exact passivity: all synthesized ``R_k > 0`` and ``C_k > 0``.
- Exact DC thermal resistance sum: ``|sum(R_cauer) - sum(R_foster)| / sum(R_foster) < 1e-13``.
- Exact total complex frequency-response equivalence across 5 decades:
  ``max |Z_foster(j*w) - Z_cauer(j*w)| / |Z_foster(j*w)| < 1e-12``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class FosterCauerSpec:
    """Multi-pole Foster thermal RC model parameters ``(R_i [K/W], tau_i [s])``."""

    r_poles_k_w: tuple[float, ...] = (0.45, 1.20, 2.80, 4.50)
    tau_poles_s: tuple[float, ...] = (0.002, 0.035, 0.40, 5.0)


def _poly_add(a: list[Fraction], b: list[Fraction]) -> list[Fraction]:
    # Polynomials stored highest degree first: [c_d, c_{d-1}, ..., c_0]
    n = max(len(a), len(b))
    pa = [Fraction(0)] * (n - len(a)) + a
    pb = [Fraction(0)] * (n - len(b)) + b
    return [x + y for x, y in zip(pa, pb, strict=True)]


def _poly_mul(a: list[Fraction], b: list[Fraction]) -> list[Fraction]:
    out = [Fraction(0)] * (len(a) + len(b) - 1)
    for i, x in enumerate(a):
        for j, y in enumerate(b):
            out[i + j] += x * y
    return out


def _poly_trim(p: list[Fraction]) -> list[Fraction]:
    i = 0
    while i < len(p) - 1 and p[i] == 0:
        i += 1
    return p[i:]


def synthesize_foster_to_cauer(spec: FosterCauerSpec) -> dict[str, Any]:
    """Synthesize exact Cauer RC thermal ladder from Foster poles."""
    r_list = list(spec.r_poles_k_w)
    tau_list = list(spec.tau_poles_s)
    if not r_list or len(r_list) != len(tau_list):
        raise ValueError("r_poles_k_w and tau_poles_s must be non-empty and equal length")
    if len(r_list) > 6:
        raise ValueError("Maximum 6 poles supported for exact rational synthesis")
    if any(r <= 0.0 for r in r_list) or any(t <= 0.0 for t in tau_list):
        raise ValueError("All Foster R_i and tau_i must be positive")
    if len(set(tau_list)) != len(tau_list):
        raise ValueError("Foster time constants tau_i must be distinct")

    # Build exact rational Z(s) = num(s) / den(s) with exact Fraction coefficients.
    rf = [Fraction(str(r)) for r in r_list]
    tf = [Fraction(str(t)) for t in tau_list]
    den: list[Fraction] = [Fraction(1)]
    for t in tf:
        den = _poly_mul(den, [t, Fraction(1)])

    num: list[Fraction] = [Fraction(0)]
    for i in range(len(rf)):
        prod = [rf[i]]
        for j in range(len(tf)):
            if j != i:
                prod = _poly_mul(prod, [tf[j], Fraction(1)])
        num = _poly_add(num, prod)
    num = _poly_trim(num)
    den = _poly_trim(den)

    # Exact Stieltjes continued-fraction expansion from s -> inf:
    # Y(s) = den(s) / num(s) = s*C_1 + 1 / (R_1 + 1 / (s*C_2 + 1 / (R_2 + ...)))
    p_y = den
    q_y = num
    cauer_c: list[float] = []
    cauer_r: list[float] = []
    for _ in range(len(rf)):
        p_y = _poly_trim(p_y)
        q_y = _poly_trim(q_y)
        c_k = p_y[0] / q_y[0]
        cauer_c.append(float(c_k))
        # Remainder: r1 = p_y - c_k * s * q_y
        rem_y = _poly_trim(_poly_add(p_y, [-c_k * x for x in q_y] + [Fraction(0)]))
        # Now invert: Z_rem = q_y / rem_y = R_k + rem_z / rem_y
        r_k = q_y[0] / rem_y[0]
        cauer_r.append(float(r_k))
        rem_z = _poly_trim(_poly_add(q_y, [-r_k * x for x in rem_y]))
        p_y = rem_y
        q_y = rem_z

    passive = all(r > 0.0 for r in cauer_r) and all(c > 0.0 for c in cauer_c)
    r_sum_foster = sum(r_list)
    r_sum_cauer = sum(cauer_r)
    dc_sum_err = abs(r_sum_cauer - r_sum_foster) / max(r_sum_foster, 1e-30)

    # Evaluate exact complex Z(j*w) across 5 decades around poles.
    f_min = 0.01 / (2.0 * math.pi * max(tau_list))
    f_max = 100.0 / (2.0 * math.pi * min(tau_list))
    freqs = np.geomspace(f_min, f_max, 200)
    s = 2j * math.pi * freqs

    z_foster = np.zeros_like(s, dtype=np.complex128)
    for r, t in zip(r_list, tau_list, strict=True):
        z_foster += r / (1.0 + s * t)

    # Backward continued-fraction evaluation of Cauer ladder from bottom to top.
    y_ladder = np.zeros_like(s, dtype=np.complex128)
    for r_k, c_k in zip(reversed(cauer_r), reversed(cauer_c), strict=True):
        z_branch = r_k + (0.0 if np.all(y_ladder == 0.0) else (1.0 / y_ladder))
        y_ladder = s * c_k + 1.0 / z_branch
    z_cauer = 1.0 / y_ladder

    max_freq_err = float(
        np.max(np.abs(z_foster - z_cauer) / np.maximum(np.abs(z_foster), 1e-30))
    )

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Stieltjes_Exact_Rational_Foster_to_Cauer_RC_Synthesis",
        material_basis="user_multi_pole_thermal_impedance_curve",
        validity_bounds=(
            f"poles={len(r_list)}, R_tot={r_sum_cauer:.3f} K/W, passive={passive}",
            f"dc_err={dc_sum_err:.2e}, max_freq_err={max_freq_err:.2e}",
        ),
        failure_conditions=(
            "Requires strictly positive distinct real Foster poles",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(passive and dc_sum_err < 1e-13 and max_freq_err < 1e-12),
        "dc_sum_err": float(dc_sum_err),
        "max_freq_err": max_freq_err,
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "passive": passive,
        "cauer_r_k_w": cauer_r,
        "cauer_c_j_k": cauer_c,
        "r_total_k_w": float(r_sum_cauer),
        "dc_sum_err": float(dc_sum_err),
        "max_freq_err": max_freq_err,
        "provenance": prov,
    }
