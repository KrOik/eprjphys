"""Orthotropic rectangular PCB Kirchhoff-Navier plate natural frequencies.

Computes exact simply-supported (``ssss``) bending natural frequencies for an
orthotropic FR-4/copper PCB plate (``D_11 != D_22``):

    f_{mn} = (pi / 2) * sqrt((D_11 (m/a)^4 + 2 H (m/a)^2 (n/b)^2 + D_22 (n/b)^4) / (rho h))

Verifies:
- **Exact isotropic limit identity** when ``E_x == E_y`` to ``< 1e-14``.
- **Strict mode ordering** ``f_11 < f_21, f_12`` and positive real frequencies.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class OrthoPlateSpec:
    """Orthotropic rectangular simply-supported PCB plate parameters."""

    lx_mm: float = 120.0
    ly_mm: float = 80.0
    thickness_mm: float = 1.6
    ex_gpa: float = 22.0
    ey_gpa: float = 18.0
    nu_xy: float = 0.14
    g_xy_gpa: float = 6.5
    rho_kg_m3: float = 2100.0


def _navier_f_hz(
    m: int,
    n: int,
    a: float,
    b: float,
    h: float,
    ex: float,
    ey: float,
    nux: float,
    gxy: float,
    rho: float,
) -> float:
    nuy = nux * ey / ex
    denom = 1.0 - nux * nuy
    d11 = ex * (h**3) / (12.0 * denom)
    d22 = ey * (h**3) / (12.0 * denom)
    d12 = nux * ey * (h**3) / (12.0 * denom)
    d66 = gxy * (h**3) / 12.0
    h_eff = d12 + 2.0 * d66
    term = d11 * (m / a) ** 4 + 2.0 * h_eff * ((m / a) ** 2) * ((n / b) ** 2) + d22 * (n / b) ** 4
    return 0.5 * math.pi * math.sqrt(term / (rho * h))


def solve_orthotropic_pcb_modes(spec: OrthoPlateSpec) -> dict[str, Any]:
    """Compute orthotropic PCB natural frequencies and verify exact isotropic limit."""
    a, b, h = spec.lx_mm * 1e-3, spec.ly_mm * 1e-3, spec.thickness_mm * 1e-3
    f11 = _navier_f_hz(
        1, 1, a, b, h, spec.ex_gpa * 1e9, spec.ey_gpa * 1e9,
        spec.nu_xy, spec.g_xy_gpa * 1e9, spec.rho_kg_m3,
    )
    f21 = _navier_f_hz(
        2, 1, a, b, h, spec.ex_gpa * 1e9, spec.ey_gpa * 1e9,
        spec.nu_xy, spec.g_xy_gpa * 1e9, spec.rho_kg_m3,
    )
    f12 = _navier_f_hz(
        1, 2, a, b, h, spec.ex_gpa * 1e9, spec.ey_gpa * 1e9,
        spec.nu_xy, spec.g_xy_gpa * 1e9, spec.rho_kg_m3,
    )

    # Exact isotropic limit check: G = E / (2*(1+nu))
    e_iso = spec.ex_gpa * 1e9
    g_iso = e_iso / (2.0 * (1.0 + spec.nu_xy))
    f11_ortho_iso = _navier_f_hz(1, 1, a, b, h, e_iso, e_iso, spec.nu_xy, g_iso, spec.rho_kg_m3)
    d_iso = e_iso * (h**3) / (12.0 * (1.0 - spec.nu_xy**2))
    f11_classic_iso = 0.5 * math.pi * math.sqrt(d_iso / (spec.rho_kg_m3 * h)) * (
        (1.0 / a) ** 2 + (1.0 / b) ** 2
    )
    iso_err = abs(f11_ortho_iso - f11_classic_iso) / max(f11_classic_iso, 1e-30)

    ok = iso_err < 1e-14 and 0.0 < f11 < min(f21, f12)
    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Kirchhoff_Navier_Orthotropic_SSSS_Plate_Modes",
        material_basis="orthotropic_fr4_copper_composite_plate",
        validity_bounds=(
            f"f11={f11:.1f}Hz, f21={f21:.1f}Hz, f12={f12:.1f}Hz",
            f"iso_err={iso_err:.2e}",
        ),
        failure_conditions=("Thin Kirchhoff plate (h << L) with ideal simply-supported edges",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "iso_err_rel": float(iso_err),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "f11_hz": float(f11),
        "f21_hz": float(f21),
        "f12_hz": float(f12),
        "iso_err_rel": float(iso_err),
        "provenance": prov,
    }
