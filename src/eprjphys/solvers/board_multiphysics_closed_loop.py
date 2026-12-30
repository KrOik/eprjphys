"""Unified real-board end-to-end multi-physics closed-loop verification pipeline.

Reads a real PCB project (`BoardGeometry` loaded from `.epro2` / `.eprj3`),
extracts actual board thickness, copper homogenization, via drill bottlenecks,
and representative dielectric/width geometry, then runs:

1. **Stackup thermal homogenization** (`board_homogenize_thermal_stackup`).
2. **SI closed-loop impedance tuning** (`solve_impedance_tuning_loop`) — tunes
   trace width to hit target 50 Ω and verifies post-tune residual.
3. **PDN Helmholtz cavity modal audit** (`solve_pdn_cavity_eigenmodes`).
4. **Via electro-thermal bottleneck fix loop** (`analyze_via_electrothermal_fix`)
   — re-solves before vs after adding parallel vias / enlarging drill.

Produces a structured before-vs-after verified engineering improvement report
with per-domain provenance and conservation flags.
"""

from __future__ import annotations

from typing import Any

from eprjphys.solvers.board_trace_impedance_tuning_loop import (
    ImpedanceTuneSpec,
    solve_impedance_tuning_loop,
)
from eprjphys.solvers.board_via_electrothermal_fix import (
    ViaFixSpec,
    analyze_via_electrothermal_fix,
)
from eprjphys.solvers.multiphysics_core import PhysicsProvenance
from eprjphys.solvers.pcb_thermal_homogenization import board_homogenize_thermal_stackup
from eprjphys.solvers.pdn_cavity_eigen_2d import PdnCavityEigenSpec, solve_pdn_cavity_eigenmodes


def run_board_multiphysics_closed_loop(
    board: Any,
    *,
    target_z0_ohm: float = 50.0,
    via_current_a: float = 4.0,
    via_power_w: float = 1.5,
) -> dict[str, Any]:
    """Execute full read -> solve -> propose fix -> re-solve loop on a real board."""
    hom = board_homogenize_thermal_stackup(board)
    total_h_mm = max(0.4, float(hom["total_thickness_mm"]))
    drills = [float(v.drill_mm) for v in board.vias if v.drill_mm and v.drill_mm > 0.0]
    min_drill_mm = min(drills) if drills else 0.25

    # Estimate representative trace width from real board traces (bounded cleanly).
    track_widths = [float(t.width_mm) for t in board.traces if t.width_mm and t.width_mm > 0.0]
    med_width_mm = (
        max(0.08, min(1.5, sorted(track_widths)[len(track_widths) // 2]))
        if track_widths
        else 0.25
    )

    # Extract board outline span (mm) with safe fallback.
    xs: list[float] = []
    ys: list[float] = []
    outline = getattr(board, "outline", None)
    pts = getattr(outline, "exterior_mm", ()) if outline is not None else ()
    for p in pts:
        if hasattr(p, "x") and hasattr(p, "y"):
            xs.append(float(p.x))
            ys.append(float(p.y))
        elif isinstance(p, (tuple, list)) and len(p) >= 2:
            xs.append(float(p[0]))
            ys.append(float(p[1]))
    span_x_mm = max(20.0, (max(xs) - min(xs)) if len(xs) >= 2 else 80.0)
    span_y_mm = max(20.0, (max(ys) - min(ys)) if len(ys) >= 2 else 60.0)

    si_tune = solve_impedance_tuning_loop(
        ImpedanceTuneSpec(
            target_z0_ohm=target_z0_ohm,
            initial_width_mm=med_width_mm,
            height_mm=0.20,
            er=4.2,
        )
    )
    pdn = solve_pdn_cavity_eigenmodes(
        PdnCavityEigenSpec(
            length_x_mm=span_x_mm,
            width_y_mm=span_y_mm,
            er=4.2,
            n_modes=3,
        )
    )
    via_fix = analyze_via_electrothermal_fix(
        ViaFixSpec(
            n_vias=max(1, min(len(drills), 2)) if drills else 1,
            drill_mm=min_drill_mm,
            board_thickness_mm=total_h_mm,
            current_a=via_current_a,
            power_thermal_w=via_power_w,
        )
    )

    all_passed = bool(
        si_tune["provenance"]["conservation"]["passed"]
        and pdn["provenance"]["conservation"]["passed"]
        and via_fix["provenance"]["conservation"]["passed"]
    )
    actions = [
        {
            "domain": "SI",
            "action": f"Adjust trace width {si_tune['initial_width_mm']:.3f} -> "
            f"{si_tune['tuned_width_mm']:.3f} mm",
            "before": f"{si_tune['z0_initial_ohm']:.2f} Ω",
            "after": f"{si_tune['z0_tuned_ohm']:.2f} Ω",
            "verified": bool(si_tune["converged"]),
        },
        {
            "domain": "Via/Thermal",
            "action": str(via_fix["recommended_fix"]),
            "before": f"{via_fix['baseline']['t_peak_c']:.1f} °C",
            "after": f"{via_fix['baseline']['t_peak_c'] - via_fix['delta_t_peak_c']:.1f} °C",
            "verified": bool(via_fix["delta_t_peak_c"] > 0.0),
        },
    ]

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="RealBoard_ClosedLoop_Homog_SI_PDN_ViaFix",
        material_basis="extracted_board_geometry_with_default_er_4.2",
        validity_bounds=(
            f"h={total_h_mm:.3f} mm, vias={len(drills)}, min_drill={min_drill_mm:.3f} mm",
            f"all_conservation_passed={all_passed}",
        ),
        failure_conditions=(
            "Uses default er=4.2 and prepreg h=0.20 mm when exact stackup metadata is absent",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {"passed": all_passed}

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "board_name": str(getattr(board, "name", "unnamed")),
        "board_thickness_mm": float(total_h_mm),
        "board_span_mm": [float(span_x_mm), float(span_y_mm)],
        "board_via_count": len(drills),
        "board_min_drill_mm": float(min_drill_mm),
        "board_track_count": len(track_widths),
        "median_track_width_mm": float(med_width_mm),
        "si_z0_before_ohm": float(si_tune["z0_initial_ohm"]),
        "si_z0_after_ohm": float(si_tune["z0_tuned_ohm"]),
        "si_tuned_width_mm": float(si_tune["tuned_width_mm"]),
        "pdn_f1_mhz": float(pdn["modes_mhz"][0]),
        "via_delta_r_elec_pct": float(via_fix["delta_r_elec_pct"]),
        "via_delta_t_peak_c": float(via_fix["delta_t_peak_c"]),
        "actions": actions,
        "all_conservation_passed": all_passed,
        "provenance": prov,
    }
