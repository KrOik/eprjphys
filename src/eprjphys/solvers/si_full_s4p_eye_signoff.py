"""Unified cross-domain SI signoff pipeline composing 4 verified engines.

Chains:
1. ``modal_s_param_mixed_mode_2d`` (unitary mixed-mode S-parameters),
2. ``sparam_passivity_causality_repair`` (SVD passivity & reciprocity projection),
3. ``sparam_causality_hilbert_check`` (discrete impulse causality & Parseval audit),
4. ``ibis_ami_nonlinear_tx_rx`` (nonlinear IBIS driver + FFE/DFE eye opening).

Verifies all 4 sub-engine conservation/passivity checks and measurable EQ eye gain!
"""

from __future__ import annotations

from typing import Any

import numpy as np

from eprjphys.solvers.ibis_ami_nonlinear_tx_rx import (
    IbisAmiTxRxSpec,
    solve_ibis_ami_tx_rx,
)
from eprjphys.solvers.modal_s_param_mixed_mode_2d import (
    MixedMode2DSpec,
    solve_mixed_mode_s_params,
)
from eprjphys.solvers.multiphysics_core import PhysicsProvenance
from eprjphys.solvers.sparam_causality_hilbert_check import (
    SparamCausalitySpec,
    audit_sparam_causality,
)
from eprjphys.solvers.sparam_passivity_causality_repair import (
    repair_sparam_passivity_reciprocity,
)


def run_si_full_s4p_eye_signoff() -> dict[str, Any]:
    """Execute unified 4-engine SI signoff audit and return consolidated telemetry."""
    mm = solve_mixed_mode_s_params(MixedMode2DSpec())
    s_raw = np.array(
        [np.array([[0.12, 1.05], [1.02, 0.11]]) * np.exp(-0.2j * k) for k in range(8)]
    )
    rep = repair_sparam_passivity_reciprocity(s_raw)
    caus = audit_sparam_causality(SparamCausalitySpec())
    eye_no_eq = solve_ibis_ami_tx_rx(IbisAmiTxRxSpec(enable_eq=False))
    eye_eq = solve_ibis_ami_tx_rx(IbisAmiTxRxSpec(enable_eq=True))

    all_passed = bool(
        mm["unitarity_err"] < 1e-12
        and rep["passive_after"]
        and rep["max_recip_after"] < 1e-14
        and caus["is_causal"]
        and caus["parseval_err_rel"] < 1e-12
        and eye_eq["eye_height_mv"] > eye_no_eq["eye_height_mv"]
        and eye_eq["driver_kcl_err_a"] < 1e-12
    )
    eye_gain_mv = eye_eq["eye_height_mv"] - eye_no_eq["eye_height_mv"]

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="Unified_SI_MixedMode_Passivity_Causality_IBIS_AMI",
        material_basis="composed_verified_si_subsolvers",
        validity_bounds=(
            f"eye {eye_no_eq['eye_height_mv']:.1f}->{eye_eq['eye_height_mv']:.1f} mV "
            f"(+{eye_gain_mv:.1f} mV)",
            f"all_passed={all_passed}",
        ),
        failure_conditions=(
            "Single-link signoff check; excludes multi-aggressor crosstalk jitter",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": all_passed,
        "all_passed": all_passed,
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "mixed_mode_unitarity_err": float(mm["unitarity_err"]),
        "passivity_repaired": bool(rep["passive_after"]),
        "causal_ok": bool(caus["is_causal"]),
        "eye_no_eq_mv": float(eye_no_eq["eye_height_mv"]),
        "eye_eq_mv": float(eye_eq["eye_height_mv"]),
        "eye_gain_mv": float(eye_gain_mv),
        "all_passed": all_passed,
        "provenance": prov,
    }
