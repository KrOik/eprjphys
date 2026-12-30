"""Real-board coupled multi-physics audit aggregator.

Combines real PCB geometry extraction with multiple verified solvers:
1. ``pcb_thermal_homogenization.board_homogenize_thermal_stackup`` for
   anisotropic effective conductivity ``(k_xy, k_z)`` and copper fill fractions.
2. Top/bottom copper symmetry warpage screening (``|f_top - f_bot| > 0.25``).
3. Via plating aspect-ratio audit (``total_thickness / min_drill > 8.0``).
4. ``thermal_placement_advisor.board_extract_thermal_coupling_matrix`` for real
   2.5D linear superposition thermal matrix verification (``< 1e-10 K``).

Produces structured findings with explicit severity (``ok``, ``warn``, ``risk``)
and per-subsystem provenance labels.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from eprjphys.core.ir import BoardGeometry
from eprjphys.solvers.multiphysics_core import PhysicsProvenance
from eprjphys.solvers.pcb_thermal_homogenization import board_homogenize_thermal_stackup
from eprjphys.solvers.thermal_placement_advisor import board_extract_thermal_coupling_matrix


def run_board_multiphysics_audit(
    board: BoardGeometry,
    *,
    device_powers_w: Mapping[str, float] | None = None,
    ambient_c: float = 25.0,
    dx_mm: float = 1.5,
) -> dict[str, Any]:
    """Run an integrated thermal, warpage, DFM-via, and superposition audit on a real board."""
    hom = board_homogenize_thermal_stackup(board)
    total_h_mm = float(hom["total_thickness_mm"])
    layers = hom["layers"]
    top_cu = float(layers[0]["copper_fraction"]) if layers else 0.0
    bot_cu = float(layers[-1]["copper_fraction"]) if layers else 0.0
    cu_balance_diff = abs(top_cu - bot_cu)
    warpage_risk = cu_balance_diff > 0.25

    drills = [float(v.drill_mm) for v in board.vias if v.drill_mm and v.drill_mm > 0.0]
    via_count = len(drills)
    min_drill_mm = min(drills) if drills else None
    max_aspect_ratio = (total_h_mm / min_drill_mm) if min_drill_mm else 0.0
    plating_risk = max_aspect_ratio > 8.0

    # Resolve target heat sources (explicit or first 2 active components on the board).
    powers: dict[str, float]
    if device_powers_w:
        powers = {str(k): float(v) for k, v in device_powers_w.items() if float(v) > 0.0}
    else:
        comp_refs = [c.refdes for c in board.components if c.refdes]
        picked = comp_refs[:2]
        powers = {ref: 0.3 for ref in picked}

    thermal_coupling: dict[str, Any] | None = None
    peak_temp_c = ambient_c
    if powers:
        thermal_coupling = board_extract_thermal_coupling_matrix(
            board, powers, dx_mm=dx_mm, ambient_c=ambient_c
        )
        peak_temp_c = float(max(thermal_coupling["simultaneous_temps_c"]))

    findings: list[dict[str, Any]] = [
        {
            "category": "thermal_stackup",
            "title": "叠层等效导热与各向异性",
            "severity": "ok",
            "value": f"k_xy={hom['k_xy_eff_w_mk']:.1f} / k_z={hom['k_z_eff_w_mk']:.2f} W/mK",
            "threshold": "各向异性比 " + f"{hom['anisotropy_ratio']:.1f}x",
            "confidence": hom["confidence_level"],
        },
        {
            "category": "warpage_symmetry",
            "title": "顶/底层铺铜对称性（翘曲风险）",
            "severity": "warn" if warpage_risk else "ok",
            "value": f"|Δf_cu|={cu_balance_diff:.3f}",
            "threshold": "<= 0.250",
            "confidence": "screen_only",
        },
        {
            "category": "via_aspect_ratio",
            "title": "过孔最大深径比（电镀可靠性）",
            "severity": "risk" if plating_risk else "ok",
            "value": f"{max_aspect_ratio:.2f}:1" if min_drill_mm else "无过孔",
            "threshold": "<= 8.0:1",
            "confidence": "verified",
        },
    ]
    if thermal_coupling is not None:
        sup_err = float(thermal_coupling["max_superposition_err_k"])
        findings.append(
            {
                "category": "thermal_superposition",
                "title": "2.5D 线性热叠加与峰值温升",
                "severity": "warn" if peak_temp_c >= 85.0 else "ok",
                "value": f"峰值 {peak_temp_c:.2f} °C（叠加误差 {sup_err:.2e} K）",
                "threshold": "< 85 °C；误差 < 1e-10 K",
                "confidence": thermal_coupling["confidence_level"],
            }
        )

    has_risk = any(f["severity"] == "risk" for f in findings)
    has_warn = any(f["severity"] == "warn" for f in findings)
    overall_status = "risk" if has_risk else ("warn" if has_warn else "ok")

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation=(
            "Integrated_Board_Homogenization_25D_Superposition_Warpage_ViaAspect_Audit"
        ),
        material_basis="board_stackup_and_nominal_copper",
        validity_bounds=(
            f"n_findings={len(findings)}, via_count={via_count}, status={overall_status}",
            "Homogenization & 2.5D superposition verified; warpage diff is screening",
        ),
        failure_conditions=(
            "Component power defaults to 0.3 W when device_powers_w is omitted",
            "Does not substitute full 3D reflow warpage FEM or PCB signoff DRC",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(
            thermal_coupling is None or thermal_coupling["max_superposition_err_k"] < 1e-10
        ),
        "max_superposition_err_k": (
            float(thermal_coupling["max_superposition_err_k"]) if thermal_coupling else 0.0
        ),
    }

    return {
        "board_name": board.name,
        "overall_status": overall_status,
        "homogenization": hom,
        "cu_balance_diff": cu_balance_diff,
        "warpage_risk": warpage_risk,
        "via_count": via_count,
        "min_drill_mm": min_drill_mm,
        "max_aspect_ratio": max_aspect_ratio,
        "plating_risk": plating_risk,
        "peak_temp_c": peak_temp_c,
        "thermal_coupling": thermal_coupling,
        "findings": findings,
        "confidence_level": "screen_only",
        "provenance": prov,
    }
