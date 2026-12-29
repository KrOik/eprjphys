"""Shared 2D PCB copper geometry and layer-span primitives.

Provides canonical copper layer normalization, pad/via layer-span resolution,
and Shapely polygon builders shared across DFM/padcheck gates, declarative
assertions, return-path/stitch analysis, placement, and patching.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import shapely as shp
from shapely import LineString, Point, Polygon, affinity, box
from shapely.geometry.base import BaseGeometry

from eprjphys.core.ir import BoardGeometry, Pad, TraceSegment, Via

_EPS = 1e-6
_QUAD_SEGS = 12

_TOP_TOKENS = frozenset({"top", "toplayer", "f.cu", "l1", "1"})
_BOTTOM_TOKENS = frozenset({"bottom", "bottomlayer", "b.cu", "l2", "2"})
_MULTI_TOKENS = frozenset({"multi", "multilayer", "all", "12", "through"})


def canonical_layer(name: str) -> str:
    """Normalize common EDA copper layer aliases into canonical layer names."""
    raw = (name or "").strip()
    token = raw.lower().replace(" ", "").replace("_", "").replace("-", "")
    if token in _TOP_TOKENS:
        return "Top Layer"
    if token in _BOTTOM_TOKENS:
        return "Bottom Layer"
    if token in _MULTI_TOKENS:
        return "Multi-Layer"
    return raw


def layer_side(name: str) -> str | None:
    """Return ``'top'``, ``'bottom'``, ``'both'``, or ``None`` for an IR layer name."""
    raw = (name or "").strip().lower()
    canon = canonical_layer(name)
    if canon == "Top Layer" or "top" in raw or raw.startswith("f."):
        return "top"
    if canon == "Bottom Layer" or "bottom" in raw or raw.startswith("b."):
        return "bottom"
    if canon == "Multi-Layer":
        return "both"
    return None


def placement_faces(layer: str) -> str:
    """Use the F/B keys of assembly contours for lands and placement keepouts."""
    canonical = canonical_layer(layer)
    if canonical in ("*.Cu", "F&B.Cu", "Multi-Layer", "*"):
        return "FB"
    return {"Top Layer": "F", "Bottom Layer": "B"}.get(canonical, "")


def ordered_copper_layers(board: BoardGeometry) -> list[str]:
    """Return ordered canonical copper layer names present on the board."""
    copper = [canonical_layer(layer.name) for layer in board.copper_layers()]
    if copper:
        seen: list[str] = []
        for name in copper:
            if name not in seen:
                seen.append(name)
        return seen

    found: set[str] = set()
    for trace in board.traces:
        if trace.layer:
            found.add(canonical_layer(trace.layer))
    for poly in board.polygons:
        if poly.layer:
            found.add(canonical_layer(poly.layer))
    for pad in board.pads:
        if pad.layer:
            c = canonical_layer(pad.layer)
            if c != "Multi-Layer":
                found.add(c)
    for via in board.vias:
        for lname in (via.start_layer, via.end_layer):
            if lname:
                c = canonical_layer(lname)
                if c != "Multi-Layer":
                    found.add(c)
    if not found:
        return ["Top Layer", "Bottom Layer"]

    def _rank(name: str) -> tuple[int, str]:
        if name == "Top Layer":
            return (-1, name)
        if name == "Bottom Layer":
            return (1, name)
        return (0, name)

    return sorted(found, key=_rank)


def pad_layers(
    pad: Pad,
    all_layers: Sequence[str],
    *,
    include_multilayer: bool = False,
) -> frozenset[str]:
    """Return the set of canonical copper layers occupied by ``pad``."""
    full = (
        frozenset(all_layers) | {"Multi-Layer"} if include_multilayer else frozenset(all_layers)
    )
    canon = canonical_layer(pad.layer)
    if pad.drill_mm > 0 or canon == "Multi-Layer":
        return full
    if pad.copper_polygons:
        cp_layers = {canonical_layer(cp.layer) for cp in pad.copper_polygons if cp.layer}
        if "Multi-Layer" in cp_layers:
            return full
        if cp_layers:
            return frozenset(cp_layers)
    return frozenset({canon})


def via_layers(
    via: Via,
    all_layers: Sequence[str],
    *,
    include_multilayer: bool = False,
) -> frozenset[str]:
    """Return the set of canonical copper layers spanned by ``via``."""
    full = (
        frozenset(all_layers) | {"Multi-Layer"} if include_multilayer else frozenset(all_layers)
    )
    start = canonical_layer(via.start_layer)
    end = canonical_layer(via.end_layer)
    if "Multi-Layer" in (start, end):
        return full
    if start in all_layers and end in all_layers:
        i0 = all_layers.index(start)
        i1 = all_layers.index(end)
        lo, hi = (i0, i1) if i0 <= i1 else (i1, i0)
        if (
            include_multilayer
            and lo == 0
            and hi == len(all_layers) - 1
            and via.hole_type == "through"
        ):
            return full
        return frozenset(all_layers[lo : hi + 1])
    return full


def via_layer_range(
    via: Via,
    layer_idx: Mapping[str, int],
) -> tuple[int, int] | None:
    """Return the ordered ``(lo, hi)`` copper-layer index span for ``via``, or ``None``."""
    i0 = layer_idx.get(via.start_layer)
    if i0 is None:
        i0 = layer_idx.get(canonical_layer(via.start_layer))
    i1 = layer_idx.get(via.end_layer)
    if i1 is None:
        i1 = layer_idx.get(canonical_layer(via.end_layer))
    if i0 is None or i1 is None:
        return None
    return (i0, i1) if i0 <= i1 else (i1, i0)


def valid_polygon(
    exterior: Sequence[tuple[float, float]],
    holes: Sequence[Sequence[tuple[float, float]]] = (),
    *,
    min_area: float = 0.0,
) -> BaseGeometry | None:
    """Build a valid non-empty Shapely polygon, optionally filtering tiny areas."""
    if len(exterior) < 3:
        return None
    valid_holes = [h for h in holes if len(h) >= 3]
    try:
        geom = Polygon(exterior, valid_holes)
    except (ValueError, TypeError):
        return None
    if not geom.is_valid:
        geom = geom.buffer(0)
    if geom.is_empty:
        return None
    if min_area > 0.0 and geom.area <= min_area:
        return None
    return geom


def pad_copper_polygon(
    pad: Pad,
    *,
    fallback_angle_deg: float = 0.0,
    allow_placeholder: bool = False,
) -> BaseGeometry | None:
    """Build the true-polygon copper geometry for a pad (or ``None`` for bare NPTH)."""
    if pad.is_placeholder and not allow_placeholder:
        return None
    if pad.copper_polygons:
        parts = [
            g
            for cp in pad.copper_polygons
            if (g := valid_polygon(cp.exterior_mm, cp.holes_mm)) is not None
        ]
        if parts:
            merged = shp.union_all(parts)
            if not merged.is_valid:
                merged = merged.buffer(0)
            return None if merged.is_empty else merged
    if (
        not pad.plated
        and pad.drill_mm > 0
        and max(pad.width_mm, pad.height_mm) <= pad.drill_mm + _EPS
    ):
        return None  # bare NPTH: the "pad" is only the hole, there is no copper land
    if pad.width_mm > 0 and pad.height_mm > 0:
        rect = box(
            pad.x_mm - pad.width_mm / 2.0,
            pad.y_mm - pad.height_mm / 2.0,
            pad.x_mm + pad.width_mm / 2.0,
            pad.y_mm + pad.height_mm / 2.0,
        )
        if abs(fallback_angle_deg) > 1e-9:
            rect = affinity.rotate(rect, fallback_angle_deg, origin=(pad.x_mm, pad.y_mm))
        return rect
    return None


def pad_drill_polygon(pad: Pad) -> BaseGeometry | None:
    """Build the drill hole geometry for a pad, if any."""
    if pad.is_placeholder:
        return None
    if len(pad.drill_outline_mm) >= 3:
        return valid_polygon(pad.drill_outline_mm)
    if pad.drill_mm > 0:
        return Point(pad.x_mm, pad.y_mm).buffer(pad.drill_mm / 2.0, quad_segs=_QUAD_SEGS)
    return None


def via_copper_polygon(via: Via) -> BaseGeometry | None:
    """Build the circular copper pad geometry for a via."""
    if via.pad_mm <= 0:
        return None
    return Point(via.x_mm, via.y_mm).buffer(via.pad_mm / 2.0, quad_segs=_QUAD_SEGS)


def via_drill_polygon(via: Via) -> BaseGeometry | None:
    """Build the circular drill hole geometry for a via."""
    if via.drill_mm <= 0:
        return None
    return Point(via.x_mm, via.y_mm).buffer(via.drill_mm / 2.0, quad_segs=_QUAD_SEGS)


def trace_polygon(trace: TraceSegment) -> BaseGeometry | None:
    """Build the round-capped capsule polygon for a trace segment."""
    if trace.width_mm <= 0:
        return None
    if trace.start_mm == trace.end_mm:
        return Point(trace.start_mm).buffer(trace.width_mm / 2.0, quad_segs=8)
    return LineString([trace.start_mm, trace.end_mm]).buffer(
        trace.width_mm / 2.0, quad_segs=8, cap_style="round"
    )


def geometry_midpoint(geom_a: BaseGeometry, geom_b: BaseGeometry) -> tuple[float, float]:
    """Return a representative point on the intersection of two geometries, or their midpoint."""
    if geom_a.intersects(geom_b):
        inter = geom_a.intersection(geom_b)
        if not inter.is_empty:
            pt = inter.representative_point()
            return (float(pt.x), float(pt.y))
    ca = geom_a.centroid
    cb = geom_b.centroid
    return ((float(ca.x) + float(cb.x)) / 2.0, (float(ca.y) + float(cb.y)) / 2.0)


__all__ = [
    "canonical_layer",
    "geometry_midpoint",
    "layer_side",
    "ordered_copper_layers",
    "pad_copper_polygon",
    "pad_drill_polygon",
    "pad_layers",
    "placement_faces",
    "trace_polygon",
    "valid_polygon",
    "via_copper_polygon",
    "via_drill_polygon",
    "via_layer_range",
    "via_layers",
]
