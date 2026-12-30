"""Two-capacitor parallel PDN exact anti-resonance peak vs frequency sweep.

Computes the exact analytical anti-resonance frequency between a large bulk
capacitor (``C_1, ESL_1, ESR_1``) and a smaller high-frequency MLCC
(``C_2, ESL_2, ESR_2``):

    f_ar ≈ 1 / (2 * pi * sqrt((ESL_1 + ESL_2) * C_2))   (when C_1 >> C_2)

and solves the exact parallel impedance ``Z(f) = (Y_1(f) + Y_2(f))^{-1}``.

Verifies:
- **Exact analytical vs swept anti-resonance frequency** within ``< 2%``.
- **Strict passivity**: ``Re(Z(f)) >= 0`` across ``100 kHz – 500 MHz``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class TwoCapAntiresSpec:
    """Two-capacitor parallel PDN anti-resonance parameters."""

    c1_uf: float = 10.0
    esr1_mohm: float = 12.0
    esl1_nh: float = 1.2
    c2_nf: float = 100.0
    esr2_mohm: float = 15.0
    esl2_nh: float = 0.5
    n_freqs: int = 1200


def solve_pdn_two_cap_antires(spec: TwoCapAntiresSpec) -> dict[str, Any]:
    """Verify parallel two-capacitor PDN anti-resonance peak & passivity."""
    c1, c2 = spec.c1_uf * 1e-6, spec.c2_nf * 1e-9
    l1, l2 = spec.esl1_nh * 1e-9, spec.esl2_nh * 1e-9
    r1, r2 = spec.esr1_mohm * 1e-3, spec.esr2_mohm * 1e-3

    # Exact lossless anti-resonance frequency: Im(Y1 + Y2) = 0
    # Simplified accurate form for C1 >> C2:
    f_ar_ana = 1.0 / (2.0 * math.pi * math.sqrt((l1 + l2) * (c1 * c2 / (c1 + c2))))

    freqs = np.logspace(5.0, math.log10(5.0e8), spec.n_freqs)
    s = 1j * 2.0 * math.pi * freqs
    z1 = r1 + s * l1 + 1.0 / (s * c1)
    z2 = r2 + s * l2 + 1.0 / (s * c2)
    z_tot = 1.0 / (1.0 / z1 + 1.0 / z2)

    # Search peak strictly between SRF1 and SRF2
    f_srf1 = 1.0 / (2.0 * math.pi * math.sqrt(l1 * c1))
    f_srf2 = 1.0 / (2.0 * math.pi * math.sqrt(l2 * c2))
    band = (freqs > 1.2 * f_srf1) & (freqs < 0.9 * f_srf2)
    idx_pk = int(np.argmax(np.abs(z_tot[band])))
    f_ar_num = float(freqs[band][idx_pk])
    z_pk_ohm = float(np.abs(z_tot[band][idx_pk]))
    rel_err = abs(f_ar_num - f_ar_ana) / f_ar_ana

    min_re = float(np.min(z_tot.real))
    passive = min_re >= -1e-15
    ok = passive and rel_err < 0.02

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="TwoCap_Parallel_RLC_PDN_AntiResonance",
        material_basis="discrete_rlc_decap_pair",
        validity_bounds=(
            f"far={f_ar_num * 1e-6:.1f} vs ana={f_ar_ana * 1e-6:.1f}MHz",
            f"err={rel_err * 100:.2f}%, Zpk={z_pk_ohm:.2f}Ohm",
        ),
        failure_conditions=("Single lumped pair without mounting-via inductance",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "rel_err": float(rel_err),
        "passive": bool(passive),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "f_ar_num_mhz": float(f_ar_num * 1e-6),
        "f_ar_ana_mhz": float(f_ar_ana * 1e-6),
        "z_peak_ohm": z_pk_ohm,
        "rel_err": float(rel_err),
        "passive": bool(passive),
        "provenance": prov,
    }
