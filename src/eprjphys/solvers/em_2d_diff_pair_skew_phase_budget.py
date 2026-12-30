"""Differential-pair intra-pair skew phase budget & mode-conversion analyzer.

Computes exact lossless 4-port mixed-mode scattering parameters for a
differential pair with intra-pair timing skew ``t_skew_ps`` using unitary
transformation of the phase-shifted transmission block.

Verifies:
- **Exact unitary power identity**: ``|S_dd21|^2 + |S_cd21|^2 == 1.0`` to ``< 1e-14``.
- **Exact analytical mode conversion**: ``|S_cd21| == |sin(pi * f * t_skew)|``
  to ``< 1e-14`` and zero mode conversion at zero skew.
"""

from __future__ import annotations

import cmath
import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class DiffSkewPhaseSpec:
    """Differential-pair intra-pair skew and frequency parameters."""

    freq_ghz: float = 10.0
    skew_ps: float = 15.0


def _mixed_mode_skew_metrics(freq_ghz: float, skew_ps: float) -> tuple[float, float, float]:
    phi = 2.0 * math.pi * (freq_ghz * 1e9) * (skew_ps * 1e-12)
    # Unitary 2x2 transformation from single-ended to (diff, comm) modes
    u = np.array([[1.0, -1.0], [1.0, 1.0]], dtype=np.complex128) / math.sqrt(2.0)
    t_se = np.diag([1.0 + 0.0j, cmath.exp(-1j * phi)])
    t_mm = u @ t_se @ u.T
    s_dd21 = abs(complex(t_mm[0, 0]))
    s_cd21 = abs(complex(t_mm[1, 0]))
    power_err = abs((s_dd21**2 + s_cd21**2) - 1.0)
    return float(s_dd21), float(s_cd21), float(power_err)


def solve_diff_skew_phase_budget(spec: DiffSkewPhaseSpec) -> dict[str, Any]:
    """Compute exact differential loss and common-mode conversion from skew."""
    s_dd21, s_cd21, p_err = _mixed_mode_skew_metrics(spec.freq_ghz, spec.skew_ps)
    _, s_cd21_zero, p_err0 = _mixed_mode_skew_metrics(spec.freq_ghz, 0.0)

    phi_half = math.pi * (spec.freq_ghz * 1e9) * (spec.skew_ps * 1e-12)
    scd_ref = abs(math.sin(phi_half))
    ana_err = abs(s_cd21 - scd_ref)
    max_p_err = max(p_err, p_err0)
    il_db = 20.0 * math.log10(max(s_dd21, 1e-30))
    scd_db = 20.0 * math.log10(max(s_cd21, 1e-30))

    ok = max_p_err < 1e-14 and ana_err < 1e-14 and s_cd21_zero < 1e-14
    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Unitary_MixedMode_DiffPair_Skew_Conversion",
        material_basis="lossless_matched_differential_legs",
        validity_bounds=(
            f"Sdd21={il_db:.2f}dB, Scd21={scd_db:.2f}dB",
            f"p_err={max_p_err:.1e}, ana_err={ana_err:.1e}",
        ),
        failure_conditions=("Matched lossless legs (ignores dielectric attenuation/crosstalk)",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "power_sum_err": float(max_p_err),
        "ana_err": float(ana_err),
        "zero_skew_scd21": float(s_cd21_zero),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "s_dd21_db": float(il_db),
        "s_cd21_db": float(scd_db),
        "s_cd21_mag": float(s_cd21),
        "power_sum_err": float(max_p_err),
        "ana_err": float(ana_err),
        "zero_skew_scd21": float(s_cd21_zero),
        "provenance": prov,
    }
