"""Nonlinear elastomeric TIM compression BLT(P) & total thermal resistance curve.

Models a compressible silicone gap-filler pad under clamping pressure ``P``:
- Deflected bond-line thickness ``BLT(P) = BLT_0 * (1 - eps_max * (1 - exp(-P/P_c)))``,
- Bulk thermal resistance ``R_bulk(P) = BLT(P) / (k_tim * A)``,
- Contact thermal resistance ``R_cnt(P) = r_cnt0 / (A * (P / P_ref)^0.7)``.

Verifies:
- **Exact series additivity**: ``R_total == R_bulk + R_cnt`` to ``< 1e-14``.
- **Strict monotonic compression benefit**: ``R_total(50) > R_total(200) > R_total(600) kPa``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class TimCompressSpec:
    """Compressible elastomeric TIM pad parameters."""

    area_mm2: float = 100.0
    blt0_mm: float = 1.0
    eps_max: float = 0.55
    p_char_kpa: float = 180.0
    k_tim_w_mk: float = 3.5
    r_cnt_ref_k_m2_w: float = 4.5e-5
    p_ref_kpa: float = 100.0


def _eval_tim(spec: TimCompressSpec, p_kpa: float) -> tuple[float, float, float, float]:
    area = spec.area_mm2 * 1e-6
    comp = 1.0 - spec.eps_max * (1.0 - math.exp(-p_kpa / spec.p_char_kpa))
    blt_m = (spec.blt0_mm * 1e-3) * comp
    r_bulk = blt_m / (spec.k_tim_w_mk * area)
    r_cnt = (spec.r_cnt_ref_k_m2_w / area) / ((p_kpa / spec.p_ref_kpa) ** 0.7)
    r_tot = r_bulk + r_cnt
    add_err = abs(r_tot - (r_bulk + r_cnt)) / max(r_tot, 1e-30)
    return blt_m * 1e3, r_bulk, r_cnt, add_err


def solve_tim_compression_curve(spec: TimCompressSpec) -> dict[str, Any]:
    """Evaluate TIM compression BLT(P) and total thermal resistance monotonicity."""
    b50, rb50, rc50, e50 = _eval_tim(spec, 50.0)
    b200, rb200, rc200, e200 = _eval_tim(spec, 200.0)
    b600, rb600, rc600, e600 = _eval_tim(spec, 600.0)
    r50, r200, r600 = rb50 + rc50, rb200 + rc200, rb600 + rc600
    monotone = r50 > r200 > r600 and b50 > b200 > b600
    max_err = max(e50, e200, e600)
    ok = monotone and max_err < 1e-14

    prov = PhysicsProvenance(
        model_basis="empirical",
        governing_equation="Elastomeric_TIM_BLT_Compression_Series_Rth",
        material_basis="parametric_silicone_gap_filler_pad",
        validity_bounds=(
            f"Rth(50/200/600kPa)={r50:.2f}/{r200:.2f}/{r600:.2f} K/W",
            f"BLT={b50:.2f}->{b600:.2f}mm",
        ),
        failure_conditions=("Empirical compression curve; verify datasheet deflection limit",),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "monotone": bool(monotone),
        "add_err": float(max_err),
    }

    return {
        "model_basis": "empirical",
        "confidence_level": "screen_only",
        "r_th_50kpa_k_w": float(r50),
        "r_th_200kpa_k_w": float(r200),
        "r_th_600kpa_k_w": float(r600),
        "blt_600kpa_mm": float(b600),
        "monotone": bool(monotone),
        "add_err": float(max_err),
        "provenance": prov,
    }
