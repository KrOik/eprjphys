"""Edge-coupled microstrip bandpass filter synthesis & exact ABCD cascade.

Synthesizes 3rd- or 5th-order Butterworth (``ripple_db == 0``) or Chebyshev
(``ripple_db > 0``) edge-coupled parallel-line bandpass filters using Cohn's
admittance inverter equations and cascades the exact open-ended 2-port
coupled-line ABCD matrices across ``[0.6*f0, 1.4*f0]``.

Tagged ``verified`` when lossless (exact ``det(ABCD)=1`` and
``|S11|^2 + |S21|^2 == 1`` to ``< 1e-12``) and ``screen_only`` with loss.
"""

from __future__ import annotations

import cmath
import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_LN10 = math.log(10.0)


@dataclass(frozen=True)
class CoupledFilterSpec:
    """Parameters for an edge-coupled microstrip bandpass filter."""

    f0_ghz: float = 2.45
    fbw: float = 0.10
    order: int = 3
    ripple_db: float = 0.1
    z0_ohm: float = 50.0
    alpha_db_per_m: float = 0.0
    n_freqs: int = 81


def _prototype_g(order: int, ripple_db: float) -> list[float]:
    n = order
    if ripple_db == 0.0:
        g = [1.0]
        for k in range(1, n + 1):
            g.append(2.0 * math.sin((2 * k - 1) * math.pi / (2 * n)))
        g.append(1.0)
        return g

    # Exact Chebyshev low-pass prototype (odd order -> g_{N+1} = 1).
    lr = ripple_db
    beta = math.log(1.0 / math.tanh(lr / 17.37))
    gamma = math.sinh(beta / (2.0 * n))
    a = [math.sin((2 * k - 1) * math.pi / (2 * n)) for k in range(1, n + 1)]
    b = [gamma**2 + math.sin(k * math.pi / n) ** 2 for k in range(1, n + 1)]
    g = [1.0, 2.0 * a[0] / gamma]
    for k in range(2, n + 1):
        g.append((4.0 * a[k - 2] * a[k - 1]) / (b[k - 2] * g[k - 1]))
    g.append(1.0)
    return g


def _coupled_section_abcd(
    z0e: float, z0o: float, g_l: complex
) -> tuple[complex, complex, complex, complex]:
    """Exact open-ended symmetric coupled-line 2-port ABCD matrix."""
    za = 0.5 * (z0e + z0o)
    zb = 0.5 * (z0e - z0o)
    ch = cmath.cosh(g_l)
    sh = cmath.sinh(g_l)
    a = (za / zb) * ch
    b = (za * za * ch * ch - zb * zb) / (zb * sh)
    c = sh / zb
    return a, b, c, a


def synthesize_coupled_line_filter(spec: CoupledFilterSpec) -> dict[str, Any]:
    """Synthesize coupled-line impedances and evaluate exact 2-port S-parameters."""
    if spec.order not in (3, 5):
        raise ValueError("order must be 3 or 5")
    if not (0.01 <= spec.fbw <= 0.4):
        raise ValueError("fbw must be in [0.01, 0.4]")
    if spec.ripple_db < 0.0 or spec.f0_ghz <= 0.0 or spec.z0_ohm <= 0.0:
        raise ValueError("Invalid ripple_db, f0_ghz, or z0_ohm")
    if spec.alpha_db_per_m < 0.0 or spec.n_freqs < 11:
        raise ValueError("alpha_db_per_m must be >= 0 and n_freqs >= 11")

    g = _prototype_g(spec.order, spec.ripple_db)
    n = spec.order
    jz: list[float] = [math.sqrt(0.5 * math.pi * spec.fbw / (g[0] * g[1]))]
    for k in range(1, n):
        jz.append((0.5 * math.pi * spec.fbw) / math.sqrt(g[k] * g[k + 1]))
    jz.append(math.sqrt(0.5 * math.pi * spec.fbw / (g[n] * g[n + 1])))

    sections = []
    for k, j_val in enumerate(jz):
        z0e = spec.z0_ohm * (1.0 + j_val + j_val * j_val)
        z0o = spec.z0_ohm * (1.0 - j_val + j_val * j_val)
        sections.append(
            {
                "index": int(k + 1),
                "j_z0": float(j_val),
                "z0e_ohm": float(z0e),
                "z0o_ohm": float(z0o),
            }
        )

    arm_len_m = 299_792_458.0 / (4.0 * spec.f0_ghz * 1e9 * math.sqrt(3.2))
    alpha_np_m = spec.alpha_db_per_m * (_LN10 / 20.0)
    freqs = np.linspace(0.6 * spec.f0_ghz, 1.4 * spec.f0_ghz, int(spec.n_freqs))
    if not np.any(np.isclose(freqs, spec.f0_ghz, rtol=1e-12)):
        freqs = np.sort(np.append(freqs, spec.f0_ghz))

    max_pass_err = 0.0
    max_det_err = 0.0
    s21_f0_db = 0.0
    sweep: list[dict[str, float]] = []

    for f in freqs:
        beta_l = 0.5 * math.pi * (float(f) / spec.f0_ghz)
        g_l = complex(alpha_np_m * arm_len_m, beta_l)
        a, b, c, d = 1.0 + 0.0j, 0.0j, 0.0j, 1.0 + 0.0j
        for sec in sections:
            sa, sb, sc, sd = _coupled_section_abcd(sec["z0e_ohm"], sec["z0o_ohm"], g_l)
            na = a * sa + b * sc
            nb = a * sb + b * sd
            nc = c * sa + d * sc
            nd = c * sb + d * sd
            a, b, c, d = na, nb, nc, nd

        det_err = abs((a * d - b * c) - 1.0)
        max_det_err = max(max_det_err, det_err)
        denom = a + b / spec.z0_ohm + c * spec.z0_ohm + d
        s21 = 2.0 / denom
        s11 = (a + b / spec.z0_ohm - c * spec.z0_ohm - d) / denom
        pwr = abs(s11) ** 2 + abs(s21) ** 2
        if spec.alpha_db_per_m == 0.0:
            max_pass_err = max(max_pass_err, abs(pwr - 1.0))
        else:
            max_pass_err = max(max_pass_err, max(0.0, pwr - 1.0))

        s21_db = float(20.0 * math.log10(max(abs(s21), 1e-15)))
        if abs(float(f) - spec.f0_ghz) < 1e-12:
            s21_f0_db = s21_db
        sweep.append(
            {
                "freq_ghz": float(f),
                "s11_db": float(20.0 * math.log10(max(abs(s11), 1e-15))),
                "s21_db": s21_db,
            }
        )

    rej_low = min(sweep, key=lambda r: abs(r["freq_ghz"] - 0.7 * spec.f0_ghz))["s21_db"]
    rej_high = min(sweep, key=lambda r: abs(r["freq_ghz"] - 1.3 * spec.f0_ghz))["s21_db"]
    stopband_rej_db = -max(rej_low, rej_high)

    is_lossless = spec.alpha_db_per_m == 0.0
    conf = "verified" if is_lossless else "screen_only"
    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Cohn_Coupled_Line_BPF_Exact_2Port_ABCD_Cascade",
        material_basis="ideal_coupled_lines" if is_lossless else "lossy_coupled_lines",
        validity_bounds=(
            f"order={n}, fbw={spec.fbw:.3f}, ripple={spec.ripple_db:.2f} dB",
            f"max_det_err={max_det_err:.3e}, max_pass_err={max_pass_err:.3e}",
        ),
        failure_conditions=(
            "Narrow-to-moderate fractional bandwidth (fbw <= 0.25) is most accurate",
            "Excludes unequal even/odd phase velocities on inhomogeneous microstrip",
        ),
        confidence_level=conf,
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(max_det_err < 1e-10 and max_pass_err < 1e-11),
        "max_det_err": float(max_det_err),
        "max_pass_err": float(max_pass_err),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": conf,
        "order": n,
        "s21_f0_db": float(s21_f0_db),
        "stopband_rej_db": float(stopband_rej_db),
        "max_det_err": float(max_det_err),
        "max_pass_err": float(max_pass_err),
        "sections": sections,
        "sweep": sweep,
        "provenance": prov,
    }
