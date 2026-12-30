"""Anisotropic PCB thermal stackup homogenization with 2D Hashin-Shtrikman bounds.

Computes exact stackup effective in-plane conductivity (k_xy), through-plane conductivity
(k_z) with cylindrical-shell PTH via-array enhancement, volumetric heat capacity
(rho*cp), thermal diffusivities, and per-layer 2D Hashin-Shtrikman conductivity bounds
for partial-copper layers.

Also provides ``board_homogenize_thermal_stackup(board, ...)`` to extract per-layer
non-overlapping copper area fractions (via ``shapely.ops.unary_union``) and PTH via counts
directly from a ``BoardGeometry`` ROI.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import shapely
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from eprjphys.solvers.multiphysics_core import (
    FR4_K_XY,
    FR4_K_Z,
    FR4_RHO_CP,
    PhysicsProvenance,
    copper_thermal_conductivity,
    copper_volumetric_heat_capacity,
    validate_positive_finite,
)

DEFAULT_CU_K_W_MK = float(copper_thermal_conductivity(25.0))
DEFAULT_CU_RHO_CP = float(copper_volumetric_heat_capacity(25.0))


@dataclass(frozen=True, slots=True)
class StackupThermalLayer:
    """One physical PCB stackup layer (copper/dielectric mixture or pure dielectric)."""

    name: str
    thickness_mm: float
    copper_fraction: float = 0.0
    k_cu_w_mk: float = DEFAULT_CU_K_W_MK
    k_diel_xy_w_mk: float = FR4_K_XY
    k_diel_z_w_mk: float = FR4_K_Z
    rho_cp_cu: float = DEFAULT_CU_RHO_CP
    rho_cp_diel: float = FR4_RHO_CP

    def __post_init__(self) -> None:
        validate_positive_finite(self.thickness_mm, f"{self.name}.thickness_mm")
        if not (math.isfinite(self.copper_fraction) and 0.0 <= self.copper_fraction <= 1.0):
            raise ValueError(f"{self.name}.copper_fraction must be in [0, 1]")
        validate_positive_finite(self.k_cu_w_mk, f"{self.name}.k_cu_w_mk")
        validate_positive_finite(self.k_diel_xy_w_mk, f"{self.name}.k_diel_xy_w_mk")
        validate_positive_finite(self.k_diel_z_w_mk, f"{self.name}.k_diel_z_w_mk")
        validate_positive_finite(self.rho_cp_cu, f"{self.name}.rho_cp_cu")
        validate_positive_finite(self.rho_cp_diel, f"{self.name}.rho_cp_diel")


def hashin_shtrikman_2d_bounds(
    alpha: float,
    k_phase1_w_mk: float,
    k_phase2_w_mk: float,
) -> tuple[float, float]:
    """Return exact 2D isotropic Hashin-Shtrikman bounds ``(k_hs_lower, k_hs_upper)``.

    ``alpha`` is the area fraction of phase 2 (e.g. copper). Works symmetrically for any
    positive finite ``k_phase1_w_mk`` and ``k_phase2_w_mk``.
    """
    if not (math.isfinite(alpha) and 0.0 <= alpha <= 1.0):
        raise ValueError("alpha must be finite and in [0, 1]")
    k1 = validate_positive_finite(k_phase1_w_mk, "k_phase1_w_mk")
    k2 = validate_positive_finite(k_phase2_w_mk, "k_phase2_w_mk")
    if alpha == 0.0:
        return (k1, k1)
    if alpha == 1.0:
        return (k2, k2)
    if math.isclose(k1, k2, rel_tol=1e-12, abs_tol=1e-12):
        return (k1, k1)

    if k1 < k2:
        k_lo_p, k_hi_p, f_hi = k1, k2, alpha
    else:
        k_lo_p, k_hi_p, f_hi = k2, k1, 1.0 - alpha
    f_lo = 1.0 - f_hi

    k_hs_lo = k_lo_p + f_hi / (1.0 / (k_hi_p - k_lo_p) + f_lo / (2.0 * k_lo_p))
    k_hs_hi = k_hi_p + f_lo / (1.0 / (k_lo_p - k_hi_p) + f_hi / (2.0 * k_hi_p))
    return (float(k_hs_lo), float(k_hs_hi))


def homogenize_pcb_thermal_stackup(
    layers: Sequence[StackupThermalLayer],
    *,
    via_count: int = 0,
    via_drill_mm: float = 0.30,
    via_plating_mm: float = 0.025,
    roi_area_mm2: float = 100.0,
    k_cu_via_w_mk: float = DEFAULT_CU_K_W_MK,
    extra_via_area_mm2: float | None = None,
    has_assumed_inputs: bool = False,
) -> dict[str, Any]:
    """Compute effective anisotropic thermal properties of a multilayer PCB stackup.

    Args:
        layers: Ordered physical stackup layers.
        via_count: Number of identical PTH vias penetrating the stackup ROI (used when
            ``extra_via_area_mm2`` is ``None``).
        via_drill_mm: Nominal PTH drill diameter (mm).
        via_plating_mm: PTH barrel copper plating thickness (mm).
        roi_area_mm2: ROI footprint area (mm^2) used for via area-fraction enhancement.
        k_cu_via_w_mk: Copper barrel thermal conductivity (W/(m*K)).
        extra_via_area_mm2: Optional exact summed barrel copper cross-section area (mm^2)
            over the ROI (overrides ``via_count``).
        has_assumed_inputs: Marks provenance ``screen_only`` if upstream thicknesses or
            materials used fallback defaults.
    """
    if not layers:
        raise ValueError("layers must be non-empty")
    if via_count < 0:
        raise ValueError("via_count must be >= 0")
    validate_positive_finite(roi_area_mm2, "roi_area_mm2")
    validate_positive_finite(k_cu_via_w_mk, "k_cu_via_w_mk")

    if extra_via_area_mm2 is not None:
        if not (math.isfinite(extra_via_area_mm2) and extra_via_area_mm2 >= 0.0):
            raise ValueError("extra_via_area_mm2 must be finite and >= 0")
        via_cu_area_mm2 = float(extra_via_area_mm2)
    elif via_count > 0:
        d_mm = validate_positive_finite(via_drill_mm, "via_drill_mm")
        p_mm = validate_positive_finite(via_plating_mm, "via_plating_mm")
        if 2.0 * p_mm >= d_mm:
            raise ValueError("2 * via_plating_mm must be smaller than via_drill_mm")
        r_out = 0.5 * d_mm
        r_in = r_out - p_mm
        via_cu_area_mm2 = float(via_count) * math.pi * (r_out * r_out - r_in * r_in)
    else:
        via_cu_area_mm2 = 0.0

    total_h_mm = sum(layer.thickness_mm for layer in layers)
    total_h_m = total_h_mm * 1.0e-3
    k_xy_par_sum = 0.0
    k_xy_hs_lo_sum = 0.0
    k_xy_hs_hi_sum = 0.0
    r_z_series_sum = 0.0
    rho_cp_sum = 0.0
    has_partial_copper = False
    layer_summaries: list[dict[str, Any]] = []

    for layer in layers:
        alpha = float(layer.copper_fraction)
        if 0.0 < alpha < 1.0:
            has_partial_copper = True
        t_mm = float(layer.thickness_mm)
        t_m = t_mm * 1.0e-3

        k_xy_par = alpha * layer.k_cu_w_mk + (1.0 - alpha) * layer.k_diel_xy_w_mk
        k_xy_ser = 1.0 / (alpha / layer.k_cu_w_mk + (1.0 - alpha) / layer.k_diel_xy_w_mk)
        k_hs_lo, k_hs_hi = hashin_shtrikman_2d_bounds(
            alpha, layer.k_diel_xy_w_mk, layer.k_cu_w_mk
        )
        k_z_layer = alpha * layer.k_cu_w_mk + (1.0 - alpha) * layer.k_diel_z_w_mk
        rho_cp_layer = alpha * layer.rho_cp_cu + (1.0 - alpha) * layer.rho_cp_diel

        k_xy_par_sum += t_mm * k_xy_par
        k_xy_hs_lo_sum += t_mm * k_hs_lo
        k_xy_hs_hi_sum += t_mm * k_hs_hi
        r_z_series_sum += t_m / k_z_layer
        rho_cp_sum += t_mm * rho_cp_layer

        layer_summaries.append(
            {
                "name": layer.name,
                "thickness_mm": t_mm,
                "copper_fraction": alpha,
                "k_xy_parallel_w_mk": float(k_xy_par),
                "k_xy_series_w_mk": float(k_xy_ser),
                "k_xy_hs_lower_w_mk": float(k_hs_lo),
                "k_xy_hs_upper_w_mk": float(k_hs_hi),
                "k_z_w_mk": float(k_z_layer),
                "rho_cp_j_m3k": float(rho_cp_layer),
            }
        )

    k_xy_eff = k_xy_par_sum / total_h_mm
    k_xy_hs_lo_eff = k_xy_hs_lo_sum / total_h_mm
    k_xy_hs_hi_eff = k_xy_hs_hi_sum / total_h_mm
    k_z_bare = total_h_m / r_z_series_sum
    via_area_frac = min(via_cu_area_mm2 / float(roi_area_mm2), 1.0)
    k_z_via_boost = via_area_frac * float(k_cu_via_w_mk)
    k_z_eff = k_z_bare + k_z_via_boost
    rho_cp_eff = rho_cp_sum / total_h_mm

    r_z_bare_m2k_w = total_h_m / k_z_bare
    r_z_eff_m2k_w = total_h_m / k_z_eff
    anisotropy_ratio = k_xy_eff / k_z_eff
    diffusivity_xy_m2_s = k_xy_eff / rho_cp_eff
    diffusivity_z_m2_s = k_z_eff / rho_cp_eff

    conf = "screen_only" if has_assumed_inputs else "verified"
    notes = [
        f"total_thickness_mm={total_h_mm:.4g}, n_layers={len(layers)}",
        f"via_area_frac={via_area_frac:.4e}, k_z_via_boost={k_z_via_boost:.4g} W/(m*K)",
    ]
    if has_partial_copper:
        notes.append(
            "Partial copper layers present: k_xy_eff is Voigt upper bound; "
            "use [k_xy_hs_lower_w_mk, k_xy_hs_upper_w_mk] to gauge topology uncertainty"
        )

    provenance = PhysicsProvenance(
        model_basis="analytical",
        governing_equation=(
            "Multilayer_Rule_of_Mixtures_Series_Parallel_with_2D_Hashin_Shtrikman_Bounds"
        ),
        material_basis="user_override" if not has_assumed_inputs else "assumed_fr4_cu",
        validity_bounds=tuple(notes),
        failure_conditions=(
            "Disconnected copper islands deviate sharply from Voigt parallel k_xy bound",
            "Blind/buried vias spanning only a subset of layers require sub-stack decomposition",
        ),
        confidence_level=conf,
    ).to_dict()

    return {
        "model_basis": "analytical",
        "confidence_level": conf,
        "total_thickness_mm": float(total_h_mm),
        "roi_area_mm2": float(roi_area_mm2),
        "k_xy_eff_w_mk": float(k_xy_eff),
        "k_xy_hs_lower_w_mk": float(k_xy_hs_lo_eff),
        "k_xy_hs_upper_w_mk": float(k_xy_hs_hi_eff),
        "k_z_bare_w_mk": float(k_z_bare),
        "k_z_via_boost_w_mk": float(k_z_via_boost),
        "k_z_eff_w_mk": float(k_z_eff),
        "r_z_bare_m2k_w": float(r_z_bare_m2k_w),
        "r_z_eff_m2k_w": float(r_z_eff_m2k_w),
        "rho_cp_eff_j_m3k": float(rho_cp_eff),
        "anisotropy_ratio": float(anisotropy_ratio),
        "diffusivity_xy_m2_s": float(diffusivity_xy_m2_s),
        "diffusivity_z_m2_s": float(diffusivity_z_m2_s),
        "via_count": int(via_count),
        "via_cu_area_mm2": float(via_cu_area_mm2),
        "via_area_fraction": float(via_area_frac),
        "has_partial_copper": bool(has_partial_copper),
        "layers": layer_summaries,
        "provenance": provenance,
    }


def _polygon_from_copper_poly(cp: Any) -> shapely.geometry.base.BaseGeometry | None:
    ext = getattr(cp, "exterior_mm", None)
    if not ext or len(ext) < 3:
        return None
    holes = [h for h in getattr(cp, "holes_mm", ()) if len(h) >= 3]
    poly = Polygon(ext, holes)
    if not poly.is_valid:
        poly = poly.buffer(0)
    return poly if (not poly.is_empty and poly.area > 0.0) else None


def board_homogenize_thermal_stackup(
    board: Any,
    *,
    roi_bounds_mm: tuple[float, float, float, float] | None = None,
    k_cu_w_mk: float = DEFAULT_CU_K_W_MK,
    k_diel_xy_w_mk: float = FR4_K_XY,
    k_diel_z_w_mk: float = FR4_K_Z,
) -> dict[str, Any]:
    """Extract per-layer copper fractions & PTH vias from ``BoardGeometry`` and homogenize."""
    if roi_bounds_mm is None:
        if board.outline is not None and len(board.outline.exterior_mm) >= 3:
            roi_poly = Polygon(board.outline.exterior_mm, list(board.outline.cutouts_mm))
            if not roi_poly.is_valid:
                roi_poly = roi_poly.buffer(0)
        else:
            xs = [p.x_mm for p in board.pads]
            ys = [p.y_mm for p in board.pads]
            if not xs or not ys:
                raise ValueError("Board has neither outline nor pads to infer ROI bounds")
            roi_poly = shapely.box(min(xs) - 1.0, min(ys) - 1.0, max(xs) + 1.0, max(ys) + 1.0)
    else:
        x0, y0, x1, y1 = roi_bounds_mm
        if not (x1 > x0 and y1 > y0):
            raise ValueError("roi_bounds_mm must satisfy x1 > x0 and y1 > y0")
        roi_poly = shapely.box(float(x0), float(y0), float(x1), float(y1))

    roi_area_mm2 = float(roi_poly.area)
    if roi_area_mm2 <= 0.0:
        raise ValueError("ROI area must be positive")

    ordered = board.ordered_stackup()
    has_assumed = False
    if not ordered:
        has_assumed = True
        cu_names = sorted({t.layer for t in board.traces} | {p.layer for p in board.pads})
        if not cu_names:
            cu_names = ["TopLayer", "BottomLayer"]
        stack_layers = []
        for idx, name in enumerate(cu_names):
            stack_layers.append((name, "copper", 0.035, k_diel_xy_w_mk, k_diel_z_w_mk))
            if idx < len(cu_names) - 1:
                d_t = 1.50 / max(1, len(cu_names) - 1)
                stack_layers.append(
                    (f"Diel_{idx + 1}", "dielectric", d_t, k_diel_xy_w_mk, k_diel_z_w_mk)
                )
    else:
        stack_layers = []
        for st in ordered:
            t_mm = float(st.thickness_m) * 1.0e3
            if t_mm <= 0.0:
                has_assumed = True
                t_mm = 0.035 if st.kind == "copper" else 0.5
            kxy = float(st.thermal_k_xy_w_per_mk or k_diel_xy_w_mk)
            kz = float(st.thermal_k_z_w_per_mk or k_diel_z_w_mk)
            if st.assumed:
                has_assumed = True
            stack_layers.append((st.name, st.kind, t_mm, kxy, kz))

    # Gather clipped copper geometries per layer name.
    layer_geoms: dict[str, list[shapely.geometry.base.BaseGeometry]] = {}
    for cp in board.polygons:
        g = _polygon_from_copper_poly(cp)
        if g is not None:
            hit = g.intersection(roi_poly)
            if not hit.is_empty and hit.area > 0.0:
                layer_geoms.setdefault(cp.layer, []).append(hit)

    for tr in board.traces:
        if tr.width_mm <= 0.0:
            continue
        seg = LineString([tr.start_mm, tr.end_mm]).buffer(0.5 * float(tr.width_mm), cap_style=1)
        hit = seg.intersection(roi_poly)
        if not hit.is_empty and hit.area > 0.0:
            layer_geoms.setdefault(tr.layer, []).append(hit)

    for pad in board.pads:
        if pad.is_placeholder or pad.is_footprint_via:
            continue
        if pad.copper_polygons:
            for cp in pad.copper_polygons:
                g = _polygon_from_copper_poly(cp)
                if g is not None:
                    hit = g.intersection(roi_poly)
                    if not hit.is_empty and hit.area > 0.0:
                        layer_geoms.setdefault(cp.layer or pad.layer, []).append(hit)
        elif pad.width_mm > 0.0 and pad.height_mm > 0.0:
            hw, hh = 0.5 * float(pad.width_mm), 0.5 * float(pad.height_mm)
            box = shapely.box(pad.x_mm - hw, pad.y_mm - hh, pad.x_mm + hw, pad.y_mm + hh)
            hit = box.intersection(roi_poly)
            if not hit.is_empty and hit.area > 0.0:
                layer_geoms.setdefault(pad.layer, []).append(hit)

    # Build StackupThermalLayer list.
    thermal_layers: list[StackupThermalLayer] = []
    for name, kind, t_mm, kxy, kz in stack_layers:
        if kind == "copper":
            geoms = layer_geoms.get(name, [])
            if geoms:
                cov = min(1.0, max(0.0, float(unary_union(geoms).area) / roi_area_mm2))
            else:
                cov = 0.0
            thermal_layers.append(
                StackupThermalLayer(
                    name=name,
                    thickness_mm=t_mm,
                    copper_fraction=cov,
                    k_cu_w_mk=k_cu_w_mk,
                    k_diel_xy_w_mk=k_diel_xy_w_mk,
                    k_diel_z_w_mk=k_diel_z_w_mk,
                )
            )
        else:
            thermal_layers.append(
                StackupThermalLayer(
                    name=name,
                    thickness_mm=t_mm,
                    copper_fraction=0.0,
                    k_cu_w_mk=k_cu_w_mk,
                    k_diel_xy_w_mk=kxy,
                    k_diel_z_w_mk=kz,
                )
            )

    # Count PTH vias inside ROI and sum exact barrel cross-section areas.
    via_count = 0
    via_area_mm2 = 0.0
    for via in board.vias:
        if roi_poly.covers(Point(float(via.x_mm), float(via.y_mm))) and via.drill_mm > 0.0:
            r_out = 0.5 * float(via.drill_mm)
            p_mm = max(0.0, float(via.plating_m) * 1.0e3)
            r_in = max(0.0, r_out - p_mm)
            via_area_mm2 += math.pi * (r_out * r_out - r_in * r_in)
            via_count += 1

    res = homogenize_pcb_thermal_stackup(
        thermal_layers,
        via_count=via_count,
        roi_area_mm2=roi_area_mm2,
        k_cu_via_w_mk=k_cu_w_mk,
        extra_via_area_mm2=via_area_mm2,
        has_assumed_inputs=has_assumed,
    )
    res["board_name"] = str(getattr(board, "name", ""))
    return res


__all__ = [
    "StackupThermalLayer",
    "board_homogenize_thermal_stackup",
    "hashin_shtrikman_2d_bounds",
    "homogenize_pcb_thermal_stackup",
]
