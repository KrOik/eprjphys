"""Pad contact typing, contact-region overlap calculation, surface device specs, and rail-foil coupling."""

from __future__ import annotations

import copy
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from functools import wraps
from typing import Any, Literal

import numpy as np
import shapely
from shapely.geometry import Point, Polygon
from shapely.geometry.base import BaseGeometry

from eprjphys.core.ir import Pad
from eprjphys.core.ota_registry import get_ota_domain
from eprjphys.solvers.mesh_geometry import (
    extract_polygonal,
    is_multilayer_pad,
    polygon_cell_areas,
    terminal_to_mask,
    to_polygon_geom,
)
from eprjphys.solvers.thermal_specs import PadContactGroups

_polygon_cell_areas = polygon_cell_areas

@dataclass(frozen=True, slots=True)
class _SurfaceDeviceSpec:
    """Internal precomputed surface heat source metadata for DeviceThermalResult."""

    refdes: str
    layer: str
    layer_idx: int
    power_w: float
    theta_ja_c_per_w: float | None
    tj_max_c: float | None
    cell_ids: np.ndarray
    contact_nodes: np.ndarray
    cell_weights: np.ndarray


_EPAD_PIN_NAMES: frozenset[str] = frozenset({"EP", "EPAD", "TAB", "PAD", "THERMAL", "GND_PAD", "0"})


def _effective_epad_pin_names() -> frozenset[str]:
    extra = get_ota_domain("thermal_packages").get("epad_pin_names")
    return _EPAD_PIN_NAMES | frozenset(extra) if extra else _EPAD_PIN_NAMES


def _contact_pads(pads: Sequence[Pad], layer: str, layers: Sequence[str]) -> list[Pad]:
    """Select copper on the mounting face, including through-hole lands."""
    indices = {name: i for i, name in enumerate(layers)}
    outer = layer in (layers[0], layers[-1])
    selected = []
    for pad in pads:
        if not pad.is_conductive:
            continue
        if pad.layer != layer and not (outer and is_multilayer_pad(pad, indices)):
            continue
        if pad.copper_polygons:
            # Plated pads may have different copper outlines on each face.
            face = tuple(
                cp for cp in pad.copper_polygons if cp.layer == layer or cp.layer not in indices
            )
            if not face:
                continue
            if len(face) != len(pad.copper_polygons):
                pad = replace(pad, copper_polygons=face)
        selected.append(pad)
    return selected


_MECHANICAL_PIN_RE = re.compile(
    r"^(?:MH\d*|MOUNT\d*|SHIELD\d*|SHELL\d*|CASE\d*|PEG\d*|NPTH\d*|FIX\d*|M\d+)$",
    re.I,
)


def _is_mechanical_only_pad(pad: Any) -> bool:
    """Return True if a pad is a non-conductive / NPTH / mechanical mounting pin."""
    if not getattr(pad, "is_conductive", True) or getattr(pad, "is_placeholder", False):
        return True
    pin_str = str(getattr(pad, "pin", "") or "").strip()
    net_str = str(getattr(pad, "net", "") or "").strip()
    return bool(pin_str and _MECHANICAL_PIN_RE.match(pin_str) and not net_str)


def _pad_land_polygon(pad: Pad) -> BaseGeometry | None:
    """Return 2D polygonal copper land for a single pad with drill holes subtracted."""
    if pad.copper_polygons:
        land = shapely.union_all([to_polygon_geom(cp) for cp in pad.copper_polygons])
    else:
        land = to_polygon_geom((pad.x_mm, pad.y_mm, pad.width_mm, pad.height_mm))
    if len(pad.drill_outline_mm) >= 3:
        land = land.difference(extract_polygonal(Polygon(pad.drill_outline_mm)))
    elif pad.drill_mm > 0:
        land = land.difference(to_polygon_geom((pad.x_mm, pad.y_mm, pad.drill_mm / 2)))
    return land if land.area > 0.0 else None


def _pad_contact_wkb_hex(pads: Sequence[Pad], epad: Pad | None) -> str | None:
    """Preserve all physical solder contacts (EPAD/Tab + peripheral leads), excluding mechanical-only pads.

    Preserves disconnected lands and cutouts, counting overlapping copper only once.
    When an EPAD/Tab is present, peripheral electrical solder pads are retained rather than
    discarded so heat conduction through both the EPAD/Tab and electrical leads is represented.
    """
    selected: list[Pad] = [p for p in pads if not _is_mechanical_only_pad(p)]
    if epad is not None and epad not in selected and not _is_mechanical_only_pad(epad):
        selected.append(epad)
    if not selected and epad is not None:
        selected = [epad]
    lands = []
    for pad in selected:
        land = _pad_land_polygon(pad)
        if land is not None:
            lands.append(land)
    return shapely.union_all(lands).wkb_hex if lands else None


_BGA_HINT_RE = re.compile(r"(?:BGA|WLCSP|CSP|FBGA|LFBGA|TFBGA|PBGA|VFBGA|UFBGA)", re.I)


def _is_bga_pad_array(
    pads: Sequence[Pad],
    *,
    footprint: str = "",
    package_family: str | None = None,
) -> bool:
    """Detect whether a mounting-face pad array represents a BGA/CSP ball grid."""
    if len(pads) < 4:
        return False
    hint = f"{footprint or ''} {package_family or ''}"
    if _BGA_HINT_RE.search(hint):
        return True
    if len(pads) < 9:
        return False
    # Geometric heuristic: >= 3 distinct X and >= 3 distinct Y grid lines with interior balls.
    xs = np.array([float(p.x_mm) for p in pads], dtype=np.float64)
    ys = np.array([float(p.y_mm) for p in pads], dtype=np.float64)
    span_x = float(xs.max() - xs.min())
    span_y = float(ys.max() - ys.min())
    if span_x <= 0.0 or span_y <= 0.0:
        return False
    tol = max(0.05, 0.04 * min(span_x, span_y))
    ux = np.unique(np.round(xs / tol))
    uy = np.unique(np.round(ys / tol))
    if len(ux) < 3 or len(uy) < 3:
        return False
    # Check that pads are roughly square/circular (aspect ratio <= 1.6) and interior pads exist.
    aspects = [
        max(float(p.width_mm), float(p.height_mm)) / max(min(float(p.width_mm), float(p.height_mm)), 1e-6)
        for p in pads
        if float(p.width_mm) > 0.0 and float(p.height_mm) > 0.0
    ]
    if not aspects or float(np.median(aspects)) > 1.6:
        return False
    xmin, xmax = float(xs.min()), float(xs.max())
    ymin, ymax = float(ys.min()), float(ys.max())
    interior = np.sum(
        (xs > xmin + 0.15 * span_x)
        & (xs < xmax - 0.15 * span_x)
        & (ys > ymin + 0.15 * span_y)
        & (ys < ymax - 0.15 * span_y)
    )
    return int(interior) >= 1


def extract_typed_pad_contacts(
    pads: Sequence[Pad],
    epad: Pad | None,
    *,
    footprint: str = "",
    package_family: str | None = None,
    die_shadow_ratio: float = 0.5,
) -> PadContactGroups:
    """Split mounting-face pads into typed contact groups for EPAD, peripheral leads, and BGA balls."""
    electrical: list[Pad] = [p for p in pads if not _is_mechanical_only_pad(p)]
    if epad is not None and epad not in electrical and not _is_mechanical_only_pad(epad):
        electrical.append(epad)
    if not electrical:
        return PadContactGroups(package_kind="generic")

    if epad is None and _is_bga_pad_array(
        electrical, footprint=footprint, package_family=package_family
    ):
        xs = np.array([float(p.x_mm) for p in electrical], dtype=np.float64)
        ys = np.array([float(p.y_mm) for p in electrical], dtype=np.float64)
        cx = 0.5 * (float(xs.min()) + float(xs.max()))
        cy = 0.5 * (float(ys.min()) + float(ys.max()))
        hx = max(0.5 * (float(xs.max()) - float(xs.min())), 1.0e-6)
        hy = max(0.5 * (float(ys.max()) - float(ys.min())), 1.0e-6)
        ratio = min(max(float(die_shadow_ratio), 0.15), 0.85)
        inner_lands: list[BaseGeometry] = []
        outer_lands: list[BaseGeometry] = []
        radii: list[float] = []
        scored: list[tuple[float, BaseGeometry]] = []
        for p in electrical:
            land = _pad_land_polygon(p)
            if land is None:
                continue
            radii.append(math.sqrt(land.area / math.pi))
            nx_d = abs(float(p.x_mm) - cx) / hx
            ny_d = abs(float(p.y_mm) - cy) / hy
            d_inf = max(nx_d, ny_d)
            scored.append((d_inf, land))
            if d_inf <= ratio + 1.0e-9:
                inner_lands.append(land)
            else:
                outer_lands.append(land)
        # Ensure both die-shadow and perimeter zones are populated when >= 4 balls exist.
        if (not inner_lands or not outer_lands) and len(scored) >= 4:
            scored.sort(key=lambda item: item[0])
            split = max(1, min(len(scored) - 1, int(round(len(scored) * ratio * ratio))))
            inner_lands = [item[1] for item in scored[:split]]
            outer_lands = [item[1] for item in scored[split:]]
        inner_u = shapely.union_all(inner_lands) if inner_lands else None
        outer_u = shapely.union_all(outer_lands) if outer_lands else None
        return PadContactGroups(
            package_kind="bga",
            bga_inner_wkb_hex=inner_u.wkb_hex if inner_u is not None and inner_u.area > 0 else None,
            bga_outer_wkb_hex=outer_u.wkb_hex if outer_u is not None and outer_u.area > 0 else None,
            bga_inner_count=len(inner_lands),
            bga_outer_count=len(outer_lands),
            bga_mean_pad_radius_mm=float(np.mean(radii)) if radii else 0.15,
        )

    if epad is not None:
        epad_land = _pad_land_polygon(epad)
        lead_lands: list[BaseGeometry] = []
        lead_wkbs: list[str] = []
        for p in electrical:
            if p is epad:
                continue
            land = _pad_land_polygon(p)
            if land is not None:
                lead_lands.append(land)
                lead_wkbs.append(land.wkb_hex)
        lead_u = shapely.union_all(lead_lands) if lead_lands else None
        return PadContactGroups(
            package_kind="epad_leads",
            epad_wkb_hex=epad_land.wkb_hex if epad_land is not None else None,
            epad_area_mm2=float(epad_land.area) if epad_land is not None else 0.0,
            lead_wkb_hex=lead_u.wkb_hex if lead_u is not None and lead_u.area > 0 else None,
            lead_count=len(lead_lands),
            lead_area_mm2=float(lead_u.area) if lead_u is not None else 0.0,
            lead_pad_wkbs=tuple(lead_wkbs),
        )

    lead_lands = []
    lead_wkbs = []
    for p in electrical:
        land = _pad_land_polygon(p)
        if land is not None:
            lead_lands.append(land)
            lead_wkbs.append(land.wkb_hex)
    lead_u = shapely.union_all(lead_lands) if lead_lands else None
    pkg_kind: Literal["leaded", "generic"] = "leaded" if len(lead_lands) >= 2 else "generic"
    return PadContactGroups(
        package_kind=pkg_kind,
        lead_wkb_hex=lead_u.wkb_hex if lead_u is not None and lead_u.area > 0 else None,
        lead_count=len(lead_lands),
        lead_area_mm2=float(lead_u.area) if lead_u is not None else 0.0,
        lead_pad_wkbs=tuple(lead_wkbs),
    )


def detect_epad_pad(ref_pads: Sequence[Any], comp: Any | None = None) -> Any | None:
    """Detect an exposed thermal pad or power tab among a component's pads, if present.

    Supports both >=5-lead EPAD packages (QFN/DFN/eSOP/VQFN) and 3-4-lead power tab
    packages (SOT-89, SOT-223, TO-252/DPAK, TO-263/D2PAK) regardless of pad net
    (GND or non-GND such as VOUT/VIN/Drain/SW). 2-pin packages (e.g. SMA diodes,
    chip resistors) never return an EPAD.
    """
    electrical_pads = [p for p in ref_pads if not _is_mechanical_only_pad(p)]
    if len(electrical_pads) < 3:
        return None
    areas = [max(float(p.width_mm), 0.0) * max(float(p.height_mm), 0.0) for p in electrical_pads]
    max_idx = int(np.argmax(areas))
    a_max = areas[max_idx]
    if a_max <= 0.0:
        return None
    other_areas = [a for i, a in enumerate(areas) if i != max_idx and a > 0.0]
    if not other_areas:
        return None
    a_med = float(np.median(other_areas))
    if a_med <= 0.0 or a_max < 2.5 * a_med:
        return None

    cand = electrical_pads[max_idx]
    pin_str = str(getattr(cand, "pin", "") or "").strip().upper()
    if pin_str in _effective_epad_pin_names():
        return cand

    # 3-4 lead power tab packages (SOT-89, SOT-223, TO-252/DPAK, TO-263):
    # require a physically substantial tab (>= 0.8 mm^2 and >= 2.5x median lead area).
    if len(electrical_pads) < 5:
        if a_max >= 0.8 and a_max >= 2.5 * a_med:
            return cand
        return None

    if pin_str == str(len(electrical_pads)):
        return cand

    # Check if the large pad sits near the component / pad-array centroid (center EPAD).
    xs = [float(p.x_mm) for p in electrical_pads]
    ys = [float(p.y_mm) for p in electrical_pads]
    span_x = max(xs) - min(xs)
    span_y = max(ys) - min(ys)
    cx = float(comp.x_mm) if comp is not None else 0.5 * (min(xs) + max(xs))
    cy = float(comp.y_mm) if comp is not None else 0.5 * (min(ys) + max(ys))
    dx_c = abs(float(cand.x_mm) - cx)
    dy_c = abs(float(cand.y_mm) - cy)
    tol_x = max(0.35 * span_x, 0.5)
    tol_y = max(0.35 * span_y, 0.5)
    if dx_c <= tol_x and dy_c <= tol_y:
        return cand
    # Also accept a prominent tab whose area is >= 4x median lead area.
    if a_max >= 4.0 * a_med and a_max >= 0.5:
        return cand
    return None


def _box_overlap_area_mm2(
    cx_mm: float,
    cy_mm: float,
    w_mm: float,
    h_mm: float,
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
) -> np.ndarray:
    """Exact 2D overlap area (mm^2) of axis-aligned box `(cx, cy, w, h)` with every grid cell."""
    x0 = cx_mm - 0.5 * w_mm
    x1 = cx_mm + 0.5 * w_mm
    y0 = cy_mm - 0.5 * h_mm
    y1 = cy_mm + 0.5 * h_mm
    ox = np.maximum(
        0.0,
        np.minimum(x_coords_mm + 0.5 * dx_mm, x1) - np.maximum(x_coords_mm - 0.5 * dx_mm, x0),
    )
    oy = np.maximum(
        0.0,
        np.minimum(y_coords_mm + 0.5 * dy_mm, y1) - np.maximum(y_coords_mm - 0.5 * dy_mm, y0),
    )
    return oy[:, None] * ox[None, :]


_MIN_POINT_SOURCE_PAD_MM: float = 1.0


def _normalize_overlap_area(
    area: np.ndarray,
    board_area_fraction: np.ndarray | None,
) -> np.ndarray:
    tot = float(area.sum())
    if tot <= 0.0:
        return np.zeros_like(area, dtype=np.float64)
    if board_area_fraction is not None:
        masked = area * board_area_fraction
        m_tot = float(masked.sum())
        if m_tot > 0.0:
            return masked / m_tot
        return np.zeros_like(area, dtype=np.float64)
    return area / tot


def _region_overlap_weights(
    region: Any,
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    board_area_fraction: np.ndarray | None = None,
) -> np.ndarray:
    """Normalized 2D cell-overlap weights (`sum == 1.0`) eliminating `2*dx` cliffs and point singularities."""
    if (
        isinstance(region, tuple)
        and len(region) == 4
        and all(isinstance(v, (int, float)) for v in region)
    ):
        cx, cy, w, h = (float(v) for v in region)
        eff_w = w if w > 0.0 else _MIN_POINT_SOURCE_PAD_MM
        eff_h = h if h > 0.0 else _MIN_POINT_SOURCE_PAD_MM
        area = _box_overlap_area_mm2(cx, cy, eff_w, eff_h, x_coords_mm, y_coords_mm, dx_mm, dy_mm)
        return _normalize_overlap_area(area, board_area_fraction)

    if (
        isinstance(region, tuple)
        and len(region) == 2
        and all(isinstance(v, (int, float)) for v in region)
    ):
        cx, cy = float(region[0]), float(region[1])
        area = _box_overlap_area_mm2(
            cx,
            cy,
            _MIN_POINT_SOURCE_PAD_MM,
            _MIN_POINT_SOURCE_PAD_MM,
            x_coords_mm,
            y_coords_mm,
            dx_mm,
            dy_mm,
        )
        return _normalize_overlap_area(area, board_area_fraction)

    if isinstance(region, BaseGeometry) and not region.is_empty:
        if float(region.area) > 0.0:
            if region.geom_type == "MultiPolygon" and len(region.geoms) >= 16:
                # Reuse the exact polygon integral used for the copper foil.
                # Summing contour segments is linear in the number of pads.
                area = _polygon_cell_areas(region, x_coords_mm, y_coords_mm, dx_mm, dy_mm)
                area[area < 1e-12] = 0.0
                return _normalize_overlap_area(area, board_area_fraction)
            minx, miny, maxx, maxy = (float(v) for v in region.bounds)
            x_lo = x_coords_mm - 0.5 * dx_mm
            x_hi = x_coords_mm + 0.5 * dx_mm
            y_lo = y_coords_mm - 0.5 * dy_mm
            y_hi = y_coords_mm + 0.5 * dy_mm
            cols = np.flatnonzero((x_hi > minx) & (x_lo < maxx))
            rows = np.flatnonzero((y_hi > miny) & (y_lo < maxy))
            area = np.zeros((len(y_coords_mm), len(x_coords_mm)), dtype=np.float64)
            if len(rows) > 0 and len(cols) > 0:
                rr, cc = np.meshgrid(rows, cols, indexing="ij")
                boxes = shapely.box(
                    x_lo[cc].ravel(),
                    y_lo[rr].ravel(),
                    x_hi[cc].ravel(),
                    y_hi[rr].ravel(),
                )
                inter = shapely.area(shapely.intersection(boxes, region))
                area[rr.ravel(), cc.ravel()] = inter
                if float(area.sum()) > 0.0:
                    return _normalize_overlap_area(area, board_area_fraction)
        else:
            c_pt = region.centroid
            area = _box_overlap_area_mm2(
                float(c_pt.x),
                float(c_pt.y),
                _MIN_POINT_SOURCE_PAD_MM,
                _MIN_POINT_SOURCE_PAD_MM,
                x_coords_mm,
                y_coords_mm,
                dx_mm,
                dy_mm,
            )
            return _normalize_overlap_area(area, board_area_fraction)

    mask = terminal_to_mask(region, x_coords_mm, y_coords_mm, dx_mm, dy_mm)
    if not np.any(mask):
        return np.zeros((len(y_coords_mm), len(x_coords_mm)), dtype=np.float64)
    return _normalize_overlap_area(mask.astype(np.float64), board_area_fraction)


def _coerce_contact_region(region: Any) -> Any:
    """Convert circle (cx, cy, r) or polygon point sequence to Shapely geometry when needed."""
    if isinstance(region, BaseGeometry):
        return region
    if (
        isinstance(region, (tuple, list))
        and len(region) == 4
        and all(isinstance(v, (int, float)) for v in region)
    ):
        return tuple(float(v) for v in region)
    if (
        isinstance(region, (tuple, list))
        and len(region) == 3
        and all(isinstance(v, (int, float)) for v in region)
    ):
        cx, cy, r = (float(v) for v in region)
        if not (math.isfinite(cx) and math.isfinite(cy) and math.isfinite(r) and r > 0.0):
            raise ValueError("Circular chassis contact requires finite (cx, cy, r) with r > 0.")
        return Point(cx, cy).buffer(r, quad_segs=32)
    if (
        isinstance(region, (tuple, list))
        and len(region) >= 3
        and all(
            isinstance(pt, (tuple, list))
            and len(pt) == 2
            and isinstance(pt[0], (int, float))
            and isinstance(pt[1], (int, float))
            for pt in region
        )
    ):
        poly = Polygon([(float(pt[0]), float(pt[1])) for pt in region])
        if not poly.is_valid:
            poly = poly.buffer(0.0)
        return poly
    return region


def _contact_region_cache_key(region: Any) -> Any:
    """Return a hashable canonical cache key for a contact region."""
    geom = _coerce_contact_region(region)
    return geom.wkb if isinstance(geom, BaseGeometry) else geom


def _region_overlap_areas_mm2(
    region: Any,
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    board_area_fraction: np.ndarray | None = None,
) -> np.ndarray:
    """Exact 2D cell-overlap areas (mm^2) for area-based Robin contacts (e.g. TIM pads)."""
    geom = _coerce_contact_region(region)
    ny, nx = len(y_coords_mm), len(x_coords_mm)
    area = np.zeros((ny, nx), dtype=np.float64)
    if (
        isinstance(geom, tuple)
        and len(geom) == 4
        and all(isinstance(v, (int, float)) for v in geom)
    ):
        cx, cy, w, h = (float(v) for v in geom)
        if w > 0.0 and h > 0.0:
            area = _box_overlap_area_mm2(cx, cy, w, h, x_coords_mm, y_coords_mm, dx_mm, dy_mm)
    elif isinstance(geom, BaseGeometry) and not geom.is_empty and float(geom.area) > 0.0:
        minx, miny, maxx, maxy = (float(v) for v in geom.bounds)
        x_lo = x_coords_mm - 0.5 * dx_mm
        x_hi = x_coords_mm + 0.5 * dx_mm
        y_lo = y_coords_mm - 0.5 * dy_mm
        y_hi = y_coords_mm + 0.5 * dy_mm
        cols = np.flatnonzero((x_hi > minx) & (x_lo < maxx))
        rows = np.flatnonzero((y_hi > miny) & (y_lo < maxy))
        if len(rows) > 0 and len(cols) > 0:
            rr, cc = np.meshgrid(rows, cols, indexing="ij")
            boxes = shapely.box(
                x_lo[cc].ravel(),
                y_lo[rr].ravel(),
                x_hi[cc].ravel(),
                y_hi[rr].ravel(),
            )
            area[rr.ravel(), cc.ravel()] = shapely.area(shapely.intersection(boxes, geom))
    else:
        mask = terminal_to_mask(geom, x_coords_mm, y_coords_mm, dx_mm, dy_mm)
        area = mask.astype(np.float64) * (dx_mm * dy_mm)

    if board_area_fraction is not None:
        max_cell_mm2 = board_area_fraction * (dx_mm * dy_mm)
        area = np.minimum(area, max_cell_mm2)
    area[area < 1.0e-12] = 0.0
    return area


class _RailFoilCoupling:
    """Gather temperatures and scatter losses using the SAME geometric incidence."""

    def __init__(self, model, rail, src, dst):
        self.model, self.rail, self.src, self.dst = model, rail, src, dst
        self.sec_idx = np.searchsorted(model.sec_all_nodes, dst)

    def at_temperature(self, fragment_c):
        if not len(self.src) or fragment_c is None:
            return self.rail
        rail = copy.copy(self.rail)
        rail.mesh = replace(rail.mesh, piece_temperature_c=(self.src, fragment_c[self.sec_idx]))
        return rail

    def trace_temperature(self, grid_c, fragment_c):
        """Project temperatures for legacy consumers with a single destination per cell."""
        if fragment_c is None or not len(self.src):
            return grid_c
        out = np.array(grid_c, copy=True)
        live = self.rail.active_copper_flags[self.src]
        out[tuple(self.rail.copper_coords[self.src[live]].T)] = fragment_c[self.sec_idx[live]]
        return out

    def losses(self, rail, ir, temperature):
        """Partition the same condensed branch quadratic forms as project_edge_power."""
        if not len(self.src):
            return None
        if ir.node_joule_power_w is not None:
            return np.bincount(
                self.sec_idx, weights=ir.node_joule_power_w[self.src],
                minlength=len(self.model.sec_all_nodes),
            )
        if ir.solver_used.startswith(("trace_", "schur_")):
            # Refined submodels integrate a different physical operator. Their
            # raster is exact for a cell with one active thermal destination.
            # Never manufacture individual branch watts from coarse voltages.
            shape = rail.copper_mask.shape
            all_cells = np.ravel_multi_index(rail.copper_coords.T, shape)
            active = rail.active_copper_flags
            destination = np.full(rail.n_copper, -1)
            destination[self.src] = self.sec_idx
            selected = np.unique(all_cells[self.src[active[self.src]]])
            active_ids = np.flatnonzero(active & np.isin(all_cells, selected))
            keys = np.unique(np.stack((all_cells[active_ids], destination[active_ids]), axis=1), axis=0)
            if np.any(np.diff(keys[:, 0]) == 0):
                raise ValueError("Split-cell refined loss requires fragment-resolved ROI output.")
            return np.bincount(keys[:, 1], weights=ir.joule_power_map_w.ravel()[keys[:, 0]],
                               minlength=len(self.model.sec_all_nodes))
        _, gx, gy, gv, _ = rail.update_sigma(temperature)
        g = np.concatenate((gx, gy, gv))[rail.edge_active]
        voltage = ir.node_voltage_v
        power = g * (voltage[rail.eu] - voltage[rail.ev])**2
        node_w = np.zeros(rail.n_copper)
        shared = rail.owner_in < 0
        n = len(shared)
        planar = power[:n]
        np.add.at(node_w, rail.eu_in[shared], .5*planar[shared])
        np.add.at(node_w, rail.ev_in[shared], .5*planar[shared])
        np.add.at(node_w, rail.owner_in[~shared], planar[~shared])
        if len(rail.u_via):
            barrel = np.zeros(len(rail.u_via))
            barrel[rail.edge_active[rail.n_inplane_edges:]] = power[n:]
            for via in rail.via_meta:
                for seg in via.segments:
                    w = barrel[seg.edge_start:seg.edge_end] * (.5/len(seg.traversed_layers))
                    # Intermediate non-contact dielectric rows retain their projected heat.
                    for nodes in (seg.u_cells, seg.v_cells):
                        for layer in (seg.l_a, seg.l_b):
                            # Both footprints contribute on each contacted end layer.
                            reach = seg.u_cells if layer == seg.l_a else seg.v_cells
                            if np.array_equal(rail.copper_coords[nodes, 1:], rail.copper_coords[reach, 1:]):
                                np.add.at(node_w, reach, w)
                            elif nodes is reach:
                                np.add.at(node_w, nodes, w)
        return np.bincount(self.sec_idx, weights=node_w[self.src],
                           minlength=len(self.model.sec_all_nodes))


def _model_transaction(method):
    """Keep one owner's mutable hierarchy, solutions and transient state together."""
    @wraps(method)
    def locked(self, *args, **kwargs):
        with self._state_lock:
            return method(self, *args, **kwargs)

    return locked


contact_pads = _contact_pads
pad_contact_wkb_hex = _pad_contact_wkb_hex
