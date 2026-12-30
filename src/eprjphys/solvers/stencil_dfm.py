"""IPC-7525 SMT stencil aperture ratios and QFN EPAD window-pane designer.

Evaluates exact rectangular, rounded-rectangular, and circular aperture area/aspect
ratios against IPC-7525 release thresholds, designs QFN/DFN exposed-pad window-pane
grids to control solder voiding and floating, and audits real SMD ``board.pads``
including explicit ``paste_mask_expansion_mm`` values.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, Literal

from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite

ApertureShape = Literal["rect", "rounded_rect", "circle"]


def evaluate_stencil_aperture(
    width_mm: float,
    height_mm: float,
    stencil_thickness_mm: float,
    *,
    shape: ApertureShape = "rect",
    corner_radius_mm: float = 0.0,
    ar_min: float = 0.66,
    asp_min: float = 1.50,
) -> dict[str, Any]:
    """Compute exact IPC-7525 stencil aperture Area Ratio (AR) and Aspect Ratio (ASP)."""
    w = validate_positive_finite(width_mm, "width_mm")
    h = validate_positive_finite(height_mm, "height_mm")
    t = validate_positive_finite(stencil_thickness_mm, "stencil_thickness_mm")
    ar_lim = validate_positive_finite(ar_min, "ar_min")
    asp_lim = validate_positive_finite(asp_min, "asp_min")

    if shape == "circle":
        d = min(w, h)
        area = (math.pi / 4.0) * d * d
        perimeter = math.pi * d
        area_ratio = d / (4.0 * t)
        aspect_ratio = d / t
    elif shape in ("rect", "rounded_rect"):
        r = 0.0 if shape == "rect" else float(corner_radius_mm)
        if not math.isfinite(r) or r < 0.0 or r > 0.5 * min(w, h) + 1.0e-12:
            raise ValueError("corner_radius_mm must be in [0, min(width_mm, height_mm) / 2]")
        r = min(r, 0.5 * min(w, h))
        area = w * h - (4.0 - math.pi) * (r * r)
        perimeter = 2.0 * (w + h) - (8.0 - 2.0 * math.pi) * r
        area_ratio = area / (perimeter * t)
        aspect_ratio = min(w, h) / t
    else:
        raise ValueError(f"Unsupported aperture shape: {shape!r}")

    ar_ok = area_ratio >= ar_lim - 1.0e-12
    asp_ok = aspect_ratio >= asp_lim - 1.0e-12
    return {
        "shape": shape,
        "width_mm": w,
        "height_mm": h,
        "stencil_thickness_mm": t,
        "corner_radius_mm": float(corner_radius_mm if shape == "rounded_rect" else 0.0),
        "area_mm2": float(area),
        "perimeter_mm": float(perimeter),
        "wall_area_mm2": float(perimeter * t),
        "area_ratio": float(area_ratio),
        "aspect_ratio": float(aspect_ratio),
        "ar_min": ar_lim,
        "asp_min": asp_lim,
        "ar_passed": bool(ar_ok),
        "asp_passed": bool(asp_ok),
        "passed": bool(ar_ok and asp_ok),
    }


def design_epad_window_pane(
    pad_width_mm: float,
    pad_height_mm: float,
    *,
    stencil_thickness_mm: float = 0.12,
    target_coverage_pct: float = 65.0,
    coverage_band_pct: tuple[float, float] = (50.0, 80.0),
    min_web_mm: float = 0.30,
    edge_inset_mm: float = 0.10,
    ar_min: float = 0.66,
    asp_min: float = 1.50,
    max_grid: int = 6,
) -> dict[str, Any]:
    """Design a stencil window-pane grid for a QFN/DFN exposed thermal pad."""
    pw = validate_positive_finite(pad_width_mm, "pad_width_mm")
    ph = validate_positive_finite(pad_height_mm, "pad_height_mm")
    t = validate_positive_finite(stencil_thickness_mm, "stencil_thickness_mm")
    web = validate_positive_finite(min_web_mm, "min_web_mm")
    inset = float(edge_inset_mm)
    if not (math.isfinite(inset) and inset >= 0.0):
        raise ValueError("edge_inset_mm must be finite and >= 0")
    lo_cov, hi_cov = float(coverage_band_pct[0]), float(coverage_band_pct[1])
    if not (0.0 < lo_cov < hi_cov <= 100.0):
        raise ValueError("coverage_band_pct must satisfy 0 < low < high <= 100")

    pad_area = pw * ph
    usable_w = pw - 2.0 * inset
    usable_h = ph - 2.0 * inset
    if usable_w <= 0.0 or usable_h <= 0.0:
        raise ValueError("Pad dimensions are too small for edge_inset_mm")

    # Target open fraction scaled uniformly into candidate grid apertures.
    target_frac = max(0.05, min(0.95, float(target_coverage_pct) / 100.0))
    candidates: list[dict[str, Any]] = []
    for nx in range(1, max(1, int(max_grid)) + 1):
        for ny in range(1, max(1, int(max_grid)) + 1):
            max_open_w = usable_w - (nx - 1) * web
            max_open_h = usable_h - (ny - 1) * web
            if max_open_w <= 0.0 or max_open_h <= 0.0:
                continue
            max_pane_w = max_open_w / nx
            max_pane_h = max_open_h / ny
            max_cov = (nx * ny * max_pane_w * max_pane_h) / pad_area
            if max_cov < target_frac:
                pane_w, pane_h = max_pane_w, max_pane_h
            else:
                scale = math.sqrt(target_frac / max_cov)
                pane_w = max_pane_w * scale
                pane_h = max_pane_h * scale
            if pane_w <= 0.05 or pane_h <= 0.05:
                continue
            cov_pct = (nx * ny * pane_w * pane_h) / pad_area * 100.0
            web_x = (usable_w - nx * pane_w) / (nx - 1) if nx > 1 else 0.0
            web_y = (usable_h - ny * pane_h) / (ny - 1) if ny > 1 else 0.0
            ap = evaluate_stencil_aperture(
                pane_w, pane_h, t, shape="rect", ar_min=ar_min, asp_min=asp_min
            )
            in_band = lo_cov <= cov_pct <= hi_cov
            # Reject single-pane for large EPAD (>= 2 mm) in preference scoring.
            is_split = (nx * ny) > 1 or min(pw, ph) < 2.0
            score = (
                (0 if (ap["passed"] and in_band and is_split) else 1),
                (0 if in_band else 1),
                abs(cov_pct - float(target_coverage_pct)),
                abs(nx - ny),
                nx * ny,
            )
            candidates.append(
                {
                    "grid_nx": nx,
                    "grid_ny": ny,
                    "pane_count": nx * ny,
                    "pane_width_mm": float(pane_w),
                    "pane_height_mm": float(pane_h),
                    "web_x_mm": float(web_x),
                    "web_y_mm": float(web_y),
                    "coverage_pct": float(cov_pct),
                    "in_coverage_band": bool(in_band),
                    "area_ratio": ap["area_ratio"],
                    "aspect_ratio": ap["aspect_ratio"],
                    "aperture_passed": ap["passed"],
                    "recommended_ok": bool(ap["passed"] and in_band and is_split),
                    "_score": score,
                }
            )

    if not candidates:
        raise ValueError("No valid EPAD window-pane grid fits within given web/inset constraints")

    candidates.sort(key=lambda c: c["_score"])
    best = {k: v for k, v in candidates[0].items() if k != "_score"}
    nx, ny = best["grid_nx"], best["grid_ny"]
    pw_cell, ph_cell = best["pane_width_mm"], best["pane_height_mm"]
    wx, wy = best["web_x_mm"], best["web_y_mm"]
    pitch_x = pw_cell + wx if nx > 1 else 0.0
    pitch_y = ph_cell + wy if ny > 1 else 0.0
    panes: list[dict[str, float]] = []
    for ix in range(nx):
        for iy in range(ny):
            cx = (ix - 0.5 * (nx - 1)) * pitch_x
            cy = (iy - 0.5 * (ny - 1)) * pitch_y
            panes.append(
                {
                    "ix": float(ix),
                    "iy": float(iy),
                    "cx_mm": float(cx),
                    "cy_mm": float(cy),
                    "width_mm": float(pw_cell),
                    "height_mm": float(ph_cell),
                }
            )
    best["panes_rel_mm"] = panes

    cleaned_candidates = [{k: v for k, v in c.items() if k != "_score"} for c in candidates[:8]]
    return {
        "model_basis": "analytical",
        "confidence_level": "screen_only",
        "pad_width_mm": pw,
        "pad_height_mm": ph,
        "stencil_thickness_mm": t,
        "target_coverage_pct": float(target_coverage_pct),
        "coverage_band_pct": [lo_cov, hi_cov],
        "min_web_mm": web,
        "edge_inset_mm": inset,
        "recommended": best,
        "candidates": cleaned_candidates,
        "provenance": PhysicsProvenance(
            model_basis="analytical",
            governing_equation="IPC_7525_Window_Pane_Coverage_and_Aperture_Area_Ratio",
            material_basis="user_override",
            validity_bounds=(
                f"pad={pw:.3f}x{ph:.3f} mm, t={t:.3f} mm, web>={web:.3f} mm",
                "Target 50-80% paste coverage reduces QFN voiding and package tilt",
            ),
            failure_conditions=(
                "Via-in-pad open vias without plugging/tenting can wick molten solder",
                "Reflow profile and solder paste alloy rheology affect actual void fraction",
            ),
            confidence_level="screen_only",
        ).to_dict(),
    }


def board_stencil_dfm_audit(
    board: Any,
    *,
    stencil_thickness_mm: float = 0.12,
    candidate_thicknesses_mm: Sequence[float] = (0.15, 0.12, 0.10, 0.08),
    ar_min: float = 0.66,
    asp_min: float = 1.50,
    epad_min_dim_mm: float = 2.0,
) -> dict[str, Any]:
    """Audit real SMD ``board.pads`` for IPC-7525 stencil release and EPAD window-paning."""
    t_nom = validate_positive_finite(stencil_thickness_mm, "stencil_thickness_mm")
    smd_pads: list[dict[str, Any]] = []
    epad_recommendations: list[dict[str, Any]] = []
    assumed_paste_count = 0

    for pad in getattr(board, "pads", ()) or ():
        if getattr(pad, "is_placeholder", False) or getattr(pad, "is_footprint_via", False):
            continue
        if float(getattr(pad, "drill_mm", 0.0) or 0.0) > 0.0:
            continue
        w_raw = float(getattr(pad, "width_mm", 0.0) or 0.0)
        h_raw = float(getattr(pad, "height_mm", 0.0) or 0.0)
        if w_raw <= 0.0 or h_raw <= 0.0:
            continue
        exp = getattr(pad, "paste_mask_expansion_mm", None)
        if exp is None:
            exp_mm = 0.0
            assumed_paste_count += 1
        else:
            exp_mm = float(exp)
        aw = w_raw + 2.0 * exp_mm
        ah = h_raw + 2.0 * exp_mm
        if aw <= 0.0 or ah <= 0.0:
            continue
        ap = evaluate_stencil_aperture(aw, ah, t_nom, shape="rect", ar_min=ar_min, asp_min=asp_min)
        entry = {
            "refdes": str(getattr(pad, "refdes", "")),
            "pin": str(getattr(pad, "pin", "")),
            "net": str(getattr(pad, "net", "")),
            "layer": str(getattr(pad, "layer", "")),
            "pad_width_mm": w_raw,
            "pad_height_mm": h_raw,
            "paste_mask_expansion_mm": exp_mm,
            "paste_expansion_assumed": exp is None,
            "aperture_width_mm": aw,
            "aperture_height_mm": ah,
            "area_ratio": ap["area_ratio"],
            "aspect_ratio": ap["aspect_ratio"],
            "ar_passed": ap["ar_passed"],
            "asp_passed": ap["asp_passed"],
            "passed": ap["passed"],
        }
        smd_pads.append(entry)

        if min(w_raw, h_raw) >= float(epad_min_dim_mm):
            try:
                wp = design_epad_window_pane(
                    w_raw, h_raw, stencil_thickness_mm=t_nom, ar_min=ar_min, asp_min=asp_min
                )
                epad_recommendations.append(
                    {
                        "refdes": entry["refdes"],
                        "pin": entry["pin"],
                        "net": entry["net"],
                        "pad_width_mm": w_raw,
                        "pad_height_mm": h_raw,
                        "recommended_grid": (
                            f"{wp['recommended']['grid_nx']}x{wp['recommended']['grid_ny']}"
                        ),
                        "coverage_pct": wp["recommended"]["coverage_pct"],
                        "pane_width_mm": wp["recommended"]["pane_width_mm"],
                        "pane_height_mm": wp["recommended"]["pane_height_mm"],
                    }
                )
            except ValueError:
                pass

    failing = [p for p in smd_pads if not p["passed"]]
    failing.sort(key=lambda p: (p["area_ratio"], p["aspect_ratio"]))

    # Sweep standard foil thicknesses (thickest first) for step-stencil recommendation.
    thickness_sweep: list[dict[str, Any]] = []
    rec_thickness: float | None = None
    sorted_t = sorted(
        {validate_positive_finite(float(x), "thickness") for x in candidate_thicknesses_mm},
        reverse=True,
    )
    best_pass_rate = -1.0
    for tc in sorted_t:
        pass_cnt = 0
        for p in smd_pads:
            r = evaluate_stencil_aperture(
                p["aperture_width_mm"],
                p["aperture_height_mm"],
                tc,
                shape="rect",
                ar_min=ar_min,
                asp_min=asp_min,
            )
            if r["passed"]:
                pass_cnt += 1
        rate = (pass_cnt / len(smd_pads) * 100.0) if smd_pads else 100.0
        thickness_sweep.append(
            {
                "stencil_thickness_mm": tc,
                "pass_count": pass_cnt,
                "fail_count": len(smd_pads) - pass_cnt,
                "pass_rate_pct": rate,
            }
        )
        if rec_thickness is None and rate >= 100.0:
            rec_thickness = tc
        if rate > best_pass_rate:
            best_pass_rate = rate
    if rec_thickness is None and thickness_sweep:
        # Pick thickest thickness achieving the best observed pass rate.
        for row in thickness_sweep:
            if abs(row["pass_rate_pct"] - best_pass_rate) < 1.0e-9:
                rec_thickness = row["stencil_thickness_mm"]
                break

    return {
        "board_name": str(getattr(board, "name", "")),
        "model_basis": "analytical",
        "confidence_level": "screen_only",
        "stencil_thickness_mm": t_nom,
        "recommended_stencil_thickness_mm": rec_thickness,
        "smd_pad_count": len(smd_pads),
        "pass_count": len(smd_pads) - len(failing),
        "fail_count": len(failing),
        "assumed_paste_expansion_count": assumed_paste_count,
        "passed": len(failing) == 0,
        "thickness_sweep": thickness_sweep,
        "failing_pads": failing[:50],
        "epad_recommendations": epad_recommendations[:30],
        "provenance": PhysicsProvenance(
            model_basis="analytical",
            governing_equation="IPC_7525_Area_Ratio_and_Aspect_Ratio_Board_SMD_Audit",
            material_basis="user_override" if assumed_paste_count == 0 else "nominal_assumed",
            validity_bounds=(
                f"t={t_nom:.3f} mm, ar_min={ar_min}, asp_min={asp_min}",
                "Geometric screening only; verify wall finish, solder powder type, and reflow",
            ),
            failure_conditions=(
                "Missing paste_mask_expansion_mm defaults to 0.0 mm (1:1 with copper pad)",
                "Custom polygon/rounded-corner stencil shapes approximated as bounding rect",
            ),
            confidence_level="screen_only",
        ).to_dict(),
    }


__all__ = [
    "board_stencil_dfm_audit",
    "design_epad_window_pane",
    "evaluate_stencil_aperture",
]
