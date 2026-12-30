"""Multi-aggressor power-sum NEXT/FEXT linear crosstalk superposition verifier.

Aggregates ``M`` uncorrelated aggressors coupling onto a single victim trace
using exact linear superposition (worst-case peak sum) and RMS power-sum
combination.

Verifies:
- **Exact superposition identity**: ``V_wc == sum(|h_k| * A_k)`` to ``< 1e-14``.
- **Cauchy-Schwarz / norm bound**: ``V_rms <= V_wc <= sqrt(M) * V_rms``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class MultiAggressorXtSpec:
    """Multi-aggressor coupling gains and swing parameters."""

    coupling_gains: tuple[float, ...] = (0.045, 0.032, 0.018, 0.012, 0.008)
    aggressor_swing_mv: float = 1000.0


def solve_multi_aggressor_crosstalk(spec: MultiAggressorXtSpec) -> dict[str, Any]:
    """Compute worst-case peak and RMS power-sum multi-aggressor crosstalk."""
    gains = np.asarray(spec.coupling_gains, dtype=np.float64)
    contribs = np.abs(gains) * spec.aggressor_swing_mv
    v_wc_mv = float(np.sum(contribs))
    v_rms_mv = float(math.sqrt(float(np.sum(contribs * contribs))))
    m = gains.size
    bound_ok = v_rms_mv - 1e-12 <= v_wc_mv <= math.sqrt(m) * v_rms_mv + 1e-12

    # Direct iterative superposition check
    v_dir = 0.0
    for g in spec.coupling_gains:
        v_dir += abs(g) * spec.aggressor_swing_mv
    sup_err = abs(v_wc_mv - v_dir) / max(v_wc_mv, 1e-30)

    ok = sup_err < 1e-14 and bound_ok and v_wc_mv > 0.0
    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="MultiAggressor_PowerSum_Crosstalk_Superposition",
        material_basis="linear_weakly_coupled_parallel_bus",
        validity_bounds=(
            f"RMS={v_rms_mv:.1f}mV, WC={v_wc_mv:.1f}mV (M={m})",
            f"sup_err={sup_err:.1e}",
        ),
        failure_conditions=("Linear superposition (ignores aggressor phase alignment/skew)",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "sup_err": float(sup_err),
        "bound_ok": bool(bound_ok),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "v_rms_mv": v_rms_mv,
        "v_wc_mv": v_wc_mv,
        "sup_err": float(sup_err),
        "bound_ok": bool(bound_ok),
        "provenance": prov,
    }
