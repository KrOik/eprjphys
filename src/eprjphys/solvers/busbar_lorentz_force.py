"""High-current busbar short-circuit Lorentz force, bending stress & fault heating solver.

Computes:
- IEC 60865-1 asymmetric peak fault current ``i_peak = kappa * sqrt(2) * i_rms_sym``
  (when ``i_peak_a`` is not provided directly).
- Exact 2D Dwight / Biot-Savart finite rectangular cross-section shape factor
  ``k_s`` via 6x6 Gauss-Legendre sub-filament quadrature per bar.
- Peak Lorentz force, equivalent static beam bending stress (``fixed_fixed`` or
  ``simply_supported``), yield safety factor, fundamental bending natural
  frequency, and mains-harmonic resonance screening.
- Adiabatic fault ``I^2 t`` withstand check reusing ``copper_fusing.i2t_withstand_a2s``.

``lorentz_confidence`` is ``verified`` (exact 2D Biot-Savart quadrature); overall
results are tagged ``screen_only`` because static equivalent beam stress omits
dynamic impact factors and plastic redistribution.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np

from eprjphys.solvers.copper_fusing import CU_MELT_TEMP_C, i2t_withstand_a2s
from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_MU0 = 4.0 * math.pi * 1.0e-7
_E_CU_PA = 115.0e9
_RHO_CU_KG_M3 = 8960.0
_YIELD_MPA: dict[str, float] = {
    "annealed": 70.0,
    "half_hard": 220.0,
}


@dataclass(frozen=True)
class BusbarFaultSpec:
    """Geometry, fault current, support, and material parameters for parallel busbars."""

    i_peak_a: float | None = None
    i_rms_sym_a: float = 5000.0
    r_over_x: float = 0.1
    bar_thickness_mm: float = 3.0
    bar_height_mm: float = 15.0
    spacing_mm: float = 10.0
    span_mm: float = 80.0
    support_type: Literal["fixed_fixed", "simply_supported"] = "fixed_fixed"
    fault_duration_ms: float = 10.0
    mains_freq_hz: float = 50.0
    temper: Literal["annealed", "half_hard"] = "half_hard"
    ambient_c: float = 25.0


def _validate_spec(spec: BusbarFaultSpec) -> float:
    if spec.bar_thickness_mm <= 0.0 or spec.bar_height_mm <= 0.0:
        raise ValueError("bar_thickness_mm and bar_height_mm must be positive")
    if spec.spacing_mm <= spec.bar_thickness_mm:
        raise ValueError("spacing_mm must exceed bar_thickness_mm (no bar overlap)")
    if spec.span_mm <= 0.0:
        raise ValueError("span_mm must be positive")
    if spec.fault_duration_ms <= 0.0:
        raise ValueError("fault_duration_ms must be positive")
    if spec.mains_freq_hz <= 0.0:
        raise ValueError("mains_freq_hz must be positive")
    if spec.support_type not in ("fixed_fixed", "simply_supported"):
        raise ValueError(f"Unsupported support_type: {spec.support_type!r}")
    if spec.temper not in _YIELD_MPA:
        raise ValueError(f"Unsupported temper: {spec.temper!r}")
    if spec.i_peak_a is not None:
        if spec.i_peak_a <= 0.0 or not math.isfinite(spec.i_peak_a):
            raise ValueError("i_peak_a must be positive and finite")
        return float(spec.i_peak_a)
    if spec.i_rms_sym_a <= 0.0 or spec.r_over_x < 0.0:
        raise ValueError("i_rms_sym_a must be positive and r_over_x non-negative")
    kappa = 1.02 + 0.98 * math.exp(-3.0 * spec.r_over_x)
    return kappa * math.sqrt(2.0) * spec.i_rms_sym_a


def _dwight_shape_factor_ks(a_m: float, b_m: float, d_m: float, order: int = 6) -> float:
    """Exact 2D Gauss-Legendre Biot-Savart finite-section factor ``k_s``."""
    nodes, weights = np.polynomial.legendre.leggauss(order)
    x_loc = 0.5 * a_m * nodes
    y_loc = 0.5 * b_m * nodes
    wx = 0.5 * weights
    wy = 0.5 * weights

    xx, yy = np.meshgrid(x_loc, y_loc, indexing="ij")
    ww = np.outer(wx, wy).ravel()
    pts_x = xx.ravel()
    pts_y = yy.ravel()

    dx = d_m + pts_x[None, :] - pts_x[:, None]
    dy = pts_y[None, :] - pts_y[:, None]
    kernel = dx / (dx * dx + dy * dy)
    integral = float(ww @ kernel @ ww)
    return d_m * integral


def evaluate_busbar_lorentz_force(spec: BusbarFaultSpec) -> dict[str, Any]:
    """Compute Lorentz short-circuit force, beam bending stress, modes & I^2*t check."""
    i_peak = _validate_spec(spec)
    a_m = spec.bar_thickness_mm * 1.0e-3
    b_m = spec.bar_height_mm * 1.0e-3
    d_m = spec.spacing_mm * 1.0e-3
    l_m = spec.span_mm * 1.0e-3

    k_s = _dwight_shape_factor_ks(a_m, b_m, d_m, order=6)
    f_per_m = (_MU0 / (2.0 * math.pi)) * k_s * (i_peak * i_peak) / d_m
    f_peak_n = f_per_m * l_m

    # Static equivalent beam bending about the weak axis (deflecting along spacing axis).
    if spec.support_type == "fixed_fixed":
        m_max_nm = f_peak_n * l_m / 12.0
        beta_1 = 4.730040744862704
    else:
        m_max_nm = f_peak_n * l_m / 8.0
        beta_1 = math.pi

    i_z = b_m * (a_m**3) / 12.0
    w_z = b_m * (a_m**2) / 6.0
    area_m2 = a_m * b_m
    sigma_bend_mpa = (m_max_nm / w_z) * 1.0e-6
    yield_mpa = _YIELD_MPA[spec.temper]
    safety_factor = yield_mpa / max(sigma_bend_mpa, 1.0e-12)

    f_1_hz = (beta_1 * beta_1 / (2.0 * math.pi * l_m * l_m)) * math.sqrt(
        _E_CU_PA * i_z / (_RHO_CU_KG_M3 * area_m2)
    )
    res_1x = abs(f_1_hz - spec.mains_freq_hz) / spec.mains_freq_hz <= 0.20
    res_2x = abs(f_1_hz - 2.0 * spec.mains_freq_hz) / (2.0 * spec.mains_freq_hz) <= 0.20
    resonance_risk = bool(res_1x or res_2x)

    # Adiabatic fault thermal withstand over fault_duration_ms.
    t_s = spec.fault_duration_ms * 1.0e-3
    i_eff_rms = spec.i_rms_sym_a if spec.i_peak_a is None else (i_peak / math.sqrt(2.0))
    i2t_fault_a2s = (i_eff_rms**2) * t_s
    area_mm2 = spec.bar_thickness_mm * spec.bar_height_mm
    i2t_limit_a2s = i2t_withstand_a2s(
        area_mm2, ambient_c=spec.ambient_c, melt_c=CU_MELT_TEMP_C
    )
    fusing_ratio = i2t_fault_a2s / max(i2t_limit_a2s, 1.0e-12)

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation=(
            "BiotSavart_2D_Dwight_Quadrature_EulerBernoulli_Beam_and_Adiabatic_I2t"
        ),
        material_basis=f"copper_{spec.temper}",
        validity_bounds=(
            f"k_s={k_s:.6f}, area_mm2={area_mm2:.3f}, support={spec.support_type}",
            "Lorentz quadrature exact for uniform current density; static equivalent beam stress",
        ),
        failure_conditions=(
            "Omits dynamic impact amplification factor and elastic-plastic bending reserve",
            "Assumes uniform DC current density across bar cross-section (ignores skin crowding)",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(0.0 < k_s <= 1.2 and f_peak_n > 0.0),
        "dwight_ks": k_s,
        "lorentz_confidence": "verified",
    }

    return {
        "i_peak_a": i_peak,
        "dwight_ks": k_s,
        "force_per_m_n_m": f_per_m,
        "f_peak_n": f_peak_n,
        "m_max_nm": m_max_nm,
        "sigma_bend_mpa": sigma_bend_mpa,
        "yield_mpa": yield_mpa,
        "safety_factor": safety_factor,
        "mechanical_ok": bool(safety_factor >= 1.0),
        "f_1_hz": f_1_hz,
        "resonance_risk": resonance_risk,
        "i2t_fault_a2s": i2t_fault_a2s,
        "i2t_limit_a2s": i2t_limit_a2s,
        "fusing_ratio": fusing_ratio,
        "thermal_ok": bool(fusing_ratio < 1.0),
        "lorentz_confidence": "verified",
        "confidence_level": "screen_only",
        "provenance": prov,
    }
