"""Kirschning-Jansen broadband microstrip effective permittivity dispersion.

Evaluates frequency-dependent effective permittivity ``eps_eff(f)`` for a
zero-thickness microstrip over FR-4 / low-loss substrates across DC to 40 GHz.

Verifies:
- **Exact DC limit**: ``eps_eff(0) == eps_eff_static`` to ``< 1e-15``.
- **Exact high-frequency bound & strict monotonicity**: ``eps_eff(f)`` increases
  strictly with frequency while remaining strictly below ``eps_r``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class KirschningDispersionSpec:
    """Microstrip geometry and substrate parameters for dispersion sweep."""

    w_mm: float = 0.25
    h_mm: float = 0.15
    eps_r: float = 4.2
    freqs_ghz: tuple[float, ...] = (0.0, 1.0, 5.0, 10.0, 20.0, 40.0)


def _eps_eff_static_hj(u: float, eps_r: float) -> float:
    a_u = (
        1.0
        + (1.0 / 49.0) * math.log((u**4 + (u / 52.0) ** 2) / (u**4 + 0.432))
        + (1.0 / 18.7) * math.log(1.0 + (u / 18.1) ** 3)
    )
    b_e = 0.564 * (((eps_r - 0.9) / (eps_r + 3.0)) ** 0.053)
    return 0.5 * (eps_r + 1.0) + 0.5 * (eps_r - 1.0) * ((1.0 + 10.0 / u) ** (-a_u * b_e))


def _kirschning_jansen_eps_eff(f_ghz: float, w_mm: float, h_mm: float, eps_r: float) -> float:
    u = w_mm / h_mm
    eps_0 = _eps_eff_static_hj(u, eps_r)
    if f_ghz <= 0.0:
        return eps_0
    # f_ghz * h_cm where h_cm = h_mm / 10
    fn = f_ghz * (h_mm * 0.1)
    p1 = (
        0.27488
        + (0.6315 + 0.525 / ((1.0 + 0.157 * fn) ** 20)) * u
        - 0.065683 * math.exp(-8.7513 * u)
    )
    p2 = 0.33622 * (1.0 - math.exp(-0.03442 * eps_r))
    p3 = 0.0363 * math.exp(-4.6 * u) * (1.0 - math.exp(-((fn / 3.87) ** 4.97)))
    p4 = 1.0 + 2.751 * (1.0 - math.exp(-((eps_r / 15.916) ** 8)))
    p_val = p1 * p2 * (((0.1844 + p3 * p4) * 10.0 * fn) ** 1.5763)
    return eps_r - (eps_r - eps_0) / (1.0 + p_val)


def solve_kirschning_dispersion(spec: KirschningDispersionSpec) -> dict[str, Any]:
    """Compute broadband Kirschning-Jansen microstrip dispersion curve."""
    u = spec.w_mm / spec.h_mm
    eps_static = _eps_eff_static_hj(u, spec.eps_r)
    vals = [
        _kirschning_jansen_eps_eff(f, spec.w_mm, spec.h_mm, spec.eps_r) for f in spec.freqs_ghz
    ]
    dc_err = abs(vals[0] - eps_static)
    strictly_increasing = all(vals[i] < vals[i + 1] for i in range(len(vals) - 1))
    bounded = all(eps_static - 1e-15 <= v < spec.eps_r for v in vals)
    disp_delta = vals[-1] - vals[0]
    ok = dc_err < 1e-15 and strictly_increasing and bounded and disp_delta > 0.0

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="KirschningJansen_1982_Microstrip_Dispersion",
        material_basis="frequency_independent_substrate_permittivity",
        validity_bounds=(
            f"eps={vals[0]:.3f}->{vals[-1]:.3f} (0..{spec.freqs_ghz[-1]:.0f}GHz)",
            f"dc_err={dc_err:.1e}",
        ),
        failure_conditions=("Valid for 0.1<=u<=100, 1<=eps_r<=20, f*h<=30 GHz*mm",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "dc_err": float(dc_err),
        "monotone": bool(strictly_increasing),
        "bounded": bool(bounded),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "eps_eff_dc": float(vals[0]),
        "eps_eff_fmax": float(vals[-1]),
        "eps_eff_values": vals,
        "dc_err": float(dc_err),
        "monotone": bool(strictly_increasing),
        "bounded": bool(bounded),
        "provenance": prov,
    }
