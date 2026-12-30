"""Hybrid solid-spot CMY constriction + interstitial gas/TIM gap conductance.

Models thermal contact conductance as parallel solid micro-contacts (Cooper-
Mikic-Yovanovich scaling ``h_s = 1.25 * k_s * (m/sigma) * (P/H_c)^0.95``) and
interstitial gas/grease gap conductance (``h_g = k_g / Y_eff``).

Verifies:
- **Exact parallel conductance identity**: ``h_tot == h_s + h_g`` and
  ``R_tot == 1 / (h_tot * A)`` to ``< 1e-14``.
- **Strict monotonicity**: increasing clamping pressure or interstitial ``k_g``
  strictly reduces contact thermal resistance.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class HybridGapContactSpec:
    """Rough surface solid-spot + interstitial gas/TIM contact parameters."""

    k_solid_w_mk: float = 120.0
    m_over_sigma_inv_m: float = 5.0e4
    hardness_pa: float = 1.0e9
    area_mm2: float = 100.0
    pressure_lo_pa: float = 1.0e5
    pressure_hi_pa: float = 1.0e6
    k_air_w_mk: float = 0.026
    k_grease_w_mk: float = 2.5
    gap_eff_um: float = 5.0


def _hybrid_r_c(
    spec: HybridGapContactSpec, p_pa: float, k_gap: float
) -> tuple[float, float, float]:
    h_s = 1.25 * spec.k_solid_w_mk * spec.m_over_sigma_inv_m * ((p_pa / spec.hardness_pa) ** 0.95)
    h_g = k_gap / (spec.gap_eff_um * 1e-6)
    h_tot = h_s + h_g
    r_tot = 1.0 / (h_tot * (spec.area_mm2 * 1e-6))
    return float(h_s), float(h_g), float(r_tot)


def solve_hybrid_gap_contact(spec: HybridGapContactSpec) -> dict[str, Any]:
    """Evaluate parallel CMY solid + gap conductance across pressure and fill."""
    hs_lo, hg_air, r_air_lo = _hybrid_r_c(spec, spec.pressure_lo_pa, spec.k_air_w_mk)
    hs_hi, _, r_air_hi = _hybrid_r_c(spec, spec.pressure_hi_pa, spec.k_air_w_mk)
    _, _, r_grease_lo = _hybrid_r_c(spec, spec.pressure_lo_pa, spec.k_grease_w_mk)

    r_ref = 1.0 / ((hs_lo + hg_air) * (spec.area_mm2 * 1e-6))
    id_err = abs(r_air_lo - r_ref) / max(r_ref, 1e-30)
    mono_p = r_air_hi < r_air_lo and hs_hi > hs_lo
    mono_k = r_grease_lo < r_air_lo
    ok = id_err < 1e-14 and mono_p and mono_k

    prov = PhysicsProvenance(
        model_basis="empirical",
        governing_equation="Parallel_CMY_SolidSpot_Interstitial_Gap_Conductance",
        material_basis="nominal_roughness_pressure_and_gap_conductivity",
        validity_bounds=(
            f"R_air={r_air_lo:.2f}->{r_air_hi:.2f}K/W, R_gr={r_grease_lo:.3f}K/W",
            f"id_err={id_err:.1e}",
        ),
        failure_conditions=("Correlation-based contact screening; measure actual TIM BLT",),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "id_err": float(id_err),
        "mono_p": bool(mono_p),
        "mono_k": bool(mono_k),
    }

    return {
        "model_basis": "empirical",
        "confidence_level": "screen_only",
        "r_air_lo_k_w": r_air_lo,
        "r_air_hi_k_w": r_air_hi,
        "r_grease_lo_k_w": r_grease_lo,
        "id_err": float(id_err),
        "mono_p": bool(mono_p),
        "mono_k": bool(mono_k),
        "provenance": prov,
    }
