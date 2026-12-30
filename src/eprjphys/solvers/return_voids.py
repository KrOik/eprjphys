"""Attribute reference gaps to measured polygon openings and plated via barrels."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import shapely as sh
from shapely.geometry import LineString, Point, Polygon
from shapely.geometry.base import BaseGeometry

from eprjphys.core.ir import BoardGeometry, TraceSegment
from eprjphys.core.net_classification import is_unassigned_net_name
from eprjphys.core.units import MM_TO_MIL

PlaneSources = dict[str, list[tuple[str, BaseGeometry]]]
TraceGaps = tuple[TraceSegment, float, list[LineString]]
_EPS = 1e-6  # mm, also used for endpoint identity
_MIL_PER_MM = MM_TO_MIL
_Edge = tuple[int, int]
_Node = tuple[str, str, float, float]


@dataclass(frozen=True, order=True, slots=True)
class AntipadVia:
    ref_layer: str
    net: str
    x_mm: float
    y_mm: float


@dataclass(slots=True)
class GapScreen:
    antipads: dict[_Edge, tuple[AntipadVia, ...]] = field(default_factory=dict)
    screened_via_escapes: int = 0
    contiguous_lengths: dict[_Edge, float] = field(default_factory=dict)
    defect_rois: dict[_Edge, dict[str, Any]] = field(default_factory=dict)


def compute_gap_defect_roi(
    start_mm: Sequence[float],
    end_mm: Sequence[float],
    length_mm: float | None = None,
    *,
    extra_points_mm: Sequence[Sequence[float]] = (),
    min_span_mm: float = 9.0,
    max_span_mm: float = 24.0,
    span_factor: float = 2.5,
) -> dict[str, Any]:
    """Build tight localized defect coordinates & padded zoom_box_mil around a return gap.

    Ensures the viewport frames the specific return-plane discontinuity (e.g. a 4.57 mm
    copper split -> ~11.4 mm viewport) instead of zooming out to the entire net bbox.
    """
    sx, sy = float(start_mm[0]), float(start_mm[1])
    ex, ey = float(end_mm[0]), float(end_mm[1])
    mx = 0.5 * (sx + ex)
    my = 0.5 * (sy + ey)
    chord_mm = math.hypot(ex - sx, ey - sy)
    gap_span_mm = max(chord_mm, float(length_mm) if length_mm is not None else 0.0)

    min_x, max_x = min(sx, ex), max(sx, ex)
    min_y, max_y = min(sy, ey), max(sy, ey)
    local_guard_mm = max(gap_span_mm * 0.75, 2.0)
    seg_geom = LineString([(sx, sy), (ex, ey)]) if chord_mm > _EPS else Point(mx, my)
    for pt in extra_points_mm:
        if len(pt) < 2:
            continue
        px, py = float(pt[0]), float(pt[1])
        if not (math.isfinite(px) and math.isfinite(py)):
            continue
        if seg_geom.distance(Point(px, py)) <= local_guard_mm:
            min_x = min(min_x, px)
            max_x = max(max_x, px)
            min_y = min(min_y, py)
            max_y = max(max_y, py)

    focus_span_mm = min(max_span_mm, max(min_span_mm, gap_span_mm * span_factor))
    raw_w = max_x - min_x
    raw_h = max_y - min_y
    pad_mm = max(2.0, 0.5 * (focus_span_mm - max(raw_w, raw_h)))
    half_w_mm = min(0.5 * max_span_mm, max(0.5 * focus_span_mm, 0.5 * raw_w + pad_mm))
    half_h_mm = min(0.5 * max_span_mm, max(0.5 * focus_span_mm, 0.5 * raw_h + pad_mm))

    cx_mm = 0.5 * (min_x + max_x)
    cy_mm = 0.5 * (min_y + max_y)
    left_mil = (cx_mm - half_w_mm) * _MIL_PER_MM
    right_mil = (cx_mm + half_w_mm) * _MIL_PER_MM
    top_mil = (cy_mm + half_h_mm) * _MIL_PER_MM
    bottom_mil = (cy_mm - half_h_mm) * _MIL_PER_MM

    return {
        "x_mm": round(mx, 4),
        "y_mm": round(my, 4),
        "x_mil": round(mx * _MIL_PER_MM, 2),
        "y_mil": round(my * _MIL_PER_MM, 2),
        "start_mm": [round(sx, 4), round(sy, 4)],
        "end_mm": [round(ex, 4), round(ey, 4)],
        "start_mil": [round(sx * _MIL_PER_MM, 2), round(sy * _MIL_PER_MM, 2)],
        "end_mil": [round(ex * _MIL_PER_MM, 2), round(ey * _MIL_PER_MM, 2)],
        "gap_span_mm": round(gap_span_mm, 4),
        "bbox_mm": [round(min_x, 4), round(min_y, 4), round(max_x, 4), round(max_y, 4)],
        "focus_span_mm": round(focus_span_mm, 3),
        "zoom_box_mil": [
            round(left_mil, 2),
            round(right_mil, 2),
            round(top_mil, 2),
            round(bottom_mil, 2),
        ],
    }


def _node(trace: TraceSegment, xy: Sequence[float]) -> _Node:
    return trace.layer, trace.net, round(xy[0], 6), round(xy[1], 6)


def _local_opening(hole: Polygon, center: Point, limit: float) -> BaseGeometry | None:
    """Accept a compact opening or a measured arc around this particular barrel.

    Individual antipads can coalesce with each other or a much larger plane
    void. Only the part supported by the barrel's own arc is attributable.
    """
    x0, y0, x1, y1 = hole.bounds
    rx, ry = (x1 - x0) / 2, (y1 - y0) / 2
    if (
        max(rx, ry) <= limit + _EPS
        and min(rx, ry) >= 0.75 * max(rx, ry)
        and abs(center.x - (x0 + rx)) <= rx * 0.25 + _EPS
        and abs(center.y - (y0 + ry)) <= ry * 0.25 + _EPS
    ):
        return hole

    xy = sh.get_coordinates(hole.exterior)[:-1] - (center.x, center.y)
    radius = np.hypot(xy[:, 0], xy[:, 1])
    local = np.flatnonzero(radius <= limit + _EPS)
    if len(local) < 3:
        return None
    # A merged aperture may expose several separated arcs. Count only
    # consecutive co-radial chords, never a long edge across a slot.
    a, b = xy[local], xy[(local + 1) % len(xy)]
    r = radius[local]
    angle = np.arctan2(abs(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]), (a * b).sum(axis=1))
    arcs = (np.abs(radius[(local + 1) % len(xy)] - r) <= np.maximum(_EPS, 0.01 * r)) & (
        angle <= math.pi / 3 + _EPS
    )
    if not arcs.any():
        return None
    measured = float(np.median(r[arcs]))
    arcs &= abs(r - measured) <= max(_EPS, 0.01 * measured)
    if angle[arcs].sum() < math.pi / 3 - _EPS:
        return None
    return hole.intersection(center.buffer(measured, quad_segs=64))


class _ViaOpenings:
    """Index actual holes by reference layer. Resolve only vias near gaps."""

    def __init__(self, board: BoardGeometry, sources: PlaneSources):
        self.vias = board.vias
        self.sources = sources
        order = {layer.name: i for i, layer in enumerate(board.copper_layers())}
        self.spans = []
        rules = board.design_rules
        clearance = max(
            (rules.min_clearance_mm or 0) if rules else 0,
            (rules.hole_clearance_mm or 0) if rules else 0,
        )
        self.limits = []
        for v in self.vias:
            lo, hi = order.get(v.start_layer), order.get(v.end_layer)
            self.spans.append(
                {name for name, i in order.items() if min(lo, hi) <= i <= max(lo, hi)}
                if lo is not None and hi is not None and lo != hi
                else set()
            )
            self.limits.append(v.pad_mm / 2 + min(clearance or v.pad_mm / 2, v.pad_mm))
        self.points = sh.points([(v.x_mm, v.y_mm) for v in self.vias])
        self.tree = sh.STRtree(self.points)
        self.reach = max(self.limits, default=0.0)
        self.holes: dict[str, tuple[sh.STRtree, list[int], sh.STRtree, list[str]]] = {}
        self.supports: dict[tuple[int, str, float], BaseGeometry] = {}
        self.cache: dict[tuple[int, str], tuple[int, BaseGeometry] | None] = {}

    def _opening(self, k: int, layer: str) -> tuple[int, BaseGeometry] | None:
        via = self.vias[k]
        if (
            via.is_tht_pad
            or not 0 < via.drill_mm <= via.pad_mm
            or is_unassigned_net_name(via.net)
            or layer not in self.spans[k]
        ):
            return None
        if layer not in self.holes:
            holes, parents, copper, nets = [], [], [], []
            for net, geom in self.sources[layer]:
                for part in sh.get_parts(geom):
                    if isinstance(part, Polygon):
                        for ring in part.interiors:
                            holes.append(Polygon(ring))
                            parents.append(len(copper))
                        copper.append(part)
                        nets.append(net)
            self.holes[layer] = sh.STRtree(holes), parents, sh.STRtree(copper), nets
        tree, parents, copper, nets = self.holes[layer]
        center = self.points[k]
        matches = tree.query(center, predicate="within")
        # Ambiguous nested fills are not evidence for a specific antipad.
        if len(matches) != 1:
            return None
        # Check the enclosing ring directly instead of measuring the distance
        # to every hole in a large plane for every via. Other fills can still
        # occupy this opening, including islands in the same MultiPolygon.
        pad = via.pad_mm / 2
        nearby = copper.query(
            sh.box(via.x_mm - pad, via.y_mm - pad, via.x_mm + pad, via.y_mm + pad)
        )
        idx = int(matches[0])
        parent = parents[idx]
        if via.net == nets[parent]:
            return None
        hole = tree.geometries[idx]
        distance = center.distance(hole.exterior)
        if distance < pad - _EPS or distance > self.limits[k] + _EPS:
            return None
        if any(
            p != parent and center.distance(copper.geometries[p]) < pad - _EPS for p in nearby
        ):
            return None
        local = _local_opening(hole, center, self.limits[k])
        return (idx, local) if local is not None else None

    def evidence(
        self, segment: LineString, refs: tuple[str, ...], half: float
    ) -> tuple[tuple[AntipadVia, ...], set[int]]:
        """Return full coverage by verified openings and possible single owners."""
        # Only combine support from barrels in the SAME physical opening.
        # Unrelated holes, even on adjacent layers, cannot explain each other.
        remaining = {}
        possible = defaultdict(set)
        barrels = defaultdict(set)
        candidates = self.tree.query(segment, predicate="dwithin", distance=self.reach + half)
        for k in candidates:
            for layer in refs:
                if layer not in self.spans[k]:
                    continue
                key = (k, layer)
                if key not in self.cache:
                    self.cache[key] = self._opening(k, layer)
                opening = self.cache[key]
                if opening is None:
                    continue
                # The scan erodes reference copper by half the trace width.
                # Apply the matching offset to the verified void, including
                # edge-only grazes whose centerline stays on copper.
                idx, local = opening
                aperture = layer, idx
                rest = remaining.get(aperture, segment)
                key_w = k, layer, half
                if key_w not in self.supports:
                    self.supports[key_w] = local.buffer(half + _EPS)
                support = self.supports[key_w]
                if not support.intersects(segment):
                    continue
                via = self.vias[k]
                barrels[aperture].add(AntipadVia(layer, via.net, via.x_mm, via.y_mm))
                if not rest.is_empty:
                    rest = rest.difference(support)
                remaining[aperture] = rest
                if all(
                    math.dist(xy, (via.x_mm, via.y_mm)) <= self.limits[k] + half + _EPS
                    for xy in segment.coords
                ):
                    possible[aperture].add(k)
        proven = [key for key, rest in remaining.items() if rest.length <= _EPS]
        owners = {k for key in proven for k in possible[key]}
        return tuple(sorted({v for key in proven for v in barrels[key]})), owners


def screen_reference_gaps(
    board: BoardGeometry,
    items: list[TraceGaps],
    sources: PlaneSources,
    adjacent: dict[str, tuple[str, ...]],
    min_gap_mm: float,
    *,
    centerline: bool = False,
    require_all_refs: bool = False,
) -> GapScreen:
    """Filter whole connected gaps in place and retain the physical evidence."""
    result = GapScreen()
    if not any(gaps for _, _, gaps in items):
        return result
    openings = _ViaOpenings(board, sources) if board.vias else None
    edges: dict[_Node, list[_Edge]] = defaultdict(list)
    degree: Counter[_Node] = Counter()
    ends = {}
    owners = {}
    verified = {}
    for i, (trace, _, gaps) in enumerate(items):
        degree.update((_node(trace, trace.start_mm), _node(trace, trace.end_mm)))
        for j, seg in enumerate(gaps):
            edge = i, j
            ends[edge] = _node(trace, seg.coords[0]), _node(trace, seg.coords[-1])
            for end in ends[edge]:
                edges[end].append(edge)
            if openings is not None and not (
                require_all_refs and any(not sources[layer] for layer in adjacent[trace.layer])
            ):
                proof, owners[edge] = openings.evidence(
                    seg, adjacent[trace.layer], 0.0 if centerline else trace.width_mm / 2
                )
                if proof:
                    verified[edge] = proof

    def is_escape(component: set[_Edge], nodes: set[_Node], length: float) -> bool:
        if openings is None or not component.issubset(verified):
            return False
        terminals = [n for n in nodes if len(edges[n]) == 1]
        if len(terminals) != 2 or any(len(edges[n]) > 2 or degree[n] > 2 for n in nodes):
            return False
        for root, end in (terminals, terminals[::-1]):
            layer, net = root[:2]
            # End inside a trace, or at a joint with a covered continuation.
            # A dangling trace, branch or second terminal via is ambiguous.
            if len(adjacent[layer]) != 1 or degree[root] != 1 or degree[end] == 1:
                continue
            for k in owners[edges[root][0]]:
                via = openings.vias[k]
                if (
                    via.net != net
                    or layer not in openings.spans[k]
                    or (round(via.x_mm, 6), round(via.y_mm, 6)) != root[2:]
                    or not all(k in owners[e] for e in component)
                ):
                    continue
                max_width = max(items[i][0].width_mm for i, _ in component)
                if length > openings.limits[k] + 1.5 * max_width + _EPS:
                    continue
                for i, j in component:
                    trace, _, segments = items[i]
                    segment = segments[j]
                    half = trace.width_mm / 2
                    if any(
                        other != k
                        and adjacent[layer][0] in openings.spans[other]
                        and segment.distance(openings.points[other])
                        <= openings.vias[other].pad_mm / 2 + half
                        for other in openings.tree.query(
                            segment, predicate="dwithin", distance=openings.reach + half
                        )
                    ):
                        break
                else:
                    return True
        return False

    # Do this before thresholding. A bend or sub-threshold CAD facet must not
    # turn one physical gap into independent fragments or hide its via endpoint.
    pending = set(ends)
    ignored = set()
    lengths = {}
    while pending:
        stack = [pending.pop()]
        component: set[_Edge] = set()
        nodes: set[_Node] = set()
        while stack:
            edge = stack.pop()
            component.add(edge)
            for n in ends[edge]:
                if n in nodes:
                    continue
                nodes.add(n)
                for other in edges[n]:
                    if other in pending:
                        pending.remove(other)
                        stack.append(other)
        length = math.fsum(items[i][2][j].length for i, j in component)
        if length + 1e-12 < min_gap_mm:
            ignored.update(component)
        elif is_escape(component, nodes, length):
            result.screened_via_escapes += 1
            ignored.update(component)
        elif not component.issubset(verified):
            # A slot extending past a via must remain one split even when
            # the EDA happens to put a segment boundary inside the opening.
            for edge in component:
                verified.pop(edge, None)
        if len(component) > 1 and all(len(edges[n]) <= 2 for n in nodes):
            lengths.update(dict.fromkeys(component, length))

    for i, (_, _, gaps) in enumerate(items):
        keep = []
        for j, seg in enumerate(gaps):
            if (i, j) not in ignored:
                slot = i, len(keep)
                eff_len = lengths.get((i, j), float(seg.length))
                if (i, j) in lengths:
                    result.contiguous_lengths[slot] = lengths[i, j]
                extra_pts = ()
                if (i, j) in verified:
                    result.antipads[slot] = verified[i, j]
                    extra_pts = tuple((v.x_mm, v.y_mm) for v in verified[i, j])
                coords = list(seg.coords)
                if len(coords) >= 2:
                    result.defect_rois[slot] = compute_gap_defect_roi(
                        coords[0],
                        coords[-1],
                        eff_len,
                        extra_points_mm=extra_pts,
                    )
                keep.append(seg)
        gaps[:] = keep
    return result
