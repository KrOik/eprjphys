"""Unified real-board & parametric SI/PDN/Thermal/Via signoff bundle orchestrator.

Combines four verified physics engines into a single ranked multi-physics
signoff report:
1. **2D quasi-TEM transmission line FVM** (`solve_tline_fvm_2d`) — Gauss & TEM duality.
2. **2D PDN Helmholtz cavity eigenmodes** (`solve_pdn_cavity_eigenmodes`) — modal resonance.
3. **3D unit-cell FVM via electro-thermal fix loop** (`analyze_via_electrothermal_fix`).
4. **3D steady TIM/contact thermal screening** (`solve_step_tim_void_3d_fvm`).

When passed a real ``BoardGeometry`` (`run_board_signoff_bundle`), automatically
extracts stackup thickness and minimum via drill via
``board_homogenize_thermal_stackup`` before invoking all subsystems.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.board_via_electrothermal_fix import (
    ViaFixSpec,
    analyze_via_electrothermal_fix,
)
from eprjphys.solvers.multiphysics_core import PhysicsProvenance
from eprjphys.solvers.pcb_thermal_homogenization import board_homogenize_thermal_stackup
from eprjphys.solvers.pdn_cavity_eigen_2d import PdnCavityEigenSpec, solve_pdn_cavity_eigenmodes
from eprjphys.solvers.step_tim_void_3d_fvm import StepTimVoid3DSpec, solve_step_tim_void_3d_fvm
from eprjphys.solvers.tline_fvm_2d import Tline2DSpec, solve_tline_fvm_2d


@dataclass(frozen=True)
class SignoffBundleSpec:
    """Representative geometry/load parameters for unified multi-physics signoff."""

    trace_width_mm: float = 0.35
    dielectric_h_mm: float = 0.20
    er: float = 4.2
    board_x_mm: float = 80.0
    board_y_mm: float = 60.0
    board_thickness_mm: float = 1.6
    via_drill_mm: float = 0.25
    via_current_a: float = 4.0
    pkg_power_w: float = 10.0
    tim_void_fraction: float = 0.10


def run_signoff_bundle(spec: SignoffBundleSpec) -> dict[str, Any]:
    """Execute SI + PDN + Via + TIM 3D checks and return unified signoff summary."""
    if spec.trace_width_mm <= 0.0 or spec.dielectric_h_mm <= 0.0:
        raise ValueError("Trace width and dielectric height must be positive")
    if spec.board_x_mm <= 0.0 or spec.board_y_mm <= 0.0 or spec.board_thickness_mm <= 0.0:
        raise ValueError("Board dimensions must be positive")

    si = solve_tline_fvm_2d(
        Tline2DSpec(
            topology="microstrip",
            width_mm=spec.trace_width_mm,
            height_mm=spec.dielectric_h_mm,
            er=spec.er,
        )
    )
    pdn = solve_pdn_cavity_eigenmodes(
        PdnCavityEigenSpec(
            length_x_mm=spec.board_x_mm,
            width_y_mm=spec.board_y_mm,
            er=spec.er,
            n_modes=3,
        )
    )
    via = analyze_via_electrothermal_fix(
        ViaFixSpec(
            n_vias=2,
            drill_mm=spec.via_drill_mm,
            board_thickness_mm=spec.board_thickness_mm,
            current_a=spec.via_current_a,
        )
    )
    tim = solve_step_tim_void_3d_fvm(
        StepTimVoid3DSpec(
            power_w=spec.pkg_power_w,
            void_area_fraction=spec.tim_void_fraction,
        )
    )

    all_passed = bool(
        si["provenance"]["conservation"]["passed"]
        and pdn["provenance"]["conservation"]["passed"]
        and via["provenance"]["conservation"]["passed"]
        and tim["provenance"]["conservation"]["passed"]
    )
    risks: list[str] = []
    if not (45.0 <= float(si["z0_ohm"]) <= 55.0):
        risks.append(f"SI Z0={si['z0_ohm']:.1f} Ω outside 50±10%")
    if via["status"] != "pass":
        risks.append(f"Via bottleneck Tpk={via['baseline']['t_peak_c']:.1f} °C")
    if float(tim["t_peak_c"]) > 95.0:
        risks.append(f"TIM hotspot Tpk={tim['t_peak_c']:.1f} °C")

    overall = "pass" if (all_passed and not risks) else "attention"
    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="Unified_SI_PDN_Via_TIM_MultiPhysics_Signoff_Bundle",
        material_basis="coupled_pcb_stackup_and_package_parameters",
        validity_bounds=(
            f"Z0={si['z0_ohm']:.1f} Ω, f1={pdn['modes_mhz'][0]:.0f} MHz, "
            f"via_dT={via['delta_t_peak_c']:.1f} K, tim_Tpk={tim['t_peak_c']:.1f} °C",
            f"all_conservation_passed={all_passed}",
        ),
        failure_conditions=(
            "Subsystem models assume independent uncoupled domains at bundle summary level",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {"passed": all_passed, "risk_count": len(risks)}

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "overall_status": overall,
        "all_conservation_passed": all_passed,
        "risks": risks,
        "si_z0_ohm": float(si["z0_ohm"]),
        "si_duality_err": float(si["duality_err"]),
        "pdn_f1_mhz": float(pdn["modes_mhz"][0]),
        "via_t_peak_c": float(via["baseline"]["t_peak_c"]),
        "via_delta_r_elec_pct": float(via["delta_r_elec_pct"]),
        "tim_t_peak_c": float(tim["t_peak_c"]),
        "tim_flux_err_rel": float(tim["flux_err_rel"]),
        "provenance": prov,
    }


def run_board_signoff_bundle(board: Any) -> dict[str, Any]:
    """Extract stackup & min drill from real ``BoardGeometry`` and run full bundle."""
    hom = board_homogenize_thermal_stackup(board)
    total_h_mm = max(0.4, float(hom["total_thickness_mm"]))
    drills = [float(v.drill_mm) for v in board.vias if v.drill_mm and v.drill_mm > 0.0]
    min_drill = min(drills) if drills else 0.25
    out = run_signoff_bundle(
        SignoffBundleSpec(board_thickness_mm=total_h_mm, via_drill_mm=min_drill)
    )
    out["board_thickness_mm"] = float(total_h_mm)
    out["board_via_count"] = len(drills)
    out["board_min_drill_mm"] = float(min_drill)
    return out
