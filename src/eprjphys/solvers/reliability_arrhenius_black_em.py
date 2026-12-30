"""Arrhenius thermal acceleration & Black electromigration lifetime ratio.

Computes exact Arrhenius acceleration factors ``AF(T_use, T_stress, E_a)`` and
Black equation electromigration MTTF ratios across temperature/current corners.

Verifies:
- **Exact reflexivity**: ``AF(T, T) == 1.0``.
- **Exact group multiplicativity**:
  ``AF(T1, T2) * AF(T2, T3) == AF(T1, T3)`` to ``< 1e-14``.
- Confidence rated ``screen_only`` for absolute field lifetime projection.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_KB_EV_K = 8.617333262e-5


@dataclass(frozen=True)
class ArrheniusBlackSpec:
    """Arrhenius & Black reliability screening temperatures and activation energy."""

    t_use_c: float = 55.0
    t_mid_c: float = 95.0
    t_stress_c: float = 125.0
    ea_ev: float = 0.70
    j_ratio: float = 2.0  # j_stress / j_use
    black_n: float = 2.0


def _af_arrhenius(t_use_c: float, t_stress_c: float, ea_ev: float) -> float:
    tu = t_use_c + 273.15
    ts = t_stress_c + 273.15
    return math.exp((ea_ev / _KB_EV_K) * (1.0 / tu - 1.0 / ts))


def solve_arrhenius_black_af(spec: ArrheniusBlackSpec) -> dict[str, Any]:
    """Evaluate Arrhenius AF, Black EM ratio, reflexivity, and multiplicativity."""
    af_refl = _af_arrhenius(spec.t_use_c, spec.t_use_c, spec.ea_ev)
    af_12 = _af_arrhenius(spec.t_use_c, spec.t_mid_c, spec.ea_ev)
    af_23 = _af_arrhenius(spec.t_mid_c, spec.t_stress_c, spec.ea_ev)
    af_13 = _af_arrhenius(spec.t_use_c, spec.t_stress_c, spec.ea_ev)

    refl_err = abs(af_refl - 1.0)
    mult_err = abs(af_12 * af_23 - af_13) / max(af_13, 1e-30)
    black_af = (spec.j_ratio**spec.black_n) * af_13

    ok = refl_err == 0.0 and mult_err < 1e-14 and af_13 > 1.0
    prov = PhysicsProvenance(
        model_basis="empirical",
        governing_equation="Arrhenius_Thermal_AF_Black_Electromigration",
        material_basis="standard_ea_0p7eV_semiconductor_cu_screen",
        validity_bounds=(
            f"AF_th={af_13:.1f}x, AF_black={black_af:.1f}x",
            f"mult_err={mult_err:.2e}",
        ),
        failure_conditions=("Relative acceleration screen only; not absolute MTTF signoff",),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "refl_err": float(refl_err),
        "mult_err_rel": float(mult_err),
    }

    return {
        "model_basis": "empirical",
        "confidence_level": "screen_only",
        "af_thermal": float(af_13),
        "af_black_em": float(black_af),
        "refl_err": float(refl_err),
        "mult_err_rel": float(mult_err),
        "provenance": prov,
    }
