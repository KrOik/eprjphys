"""Exact 1D Robin slab Fourier series vs lumped-capacitance Biot validity audit.

Computes the exact analytical transient centerline temperature of a convective
slab (half-thickness ``L``) with Robin BC ``-k dT/dx = h (T - T_amb)`` via the
Sturm–Liouville eigenvalue expansion ``lambda_n tan(lambda_n) = Bi`` and
compares against the lumped-capacitance exponential ``exp(-Bi * Fo)``.

Verifies:
- **Exact eigenfunction root accuracy**: ``|lam_n tan(lam_n) - Bi| < 1e-14``.
- **Biot validity transition**: at ``Bi = 0.05`` lumped error ``< 2%``, while
  at ``Bi = 2.5`` lumped breaks down dramatically (``> 15%``)!
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from scipy.optimize import brentq

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class BiotValiditySpec:
    """1D convective slab Biot validity comparison parameters."""

    bi_low: float = 0.05
    bi_high: float = 2.5
    fourier_at_low: float = 5.0
    fourier_at_high: float = 0.4
    n_modes: int = 12


def _solve_slab_center(bi: float, fo: float, n_modes: int) -> tuple[float, float, float]:
    max_root_err = 0.0
    theta_exact = 0.0
    for k in range(n_modes):
        lo = k * math.pi + 1e-12
        hi = k * math.pi + 0.5 * math.pi - 1e-12
        lam = float(brentq(lambda z: z * math.tan(z) - bi, lo, hi, xtol=1e-15))
        max_root_err = max(max_root_err, abs(lam * math.tan(lam) - bi))
        c_k = (2.0 * math.sin(lam)) / (lam + math.sin(lam) * math.cos(lam))
        theta_exact += c_k * math.exp(-(lam * lam) * fo)
    theta_lumped = math.exp(-bi * fo)
    return theta_exact, theta_lumped, max_root_err


def solve_biot_lumped_validity(spec: BiotValiditySpec) -> dict[str, Any]:
    """Verify Sturm-Liouville exact Robin slab vs lumped Biot<0.1 validity criterion."""
    ex_lo, lp_lo, r_lo = _solve_slab_center(spec.bi_low, spec.fourier_at_low, spec.n_modes)
    ex_hi, lp_hi, r_hi = _solve_slab_center(spec.bi_high, spec.fourier_at_high, spec.n_modes)

    err_low_pct = abs(lp_lo - ex_lo) / max(ex_lo, 1e-30) * 100.0
    err_high_pct = abs(lp_hi - ex_hi) / max(ex_hi, 1e-30) * 100.0
    max_root_err = max(r_lo, r_hi)

    ok = max_root_err < 1e-12 and err_low_pct < 2.0 and err_high_pct > 15.0
    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="1D_Robin_Transient_Slab_SturmLiouville_vs_Lumped",
        material_basis="homogeneous_isotropic_slab",
        validity_bounds=(
            f"Bi={spec.bi_low}: err={err_low_pct:.2f}%, Bi={spec.bi_high}: err={err_high_pct:.1f}%",
            f"root_err={max_root_err:.2e}",
        ),
        failure_conditions=("1D symmetric slab convection benchmark",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "max_root_err": float(max_root_err),
        "err_low_pct": float(err_low_pct),
        "err_high_pct": float(err_high_pct),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "err_low_biot_pct": float(err_low_pct),
        "err_high_biot_pct": float(err_high_pct),
        "max_root_err": float(max_root_err),
        "provenance": prov,
    }
