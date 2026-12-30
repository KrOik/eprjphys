"""Korhonen/Blech electromigration stress-gradient & immortality screening.

Evaluates the steady-state Blech equilibrium hydrostatic stress gradient in a
confined copper interconnect segment of length ``L`` carrying current density
``j``:

    d_sigma / dx = (Z* e rho / Omega) * j
    delta_sigma_max = (Z* e rho / Omega) * (j * L)

Compares ``j * L`` against the critical Blech product ``(j * L)_crit`` to
classify lines as **Blech-immortal** vs **voiding-risk** (confidence labeled
``screen_only`` for lifetime prediction).

Verifies:
- **Exact Blech equilibrium identity**:
  ``delta_sigma_max / sigma_crit == (j * L) / (j * L)_crit`` to ``< 1e-14``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_E_CHARGE = 1.602176634e-19


@dataclass(frozen=True)
class BlechEmSpec:
    """Copper interconnect Blech electromigration screening parameters."""

    length_um: float = 120.0
    j_a_cm2: float = 2.5e5
    z_star: float = 1.0  # effective charge number for Cu
    rho_ohm_m: float = 2.1e-8  # ~85 C copper
    omega_m3: float = 1.18e-29  # Cu atomic volume
    sigma_crit_mpa: float = 400.0


def solve_blech_electromigration(spec: BlechEmSpec) -> dict[str, Any]:
    """Compute Korhonen/Blech stress buildup and immortality product ratio."""
    j_si = spec.j_a_cm2 * 1e4  # A/m^2
    l_m = spec.length_um * 1e-6
    grad_pa_m = (spec.z_star * _E_CHARGE * spec.rho_ohm_m / spec.omega_m3) * j_si
    delta_sig_mpa = grad_pa_m * l_m * 1e-6

    jl_product_a_cm = spec.j_a_cm2 * (spec.length_um * 1e-4)
    jl_crit_a_cm = (
        (spec.sigma_crit_mpa * 1e6)
        * spec.omega_m3
        / (spec.z_star * _E_CHARGE * spec.rho_ohm_m)
        * 1e-2  # A/m -> A/cm
    )

    stress_ratio = delta_sig_mpa / spec.sigma_crit_mpa
    jl_ratio = jl_product_a_cm / jl_crit_a_cm
    id_err = abs(stress_ratio - jl_ratio) / max(abs(jl_ratio), 1e-30)
    immortal = jl_product_a_cm < jl_crit_a_cm

    ok = id_err < 1e-14 and jl_crit_a_cm > 0.0
    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Korhonen_Blech_Electromigration_Stress_Gradient",
        material_basis="copper_atomic_volume_and_effective_charge",
        validity_bounds=(
            f"jL={jl_product_a_cm:.0f} vs crit={jl_crit_a_cm:.0f} A/cm",
            f"immortal={immortal}, id_err={id_err:.2e}",
        ),
        failure_conditions=(
            "Screening criterion only; excludes microstructure & barrier healing",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "identity_err": float(id_err),
        "immortal": bool(immortal),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "screen_only",
        "delta_sigma_mpa": float(delta_sig_mpa),
        "jl_product_a_cm": float(jl_product_a_cm),
        "jl_crit_a_cm": float(jl_crit_a_cm),
        "immortal": bool(immortal),
        "identity_err": float(id_err),
        "provenance": prov,
    }
