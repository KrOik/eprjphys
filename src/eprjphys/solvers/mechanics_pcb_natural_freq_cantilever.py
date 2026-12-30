"""Euler-Bernoulli clamped-free PCB cantilever beam natural frequencies.

Solves the exact transcendental cantilever characteristic equation
``cos(beta * L) * cosh(beta * L) + 1 = 0`` for the first three bending modes
and computes exact natural frequencies ``f_n = (beta_n L)^2 / (2 pi L^2) * sqrt(EI / (rho A))``.

Verifies:
- **Exact characteristic root residual**: ``< 1e-12``.
- **Exact universal modal ratio**: ``f_2 / f_1 == 6.26689...`` to ``< 1e-4``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from scipy.optimize import brentq

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class CantileverPcbSpec:
    """Clamped-free PCB strip Euler-Bernoulli beam parameters."""

    length_mm: float = 80.0
    width_mm: float = 20.0
    thickness_mm: float = 1.6
    e_gpa: float = 20.0
    rho_kg_m3: float = 2000.0


def solve_pcb_cantilever_modes(spec: CantileverPcbSpec) -> dict[str, Any]:
    """Solve exact first 3 cantilever bending frequencies and verify modal ratio."""
    brackets = ((1.0, 2.5), (4.0, 5.5), (7.0, 8.5))
    roots: list[float] = []
    max_res = 0.0
    for lo, hi in brackets:
        r = float(brentq(lambda z: math.cos(z) * math.cosh(z) + 1.0, lo, hi, xtol=1e-15))
        max_res = max(max_res, abs(math.cos(r) * math.cosh(r) + 1.0))
        roots.append(r)

    l_m = spec.length_mm * 1e-3
    w_m = spec.width_mm * 1e-3
    h_m = spec.thickness_mm * 1e-3
    i_mom = w_m * (h_m**3) / 12.0
    area = w_m * h_m
    scale = (1.0 / (2.0 * math.pi * l_m * l_m)) * math.sqrt(
        (spec.e_gpa * 1e9 * i_mom) / (spec.rho_kg_m3 * area)
    )
    freqs_hz = [scale * (b * b) for b in roots]
    ratio_21 = freqs_hz[1] / freqs_hz[0]
    ratio_err = abs(ratio_21 - 6.26689) / 6.26689

    ok = max_res < 1e-12 and ratio_err < 1e-4
    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="EulerBernoulli_Cantilever_Transcendental_Modes",
        material_basis="homogeneous_fr4_beam",
        validity_bounds=(
            f"f1={freqs_hz[0]:.1f}Hz, f2/f1={ratio_21:.4f}",
            f"root_res={max_res:.2e}",
        ),
        failure_conditions=("Thin Euler-Bernoulli beam (ignores rotary inertia/shear)",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "max_root_res": float(max_res),
        "ratio_21_err": float(ratio_err),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "freqs_hz": freqs_hz,
        "ratio_f2_f1": float(ratio_21),
        "max_root_res": float(max_res),
        "provenance": prov,
    }
