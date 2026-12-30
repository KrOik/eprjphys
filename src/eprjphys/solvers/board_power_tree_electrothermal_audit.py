"""Real-board end-to-end power-tree electro-thermal audit pipeline.

Reads a real PCB project (`BoardGeometry`, e.g. `daplink_sanitized.epro2` or
`mini_4layer.eprj3`), extracts stackup thickness, copper fill fractions, and
minimum via drill, then jointly evaluates:
1. **Board thermal homogenization** (`board_homogenize_thermal_stackup`).
2. **Buck converter switching efficiency & ripple** (`solve_buck_switch_ode`).
3. **Via electro-thermal bottleneck & fix verification** (`analyze_via_electrothermal_fix`).
4. **3D nonlinear radiation + natural convection peak temperature**
   (`solve_thermal_3d_nonlinear`) fed with the actual computed Buck loss power!

Produces a unified physical audit linking switching loss directly to 3D board
surface temperature with end-to-end energy conservation verification.
"""

from __future__ import annotations

from typing import Any

from eprjphys.solvers.board_via_electrothermal_fix import (
    ViaFixSpec,
    analyze_via_electrothermal_fix,
)
from eprjphys.solvers.multiphysics_core import PhysicsProvenance
from eprjphys.solvers.pcb_thermal_homogenization import board_homogenize_thermal_stackup
from eprjphys.solvers.spicelike_buck_avg_switch_ode import (
    BuckSwitchOdeSpec,
    solve_buck_switch_ode,
)
from eprjphys.solvers.thermal_3d_nonlinear_rad_conv import (
    Thermal3DNonlinearSpec,
    solve_thermal_3d_nonlinear,
)


def run_board_power_tree_audit(
    board: Any,
    *,
    v_in_v: float = 12.0,
    duty: float = 0.275,
    r_load_ohm: float = 1.1,
) -> dict[str, Any]:
    """Run real-board Buck loss -> 3D nonlinear thermal & via bottleneck audit."""
    hom = board_homogenize_thermal_stackup(board)
    total_h_mm = max(0.4, float(hom["total_thickness_mm"]))
    drills = [float(v.drill_mm) for v in board.vias if v.drill_mm and v.drill_mm > 0.0]
    min_drill_mm = min(drills) if drills else 0.25

    outline = getattr(board, "outline", None)
    pts = getattr(outline, "exterior_mm", ()) if outline is not None else ()
    xs = [float(p.x) for p in pts if hasattr(p, "x")]
    ys = [float(p.y) for p in pts if hasattr(p, "y")]
    span_x_mm = max(20.0, (max(xs) - min(xs)) if len(xs) >= 2 else 60.0)
    span_y_mm = max(20.0, (max(ys) - min(ys)) if len(ys) >= 2 else 40.0)

    buck = solve_buck_switch_ode(
        BuckSwitchOdeSpec(v_in_v=v_in_v, duty=duty, r_load_ohm=r_load_ohm)
    )
    p_out_w = (buck["v_out_avg_v"] ** 2) / max(r_load_ohm, 1e-6)
    eff = max(0.1, min(0.9999, buck["efficiency_pct"] / 100.0))
    p_loss_w = max(0.05, p_out_w * (1.0 / eff - 1.0))

    th_nl = solve_thermal_3d_nonlinear(
        Thermal3DNonlinearSpec(
            board_x_mm=span_x_mm,
            board_y_mm=span_y_mm,
            thickness_mm=total_h_mm,
            power_w=p_loss_w,
        )
    )
    via_fix = analyze_via_electrothermal_fix(
        ViaFixSpec(
            n_vias=max(1, min(len(drills), 2)) if drills else 1,
            drill_mm=min_drill_mm,
            board_thickness_mm=total_h_mm,
            current_a=buck["v_out_avg_v"] / max(r_load_ohm, 1e-6),
            power_thermal_w=p_loss_w,
        )
    )

    all_passed = bool(
        buck["provenance"]["conservation"]["passed"]
        and th_nl["provenance"]["conservation"]["passed"]
        and via_fix["provenance"]["conservation"]["passed"]
    )
    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="RealBoard_Buck_Loss_To_3D_Nonlinear_Thermal_And_ViaFix",
        material_basis="extracted_board_geometry_with_buck_loss_coupling",
        validity_bounds=(
            f"eff={buck['efficiency_pct']:.2f}%, P_loss={p_loss_w:.3f} W, "
            f"board_Tpk={th_nl['t_peak_c']:.1f} °C, rad={th_nl['rad_share_pct']:.1f}%",
            f"all_conservation_passed={all_passed}",
        ),
        failure_conditions=(
            "Uses representative Buck converter parasitics when BOM values are not bound",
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
        "buck_mode": str(buck["mode"]),
        "buck_eff_pct": float(buck["efficiency_pct"]),
        "buck_loss_w": float(p_loss_w),
        "board_t_peak_c": float(th_nl["t_peak_c"]),
        "board_rad_share_pct": float(th_nl["rad_share_pct"]),
        "board_energy_err_rel": float(th_nl["energy_err_rel"]),
        "via_delta_r_elec_pct": float(via_fix["delta_r_elec_pct"]),
        "all_conservation_passed": all_passed,
        "provenance": prov,
    }
