"""RLC damped PDN resonance suppression & passivity verifier.

Compares an undamped parallel LC tank (with small ESR) against a bulk-damped
parallel RC branch ``(R_d, C_d)`` tuned near ``sqrt(L / C)`` across a dense
logarithmic frequency sweep.

Verifies:
- **Strict passivity**: ``Re(Z(j*w)) >= -1e-12`` across the entire sweep.
- **Peak impedance reduction**: adding optimal damping strictly lowers the
  resonant peak ``max |Z(j*w)|``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class PdnDampingSpec:
    """Parallel LC PDN tank and RC bulk damping branch parameters."""

    l_pkg_nh: float = 1.5
    c_die_uf: float = 0.47
    r_esr_ohm: float = 0.005
    c_damp_uf: float = 2.2
    f_min_mhz: float = 1.0
    f_max_mhz: float = 50.0
    n_freqs: int = 400


def _z_pdn(spec: PdnDampingSpec, r_damp: float | None) -> tuple[float, float]:
    w = 2.0 * math.pi * np.geomspace(spec.f_min_mhz * 1e6, spec.f_max_mhz * 1e6, spec.n_freqs)
    y_l = 1.0 / (spec.r_esr_ohm + 1j * w * (spec.l_pkg_nh * 1e-9))
    y_c = 1j * w * (spec.c_die_uf * 1e-6)
    y_tot = y_l + y_c
    if r_damp is not None:
        y_tot = y_tot + 1.0 / (r_damp + 1.0 / (1j * w * (spec.c_damp_uf * 1e-6)))
    z = 1.0 / y_tot
    return float(np.max(np.abs(z))), float(np.min(np.real(z)))


def solve_pdn_resonance_damping(spec: PdnDampingSpec) -> dict[str, Any]:
    """Compare undamped vs optimally damped PDN peak impedance and passivity."""
    r_opt = math.sqrt((spec.l_pkg_nh * 1e-9) / (spec.c_die_uf * 1e-6))
    z_pk_raw, min_re_raw = _z_pdn(spec, None)
    z_pk_dmp, min_re_dmp = _z_pdn(spec, r_opt)
    passive = min_re_raw >= -1e-12 and min_re_dmp >= -1e-12
    atten_db = 20.0 * math.log10(max(z_pk_raw / max(z_pk_dmp, 1e-30), 1e-30))
    ok = passive and z_pk_dmp < z_pk_raw

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Parallel_RLC_PDN_RC_Snubber_Damping",
        material_basis="lumped_linear_passive_network",
        validity_bounds=(
            f"Zpk={z_pk_raw * 1e3:.1f}->{z_pk_dmp * 1e3:.1f}mOhm (-{atten_db:.1f}dB)",
            f"Ropt={r_opt * 1e3:.1f}mOhm",
        ),
        failure_conditions=("Single-stage lumped PDN (no plane cavity modes)",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "passive": bool(passive),
        "min_re_ohm": float(min(min_re_raw, min_re_dmp)),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "r_opt_mohm": float(r_opt * 1e3),
        "z_pk_raw_mohm": float(z_pk_raw * 1e3),
        "z_pk_damped_mohm": float(z_pk_dmp * 1e3),
        "attenuation_db": float(atten_db),
        "passive": bool(passive),
        "provenance": prov,
    }
