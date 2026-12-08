"""Geometric high-speed trace reference-plane split & return-path pre-check."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from shapely.geometry import LineString, MultiLineString, Polygon
from shapely.ops import unary_union

Point2D = tuple[float, float]


@dataclass(frozen=True, slots=True)
class SplitCrossing:
    start_mm: Point2D
    end_mm: Point2D
    length_mm: float
    suggested_stitching_via_mm: Point2D


@dataclass(slots=True)
class ReturnPathCheckResult:
    net: str
    layer: str
    ref_layer: str
    trace_length_mm: float
    uncovered_length_mm: float
    coverage_ratio: float
    crossings: list[SplitCrossing] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return len(self.crossings) == 0


def _extract_lines(geom: object) -> list[LineString]:
    if isinstance(geom, LineString):
        return [geom] if geom.length > 1.0e-6 else []
    if isinstance(geom, MultiLineString):
        return [line for line in geom.geoms if line.length > 1.0e-6]
    if hasattr(geom, "geoms"):
        lines: list[LineString] = []
        for sub in geom.geoms:  # type: ignore[attr-defined]
            lines.extend(_extract_lines(sub))
        return lines
    return []


def check_trace_return_path(
    trace_coords_mm: Sequence[Point2D],
    ref_polygons_mm: Sequence[Sequence[Point2D]],
    ref_cutouts_mm: Sequence[Sequence[Point2D]] = (),
    net_name: str = "",
    layer_name: str = "TopLayer",
    ref_layer_name: str = "Inner1_GND",
    min_gap_mm: float = 0.05,
) -> ReturnPathCheckResult:
    """Project a trace onto adjacent reference copper and flag plane-split crossings."""
    if len(trace_coords_mm) < 2:
        raise ValueError("Trace must have at least two coordinate points.")

    trace = LineString(trace_coords_mm)
    total_len = float(trace.length)
    if total_len <= 0.0:
        raise ValueError("Trace length must be positive.")

    ref_polys = [Polygon(pts).buffer(0) for pts in ref_polygons_mm if len(pts) >= 3]
    if ref_polys:
        ref_copper = unary_union(ref_polys)
        cutouts = [Polygon(pts).buffer(0) for pts in ref_cutouts_mm if len(pts) >= 3]
        if cutouts:
            ref_copper = ref_copper.difference(unary_union(cutouts))
        uncovered = trace.difference(ref_copper)
    else:
        uncovered = trace

    crossings: list[SplitCrossing] = []
    uncovered_len = 0.0
    for seg in _extract_lines(uncovered):
        seg_len = float(seg.length)
        if seg_len < min_gap_mm:
            continue
        uncovered_len += seg_len
        coords = list(seg.coords)
        mid = seg.interpolate(0.5, normalized=True)
        crossings.append(
            SplitCrossing(
                start_mm=(float(coords[0][0]), float(coords[0][1])),
                end_mm=(float(coords[-1][0]), float(coords[-1][1])),
                length_mm=seg_len,
                suggested_stitching_via_mm=(float(mid.x), float(mid.y)),
            )
        )

    coverage = max(0.0, min(1.0, 1.0 - uncovered_len / total_len))
    return ReturnPathCheckResult(
        net=net_name,
        layer=layer_name,
        ref_layer=ref_layer_name,
        trace_length_mm=total_len,
        uncovered_length_mm=uncovered_len,
        coverage_ratio=coverage,
        crossings=crossings,
    )
