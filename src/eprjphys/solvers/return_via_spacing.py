"""High-speed return-path stitch-via spacing & cavity-guard analyzer.

Computes:
- ``evaluate_stitch_via_spacing``: cavity-mode / perimeter-stitching maximum spacing
  ``s_max = c0 / (guard_divisor * f_max * sqrt(er))``, symmetric ``(1 + n_stitch)``
  Grover/Neumann partial-inductance loop matrix (SPD verified), exact parallel
  return-via current sharing via reduced loop-matrix inverse, transition -3 dB
  bandwidth ``f_3dB = Z0 / (pi * L_loop)``, and sweep curve over ``n_stitch``.
- ``board_return_via_spacing_audit``: real-board audit inspecting every signal via
  on ``net`` against its nearest ground-net return via, quantifying expected loop
  inductance before/after adding a nearby stitch via (``confidence_level="screen_only"``).
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite

C0_M_S = 299_792_458.0
MU0_H_M = 4.0e-7 * math.pi


def _grover_self_nh(h_m: float, r_m: float) -> float:
    term = math.log((h_m + math.hypot(h_m, r_m)) / r_m) - math.hypot(1.0, r_m / h_m) + (r_m / h_m)
    return (MU0_H_M * h_m / (2.0 * math.pi)) * term * 1.0e9


def _grover_mutual_nh(h_m: float, d_m: float) -> float:
    term = math.log((h_m + math.hypot(h_m, d_m)) / d_m) - math.hypot(1.0, d_m / h_m) + (d_m / h_m)
    return (MU0_H_M * h_m / (2.0 * math.pi)) * term * 1.0e9


def _loop_inductance_nh(
    via_height_mm: float,
    via_drill_mm: float,
    stitch_distance_mm: float,
    n_stitch_vias: int,
) -> tuple[float, float]:
    """Return ``(l_loop_nh, min_eig_nh)`` for signal via + ring of ``n_stitch_vias``."""
    h_m = via_height_mm * 1.0e-3
    r_m = 0.5 * via_drill_mm * 1.0e-3
    d_m = stitch_distance_mm * 1.0e-3

    # Coordinates: node 0 = signal via at origin, nodes 1..n = return vias on ring.
    coords: list[tuple[float, float]] = [(0.0, 0.0)]
    for k in range(n_stitch_vias):
        ang = 2.0 * math.pi * k / float(n_stitch_vias)
        coords.append((d_m * math.cos(ang), d_m * math.sin(ang)))

    dim = 1 + n_stitch_vias
    l_mat = np.zeros((dim, dim), dtype=float)
    l_self = _grover_self_nh(h_m, r_m)
    for i in range(dim):
        l_mat[i, i] = l_self
        for j in range(i + 1, dim):
            dist = math.hypot(coords[i][0] - coords[j][0], coords[i][1] - coords[j][1])
            val = _grover_mutual_nh(h_m, max(dist, 2.0 * r_m))
            l_mat[i, j] = val
            l_mat[j, i] = val

    min_eig = float(np.min(np.linalg.eigvalsh(l_mat)))
    # Reduced loop matrix relative to signal node 0: i_0 = -sum(i_r)
    l_00 = l_mat[0, 0]
    l_0r = l_mat[0, 1:]
    l_rr = l_mat[1:, 1:]
    ones = np.ones(n_stitch_vias, dtype=float)
    m_red = l_00 * np.outer(ones, ones) + l_rr - np.outer(ones, l_0r) - np.outer(l_0r, ones)
    # Exact parallel return sharing: L_loop = 1 / (1^T * M_red^{-1} * 1)
    y_loop = float(ones @ np.linalg.solve(m_red, ones))
    return float(1.0 / y_loop), min_eig


def evaluate_stitch_via_spacing(
    *,
    f_max_ghz: float = 5.0,
    er: float = 4.3,
    via_height_mm: float = 1.6,
    via_drill_mm: float = 0.30,
    stitch_distance_mm: float = 1.5,
    n_stitch_vias: int = 1,
    z0_ohm: float = 50.0,
    guard_divisor: float = 10.0,
) -> dict[str, Any]:
    """Evaluate return-path stitch-via spacing rule, loop inductance, and bandwidth."""
    f_ghz = validate_positive_finite(f_max_ghz, "f_max_ghz")
    er_val = validate_positive_finite(er, "er")
    if er_val < 1.0:
        raise ValueError("er must be >= 1.0")
    h_mm = validate_positive_finite(via_height_mm, "via_height_mm")
    d_drill = validate_positive_finite(via_drill_mm, "via_drill_mm")
    d_stitch = validate_positive_finite(stitch_distance_mm, "stitch_distance_mm")
    if d_stitch <= d_drill:
        raise ValueError("stitch_distance_mm must exceed via_drill_mm")
    if n_stitch_vias < 1 or n_stitch_vias > 16:
        raise ValueError("n_stitch_vias must be in 1..16")
    z0 = validate_positive_finite(z0_ohm, "z0_ohm")
    g_div = validate_positive_finite(guard_divisor, "guard_divisor")

    lambda_diel_mm = (C0_M_S / (f_ghz * 1.0e9 * math.sqrt(er_val))) * 1.0e3
    s_max_mm = lambda_diel_mm / g_div
    within_spacing_rule = d_stitch <= s_max_mm

    l_loop_nh, min_eig_nh = _loop_inductance_nh(h_mm, d_drill, d_stitch, n_stitch_vias)
    # Single-pole inductive transition bandwidth f_3dB = Z0 / (pi * L_loop)
    f_3db_ghz = (z0 / (math.pi * l_loop_nh * 1.0e-9)) * 1.0e-9
    # Reactive mismatch estimate at f_max
    xl_ohm = 2.0 * math.pi * f_ghz * l_loop_nh
    delta_z_ohm = math.hypot(z0, xl_ohm) - z0

    sweep_curve = []
    for n_cnt in (1, 2, 4):
        l_n, _ = _loop_inductance_nh(h_mm, d_drill, d_stitch, n_cnt)
        sweep_curve.append(
            {
                "n_stitch_vias": n_cnt,
                "l_loop_nh": float(l_n),
                "f_3db_ghz": float((z0 / (math.pi * l_n * 1.0e-9)) * 1.0e-9),
            }
        )

    provenance = PhysicsProvenance(
        model_basis="analytical",
        governing_equation=(
            "Grover_Neumann_Parallel_Return_Via_Loop_Inductance_plus_Quarter_Lambda_Guard"
        ),
        material_basis="user_override",
        validity_bounds=(
            f"f_max_ghz={f_ghz}, er={er_val}, lambda_diel_mm={lambda_diel_mm:.2f}",
            f"s_max_mm={s_max_mm:.2f} (lambda/{g_div:g}), matrix_min_eig_nh={min_eig_nh:.4f}",
            "Ignores anti-pad capacitance and plane cavity coupling (screen_only)",
        ),
        failure_conditions=(
            "Dense resonant planes near via transition require full-wave 3D extraction",
            "Large ground-plane splits invalidate ring-return assumption",
        ),
        confidence_level="screen_only",
    ).to_dict()

    return {
        "model_basis": "analytical",
        "confidence_level": "screen_only",
        "passed": bool(within_spacing_rule and min_eig_nh > 0.0),
        "f_max_ghz": float(f_ghz),
        "er": float(er_val),
        "lambda_diel_mm": float(lambda_diel_mm),
        "s_max_mm": float(s_max_mm),
        "stitch_distance_mm": float(d_stitch),
        "within_spacing_rule": bool(within_spacing_rule),
        "n_stitch_vias": int(n_stitch_vias),
        "l_loop_nh": float(l_loop_nh),
        "f_3db_ghz": float(f_3db_ghz),
        "xl_at_fmax_ohm": float(xl_ohm),
        "delta_z_est_ohm": float(delta_z_ohm),
        "matrix_spd": bool(min_eig_nh > 0.0),
        "matrix_min_eig_nh": float(min_eig_nh),
        "sweep_curve": sweep_curve,
        "provenance": provenance,
    }


def board_return_via_spacing_audit(
    board: Any,
    *,
    net: str,
    f_max_ghz: float = 5.0,
    gnd_net: str | None = None,
    max_stitch_dist_mm: float | None = None,
    er: float = 4.3,
) -> dict[str, Any]:
    """Audit nearest GND return-via distance for every signal via on ``net``."""
    target_net = str(net or "").strip()
    if not target_net:
        raise ValueError("net must be non-empty")

    gnd_candidates = {str(gnd_net).strip()} if gnd_net else {"GND", "AGND", "DGND", "VSS", "0"}
    gnd_vias = [v for v in board.vias if v.net in gnd_candidates]
    if not gnd_vias and gnd_net is None:
        gnd_vias = [v for v in board.vias if "GND" in v.net.upper() or "VSS" in v.net.upper()]
    sig_vias = [v for v in board.vias if v.net == target_net]

    lambda_diel_mm = (C0_M_S / (f_max_ghz * 1.0e9 * math.sqrt(er))) * 1.0e3
    limit_mm = (
        float(max_stitch_dist_mm) if max_stitch_dist_mm is not None else lambda_diel_mm / 10.0
    )

    findings: list[dict[str, Any]] = []
    violations = 0
    for idx, sv in enumerate(sig_vias):
        if gnd_vias:
            dists = [math.hypot(sv.x_mm - gv.x_mm, sv.y_mm - gv.y_mm) for gv in gnd_vias]
            nearest_mm = float(min(dists))
        else:
            nearest_mm = float("inf")
        ok = nearest_mm <= limit_mm
        if not ok:
            violations += 1
        d_eff = max(nearest_mm if math.isfinite(nearest_mm) else 10.0, sv.drill_mm + 0.1)
        l_before, _ = _loop_inductance_nh(1.6, max(sv.drill_mm, 0.15), d_eff, 1)
        rec_mm = min(1.0, max(sv.drill_mm + 0.4, 0.5 * limit_mm))
        l_after, _ = _loop_inductance_nh(1.6, max(sv.drill_mm, 0.15), rec_mm, 1)
        findings.append(
            {
                "via_index": idx,
                "x_mm": float(sv.x_mm),
                "y_mm": float(sv.y_mm),
                "nearest_gnd_mm": nearest_mm if math.isfinite(nearest_mm) else None,
                "within_limit": bool(ok),
                "l_loop_before_nh": float(l_before),
                "l_loop_with_stitch_nh": float(l_after),
                "recommended_stitch_offset_mm": float(rec_mm),
            }
        )

    provenance = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Board_Signal_Via_Nearest_GND_Return_Audit_Grover_Loop",
        material_basis="board_via_coords_nominal_1p6mm_height",
        validity_bounds=(
            f"net={target_net}, f_max_ghz={f_max_ghz}, limit_mm={limit_mm:.2f}",
            f"signal_vias={len(sig_vias)}, gnd_vias={len(gnd_vias)}, violations={violations}",
        ),
        failure_conditions=(
            "Uses nominal 1.6 mm barrel height when stackup span thickness is unspecified",
        ),
        confidence_level="screen_only",
    ).to_dict()

    return {
        "model_basis": "analytical",
        "confidence_level": "screen_only",
        "board_name": str(getattr(board, "name", "")),
        "net": target_net,
        "f_max_ghz": float(f_max_ghz),
        "limit_mm": float(limit_mm),
        "signal_via_count": len(sig_vias),
        "gnd_via_count": len(gnd_vias),
        "violation_count": violations,
        "passed": violations == 0,
        "findings": findings,
        "provenance": provenance,
    }


__all__ = ["board_return_via_spacing_audit", "evaluate_stitch_via_spacing"]
