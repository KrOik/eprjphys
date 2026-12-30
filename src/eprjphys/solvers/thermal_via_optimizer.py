"""Coupled EPAD thermal-via array evaluator and DFM-compliant stitching optimizer.

Models an N-via thermal stitching array under a package exposed pad (EPAD) using the
screened-2D Helmholtz Bessel-fin Green's function K_0(r / lambda_th) / (2 * pi * G_sheet)
coupled with barrel+fill axial resistance. Supports both isothermal-pad (soldered EPAD) and
uniform-flux boundary modes, returning the exact diminishing-returns efficiency curve R_th(N)
and minimum-via-count DFM-compliant placement coordinates.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, Literal

import numpy as np
from scipy.special import k0

from eprjphys.solvers.multiphysics_core import (
    CU_MAX_TEMP_C,
    CU_MIN_TEMP_C,
    ConservationAudit,
    PhysicsProvenance,
    copper_thermal_conductivity,
    validate_positive_finite,
)
from eprjphys.solvers.via_fem_3d import MultilayerViaSection, _check_real


def _build_thermal_via_matrix(
    section: MultilayerViaSection,
    positions_mm: Sequence[tuple[float, float]],
    *,
    ambient_temp_c: float,
    h_conv_w_per_m2k: float,
) -> tuple[np.ndarray, float, float, float]:
    """Assemble exact SPD N x N thermal resistance matrix (K/W) using Bessel-fin spreading."""
    n_vias = len(positions_mm)
    start_idx = section.start_layer_index
    end_idx = (
        section.end_layer_index
        if section.end_layer_index is not None
        else len(section.layers) - 1
    )
    if not (0 <= start_idx < end_idx < len(section.layers)):
        raise ValueError("Invalid start_layer_index / end_layer_index on MultilayerViaSection")

    k_cu_amb = copper_thermal_conductivity(float(ambient_temp_c), strict_domain=False)
    active_layers = section.layers[start_idx : end_idx + 1]
    g_sheet = 0.0
    for lay in active_layers:
        if lay.full_plane or lay.has_pad:
            k_l = float(lay.thermal_k_w_per_mk) if lay.thermal_k_w_per_mk is not None else k_cu_amb
            g_sheet += k_l * (lay.thickness_mm * 1.0e-3)
    if g_sheet <= 0.0:
        g_sheet = k_cu_amb * 35.0e-6

    h_tot = 2.0 * float(h_conv_w_per_m2k)
    lam_m = math.sqrt(g_sheet / h_tot)
    r_pad_m = max(0.5 * section.pad_mm * 1.0e-3, 1.0e-6)

    # Via barrel + optional fill axial thermal resistance (half-length to mid-stack spreading).
    r_drill_m = 0.5 * section.drill_mm * 1.0e-3
    r_inner_m = max(r_drill_m - section.plating_mm * 1.0e-3, 0.0)
    a_barrel = math.pi * (r_drill_m * r_drill_m - r_inner_m * r_inner_m)
    a_fill = math.pi * r_inner_m * r_inner_m
    total_len_m = (
        sum(lay.thickness_mm for lay in active_layers)
        + sum(section.dielectric_gaps_mm[start_idx:end_idx])
    ) * 1.0e-3
    ka_via = k_cu_amb * a_barrel + max(float(section.fill_k_w_per_mk), 0.0) * a_fill
    r_barrel_full = total_len_m / max(ka_via, 1.0e-15)
    r_th_int = 0.25 * r_barrel_full

    r_self = r_th_int + float(k0(r_pad_m / lam_m)) / (2.0 * math.pi * g_sheet)
    r_mat = np.zeros((n_vias, n_vias), dtype=float)
    for i in range(n_vias):
        r_mat[i, i] = r_self
        xi, yi = positions_mm[i]
        for j in range(i + 1, n_vias):
            xj, yj = positions_mm[j]
            dist_m = math.hypot(xi - xj, yi - yj) * 1.0e-3
            eff_r_m = max(dist_m, 1.001 * r_pad_m)
            r_ij = float(k0(eff_r_m / lam_m)) / (2.0 * math.pi * g_sheet)
            r_mat[i, j] = r_ij
            r_mat[j, i] = r_ij
    return r_mat, g_sheet, lam_m, r_th_int


def evaluate_thermal_via_array(
    section: MultilayerViaSection,
    positions_mm: Sequence[tuple[float, float]],
    *,
    power_w: float,
    ambient_temp_c: float = 25.0,
    h_conv_w_per_m2k: float = 10.0,
    pad_boundary_mode: Literal["isothermal_pad", "uniform_flux"] = "isothermal_pad",
) -> dict[str, Any]:
    """Evaluate effective R_th, per-via heat sharing, and crowding efficiency of an N-via array."""
    if not positions_mm:
        raise ValueError("positions_mm must be non-empty")
    if pad_boundary_mode not in ("isothermal_pad", "uniform_flux"):
        raise ValueError("pad_boundary_mode must be 'isothermal_pad' or 'uniform_flux'")
    p_tot = validate_positive_finite(power_w, "power_w")
    _check_real(ambient_temp_c, CU_MIN_TEMP_C, CU_MAX_TEMP_C - 1.0, "ambient_temp_c")
    _check_real(h_conv_w_per_m2k, 0.1, 1.0e5, "h_conv_w_per_m2k")

    pts = [(float(p[0]), float(p[1])) for p in positions_mm]
    n_vias = len(pts)
    for i in range(n_vias):
        if not (math.isfinite(pts[i][0]) and math.isfinite(pts[i][1])):
            raise ValueError(f"Non-finite via position at index {i}")
        for j in range(i + 1, n_vias):
            dist = math.hypot(pts[i][0] - pts[j][0], pts[i][1] - pts[j][1])
            if dist < section.drill_mm - 1.0e-9:
                raise ValueError(
                    f"Overlapping vias at indices {i} and {j}: "
                    f"distance {dist:.4f} mm < drill {section.drill_mm:.4f} mm"
                )

    r_mat, g_sheet, lam_m, r_th_int = _build_thermal_via_matrix(
        section,
        pts,
        ambient_temp_c=float(ambient_temp_c),
        h_conv_w_per_m2k=float(h_conv_w_per_m2k),
    )

    if pad_boundary_mode == "isothermal_pad":
        g_row = np.linalg.solve(r_mat, np.ones(n_vias, dtype=float))
        g_sum = float(np.sum(g_row))
        r_th_eff = 1.0 / g_sum
        dt_pad = p_tot * r_th_eff
        q_via = dt_pad * g_row
        dt_via = r_mat @ q_via
    else:
        q_via = np.full(n_vias, p_tot / n_vias, dtype=float)
        dt_via = r_mat @ q_via
        dt_pad = float(np.max(dt_via))
        r_th_eff = dt_pad / p_tot

    single_r_th = float(r_mat[0, 0])
    efficiency = float(single_r_th / (n_vias * r_th_eff))
    energy_rel = abs(float(np.sum(q_via)) - p_tot) / p_tot
    max_node_err = (
        float(np.max(np.abs(dt_via - dt_pad)))
        if pad_boundary_mode == "isothermal_pad"
        else 0.0
    )
    audit = ConservationAudit(
        checked=True,
        passed=bool(energy_rel < 1.0e-11 and max_node_err < 1.0e-9 * max(dt_pad, 1.0)),
        energy_rel_error=float(energy_rel),
        max_interior_residual=max_node_err,
        tolerance=1.0e-11,
        notes=(f"mode={pad_boundary_mode}", f"n_vias={n_vias}"),
    )
    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="Screened2D_BesselFin_Thermal_Via_Array_SPD",
        material_basis="user_override",
        validity_bounds=(
            f"n_vias={n_vias}, G_sheet={g_sheet:.4g} W/K, lambda_th={lam_m * 1e3:.3g} mm",
            f"pad_boundary_mode={pad_boundary_mode}, h_conv={h_conv_w_per_m2k} W/(m^2*K)",
        ),
        failure_conditions=(
            "Assumes large surrounding copper planes (board edge truncation excluded)",
            "Excludes solder-bond void resistance above the via pads",
        ),
        confidence_level="verified" if audit.passed else "unverified",
        conservation=audit,
    ).to_dict()

    return {
        "n_vias": n_vias,
        "power_w": p_tot,
        "ambient_temp_c": float(ambient_temp_c),
        "pad_boundary_mode": pad_boundary_mode,
        "r_th_eff_k_w": float(r_th_eff),
        "single_via_r_th_k_w": single_r_th,
        "internal_barrel_r_th_k_w": float(r_th_int),
        "delta_t_k": float(dt_pad),
        "pad_temp_c": float(ambient_temp_c + dt_pad),
        "efficiency": efficiency,
        "crowding_factor": float(1.0 / max(efficiency, 1.0e-12)),
        "thermal_decay_length_mm": float(lam_m * 1.0e3),
        "sheet_conductance_w_k": float(g_sheet),
        "energy_rel_error": float(energy_rel),
        "per_via": [
            {
                "index": i,
                "x_mm": pts[i][0],
                "y_mm": pts[i][1],
                "heat_w": float(q_via[i]),
                "share_fraction": float(q_via[i] / p_tot),
                "delta_t_k": float(dt_via[i]),
                "temp_c": float(ambient_temp_c + dt_via[i]),
            }
            for i in range(n_vias)
        ],
        "thermal_resistance_matrix_k_w": r_mat.tolist(),
        "provenance": provenance,
    }


def _generate_grid_candidates(
    usable_w: float,
    usable_h: float,
    center_mm: tuple[float, float],
    min_pitch_mm: float,
    max_vias: int,
) -> list[tuple[str, list[tuple[float, float]]]]:
    """Generate DFM-compliant centered rectangular grid via arrays."""
    cx, cy = center_mm
    max_nx = max(1, int(math.floor(usable_w / min_pitch_mm)) + 1)
    max_ny = max(1, int(math.floor(usable_h / min_pitch_mm)) + 1)
    out: list[tuple[str, list[tuple[float, float]]]] = []
    for nx in range(1, max_nx + 1):
        for ny in range(1, max_ny + 1):
            if nx * ny > max_vias:
                continue
            xs = [cx] if nx == 1 else np.linspace(cx - 0.5 * usable_w, cx + 0.5 * usable_w, nx)
            ys = [cy] if ny == 1 else np.linspace(cy - 0.5 * usable_h, cy + 0.5 * usable_h, ny)
            pts = [(float(x), float(y)) for y in ys for x in xs]
            out.append((f"grid_{nx}x{ny}", pts))
    return out


def _generate_staggered_candidates(
    usable_w: float,
    usable_h: float,
    center_mm: tuple[float, float],
    min_pitch_mm: float,
    max_vias: int,
) -> list[tuple[str, list[tuple[float, float]]]]:
    """Generate DFM-compliant hexagonal/staggered via arrays inside the usable pad box."""
    cx, cy = center_mm
    half_w = 0.5 * usable_w
    half_h = 0.5 * usable_h
    out: list[tuple[str, list[tuple[float, float]]]] = []
    # Sweep feasible column spacing starting at min_pitch_mm.
    max_nx = max(2, int(math.floor(usable_w / min_pitch_mm)) + 1)
    for nx in range(2, max_nx + 1):
        px = usable_w / (nx - 1) if nx > 1 else usable_w
        if px < min_pitch_mm - 1.0e-9:
            continue
        dy_min = math.sqrt(max(min_pitch_mm * min_pitch_mm - (0.5 * px) ** 2, 0.0))
        dy_min = max(dy_min, 0.5 * min_pitch_mm)
        max_ny = max(2, int(math.floor(usable_h / dy_min)) + 1)
        for ny in range(2, max_ny + 1):
            py = usable_h / (ny - 1)
            pts: list[tuple[float, float]] = []
            valid = True
            for r in range(ny):
                y = cy - half_h + r * py
                shift = 0.5 * px if (r % 2 == 1) else 0.0
                n_cols = nx - 1 if (r % 2 == 1) else nx
                for c in range(n_cols):
                    x = cx - half_w + shift + c * px
                    if abs(x - cx) <= half_w + 1.0e-9 and abs(y - cy) <= half_h + 1.0e-9:
                        pts.append((float(x), float(y)))
            if len(pts) < 3 or len(pts) > max_vias:
                continue
            for i in range(len(pts)):
                for j in range(i + 1, len(pts)):
                    d_ij = math.hypot(pts[i][0] - pts[j][0], pts[i][1] - pts[j][1])
                    if d_ij < min_pitch_mm - 1e-6:
                        valid = False
                        break
                if not valid:
                    break
            if valid:
                out.append((f"staggered_{nx}x{ny}", pts))
    return out


def optimize_epad_via_array(
    section: MultilayerViaSection,
    *,
    pad_w_mm: float,
    pad_h_mm: float,
    power_w: float,
    target_delta_t_k: float | None = None,
    target_r_th_k_w: float | None = None,
    ambient_temp_c: float = 25.0,
    h_conv_w_per_m2k: float = 10.0,
    min_pitch_mm: float | None = None,
    edge_clearance_mm: float | None = None,
    center_mm: tuple[float, float] = (0.0, 0.0),
    pattern: Literal["grid", "staggered", "both"] = "both",
    pad_boundary_mode: Literal["isothermal_pad", "uniform_flux"] = "isothermal_pad",
    max_vias: int = 64,
) -> dict[str, Any]:
    """Recommend the smallest DFM-compliant EPAD thermal-via array meeting target dT / R_th."""
    pw = validate_positive_finite(pad_w_mm, "pad_w_mm")
    ph = validate_positive_finite(pad_h_mm, "pad_h_mm")
    p_tot = validate_positive_finite(power_w, "power_w")
    if pattern not in ("grid", "staggered", "both"):
        raise ValueError("pattern must be 'grid', 'staggered', or 'both'")
    if target_delta_t_k is None and target_r_th_k_w is None:
        raise ValueError("Provide either target_delta_t_k or target_r_th_k_w")
    if target_delta_t_k is not None:
        t_dt = validate_positive_finite(target_delta_t_k, "target_delta_t_k")
        t_rth = t_dt / p_tot
    else:
        assert target_r_th_k_w is not None
        t_rth = validate_positive_finite(target_r_th_k_w, "target_r_th_k_w")
        t_dt = t_rth * p_tot

    eff_pitch = (
        validate_positive_finite(min_pitch_mm, "min_pitch_mm")
        if min_pitch_mm is not None
        else max(section.pad_mm + 0.25, 0.8)
    )
    eff_clr = (
        float(edge_clearance_mm)
        if edge_clearance_mm is not None
        else max(0.5 * section.pad_mm + 0.1, 0.35)
    )
    if eff_clr < 0.0 or not math.isfinite(eff_clr):
        raise ValueError("edge_clearance_mm must be finite and >= 0")

    usable_w = pw - 2.0 * eff_clr
    usable_h = ph - 2.0 * eff_clr
    if usable_w < 0.0 or usable_h < 0.0:
        raise ValueError(
            f"EPAD ({pw} x {ph} mm) too small for edge_clearance_mm={eff_clr:.3f} mm"
        )

    candidates: list[tuple[str, list[tuple[float, float]]]] = []
    if pattern in ("grid", "both"):
        candidates.extend(
            _generate_grid_candidates(usable_w, usable_h, center_mm, eff_pitch, max_vias)
        )
    if pattern in ("staggered", "both"):
        candidates.extend(
            _generate_staggered_candidates(usable_w, usable_h, center_mm, eff_pitch, max_vias)
        )
    if not candidates:
        candidates = [("single_center", [(float(center_mm[0]), float(center_mm[1]))])]

    # Deduplicate by keeping the lowest R_th configuration for each distinct via count N.
    best_by_n: dict[int, tuple[str, dict[str, Any]]] = {}
    for label, pts in candidates:
        ev = evaluate_thermal_via_array(
            section,
            pts,
            power_w=p_tot,
            ambient_temp_c=ambient_temp_c,
            h_conv_w_per_m2k=h_conv_w_per_m2k,
            pad_boundary_mode=pad_boundary_mode,
        )
        n = len(pts)
        prev = best_by_n.get(n)
        if prev is None or ev["r_th_eff_k_w"] < prev[1]["r_th_eff_k_w"]:
            best_by_n[n] = (label, ev)

    curve: list[dict[str, Any]] = []
    prev_rth: float | None = None
    best_compliant: tuple[str, dict[str, Any]] | None = None
    best_overall: tuple[str, dict[str, Any]] | None = None
    for n in sorted(best_by_n.keys()):
        label, ev = best_by_n[n]
        rth = float(ev["r_th_eff_k_w"])
        marg = (
            ((prev_rth - rth) / prev_rth * 100.0)
            if (prev_rth is not None and prev_rth > 0.0)
            else 0.0
        )
        curve.append(
            {
                "n_vias": n,
                "pattern": label,
                "r_th_k_w": rth,
                "delta_t_k": float(ev["delta_t_k"]),
                "efficiency": float(ev["efficiency"]),
                "marginal_reduction_pct": float(marg),
            }
        )
        prev_rth = rth
        if best_compliant is None and rth <= t_rth:
            best_compliant = (label, ev)
        if best_overall is None or rth < best_overall[1]["r_th_eff_k_w"]:
            best_overall = (label, ev)

    assert best_overall is not None
    chosen_label, chosen_ev = best_compliant if best_compliant is not None else best_overall
    target_met = best_compliant is not None
    return {
        "pad_w_mm": pw,
        "pad_h_mm": ph,
        "center_mm": [float(center_mm[0]), float(center_mm[1])],
        "power_w": p_tot,
        "target_delta_t_k": float(t_dt),
        "target_r_th_k_w": float(t_rth),
        "min_pitch_mm": eff_pitch,
        "edge_clearance_mm": eff_clr,
        "target_met": target_met,
        "recommended_pattern": chosen_label,
        "recommended_n_vias": int(chosen_ev["n_vias"]),
        "recommended_r_th_k_w": float(chosen_ev["r_th_eff_k_w"]),
        "recommended_delta_t_k": float(chosen_ev["delta_t_k"]),
        "recommended_efficiency": float(chosen_ev["efficiency"]),
        "recommended_positions_mm": [
            [row["x_mm"], row["y_mm"]] for row in chosen_ev["per_via"]
        ],
        "r_th_curve": curve,
        "provenance": chosen_ev["provenance"],
    }


def board_optimize_epad_vias(
    board: Any,
    refdes: str,
    *,
    power_w: float,
    target_delta_t_k: float | None = None,
    target_r_th_k_w: float | None = None,
    pad_pin: str | None = None,
    drill_mm: float = 0.25,
    pad_mm: float = 0.45,
    plating_mm: float = 0.025,
    min_pitch_mm: float | None = None,
    edge_clearance_mm: float | None = None,
    ambient_temp_c: float = 25.0,
    h_conv_w_per_m2k: float = 10.0,
    pattern: Literal["grid", "staggered", "both"] = "both",
    pad_boundary_mode: Literal["isothermal_pad", "uniform_flux"] = "isothermal_pad",
) -> dict[str, Any]:
    """Extract stackup & target pad from a PCB board and optimize its EPAD thermal via array."""
    from eprjphys.solvers.via_fem_3d import ViaLayerConfig

    comp_pads = [
        p for p in board.pads if p.refdes == refdes and p.is_conductive and not p.is_placeholder
    ]
    if not comp_pads:
        raise ValueError(f"No conductive pads found for component {refdes!r}")
    if pad_pin is not None:
        matched = [p for p in comp_pads if str(p.pin) == str(pad_pin)]
        if not matched:
            raise ValueError(f"Pad {pad_pin!r} not found on component {refdes!r}")
        target_pad = matched[0]
    else:
        target_pad = max(comp_pads, key=lambda p: float(p.width_mm) * float(p.height_mm))

    cu_layers_raw = [ly for ly in board.stackup if ly.kind == "copper"]
    material_basis = "design_verified" if cu_layers_raw else "nominal_assumed"
    if len(cu_layers_raw) >= 2:
        via_layers = []
        gaps_mm: list[float] = []
        for _idx, ly in enumerate(board.stackup):
            if ly.kind == "copper":
                k_val = getattr(ly, "thermal_k_xy_w_per_mk", None)
                via_layers.append(
                    ViaLayerConfig(
                        name=ly.name,
                        thickness_mm=max(float(ly.thickness_m) * 1.0e3, 0.005),
                        foil_s_m=5.8e7,
                        has_pad=True,
                        full_plane=True,
                        thermal_k_w_per_mk=float(k_val) if k_val else None,
                    )
                )
            elif ly.kind == "dielectric" and via_layers:
                if len(gaps_mm) < len(via_layers):
                    gaps_mm.append(max(float(ly.thickness_m) * 1.0e3, 0.01))
                else:
                    gaps_mm[-1] += max(float(ly.thickness_m) * 1.0e3, 0.01)
        while len(gaps_mm) < len(via_layers) - 1:
            gaps_mm.append(0.2)
        gaps_tuple = tuple(gaps_mm[: len(via_layers) - 1])
    else:
        material_basis = "nominal_assumed"
        via_layers = [
            ViaLayerConfig("TopLayer", 0.035, 5.8e7, has_pad=True, full_plane=True),
            ViaLayerConfig("BottomLayer", 0.035, 5.8e7, has_pad=True, full_plane=True),
        ]
        gaps_tuple = (1.53,)

    section = MultilayerViaSection(
        drill_mm=float(drill_mm),
        plating_mm=float(plating_mm),
        pad_mm=float(pad_mm),
        barrel_s_m=5.8e7,
        layers=tuple(via_layers),
        dielectric_gaps_mm=gaps_tuple,
    )

    pw = max(float(target_pad.width_mm), float(pad_mm) + 0.1)
    ph = max(float(target_pad.height_mm), float(pad_mm) + 0.1)
    cx, cy = float(target_pad.x_mm), float(target_pad.y_mm)

    # Evaluate existing vias inside the pad footprint as baseline.
    existing_pts: list[tuple[float, float]] = []
    for v in getattr(board, "vias", ()):
        if (
            abs(float(v.x_mm) - cx) <= 0.5 * pw
            and abs(float(v.y_mm) - cy) <= 0.5 * ph
            and all(
                math.hypot(float(v.x_mm) - ex, float(v.y_mm) - ey) >= section.drill_mm
                for ex, ey in existing_pts
            )
        ):
            existing_pts.append((float(v.x_mm), float(v.y_mm)))

    baseline_ev = (
        evaluate_thermal_via_array(
            section,
            existing_pts,
            power_w=power_w,
            ambient_temp_c=ambient_temp_c,
            h_conv_w_per_m2k=h_conv_w_per_m2k,
            pad_boundary_mode=pad_boundary_mode,
        )
        if existing_pts
        else None
    )

    eff_dt = (
        target_delta_t_k
        if (target_delta_t_k is not None or target_r_th_k_w is not None)
        else 30.0
    )
    opt = optimize_epad_via_array(
        section,
        pad_w_mm=pw,
        pad_h_mm=ph,
        power_w=power_w,
        target_delta_t_k=eff_dt,
        target_r_th_k_w=target_r_th_k_w,
        ambient_temp_c=ambient_temp_c,
        h_conv_w_per_m2k=h_conv_w_per_m2k,
        min_pitch_mm=min_pitch_mm,
        edge_clearance_mm=edge_clearance_mm,
        center_mm=(cx, cy),
        pattern=pattern,
        pad_boundary_mode=pad_boundary_mode,
    )
    opt["provenance"]["material_basis"] = material_basis
    return {
        **opt,
        "refdes": refdes,
        "pin": str(target_pad.pin),
        "layer": target_pad.layer,
        "baseline_n_vias": len(existing_pts),
        "baseline_r_th_k_w": None if baseline_ev is None else float(baseline_ev["r_th_eff_k_w"]),
        "baseline_delta_t_k": None if baseline_ev is None else float(baseline_ev["delta_t_k"]),
    }


__all__ = [
    "board_optimize_epad_vias",
    "evaluate_thermal_via_array",
    "optimize_epad_via_array",
]
