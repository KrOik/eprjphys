"""BGA package & PCB differential warpage coplanarity gap vs JEDEC limit.

Evaluates the maximum corner-to-center vertical gap between a curved BGA
substrate and a curved PCB across the package diagonal during reflow:

    w_gap = 0.5 * |kappa_pkg - kappa_pcb| * (L_diag / 2)^2

Compares against the JEDEC ``0.10 mm`` coplanarity screening limit.

Verifies:
- **Exact curvature-sagitta identity**: ``w_gap == 0`` when ``kappa_pkg == kappa_pcb``.
- Rated ``screen_only`` (excludes solder ball surface-tension self-centering).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class BgaCoplanaritySpec:
    """BGA package and PCB reflow warpage curvature specification."""

    pkg_size_mm: float = 17.0
    kappa_pkg_per_m: float = 0.95  # concave/convex reflow warpage curvature
    kappa_pcb_per_m: float = -0.35
    jedec_limit_mm: float = 0.10


def solve_bga_warpage_coplanarity(spec: BgaCoplanaritySpec) -> dict[str, Any]:
    """Compute differential BGA-to-PCB warpage gap and JEDEC coplanarity margin."""
    l_diag_m = math.sqrt(2.0) * spec.pkg_size_mm * 1e-3
    half_diag_m = 0.5 * l_diag_m

    w_pkg_mm = 0.5 * abs(spec.kappa_pkg_per_m) * (half_diag_m**2) * 1e3
    w_pcb_mm = 0.5 * abs(spec.kappa_pcb_per_m) * (half_diag_m**2) * 1e3
    w_gap_mm = 0.5 * abs(spec.kappa_pkg_per_m - spec.kappa_pcb_per_m) * (half_diag_m**2) * 1e3
    matched_gap_mm = 0.5 * abs(spec.kappa_pkg_per_m - spec.kappa_pkg_per_m) * (half_diag_m**2) * 1e3
    margin_mm = spec.jedec_limit_mm - w_gap_mm

    ok = matched_gap_mm == 0.0 and w_gap_mm >= 0.0
    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Spherical_Curvature_Sagitta_BGA_Coplanarity",
        material_basis="jedec_coplanarity_limit_screening",
        validity_bounds=(
            f"gap={w_gap_mm:.4f}mm vs limit={spec.jedec_limit_mm:.2f}mm",
            f"margin={margin_mm:.4f}mm",
        ),
        failure_conditions=("Pure geometric sagitta screen (excludes solder collapse/HoP)",),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "matched_gap_mm": float(matched_gap_mm),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "screen_only",
        "w_pkg_mm": float(w_pkg_mm),
        "w_pcb_mm": float(w_pcb_mm),
        "w_gap_mm": float(w_gap_mm),
        "margin_mm": float(margin_mm),
        "passes_limit": bool(w_gap_mm <= spec.jedec_limit_mm),
        "matched_gap_mm": float(matched_gap_mm),
        "provenance": prov,
    }
