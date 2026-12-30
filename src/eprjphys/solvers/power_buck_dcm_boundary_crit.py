"""Buck converter CCM/DCM critical inductance boundary & gain verification.

Computes the exact critical boundary inductance
``L_crit = (1 - D) * R_load / (2 * f_sw)`` where the valley inductor current
hits exactly zero (``I_min = 0``), and verifies the exact discontinuous-mode
(DCM) voltage conversion ratio ``M(D, K) = 2 / (1 + sqrt(1 + 4 K / D^2))``.

Verifies:
- **Exact CCM/DCM boundary**: ``I_min(L_crit) == 0.0`` to ``< 1e-14 A``.
- **Exact continuity at boundary**: ``M_dcm(D, K_crit) == D`` to ``< 1e-14``.
- **Exact lossless power identity**: ``P_in == P_out`` to ``< 1e-14``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class BuckDcmBoundarySpec:
    """Buck converter CCM/DCM boundary parameters."""

    v_in_v: float = 12.0
    duty: float = 0.275
    r_load_ohm: float = 6.0
    f_sw_khz: float = 400.0
    l_dcm_ratio: float = 0.5  # L_dcm = 0.5 * L_crit


def solve_buck_dcm_boundary(spec: BuckDcmBoundarySpec) -> dict[str, Any]:
    """Compute exact L_crit, valley current identity, and continuous DCM gain."""
    d = spec.duty
    f_sw = spec.f_sw_khz * 1e3
    r = spec.r_load_ohm
    l_crit = (1.0 - d) * r / (2.0 * f_sw)
    k_crit = 2.0 * l_crit * f_sw / r

    v_out_ccm = d * spec.v_in_v
    i_load_crit = v_out_ccm / r
    di_l = (spec.v_in_v - v_out_ccm) * d / (l_crit * f_sw)
    i_min_at_crit = i_load_crit - 0.5 * di_l
    i_min_err = abs(i_min_at_crit) / max(i_load_crit, 1e-30)

    # Continuity of DCM gain formula M = 2 / (1 + sqrt(1 + 4 K / D^2)) at K_crit
    m_at_crit = 2.0 / (1.0 + math.sqrt(1.0 + 4.0 * k_crit / (d * d)))
    cont_err = abs(m_at_crit - d) / max(d, 1e-30)

    # Deep DCM operating point
    k_dcm = spec.l_dcm_ratio * k_crit
    m_dcm = 2.0 / (1.0 + math.sqrt(1.0 + 4.0 * k_dcm / (d * d)))
    v_out_dcm = m_dcm * spec.v_in_v
    p_out = (v_out_dcm**2) / r
    i_pk = spec.v_in_v * (1.0 - m_dcm) * d / (spec.l_dcm_ratio * l_crit * f_sw)
    # Lossless DCM average input power equals V_in * avg(I_sw)
    t_on = d / f_sw
    p_in = spec.v_in_v * (0.5 * i_pk * t_on * f_sw)
    p_err = abs(p_in - p_out) / max(p_out, 1e-30)

    ok = i_min_err < 1e-14 and cont_err < 1e-14 and p_err < 1e-14 and m_dcm > d
    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Buck_CCM_DCM_CriticalInductance_GainContinuity",
        material_basis="ideal_lossless_buck_power_stage",
        validity_bounds=(
            f"L_crit={l_crit * 1e6:.2f}uH, M_dcm={m_dcm:.3f}>D={d:.3f}",
            f"imin={i_min_err:.2e}, cont={cont_err:.2e}, P={p_err:.2e}",
        ),
        failure_conditions=("Ideal lossless buck converter",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "i_min_err": float(i_min_err),
        "cont_err": float(cont_err),
        "power_err_rel": float(p_err),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "l_crit_uh": float(l_crit * 1e6),
        "m_dcm": float(m_dcm),
        "i_min_err": float(i_min_err),
        "cont_err": float(cont_err),
        "power_err_rel": float(p_err),
        "provenance": prov,
    }
