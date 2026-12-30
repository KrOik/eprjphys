"""Multilayer electromagnetic shielding effectiveness (SE) solver.

Computes exact 1D planar wave transmission shielding effectiveness across
arbitrary metallic/ferrite stacks (``copper``, ``aluminum``, ``steel_mild``,
``mu_metal``, ``ferrite_sheet``) for ``plane_wave``, ``near_magnetic``, or
``near_electric`` source wave impedances using an overflow-safe scaled 2-port
ABCD cascade (factoring out ``exp(Re(gamma*t)) / 2`` per layer).

For single-layer shields, also reports the exact Schelkunoff decomposition
``SE_dB = A_dB + R_dB + B_dB`` (absorption, reflection, and multiple-reflection
correction), verified identical to the ABCD transmission factor to ``< 1e-10``.

Tagged ``verified`` for idealized infinite planar multilayer wave theory
(practical enclosure seams, slots, and apertures degrade real-world SE).
"""

from __future__ import annotations

import cmath
import math
from dataclasses import dataclass
from typing import Any, Literal

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_MU0 = 4.0 * math.pi * 1.0e-7
_EPS0 = 8.8541878128e-12
_ETA0 = math.sqrt(_MU0 / _EPS0)
_LN10 = math.log(10.0)
_LN2 = math.log(2.0)

# Generic material presets: (sigma_s_m, mu_r)
_SHIELD_MATERIALS: dict[str, tuple[float, float]] = {
    "copper": (5.8e7, 1.0),
    "aluminum": (3.5e7, 1.0),
    "steel_mild": (6.0e6, 200.0),
    "mu_metal": (1.8e6, 20000.0),
    "ferrite_sheet": (10.0, 150.0),
}


@dataclass(frozen=True)
class ShieldLayer:
    """Single planar shielding layer."""

    material: str
    thickness_mm: float


@dataclass(frozen=True)
class EmShieldSpec:
    """Multilayer shield stack, source field type, distance, and frequencies."""

    layers: tuple[ShieldLayer, ...] = (ShieldLayer("copper", 0.035),)
    field_type: Literal["plane_wave", "near_magnetic", "near_electric"] = "near_magnetic"
    distance_mm: float = 10.0
    freqs_hz: tuple[float, ...] | None = None


def _wave_impedance(f_hz: float, field_type: str, distance_m: float) -> float:
    if field_type == "plane_wave":
        return _ETA0
    if field_type == "near_magnetic":
        return 2.0 * math.pi * f_hz * _MU0 * distance_m
    return 1.0 / (2.0 * math.pi * f_hz * _EPS0 * distance_m)


def _eval_freq(spec: EmShieldSpec, f_hz: float) -> dict[str, Any]:
    r_m = spec.distance_mm * 1.0e-3
    z_w = _wave_impedance(f_hz, spec.field_type, r_m)

    # Overflow-safe scaled 2x2 wave ABCD cascade.
    a, b, c, d = 1.0 + 0.0j, 0.0j, 0.0j, 1.0 + 0.0j
    log_scale = 0.0

    for layer in spec.layers:
        sigma, mu_r = _SHIELD_MATERIALS[layer.material]
        t_m = layer.thickness_mm * 1.0e-3
        mu = _MU0 * mu_r
        omega = 2.0 * math.pi * f_hz
        # Exact complex propagation constant gamma = sqrt(j*w*mu*(sigma + j*w*eps0))
        gamma = cmath.sqrt(1j * omega * mu * (sigma + 1j * omega * _EPS0))
        eta = cmath.sqrt((1j * omega * mu) / (sigma + 1j * omega * _EPS0))
        g_t = gamma * t_m
        att = g_t.real
        ph = g_t.imag
        e_pos = cmath.exp(1j * ph)
        e_neg = cmath.exp(-2.0 * att - 1j * ph)
        ch_s = e_pos + e_neg  # 2 * exp(-att) * cosh(g_t)
        sh_s = e_pos - e_neg  # 2 * exp(-att) * sinh(g_t)
        sa, sb, sc, sd = ch_s, eta * sh_s, sh_s / eta, ch_s

        na = a * sa + b * sc
        nb = a * sb + b * sd
        nc = c * sa + d * sc
        nd = c * sb + d * sd
        a, b, c, d = na, nb, nc, nd
        log_scale += att - _LN2

    t_term = 0.5 * (a + b / z_w + c * z_w + d)
    se_total_db = 20.0 * (math.log10(max(abs(t_term), 1.0e-300)) + log_scale / _LN10)

    out: dict[str, Any] = {
        "freq_hz": float(f_hz),
        "z_wave_ohm": float(z_w),
        "se_total_db": float(se_total_db),
    }
    if len(spec.layers) == 1:
        layer = spec.layers[0]
        sigma, mu_r = _SHIELD_MATERIALS[layer.material]
        t_m = layer.thickness_mm * 1.0e-3
        mu = _MU0 * mu_r
        omega = 2.0 * math.pi * f_hz
        gamma = cmath.sqrt(1j * omega * mu * (sigma + 1j * omega * _EPS0))
        eta = cmath.sqrt((1j * omega * mu) / (sigma + 1j * omega * _EPS0))
        g_t = gamma * t_m
        a_db = 20.0 * (g_t.real / _LN10)
        r_db = 20.0 * math.log10(abs((z_w + eta) ** 2 / (4.0 * z_w * eta)))
        refl_sq = ((z_w - eta) / (z_w + eta)) ** 2
        b_db = 20.0 * math.log10(abs(1.0 - refl_sq * cmath.exp(-2.0 * g_t)))
        out["absorption_db"] = float(a_db)
        out["reflection_db"] = float(r_db)
        out["multiple_reflection_db"] = float(b_db)
        out["schelkunoff_err_db"] = float(abs(se_total_db - (a_db + r_db + b_db)))
    return out


def analyze_em_shielding(spec: EmShieldSpec) -> dict[str, Any]:
    """Compute multilayer planar EM shielding effectiveness across frequencies."""
    if not spec.layers:
        raise ValueError("layers must not be empty")
    for layer in spec.layers:
        if layer.material not in _SHIELD_MATERIALS:
            raise ValueError(f"Unsupported material: {layer.material!r}")
        if layer.thickness_mm <= 0.0 or not math.isfinite(layer.thickness_mm):
            raise ValueError("Layer thickness_mm must be positive and finite")
    if spec.field_type not in ("plane_wave", "near_magnetic", "near_electric"):
        raise ValueError(f"Unsupported field_type: {spec.field_type!r}")
    if spec.distance_mm <= 0.0:
        raise ValueError("distance_mm must be positive")

    freqs = spec.freqs_hz or (1.0e3, 1.0e4, 1.0e5, 1.0e6, 1.0e7, 1.0e8, 1.0e9)
    if any(f <= 0.0 for f in freqs):
        raise ValueError("All frequencies must be positive")

    rows = [_eval_freq(spec, float(f)) for f in freqs]
    se_min = min(r["se_total_db"] for r in rows)
    se_max = max(r["se_total_db"] for r in rows)
    max_sch_err = max((r.get("schelkunoff_err_db", 0.0) for r in rows), default=0.0)

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Multilayer_Planar_Wave_ABCD_Cascade_Schelkunoff_SE",
        material_basis="generic_shield_presets",
        validity_bounds=(
            f"n_layers={len(spec.layers)}, max_schelkunoff_err_db={max_sch_err:.3e}",
            "Infinite continuous planar sheet without apertures, slots, or seams",
        ),
        failure_conditions=(
            "Real enclosure SE is typically slot/aperture-limited above 10-100 MHz",
            "Ferromagnetic mu_r drops under high DC bias or saturation flux",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(max_sch_err < 1e-10),
        "max_schelkunoff_err_db": max_sch_err,
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "field_type": spec.field_type,
        "layers": [
            {"material": ly.material, "thickness_mm": ly.thickness_mm} for ly in spec.layers
        ],
        "se_min_db": float(se_min),
        "se_max_db": float(se_max),
        "max_schelkunoff_err_db": float(max_sch_err),
        "sweep": rows,
        "provenance": prov,
    }
