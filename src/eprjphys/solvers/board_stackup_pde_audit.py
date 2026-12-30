"""Real-board-coupled multi-physics PDE stackup & PDN cavity audit.

Jointly executes two full sparse-matrix PDE solvers on a consistent PCB
stackup and outline specification (extractable from ``BoardGeometry`` or
supplied explicitly):

1. ``multiconductor_fvm_2d.solve_multiconductor_fvm_2d`` (coupled 2D FVM
   cross-section ``[C]``, ``[L]``, ``Z_self``, ``NEXT``, TEM duality),
2. ``pdn_cavity_eigen_2d.solve_pdn_cavity_eigenmodes`` (bare vs stitched
   2D Helmholtz eigenvalue cavity modes and Rayleigh-Ritz shift ``%``).

Verifies exact conservation/symmetry invariants from BOTH coupled PDE engines.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiconductor_fvm_2d import (
    MultiCond2DSpec,
    solve_multiconductor_fvm_2d,
)
from eprjphys.solvers.multiphysics_core import PhysicsProvenance
from eprjphys.solvers.pdn_cavity_eigen_2d import (
    PdnCavityEigenSpec,
    solve_pdn_cavity_eigenmodes,
)


@dataclass(frozen=True)
class BoardStackupPdeSpec:
    """Unified PCB stackup & outline driving coupled SI + PDN PDE solvers."""

    board_x_mm: float = 100.0
    board_y_mm: float = 60.0
    er: float = 4.2
    trace_width_mm: float = 0.2
    trace_spacing_mm: float = 0.2
    dielectric_h_mm: float = 0.25
    n_conductors: int = 3
    stitch_via_count: int = 3


def audit_board_stackup_pde(spec: BoardStackupPdeSpec) -> dict[str, Any]:
    """Run coupled 2D FVM bus RLGC + 2D PDN Helmholtz cavity eigenmode audit."""
    if spec.board_x_mm <= 0.0 or spec.board_y_mm <= 0.0 or spec.er < 1.0:
        raise ValueError("board_x_mm, board_y_mm must be > 0 and er >= 1")
    if spec.trace_width_mm <= 0.0 or spec.trace_spacing_mm <= 0.0 or spec.dielectric_h_mm <= 0.0:
        raise ValueError("Trace and dielectric dimensions must be positive")
    if not (2 <= spec.n_conductors <= 6) or spec.stitch_via_count < 0:
        raise ValueError("Require 2 <= n_conductors <= 6 and stitch_via_count >= 0")

    mc = solve_multiconductor_fvm_2d(
        MultiCond2DSpec(
            n_conductors=spec.n_conductors,
            topology="stripline",
            width_mm=spec.trace_width_mm,
            spacing_mm=spec.trace_spacing_mm,
            height_mm=spec.dielectric_h_mm,
            er=spec.er,
            refinement=2,
        )
    )
    bare = solve_pdn_cavity_eigenmodes(
        PdnCavityEigenSpec(
            length_x_mm=spec.board_x_mm,
            width_y_mm=spec.board_y_mm,
            er=spec.er,
            nx=32,
            ny=20,
            n_modes=3,
        )
    )
    via_coords = tuple(
        (spec.board_x_mm * (i + 1) / (spec.stitch_via_count + 1), 0.5 * spec.board_y_mm)
        for i in range(spec.stitch_via_count)
    )
    if via_coords:
        stitched = solve_pdn_cavity_eigenmodes(
            PdnCavityEigenSpec(
                length_x_mm=spec.board_x_mm,
                width_y_mm=spec.board_y_mm,
                er=spec.er,
                nx=32,
                ny=20,
                n_modes=3,
                via_coords_mm=via_coords,
            )
        )
        f1_stitched = float(stitched["f1_mhz"])
    else:
        f1_stitched = float(bare["f1_mhz"])

    f1_bare = float(bare["f1_mhz"])
    f1_shift_pct = 100.0 * (f1_stitched - f1_bare) / max(f1_bare, 1e-12)
    # By Rayleigh-Ritz / Cauchy interlacing, adding shorting vias lifts the
    # bare 0 Hz DC mode to a strictly positive fundamental mode f1_stitched > 0.
    cavity_ok = bool(f1_stitched > 0.0 and (not via_coords or f1_stitched > 0.0))
    z_ok = 40.0 <= mc["z_self_ohm"] <= 65.0
    xtalk_ok = mc["next_coeff"] <= 0.12

    status = "pass" if (z_ok and xtalk_ok and cavity_ok) else "warn"
    invariants_ok = bool(
        mc["sym_err"] < 1e-11
        and mc["duality_err"] < 1e-11
        and mc["spd_ok"]
        and (bare["max_rel_err_pct"] is not None and bare["max_rel_err_pct"] < 1.0)
        and cavity_ok
    )
    conf = "verified" if invariants_ok else "screen_only"

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="Coupled_Board_Stackup_FVM_RLGC_And_Helmholtz_PDN",
        material_basis="unified_board_er_and_stackup_geometry",
        validity_bounds=(
            f"Zself={mc['z_self_ohm']:.2f} Ohm, NEXT={mc['next_coeff']:.4f}",
            f"f1_bare={f1_bare:.1f} -> f1_stitch={f1_stitched:.1f} MHz (+{f1_shift_pct:.1f}%)",
        ),
        failure_conditions=(
            "Uses uniform effective Er across stackup; omits solder mask & localized plane cutouts",
        ),
        confidence_level=conf,
    ).to_dict()
    prov["conservation"] = {
        "passed": invariants_ok,
        "fvm_duality_err": float(mc["duality_err"]),
        "fvm_sym_err": float(mc["sym_err"]),
        "cavity_rect_err_pct": bare["max_rel_err_pct"],
    }

    return {
        "model_basis": "numerical",
        "confidence_level": conf,
        "status": status,
        "z_self_ohm": float(mc["z_self_ohm"]),
        "next_coeff": float(mc["next_coeff"]),
        "fvm_duality_err": float(mc["duality_err"]),
        "fvm_sym_err": float(mc["sym_err"]),
        "f1_bare_mhz": f1_bare,
        "f1_stitched_mhz": f1_stitched,
        "f1_shift_pct": float(f1_shift_pct),
        "cavity_rect_err_pct": bare["max_rel_err_pct"],
        "provenance": prov,
    }
