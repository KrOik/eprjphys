"""Geometric high-speed trace reference-plane split & full-board return-path pre-check."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

from shapely import STRtree, make_valid, prepare
from shapely.geometry import LineString, MultiLineString, Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from eprjphys.core.ir import BoardGeometry, CopperPolygon, TraceSegment, Via
from eprjphys.core.net_classification import (
    are_same_assigned_net,
    classify_high_speed_net_name,
    is_ground_like_net,
    is_power_or_supply_net,
    is_unassigned_net_name,
)
from eprjphys.core.payload import crossing_sort_key, make_finding_id
from eprjphys.solvers.stitch_coverage import measure_board_return_vias

Point2D = tuple[float, float]


class ReturnPathIssueKind(StrEnum):
    SPLIT_CROSSING = "split_crossing"
    ANTIPAD_VOID = "antipad_void"
    LAYER_TRANSITION = "layer_transition"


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


@dataclass(frozen=True, slots=True)
class BoardReturnPathCrossing:
    """Ranked board-level return-path discontinuity with stitching-via candidate."""

    net: str
    layer: str
    ref_layer: str
    kind: ReturnPathIssueKind
    start_mm: Point2D
    end_mm: Point2D
    length_mm: float
    trace_width_mm: float
    severity_score: float
    suggested_stitching_via_mm: Point2D
    stitching_net: str = "GND"
    reference_layers_checked: tuple[str, ...] = ()
    note: str = ""
    end_ref_layer: str = ""
    field_result: dict = field(default_factory=dict, compare=False, hash=False)
    candidate_drill_mm: float = 0.3
    candidate_pad_mm: float = 0.6
    max_transition_via_dist_mm: float = 2.5

    @property
    def finding_id(self) -> str:
        x, y = ((a + b) / 2 for a, b in zip(self.start_mm, self.end_mm, strict=True))
        return make_finding_id("return_path", self.net, self.layer, x, y, self.kind.value)


@dataclass(slots=True)
class BoardReturnPathReport:
    """Full-board high-speed return-path scan summary."""

    board_name: str
    scanned_nets: list[str]
    trace_results: list[ReturnPathCheckResult] = field(default_factory=list)
    crossings: list[BoardReturnPathCrossing] = field(default_factory=list)
    layer_transitions: list[BoardReturnPathCrossing] = field(default_factory=list)
    reference_layer_map: dict[str, tuple[str, ...]] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return len(self.crossings) == 0

    @property
    def evidence(self) -> str:
        count = sum("before" in c.field_result for c in self.crossings)
        if not count:
            return "geometry_only"
        return "local_ac" if count == len(self.crossings) else "geometry_and_local_ac"

    @property
    def total_crossings(self) -> int:
        return len(self.crossings)


def _clean_polygon(
    exterior_mm: Sequence[Point2D],
    holes_mm: Sequence[Sequence[Point2D]] = (),
) -> BaseGeometry | None:
    if len(exterior_mm) < 3:
        return None
    valid_holes = [list(h) for h in holes_mm if len(h) >= 3]
    poly = Polygon(exterior_mm, valid_holes)
    if poly.is_empty:
        return None
    cleaned = make_valid(poly)
    return None if cleaned.is_empty else cleaned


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

    ref_polys = [g for pts in ref_polygons_mm if (g := _clean_polygon(pts)) is not None]
    if ref_polys:
        ref_copper = unary_union(ref_polys)
        cutouts = [g for pts in ref_cutouts_mm if (g := _clean_polygon(pts)) is not None]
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


def is_high_speed_net(net_name: str, board: BoardGeometry | None = None) -> bool:
    """Return True if `net_name` is explicitly marked or matches high-speed conventions."""
    info = board.nets.get(net_name) if board else None
    if info and (info.is_ground or info.is_power):
        return False
    return classify_high_speed_net_name(
        net_name,
        board_net_names=board.nets.keys() if board else None,
        marked=bool(info and info.is_high_speed),
    )


def _is_reference_net(net_name: str, board: BoardGeometry) -> bool:
    if is_unassigned_net_name(net_name):
        return False
    if net_name in board.nets:
        info = board.nets[net_name]
        if info.is_ground or info.is_power:
            return True
    return bool(is_ground_like_net(net_name) or is_power_or_supply_net(net_name))


def _is_ground_net(net_name: str, board: BoardGeometry) -> bool:
    if is_unassigned_net_name(net_name):
        return False
    if net_name in board.nets and board.nets[net_name].is_ground:
        return True
    return bool(is_ground_like_net(net_name))


def adjacent_copper_layers(board: BoardGeometry) -> dict[str, tuple[str, ...]]:
    """Map each copper layer to its immediately adjacent copper layer(s) by stackup index.

    Outer microstrip layers have 1 adjacent layer; inner stripline layers have 2.
    """
    ordered = board.copper_layers()
    names = [layer.name for layer in ordered]
    mapping: dict[str, tuple[str, ...]] = {}
    for idx, name in enumerate(names):
        neighbors: list[str] = []
        if idx - 1 >= 0:
            neighbors.append(names[idx - 1])
        if idx + 1 < len(names):
            neighbors.append(names[idx + 1])
        mapping[name] = tuple(neighbors)
    return mapping


def _build_layer_reference_geometry(
    board: BoardGeometry,
    layer: str,
) -> tuple[BaseGeometry | None, list[BaseGeometry], str]:
    """Build valid union of reference-plane polygons (preserving `holes_mm`) and exteriors."""
    polys: list[CopperPolygon] = [
        p for p in board.polygons_on_layer(layer) if not is_unassigned_net_name(p.net)
    ]
    if not polys:
        return None, [], "GND"

    # Prefer ground/power polygons when present; otherwise consider all copper pours on layer.
    ref_candidates = [p for p in polys if _is_reference_net(p.net, board)]
    if not ref_candidates:
        ref_candidates = polys

    # Track dominant reference net (favoring GND nets) by polygon area.
    area_by_net: dict[str, float] = {}
    geoms: list[BaseGeometry] = []
    exterior_shells: list[BaseGeometry] = []

    for poly in ref_candidates:
        cleaned = _clean_polygon(poly.exterior_mm, poly.holes_mm)
        if cleaned is not None:
            geoms.append(cleaned)
            area_by_net[poly.net] = area_by_net.get(poly.net, 0.0) + float(cleaned.area)
        shell = _clean_polygon(poly.exterior_mm)
        if shell is not None and poly.holes_mm:
            exterior_shells.append(shell)

    if not geoms:
        return None, [], "GND"

    gnd_nets = [(net, area) for net, area in area_by_net.items() if _is_ground_net(net, board)]
    if gnd_nets:
        dominant_net = max(gnd_nets, key=lambda item: item[1])[0]
    else:
        dominant_net = max(area_by_net.items(), key=lambda item: item[1])[0]

    return unary_union(geoms), exterior_shells, dominant_net


class _ForeignObstacleIndex:
    """Lazy per-layer STRtree index for fast stitching-via clearance checks."""

    def __init__(self, board: BoardGeometry, clearance_mm: float = 0.25) -> None:
        self._board = board
        self._clearance_mm = clearance_mm
        self._global_geoms: list[tuple[BaseGeometry, str | None]] | None = None
        self._global_tree: STRtree | None = None
        self._layer_entries: dict[str, list[tuple[BaseGeometry, str | None]]] = {}
        self._layer_trees: dict[str, STRtree | None] = {}

    def _ensure_global(self) -> tuple[list[tuple[BaseGeometry, str | None]], STRtree | None]:
        if self._global_geoms is not None:
            return self._global_geoms, self._global_tree
        entries: list[tuple[BaseGeometry, str | None]] = []
        clr = self._clearance_mm
        for ko in self._board.keepouts:
            if ko.layer.lower() in {"all", "*", "multilayer"}:
                cleaned = _clean_polygon(ko.exterior_mm)
                if cleaned is not None:
                    entries.append((cleaned.buffer(clr), None))
        for pad in self._board.pads:
            if pad.layer.lower() == "multilayer":
                hx = pad.width_mm / 2.0 + clr
                hy = pad.height_mm / 2.0 + clr
                entries.append(
                    (
                        Polygon(
                            [
                                (pad.x_mm - hx, pad.y_mm - hy),
                                (pad.x_mm + hx, pad.y_mm - hy),
                                (pad.x_mm + hx, pad.y_mm + hy),
                                (pad.x_mm - hx, pad.y_mm + hy),
                            ]
                        ),
                        pad.net,
                    )
                )
        for via in self._board.vias:
            entries.append((Point(via.x_mm, via.y_mm).buffer(via.pad_mm / 2.0 + clr), via.net))
        self._global_geoms = entries
        self._global_tree = STRtree([g for g, _ in entries]) if entries else None
        return entries, self._global_tree

    def _ensure_layer(
        self, layer: str
    ) -> tuple[list[tuple[BaseGeometry, str | None]], STRtree | None]:
        if layer in self._layer_entries:
            return self._layer_entries[layer], self._layer_trees[layer]
        entries: list[tuple[BaseGeometry, str | None]] = []
        clr = self._clearance_mm
        for ko in self._board.keepouts:
            if ko.layer == layer:
                cleaned = _clean_polygon(ko.exterior_mm)
                if cleaned is not None:
                    entries.append((cleaned.buffer(clr), None))
        for trace in self._board.traces:
            if trace.layer == layer:
                seg = LineString([trace.start_mm, trace.end_mm])
                if seg.length > 0:
                    entries.append((seg.buffer(trace.width_mm / 2.0 + clr), trace.net))
        for pad in self._board.pads:
            if pad.layer == layer:
                hx = pad.width_mm / 2.0 + clr
                hy = pad.height_mm / 2.0 + clr
                entries.append(
                    (
                        Polygon(
                            [
                                (pad.x_mm - hx, pad.y_mm - hy),
                                (pad.x_mm + hx, pad.y_mm - hy),
                                (pad.x_mm + hx, pad.y_mm + hy),
                                (pad.x_mm - hx, pad.y_mm + hy),
                            ]
                        ),
                        pad.net,
                    )
                )
        self._layer_entries[layer] = entries
        self._layer_trees[layer] = STRtree([g for g, _ in entries]) if entries else None
        return entries, self._layer_trees[layer]

    def blocks_point(self, pt: Point, allowed_net: str, layers: Sequence[str]) -> bool:
        g_entries, g_tree = self._ensure_global()
        if g_tree is not None:
            for idx in g_tree.query(pt, predicate="intersects"):
                _, net = g_entries[int(idx)]
                if not are_same_assigned_net(net, allowed_net):
                    return True
        for layer in layers:
            l_entries, l_tree = self._ensure_layer(layer)
            if l_tree is not None:
                for idx in l_tree.query(pt, predicate="intersects"):
                    _, net = l_entries[int(idx)]
                    if not are_same_assigned_net(net, allowed_net):
                        return True
        return False


def _suggest_edge_stitching_via(
    seg: LineString,
    trace_width_mm: float,
    ref_copper: BaseGeometry | None,
    obstacle_index: _ForeignObstacleIndex | None,
    allowed_net: str,
    layers: Sequence[str],
) -> Point2D:
    """Place a stitching-via candidate near the split edge over reference copper."""
    coords = list(seg.coords)
    p0 = (float(coords[0][0]), float(coords[0][1]))
    p1 = (float(coords[-1][0]), float(coords[-1][1]))
    dx = p1[0] - p0[0]
    dy = p1[1] - p0[1]
    length = math.hypot(dx, dy)
    if length <= 1.0e-9:
        ux, uy = 1.0, 0.0
    else:
        ux, uy = dx / length, dy / length
    # Unit normal perpendicular to trace direction.
    nx, ny = -uy, ux

    lateral_base = max(0.55, trace_width_mm / 2.0 + 0.45)
    # Probe near split edges first (pulled back slightly over adjacent reference copper).
    candidates: list[Point2D] = []
    for edge_pt, tangent_sign in ((p0, -1.0), (p1, 1.0)):
        for pullback in (0.35, 0.65, 0.0):
            for lat_mult in (1.0, 1.5, 2.0):
                for side in (1.0, -1.0):
                    cx = (
                        edge_pt[0]
                        + tangent_sign * pullback * ux
                        + side * lateral_base * lat_mult * nx
                    )
                    cy = (
                        edge_pt[1]
                        + tangent_sign * pullback * uy
                        + side * lateral_base * lat_mult * ny
                    )
                    candidates.append((cx, cy))

    # Prefer candidate that sits on reference copper AND clears foreign obstacles.
    if ref_copper is not None:
        for cx, cy in candidates:
            pt = Point(cx, cy)
            if ref_copper.covers(pt) and (
                obstacle_index is None or not obstacle_index.blocks_point(pt, allowed_net, layers)
            ):
                return (cx, cy)
        for cx, cy in candidates:
            pt = Point(cx, cy)
            if ref_copper.covers(pt):
                return (cx, cy)

    for cx, cy in candidates:
        pt = Point(cx, cy)
        if obstacle_index is None or not obstacle_index.blocks_point(pt, allowed_net, layers):
            return (cx, cy)

    return candidates[0] if candidates else p0


def _suggest_transition_stitching_via(
    via: Via,
    ref_copper: BaseGeometry | None,
    obstacle_index: _ForeignObstacleIndex | None,
    allowed_net: str,
    layers: Sequence[str],
) -> Point2D:
    """Place a return-path stitching via near a high-speed layer-transition signal via."""
    base_r = max(0.9, via.pad_mm + 0.45)
    candidates: list[Point2D] = []
    for radius in (base_r, base_r + 0.4, base_r + 0.8):
        for k in range(8):
            angle = k * (math.pi / 4.0)
            candidates.append(
                (via.x_mm + radius * math.cos(angle), via.y_mm + radius * math.sin(angle))
            )

    if ref_copper is not None:
        for cx, cy in candidates:
            pt = Point(cx, cy)
            if ref_copper.covers(pt) and (
                obstacle_index is None or not obstacle_index.blocks_point(pt, allowed_net, layers)
            ):
                return (cx, cy)

    for cx, cy in candidates:
        pt = Point(cx, cy)
        if obstacle_index is None or not obstacle_index.blocks_point(pt, allowed_net, layers):
            return (cx, cy)

    return candidates[0]


def _trace_uncovered_segments(
    trace: TraceSegment,
    ref_copper: BaseGeometry | None,
    min_gap_mm: float,
    eroded_cache: dict[tuple[int, float], BaseGeometry] | None = None,
) -> tuple[float, list[LineString]]:
    """Check trace footprint `buffer(w/2)` against `ref_copper` and return uncovered spans."""
    line = LineString([trace.start_mm, trace.end_mm])
    total_len = float(line.length)
    if total_len <= 1.0e-9:
        return 0.0, []
    if ref_copper is None or ref_copper.is_empty:
        return total_len, [line] if total_len >= min_gap_mm else []

    half_w = max(0.0, float(trace.width_mm) / 2.0)
    if half_w > 1.0e-6:
        # Trace footprint is fully covered iff centerline stays inside ref_copper eroded by w/2.
        # Cache eroded geometry by (id(ref_copper), quantized half_w) so large poured planes
        # with thousands of antipad holes are eroded once per width instead of per segment.
        cache_key = (id(ref_copper), round(half_w, 4))
        if eroded_cache is not None and cache_key in eroded_cache:
            eroded = eroded_cache[cache_key]
        else:
            eroded = ref_copper.buffer(-half_w)
            prepare(eroded)
            if eroded_cache is not None:
                eroded_cache[cache_key] = eroded
        if not eroded.is_empty and eroded.covers(line):
            return total_len, []
        uncovered_geom = line if eroded.is_empty else line.difference(eroded)
    else:
        if ref_copper.covers(line):
            return total_len, []
        uncovered_geom = line.difference(ref_copper)

    segments = [seg for seg in _extract_lines(uncovered_geom) if float(seg.length) >= min_gap_mm]
    return total_len, segments


def _via_layer_span(via: Via, layer_order: dict[str, int]) -> set[str]:
    if via.start_layer not in layer_order or via.end_layer not in layer_order:
        return {via.start_layer, via.end_layer}
    i0 = layer_order[via.start_layer]
    i1 = layer_order[via.end_layer]
    lo, hi = (i0, i1) if i0 <= i1 else (i1, i0)
    return {name for name, idx in layer_order.items() if lo <= idx <= hi}


def scan_return_geometry(
    board: BoardGeometry,
    high_speed_nets: Sequence[str] | None = None,
    *,
    min_gap_mm: float = 0.05,
    max_transition_via_dist_mm: float = 2.5,
    require_all_stripline_refs: bool = False,
    transition_metric: Literal["geodesic", "euclidean"] = "geodesic",
    include_all_non_ground_vias: bool = False,
) -> BoardReturnPathReport:
    """Scan all high-speed traces and signal vias on `board` for return-path discontinuities.

    - Auto-detects high-speed/differential/clock nets when `high_speed_nets` is None.
    - Uses `board.copper_layers()` stackup order (1 adjacent plane for microstrip,
      both adjacent planes for stripline).
    - Preserves `CopperPolygon.holes_mm` (antipads/voids) and checks full trace width
      footprint (`buffer(w/2)`).
    - Distinguishes `SPLIT_CROSSING`, `ANTIPAD_VOID`, and `LAYER_TRANSITION` (signal via
      missing a nearby reference stitching via).
    - Returns crossings ranked by descending `severity_score`.
    """
    copper_layers = board.copper_layers()
    layer_order = {layer.name: idx for idx, layer in enumerate(copper_layers)}
    adj_map = adjacent_copper_layers(board)

    if high_speed_nets is not None:
        target_nets = sorted({net for net in high_speed_nets if not is_unassigned_net_name(net)})
    else:
        candidate_nets = (
            set(board.nets.keys())
            | {t.net for t in board.traces if t.net}
            | {v.net for v in board.vias if v.net}
            | {p.net for p in board.pads if p.drill_mm and p.plated}
        )
        target_nets = sorted(net for net in candidate_nets if is_high_speed_net(net, board))

    # Pre-build reference copper geometry per copper layer.
    ref_geom_by_layer: dict[str, BaseGeometry | None] = {}
    ref_shells_by_layer: dict[str, list[BaseGeometry]] = {}
    ref_net_by_layer: dict[str, str] = {}
    for layer in copper_layers:
        geom, shells, dom_net = _build_layer_reference_geometry(board, layer.name)
        if geom is not None:
            prepare(geom)
        ref_geom_by_layer[layer.name] = geom
        ref_shells_by_layer[layer.name] = shells
        ref_net_by_layer[layer.name] = dom_net

    # Pre-build combined adjacent reference geometry, shells union, and stitching metadata ONCE per
    # signal layer (instead of recomputing heavy unary_union/buffer inside the per-trace loop).
    combined_ref_by_sig: dict[str, BaseGeometry | None] = {}
    shells_union_by_sig: dict[str, BaseGeometry | None] = {}
    primary_ref_by_sig: dict[str, tuple[str, str]] = {}
    for layer in copper_layers:
        adj_layers = adj_map.get(layer.name, ())
        if not adj_layers:
            continue
        available_refs = [
            (
                rl,
                ref_geom_by_layer.get(rl),
                ref_shells_by_layer.get(rl, []),
                ref_net_by_layer.get(rl, "GND"),
            )
            for rl in adj_layers
        ]
        non_empty_geoms = [g for _, g, _, _ in available_refs if g is not None]
        if not non_empty_geoms:
            combined: BaseGeometry | None = None
        elif len(non_empty_geoms) == 1:
            combined = non_empty_geoms[0]
        elif not require_all_stripline_refs:
            combined = unary_union(non_empty_geoms)
            prepare(combined)
        else:
            combined = non_empty_geoms[0]
            for extra in non_empty_geoms[1:]:
                combined = combined.intersection(extra)
            prepare(combined)
        combined_ref_by_sig[layer.name] = combined

        all_shells = [shell for _, _, shells, _ in available_refs for shell in shells]
        sh_union = unary_union(all_shells) if all_shells else None
        if sh_union is not None:
            prepare(sh_union)
        shells_union_by_sig[layer.name] = sh_union

        primary_ref_layer = next(
            (rl for rl, geom, _, _ in available_refs if geom is not None), adj_layers[0]
        )
        stitching_net = ref_net_by_layer.get(primary_ref_layer, "GND")
        for rl, geom, _, dom_net in available_refs:
            if geom is not None and _is_ground_net(dom_net, board):
                primary_ref_layer = rl
                stitching_net = dom_net
                break
        primary_ref_by_sig[layer.name] = (primary_ref_layer, stitching_net)

    obstacle_index = _ForeignObstacleIndex(board)
    eroded_cache: dict[tuple[int, float], BaseGeometry] = {}

    trace_results: list[ReturnPathCheckResult] = []
    all_crossings: list[BoardReturnPathCrossing] = []
    layer_transitions: list[BoardReturnPathCrossing] = []

    target_net_set = set(target_nets)

    # 1. Scan high-speed traces against adjacent copper reference layers.
    for trace in board.traces:
        if trace.net not in target_net_set:
            continue
        adj_layers = adj_map.get(trace.layer, ())
        if not adj_layers or trace.layer not in primary_ref_by_sig:
            continue

        combined_ref = combined_ref_by_sig[trace.layer]
        shells_union = shells_union_by_sig[trace.layer]
        primary_ref_layer, stitching_net = primary_ref_by_sig[trace.layer]

        total_len, uncovered_segs = _trace_uncovered_segments(
            trace, combined_ref, min_gap_mm, eroded_cache=eroded_cache
        )
        if total_len <= 0.0:
            continue

        obs_layers = (trace.layer, *adj_layers)
        seg_crossings: list[SplitCrossing] = []
        uncovered_len = 0.0
        for seg in uncovered_segs:
            seg_len = float(seg.length)
            uncovered_len += seg_len
            coords = list(seg.coords)
            start_pt = (float(coords[0][0]), float(coords[0][1]))
            end_pt = (float(coords[-1][0]), float(coords[-1][1]))
            mid = seg.interpolate(0.5, normalized=True)

            is_antipad = bool(shells_union is not None and shells_union.covers(mid))
            kind = (
                ReturnPathIssueKind.ANTIPAD_VOID
                if is_antipad
                else ReturnPathIssueKind.SPLIT_CROSSING
            )
            stitch_pt = _suggest_edge_stitching_via(
                seg,
                trace.width_mm,
                combined_ref,
                obstacle_index,
                stitching_net,
                obs_layers,
            )

            seg_crossings.append(
                SplitCrossing(
                    start_mm=start_pt,
                    end_mm=end_pt,
                    length_mm=seg_len,
                    suggested_stitching_via_mm=stitch_pt,
                )
            )

            # Higher severity for longer uncovered crossings and microstrip (only 1 ref plane).
            layer_weight = 1.25 if len(adj_layers) == 1 else 1.0
            kind_weight = 1.0 if kind == ReturnPathIssueKind.SPLIT_CROSSING else 0.85
            severity = seg_len * layer_weight * kind_weight + 0.5 * (seg_len / max(total_len, 1e-6))

            all_crossings.append(
                BoardReturnPathCrossing(
                    net=trace.net,
                    layer=trace.layer,
                    ref_layer=primary_ref_layer,
                    kind=kind,
                    start_mm=start_pt,
                    end_mm=end_pt,
                    length_mm=seg_len,
                    trace_width_mm=trace.width_mm,
                    severity_score=round(severity, 4),
                    suggested_stitching_via_mm=stitch_pt,
                    stitching_net=stitching_net,
                    reference_layers_checked=adj_layers,
                    note=(
                        f"{kind.value} ({seg_len:.2f} mm) on {trace.layer} over "
                        f"{'/'.join(adj_layers)}."
                    ),
                )
            )

        coverage = max(0.0, min(1.0, 1.0 - uncovered_len / total_len))
        trace_results.append(
            ReturnPathCheckResult(
                net=trace.net,
                layer=trace.layer,
                ref_layer=primary_ref_layer,
                trace_length_mm=total_len,
                uncovered_length_mm=uncovered_len,
                coverage_ratio=coverage,
                crossings=seg_crossings,
            )
        )

    # 2. Scan high-speed signal vias (layer transitions) for nearby return-path stitching vias.
    if transition_metric not in ("geodesic", "euclidean"):
        raise ValueError("Unknown transition metric")
    if transition_metric == "geodesic" and (include_all_non_ground_vias or target_net_set):
        audit = measure_board_return_vias(
            board,
            nets=None if include_all_non_ground_vias else target_net_set,
            target_distance_mm=max_transition_via_dist_mm,
            # Legacy scans also accept trace-free signal port fixtures.
            assume_unconnected_span=not include_all_non_ground_vias,
        )
        if include_all_non_ground_vias:
            target_nets = sorted(target_net_set | {t.via.net for t in audit.targets})
        for target in audit.unserved:
            via = target.via
            start, end = target.connected_layers[0], target.connected_layers[-1]
            missing = next(e for e in target.ends if not e.served)
            first = missing.ref_layer or primary_ref_by_sig.get(start, (end, "GND"))[0]
            last = next(
                (
                    e.ref_layer
                    for e in reversed(target.ends)
                    if e.ref_layer and e.ref_layer != first
                ),
                primary_ref_by_sig.get(end, (start, "GND"))[0],
            )
            net = missing.ground_net or "GND"
            refs = tuple(dict.fromkeys(e.ref_layer for e in target.ends if e.ref_layer))
            pt = _suggest_transition_stitching_via(
                via, audit.scene.fill.get((net, first)), obstacle_index, net, (start, end, *refs)
            )
            d = target.distance_mm
            extra = (
                d - max_transition_via_dist_mm if math.isfinite(d) else max_transition_via_dist_mm
            )
            xy = (via.x_mm, via.y_mm)
            crossing = BoardReturnPathCrossing(
                via.net,
                f"{start}->{end}",
                first,
                ReturnPathIssueKind.LAYER_TRANSITION,
                xy,
                xy,
                0.0,
                via.pad_mm,
                round(1.5 + 0.4 * extra, 4),
                pt,
                net,
                refs,
                f"No {net} return within {max_transition_via_dist_mm:.2f} mm through copper.",
                last,
                max_transition_via_dist_mm=max_transition_via_dist_mm,
            )
            layer_transitions.append(crossing)
            all_crossings.append(crossing)
    ref_vias = [
        v
        for v in board.vias
        if transition_metric == "euclidean" and _is_reference_net(v.net, board)
    ]
    ref_via_spans = [_via_layer_span(rv, layer_order) for rv in ref_vias]
    ref_via_tree = STRtree([Point(rv.x_mm, rv.y_mm) for rv in ref_vias]) if ref_vias else None
    for via in board.vias if transition_metric == "euclidean" else ():
        if (
            _is_ground_net(via.net, board)
            if include_all_non_ground_vias
            else via.net not in target_net_set
        ):
            continue
        if via.start_layer == via.end_layer:
            continue

        start_refs = adj_map.get(via.start_layer, ())
        end_refs = adj_map.get(via.end_layer, ())
        # Only flag if the start/end layers reference different planes (return current must jump).
        if set(start_refs) == set(end_refs) and start_refs:
            continue

        first = primary_ref_by_sig.get(via.start_layer, (via.end_layer, "GND"))[0]
        last = primary_ref_by_sig.get(via.end_layer, (via.start_layer, "GND"))[0]
        if first == last:
            continue
        needed_layers = set(start_refs) | set(end_refs)
        nearest_dist = float("inf")
        if ref_via_tree is not None:
            via_pt = Point(via.x_mm, via.y_mm)
            for idx in ref_via_tree.query(via_pt.buffer(max_transition_via_dist_mm)):
                rv_idx = int(idx)
                if not {first, last} <= ref_via_spans[rv_idx]:
                    continue
                if ref_vias[rv_idx].net != ref_net_by_layer.get(first, "GND"):
                    continue
                rv = ref_vias[rv_idx]
                dist = math.hypot(rv.x_mm - via.x_mm, rv.y_mm - via.y_mm)
                if dist < nearest_dist:
                    nearest_dist = dist

        if nearest_dist <= max_transition_via_dist_mm:
            continue

        ref_layer_label = first
        stitching_net = ref_net_by_layer.get(ref_layer_label, "GND")
        ref_copper = ref_geom_by_layer.get(ref_layer_label)
        stitch_pt = _suggest_transition_stitching_via(
            via,
            ref_copper,
            obstacle_index,
            stitching_net,
            (via.start_layer, via.end_layer, *needed_layers),
        )
        effective_dist = (
            nearest_dist if math.isfinite(nearest_dist) else max_transition_via_dist_mm * 2.0
        )
        severity = round(1.5 + max(0.0, effective_dist - max_transition_via_dist_mm) * 0.4, 4)

        crossing = BoardReturnPathCrossing(
            net=via.net,
            layer=f"{via.start_layer}->{via.end_layer}",
            ref_layer=ref_layer_label,
            end_ref_layer=last,
            max_transition_via_dist_mm=max_transition_via_dist_mm,
            kind=ReturnPathIssueKind.LAYER_TRANSITION,
            start_mm=(via.x_mm, via.y_mm),
            end_mm=(via.x_mm, via.y_mm),
            length_mm=0.0,
            trace_width_mm=via.pad_mm,
            severity_score=severity,
            suggested_stitching_via_mm=stitch_pt,
            stitching_net=stitching_net,
            reference_layers_checked=tuple(sorted(needed_layers)),
            note=(
                f"High-speed via transition {via.start_layer}->{via.end_layer} has no "
                f"{stitching_net} return via within {max_transition_via_dist_mm:.1f} mm."
            ),
        )
        layer_transitions.append(crossing)
        all_crossings.append(crossing)

    all_crossings.sort(key=crossing_sort_key)
    layer_transitions.sort(key=crossing_sort_key)

    return BoardReturnPathReport(
        board_name=board.name,
        scanned_nets=target_nets,
        trace_results=trace_results,
        crossings=all_crossings,
        layer_transitions=layer_transitions,
        reference_layer_map=adj_map,
    )
