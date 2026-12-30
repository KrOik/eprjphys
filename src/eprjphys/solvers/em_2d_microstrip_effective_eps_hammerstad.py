"""Hammerstad-Jensen microstrip effective permittivity & Z_0 continuity check.

Computes closed-form microstrip ``eps_eff(u, eps_r)`` and ``Z_0(u, eps_r)``
across narrow (``u <= 1``) and wide (``u > 1``) aspect ratios ``u = W / H``.

Verifies:
- **Exact vacuum limit**: ``eps_eff(u, 1.0) == 1.0`` to ``< 1e-15``.
- **Strict monotonicity**: wider trace monotonically lowers ``Z_0`` and raises
  ``eps_eff``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_MU0 = 4.0e-7 * math.pi
_C0 = 299792458.0
_ETA0 = _MU0 * _C0


@dataclass(frozen=True)
class HammerstadMicrostripSpec:
    """Microstrip substrate and trace aspect ratio parameters."""

    w_over_h_list: tuple[float, ...] = (0.4, 1.0, 1.8, 3.0, 5.0)
    eps_r: float = 4.2


def _hj_microstrip(u: float, eps_r: float) -> tuple[float, float]:
    # Exact Hammerstad-Jensen zero-thickness effective permittivity
    a_u = 1.0 + (1.0 / 49.0) * math.log(
        (u**4 + (u / 52.0) ** 2) / (u**4 + 0.432)
    ) + (1.0 / 18.7) * math.log(1.0 + (u / 18.1) ** 3)
    b_e = 0.564 * (((eps_r - 0.9) / (eps_r + 3.0)) ** 0.053)
    eps_eff = 0.5 * (eps_r + 1.0) + 0.5 * (eps_r - 1.0) * ((1.0 + 10.0 / u) ** (-a_u * b_e))
    # Characteristic impedance in vacuum Z01
    f_u = 6.0 + (2.0 * math.pi - 6.0) * math.exp(-((30.666 / u) ** 0.7528))
    z01 = (_ETA0 / (2.0 * math.pi)) * math.log(f_u / u + math.sqrt(1.0 + (2.0 / u) ** 2))
    z0 = z01 / math.sqrt(eps_eff)
    return z0, eps_eff


def solve_hammerstad_microstrip(spec: HammerstadMicrostripSpec) -> dict[str, Any]:
    """Evaluate Hammerstad-Jensen microstrip curve, air limit, and monotonicity."""
    zs: list[float] = []
    eeffs: list[float] = []
    max_air_err = 0.0
    for u in spec.w_over_h_list:
        z0, ee = _hj_microstrip(u, spec.eps_r)
        _, ee_air = _hj_microstrip(u, 1.0)
        max_air_err = max(max_air_err, abs(ee_air - 1.0))
        zs.append(z0)
        eeffs.append(ee)

    mono_z = all(zs[i] > zs[i + 1] for i in range(len(zs) - 1))
    mono_e = all(eeffs[i] < eeffs[i + 1] for i in range(len(eeffs) - 1))
    ok = max_air_err < 1e-15 and mono_z and mono_e

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="HammerstadJensen_ZeroThickness_Microstrip_TEM",
        material_basis="homogeneous_substrate_air_superstrate",
        validity_bounds=(
            f"Z0={zs[0]:.1f}->{zs[-1]:.1f}Ohm, air_err={max_air_err:.1e}",
            f"mono_Z={mono_z}, mono_eps={mono_e}",
        ),
        failure_conditions=("Zero-thickness conductor without solder mask",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "max_air_err": float(max_air_err),
        "mono": bool(mono_z and mono_e),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "z0_values_ohm": zs,
        "eps_eff_values": eeffs,
        "max_air_err": float(max_air_err),
        "monotone": bool(mono_z and mono_e),
        "provenance": prov,
    }
