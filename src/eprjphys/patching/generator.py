"""Shapely-verified free-space additive layout patch generator.

Generates non-destructive `AdditivePatch` proposals for all four `PatchKind`s:
- `WIDEN_TRACE`: widen neckdown bottleneck traces within available clearance
- `ADD_THERMAL_VIA`: place thermal vias around hot pads / thermal hotspots
- `ADD_CURRENT_VIA`: place parallel current vias near overloaded layer transitions
- `ADD_STITCHING_VIA`: repair verified layer transitions on connected ground copper

Every candidate coordinate and width is snapped to the board mil grid BEFORE
Shapely collision verification against `KeepoutRegion`s (`REGION`), foreign-net
copper/pads/vias, and inner-plane antipad clearances. Uses per-layer
`shapely.STRtree` indices and prepared geometries (`shapely.prepare`) for fast
local bounding-box queries on dense multi-layer boards. Blocked candidates are
downgraded into non-destructive engineering advice (`DowngradedRecommendation`).
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from shapely import STRtree, linestrings, make_valid, points, prepare
from shapely.geometry import LineString, Point, Polygon, box
from shapely.geometry.base import BaseGeometry

from eprjphys.core.ir import (
    BoardGeometry,
    CopperPolygon,
    Pad,
    Point2D,
    TraceSegment,
    Via,
)
from eprjphys.core.net_classification import are_same_assigned_net, is_unassigned_net_name
from eprjphys.core.payload import (
    PREC_MM,
    hotspot_sort_key,
    quantize_float,
    thermal_hotspot_sort_key,
    truncate_top_n,
    via_sort_key,
)
from eprjphys.core.units import MIL_TO_MM
from eprjphys.patching.models import AdditivePatch, PatchKind
from eprjphys.patching.return_repair import plan_verified_returns
from eprjphys.solvers.return_path import (
    BoardReturnPathCrossing,
    adjacent_copper_layers,
    is_high_speed_net,
)


@dataclass(frozen=True, slots=True)
class IrDropHotspot:
    """Neckdown / high-current-density bottleneck candidate for trace widening."""

    net: str
    layer: str
    x_mm: float
    y_mm: float
    current_density_a_per_mm2: float
    ir_drop_mv: float = 0.0
    suggested_width_mm: float | None = None


@dataclass(frozen=True, slots=True)
class ThermalHotspot:
    """Board thermal hotspot candidate for thermal via placement."""

    layer: str
    x_mm: float
    y_mm: float
    temp_c: float
    temp_rise_c: float = 0.0
    refdes: str | None = None
    net: str | None = None


@dataclass(frozen=True, slots=True)
class OverloadedViaSpec:
    """Overloaded via transition candidate for parallel current via placement."""

    net: str
    x_mm: float
    y_mm: float
    start_layer: str
    end_layer: str
    current_a: float
    utilization_ratio: float
    drill_mm: float = 0.3
    pad_mm: float = 0.6


@dataclass(frozen=True, slots=True)
class PatchConstraints:
    """Manufacturing and clearance guardrails for additive patch pre-filtering."""

    clearance_mm: float = 0.15
    antipad_clearance_mm: float = 0.20
    allow_inner_plane_antipad: bool = True
    grid_snap_mil: float = 1.0
    widen_factor: float = 1.5
    # Target a generous low-resistance current density when widening a bottleneck trace
    # so IR drop is reduced decisively without false-alarming normal traces.
    widen_target_j_a_per_mm2: float | None = 30.0
    min_trace_width_mm: float = 0.15
    max_trace_width_mm: float = 3.0
    board_edge_clearance_mm: float = 0.25
    min_trace_widen_delta_mm: float = 0.05
    thermal_via_drill_mm: float = 0.30
    thermal_via_pad_mm: float = 0.60
    current_via_drill_mm: float = 0.30
    current_via_pad_mm: float = 0.60
    stitching_via_drill_mm: float = 0.25
    stitching_via_pad_mm: float = 0.50
    max_patches_per_kind: int = 10


@dataclass(frozen=True, slots=True)
class DowngradedRecommendation:
    """Text recommendation emitted when free-space pre-filtering blocks an edit."""

    candidate_id: str
    kind: PatchKind
    net: str
    layer: str
    x_mm: float
    y_mm: float
    blocking_reason: str
    advice: str

    def to_compact_dict(self, *, include_advice: bool = False) -> dict[str, Any]:
        """Return a canonical, quantized compact dict omitting redundant prose by default."""
        out: dict[str, Any] = {
            "candidate_id": self.candidate_id,
            "kind": self.kind.value,
            "net": self.net,
            "layer": self.layer,
            "x_mm": quantize_float(self.x_mm, PREC_MM) or 0.0,
            "y_mm": quantize_float(self.y_mm, PREC_MM) or 0.0,
            "blocking_reason": self.blocking_reason,
        }
        if include_advice and self.advice:
            out["advice"] = self.advice
        return out


@dataclass(slots=True)
class PatchGenerationResult:
    """Combined output of verified additive patches and downgraded advice."""

    patches: list[AdditivePatch] = field(default_factory=list)
    downgrade_advice: list[DowngradedRecommendation] = field(default_factory=list)

    def return_fixes(self) -> dict[str, AdditivePatch]:
        return {
            fid: p
            for p in self.patches
            if p.kind == PatchKind.ADD_STITCHING_VIA
            for fid in p.params.get("resolved_finding_ids", ())
        }

    def return_positions(self) -> dict[str, Point2D]:
        return {
            fid: (p.params["x_mm"], p.params["y_mm"]) for fid, p in self.return_fixes().items()
        }

    def compact_return_crossings(
        self, crossings: Sequence[BoardReturnPathCrossing]
    ) -> list[dict[str, Any]]:
        """Never attribute a different AC trial's gain to a repair coordinate."""
        fixes = self.return_fixes()
        rows = []
        for c in crossings:
            patch = fixes.get(c.finding_id)
            pos = (patch.params["x_mm"], patch.params["y_mm"]) if patch else None
            field = c.field_result
            if field.get("status") == "compared" and (
                not patch
                or pos != c.suggested_stitching_via_mm
                or patch.params["drill_mm"] != c.candidate_drill_mm
                or patch.params["pad_mm"] != c.candidate_pad_mm
            ):
                # The separate ground-return study retains its own trial and deltas.
                field = {
                    k: v
                    for k, v in field.items()
                    if k not in {"after", "via", "saved_loop_nh", "saved_transfer_mohm"}
                }
                field["status"] = "baseline_only"
            rows.append(
                {
                    "net": c.net,
                    "layer": c.layer,
                    "ref_layer": c.ref_layer,
                    "kind": c.kind.value,
                    "local_return": field or None,
                    "length_mm": quantize_float(c.length_mm, PREC_MM),
                    "suggested_stitching_via_mm": pos,
                }
            )
        return rows

    def to_compact_dict(
        self,
        *,
        top_n: int | None = None,
        include_prose: bool = False,
    ) -> dict[str, Any]:
        """Return bounded, canonical compact dict of patches and downgrade advice."""
        kept_p, omitted_p = truncate_top_n(self.patches, top_n)
        kept_d, omitted_d = truncate_top_n(self.downgrade_advice, top_n)
        out: dict[str, Any] = {
            "proposed_count": len(self.patches),
            "patches": [
                p.to_compact_dict(include_rationale=include_prose) for p in kept_p
            ],
        }
        if omitted_p:
            out["patches_omitted"] = omitted_p
        if self.downgrade_advice:
            out["downgrade_count"] = len(self.downgrade_advice)
            out["downgrade_advice"] = [
                d.to_compact_dict(include_advice=include_prose) for d in kept_d
            ]
        if omitted_d:
            out["downgrade_omitted"] = omitted_d
        return out


def snap_mm_to_mil_grid(value_mm: float, grid_snap_mil: float = 1.0) -> float:
    """Round a millimeter coordinate or dimension onto the board mil snap grid."""
    if grid_snap_mil <= 0.0:
        val = float(value_mm)
        return 0.0 if val == 0.0 else val
    mils = float(value_mm) / MIL_TO_MM
    snapped_mils = round(mils / grid_snap_mil) * grid_snap_mil
    snapped = round(snapped_mils * MIL_TO_MM, 6)
    return 0.0 if snapped == 0.0 else snapped


def snap_point_to_mil_grid(point_mm: Point2D, grid_snap_mil: float = 1.0) -> Point2D:
    return (
        snap_mm_to_mil_grid(point_mm[0], grid_snap_mil),
        snap_mm_to_mil_grid(point_mm[1], grid_snap_mil),
    )


def _clean_poly(
    exterior_mm: Sequence[Point2D],
    holes_mm: Sequence[Sequence[Point2D]] = (),
) -> BaseGeometry | None:
    if len(exterior_mm) < 3:
        return None
    valid_holes = [list(h) for h in holes_mm if len(h) >= 3]
    poly = Polygon(exterior_mm, valid_holes)
    if poly.is_empty:
        return None
    cleaned = poly if poly.is_valid else make_valid(poly)
    if cleaned.is_empty:
        return None
    prepare(cleaned)
    return cleaned


def _exterior_bbox(exterior_mm: Sequence[Point2D]) -> BaseGeometry | None:
    if len(exterior_mm) < 3:
        return None
    xs = [pt[0] for pt in exterior_mm]
    ys = [pt[1] for pt in exterior_mm]
    return box(min(xs), min(ys), max(xs), max(ys))


def _pad_box(pad: Pad) -> Polygon:
    hx = max(pad.width_mm / 2.0, 1.0e-4)
    hy = max(pad.height_mm / 2.0, 1.0e-4)
    return box(pad.x_mm - hx, pad.y_mm - hy, pad.x_mm + hx, pad.y_mm + hy)


def _is_global_layer(layer: str) -> bool:
    return layer.strip().lower() in {"all", "*", "multilayer"}


def _copper_layer_span(
    ordered_layers: list[str],
    start_layer: str | None = None,
    end_layer: str | None = None,
) -> list[str]:
    if not ordered_layers:
        layers = [name for name in (start_layer, end_layer) if name]
        return list(dict.fromkeys(layers)) or ["TopLayer"]
    if start_layer is None or end_layer is None:
        return ordered_layers
    if start_layer in ordered_layers and end_layer in ordered_layers:
        i0, i1 = ordered_layers.index(start_layer), ordered_layers.index(end_layer)
        lo, hi = (i0, i1) if i0 <= i1 else (i1, i0)
        return ordered_layers[lo : hi + 1]
    return ordered_layers


def _via_layer_range(via: Via, layer_idx: dict[str, int]) -> tuple[int, int] | None:
    i0 = layer_idx.get(via.start_layer)
    i1 = layer_idx.get(via.end_layer)
    if i0 is None or i1 is None:
        return None
    return (i0, i1) if i0 <= i1 else (i1, i0)


class _BoardSpatialIndex:
    """Per-layer `shapely.STRtree` index built once for O(log N) clearance checks."""

    def __init__(self, board: BoardGeometry) -> None:
        self.board = board
        self.ordered_layers: list[str] = [layer.name for layer in board.copper_layers()]
        self.layer_idx: dict[str, int] = {
            name: idx for idx, name in enumerate(self.ordered_layers)
        }
        self.outer_layers: set[str] = (
            {self.ordered_layers[0], self.ordered_layers[-1]}
            if len(self.ordered_layers) >= 2
            else set(self.ordered_layers)
        )
        self.adj_layers_map: dict[str, tuple[str, ...]] = adjacent_copper_layers(board)

        # Global via spatial index (point tree + exact Euclidean radius lookup).
        self._vias: list[Via] = list(board.vias)
        self._via_ranges: list[tuple[int, int] | None] = [
            _via_layer_range(v, self.layer_idx) for v in self._vias
        ]
        self._max_via_half_pad: float = max(
            (max(v.pad_mm / 2.0, 1.0e-4) for v in self._vias),
            default=0.0,
        )
        self._via_tree: STRtree | None = (
            STRtree(points([(v.x_mm, v.y_mm) for v in self._vias])) if self._vias else None
        )

        # Keepouts indexed per layer (plus a shared global-layer keepout tree).
        ko_by_layer: dict[str, list[BaseGeometry]] = defaultdict(list)
        ko_global: list[BaseGeometry] = []
        for ko in board.keepouts:
            cleaned = _clean_poly(ko.exterior_mm)
            if cleaned is None:
                continue
            if _is_global_layer(ko.layer):
                ko_global.append(cleaned)
            else:
                ko_by_layer[ko.layer].append(cleaned)
        self._ko_global_geoms: list[BaseGeometry] = ko_global
        self._ko_global_tree: STRtree | None = STRtree(ko_global) if ko_global else None
        self._ko_layer_geoms: dict[str, list[BaseGeometry]] = dict(ko_by_layer)
        self._ko_layer_trees: dict[str, STRtree] = {
            layer: STRtree(geoms) for layer, geoms in ko_by_layer.items()
        }

        # Traces indexed per layer as raw 2-point LineStrings (no eager .buffer()!).
        tr_lines: dict[str, list[LineString]] = defaultdict(list)
        tr_nets: dict[str, list[str]] = defaultdict(list)
        tr_half_w: dict[str, list[float]] = defaultdict(list)
        tr_max_hw: dict[str, float] = defaultdict(float)

        hs_lines: dict[str, list[LineString]] = defaultdict(list)
        hs_half_w: dict[str, list[float]] = defaultdict(list)
        hs_max_hw: dict[str, float] = defaultdict(float)

        tr_by_net_layer: dict[tuple[str, str], list[TraceSegment]] = defaultdict(list)
        tr_lines_by_net_layer: dict[tuple[str, str], list[LineString]] = defaultdict(list)

        hs_net_cache: dict[str, bool] = {}
        # Create GEOS segments in batches, keeping the original IR order for tree hits.
        usable = [
            tr
            for tr in board.traces
            if abs(tr.start_mm[0] - tr.end_mm[0]) > 1e-7
            or abs(tr.start_mm[1] - tr.end_mm[1]) > 1e-7
        ]
        segments = linestrings([(tr.start_mm, tr.end_mm) for tr in usable]) if usable else []
        for tr, line in zip(usable, segments, strict=True):
            hw = max(tr.width_mm / 2.0, 1.0e-4)
            layer = tr.layer
            tr_lines[layer].append(line)
            tr_nets[layer].append(tr.net)
            tr_half_w[layer].append(hw)
            if hw > tr_max_hw[layer]:
                tr_max_hw[layer] = hw

            key = (tr.net, layer)
            tr_by_net_layer[key].append(tr)
            tr_lines_by_net_layer[key].append(line)

            is_hs = hs_net_cache.get(tr.net)
            if is_hs is None:
                is_hs = is_high_speed_net(tr.net, board)
                hs_net_cache[tr.net] = is_hs
            if is_hs:
                hs_lines[layer].append(line)
                hs_half_w[layer].append(hw)
                if hw > hs_max_hw[layer]:
                    hs_max_hw[layer] = hw

        self._tr_lines: dict[str, list[LineString]] = dict(tr_lines)
        self._tr_nets: dict[str, list[str]] = dict(tr_nets)
        self._tr_half_w: dict[str, list[float]] = dict(tr_half_w)
        self._tr_max_hw: dict[str, float] = dict(tr_max_hw)
        self._tr_trees: dict[str, STRtree] = {
            layer: STRtree(lines) for layer, lines in tr_lines.items()
        }

        self._hs_lines: dict[str, list[LineString]] = dict(hs_lines)
        self._hs_half_w: dict[str, list[float]] = dict(hs_half_w)
        self._hs_max_hw: dict[str, float] = dict(hs_max_hw)
        self._hs_trees: dict[str, STRtree] = {
            layer: STRtree(lines) for layer, lines in hs_lines.items()
        }

        self._tr_by_net_layer: dict[tuple[str, str], list[TraceSegment]] = dict(tr_by_net_layer)
        self._tr_lines_by_net_layer: dict[tuple[str, str], list[LineString]] = dict(
            tr_lines_by_net_layer
        )
        self._tr_trees_by_net_layer: dict[tuple[str, str], STRtree] = {}

        # Pads indexed per layer + shared multilayer pads.
        pad_boxes: dict[str, list[Polygon]] = defaultdict(list)
        pad_nets: dict[str, list[str]] = defaultdict(list)
        pad_global_boxes: list[Polygon] = []
        pad_global_nets: list[str] = []
        self._same_net_layers: set[tuple[str, str]] = set(tr_by_net_layer.keys())

        for pad in board.pads:
            pbox = _pad_box(pad)
            if _is_global_layer(pad.layer):
                pad_global_boxes.append(pbox)
                pad_global_nets.append(pad.net)
                for lname in self.ordered_layers:
                    self._same_net_layers.add((pad.net, lname))
            else:
                pad_boxes[pad.layer].append(pbox)
                pad_nets[pad.layer].append(pad.net)
                self._same_net_layers.add((pad.net, pad.layer))

        self._pad_boxes: dict[str, list[Polygon]] = dict(pad_boxes)
        self._pad_nets: dict[str, list[str]] = dict(pad_nets)
        self._pad_trees: dict[str, STRtree] = {
            layer: STRtree(boxes) for layer, boxes in pad_boxes.items()
        }
        self._pad_global_boxes: list[Polygon] = pad_global_boxes
        self._pad_global_nets: list[str] = pad_global_nets
        self._pad_global_tree: STRtree | None = (
            STRtree(pad_global_boxes) if pad_global_boxes else None
        )

        # Copper polygons indexed by bounding box; full Polygon + prepare() computed lazily!
        poly_raw: dict[str, list[CopperPolygon]] = defaultdict(list)
        poly_bboxes: dict[str, list[BaseGeometry]] = defaultdict(list)
        for poly in board.polygons:
            bbox = _exterior_bbox(poly.exterior_mm)
            if bbox is None:
                continue
            poly_raw[poly.layer].append(poly)
            poly_bboxes[poly.layer].append(bbox)
            self._same_net_layers.add((poly.net, poly.layer))

        self._poly_raw: dict[str, list[CopperPolygon]] = dict(poly_raw)
        self._poly_cache: dict[str, list[BaseGeometry | None | bool]] = {
            layer: [False] * len(items) for layer, items in poly_raw.items()
        }
        self._poly_trees: dict[str, STRtree] = {
            layer: STRtree(bboxes) for layer, bboxes in poly_bboxes.items()
        }

        # Board outline polygon for board-edge DRC clearance checks
        self._outline_poly: BaseGeometry | None = None
        if board.outline is not None and len(board.outline.exterior_mm) >= 3:
            self._outline_poly = _clean_poly(board.outline.exterior_mm, board.outline.cutouts_mm)

    def collect_trace_chain(
        self,
        seed: TraceSegment,
        *,
        tol_mm: float = 0.025,
        width_tol_mm: float = 0.025,
        max_segments: int = 16,
    ) -> list[TraceSegment]:
        """Collect the continuous same-net, same-layer, same-width trace chain containing `seed`."""
        segs = self._tr_by_net_layer.get((seed.net, seed.layer), [])
        if not segs:
            return [seed]

        def _pt_near(a: Point2D, b: Point2D) -> bool:
            return math.hypot(a[0] - b[0], a[1] - b[1]) <= tol_mm

        def _key(tr: TraceSegment) -> tuple[str, str, Point2D, Point2D]:
            return (tr.net, tr.layer, tr.start_mm, tr.end_mm)

        # Keep only segments with matching width
        same_w = [
            tr for tr in segs if abs(tr.width_mm - seed.width_mm) <= width_tol_mm
        ]
        if not same_w:
            return [seed]

        chain: list[TraceSegment] = [seed]
        visited: set[tuple[str, str, Point2D, Point2D]] = {_key(seed)}

        # Walk forward from seed.end_mm and backward from seed.start_mm (stop at branches/junctions)
        for direction in ("forward", "backward"):
            curr_pt = seed.end_mm if direction == "forward" else seed.start_mm
            while len(chain) < max_segments:
                neighbors: list[tuple[TraceSegment, Point2D]] = []
                for tr in same_w:
                    k = _key(tr)
                    if k in visited:
                        continue
                    if _pt_near(tr.start_mm, curr_pt):
                        neighbors.append((tr, tr.end_mm))
                    elif _pt_near(tr.end_mm, curr_pt):
                        neighbors.append((tr, tr.start_mm))
                # Stop at T-junctions or dead ends so we only widen a single continuous trace run
                if len(neighbors) != 1:
                    break
                nxt, nxt_pt = neighbors[0]
                visited.add(_key(nxt))
                if direction == "forward":
                    chain.append(nxt)
                else:
                    chain.insert(0, nxt)
                curr_pt = nxt_pt
        return chain

    def violates_board_edge_clearance(
        self,
        geom: BaseGeometry,
        edge_clearance_mm: float,
    ) -> bool:
        if self._outline_poly is None or edge_clearance_mm <= 0.0:
            return False
        shrunk = self._outline_poly.buffer(-edge_clearance_mm)
        if shrunk.is_empty:
            return False
        return not shrunk.contains(geom)

    def _get_poly_geom(self, layer: str, idx: int) -> BaseGeometry | None:
        cache = self._poly_cache[layer]
        cached = cache[idx]
        if cached is not False:
            return cached  # type: ignore[return-value]
        raw = self._poly_raw[layer][idx]
        geom = _clean_poly(raw.exterior_mm, raw.holes_mm)
        cache[idx] = geom
        return geom

    def _via_spans(self, via_idx: int, layer: str) -> bool:
        via = self._vias[via_idx]
        if via.start_layer == layer or via.end_layer == layer:
            return True
        span = self._via_ranges[via_idx]
        l_idx = self.layer_idx.get(layer)
        if span is not None and l_idx is not None:
            return span[0] <= l_idx <= span[1]
        return True

    def intersects_keepout(self, layer: str, geom: BaseGeometry) -> bool:
        if self._ko_global_tree is not None and len(
            self._ko_global_tree.query(geom, predicate="intersects")
        ) > 0:
            return True
        tree = self._ko_layer_trees.get(layer)
        return tree is not None and len(tree.query(geom, predicate="intersects")) > 0

    def intersects_foreign_non_poly(
        self,
        layer: str,
        target_net: str,
        geom: BaseGeometry,
        *,
        skip_vias: bool = False,
    ) -> bool:
        # 1. Foreign traces on `layer` (exact distance to unbuffered LineString).
        tr_tree = self._tr_trees.get(layer)
        if tr_tree is not None:
            max_hw = self._tr_max_hw[layer]
            hits = tr_tree.query(geom, predicate="dwithin", distance=max_hw + 1e-9)
            if len(hits) > 0:
                lines = self._tr_lines[layer]
                nets = self._tr_nets[layer]
                hws = self._tr_half_w[layer]
                for idx in hits:
                    i = int(idx)
                    if are_same_assigned_net(nets[i], target_net):
                        continue
                    if geom.distance(lines[i]) <= hws[i] + 1.0e-9:
                        return True

        # 2. Foreign pads on `layer` or multilayer.
        pad_tree = self._pad_trees.get(layer)
        if pad_tree is not None:
            hits = pad_tree.query(geom, predicate="intersects")
            if len(hits) > 0:
                nets = self._pad_nets[layer]
                for idx in hits:
                    if not are_same_assigned_net(nets[int(idx)], target_net):
                        return True

        if self._pad_global_tree is not None:
            hits = self._pad_global_tree.query(geom, predicate="intersects")
            if len(hits) > 0:
                for idx in hits:
                    if not are_same_assigned_net(self._pad_global_nets[int(idx)], target_net):
                        return True

        # 3. Foreign vias spanning `layer`.
        if not skip_vias and self._via_tree is not None:
            hits = self._via_tree.query(
                geom, predicate="dwithin", distance=self._max_via_half_pad + 1e-9
            )
            if len(hits) > 0:
                for idx in hits:
                    i = int(idx)
                    via = self._vias[i]
                    if are_same_assigned_net(via.net, target_net) or not self._via_spans(i, layer):
                        continue
                    half_pad = max(via.pad_mm / 2.0, 1.0e-4)
                    if geom.distance(self._via_tree.geometries[i]) <= half_pad + 1.0e-9:
                        return True

        return False

    def intersects_foreign_polygon(self, layer: str, target_net: str, geom: BaseGeometry) -> bool:
        poly_tree = self._poly_trees.get(layer)
        if poly_tree is None:
            return False
        hits = poly_tree.query(geom)
        if len(hits) == 0:
            return False
        raw_polys = self._poly_raw[layer]
        for idx in hits:
            i = int(idx)
            if are_same_assigned_net(raw_polys[i].net, target_net):
                continue
            poly_geom = self._get_poly_geom(layer, i)
            if poly_geom is not None and poly_geom.intersects(geom):
                return True
        return False

    def intersects_adjacent_hs_trace(self, inner_layer: str, antipad_geom: BaseGeometry) -> bool:
        for adj_layer in self.adj_layers_map.get(inner_layer, ()):
            hs_tree = self._hs_trees.get(adj_layer)
            if hs_tree is None:
                continue
            max_hw = self._hs_max_hw[adj_layer]
            search = antipad_geom.buffer(max_hw) if max_hw > 0.0 else antipad_geom
            hits = hs_tree.query(search)
            if len(hits) == 0:
                continue
            lines = self._hs_lines[adj_layer]
            hws = self._hs_half_w[adj_layer]
            for idx in hits:
                i = int(idx)
                if antipad_geom.distance(lines[i]) <= hws[i] + 1.0e-9:
                    return True
        return False

    def check_existing_via_spacing(
        self,
        x_mm: float,
        y_mm: float,
        net: str,
        pad_mm: float,
        clearance_mm: float,
    ) -> tuple[bool, str]:
        if self._via_tree is None:
            return True, "ok"
        max_r = self._max_via_half_pad + pad_mm / 2.0 + clearance_mm + 1.0e-4
        search = box(x_mm - max_r, y_mm - max_r, x_mm + max_r, y_mm + max_r)
        hits = self._via_tree.query(search)
        for idx in hits:
            existing = self._vias[int(idx)]
            min_center_dist = (existing.pad_mm + pad_mm) / 2.0 + clearance_mm
            if math.hypot(existing.x_mm - x_mm, existing.y_mm - y_mm) < min_center_dist - 1.0e-6:
                reason = (
                    "foreign_via_clearance"
                    if not are_same_assigned_net(existing.net, net)
                    else "existing_same_net_via_overlap"
                )
                return False, reason
        return True, "ok"

    def point_on_same_net_copper(
        self, net: str, layer: str, pt: Point, *, allow_unmodelled: bool = False
    ) -> bool:
        if (net, layer) not in self._same_net_layers:
            return allow_unmodelled

        poly_tree = self._poly_trees.get(layer)
        if poly_tree is not None:
            raw_polys = self._poly_raw[layer]
            for idx in poly_tree.query(pt):
                i = int(idx)
                if not are_same_assigned_net(raw_polys[i].net, net):
                    continue
                poly_geom = self._get_poly_geom(layer, i)
                if poly_geom is not None and poly_geom.covers(pt):
                    return True

        tr_tree = self._tr_trees.get(layer)
        if tr_tree is not None:
            radius = self._tr_max_hw[layer] + 1e-9
            lines = self._tr_lines[layer]
            nets = self._tr_nets[layer]
            hws = self._tr_half_w[layer]
            for idx in tr_tree.query(pt, predicate="dwithin", distance=radius):
                i = int(idx)
                if are_same_assigned_net(nets[i], net) and pt.distance(lines[i]) <= hws[i] + 1.0e-9:
                    return True

        pad_tree = self._pad_trees.get(layer)
        if pad_tree is not None:
            nets = self._pad_nets[layer]
            for idx in pad_tree.query(pt, predicate="intersects"):
                if are_same_assigned_net(nets[int(idx)], net):
                    return True

        if self._pad_global_tree is not None:
            for idx in self._pad_global_tree.query(pt, predicate="intersects"):
                if are_same_assigned_net(self._pad_global_nets[int(idx)], net):
                    return True

        return False

    def find_nearest_trace(
        self,
        net: str,
        layer: str,
        x_mm: float,
        y_mm: float,
        max_search_dist_mm: float = 5.0,
    ) -> TraceSegment | None:
        key = (net, layer)
        traces = self._tr_by_net_layer.get(key)
        if not traces:
            return None
        tree = self._tr_trees_by_net_layer.get(key)
        if tree is None:
            tree = STRtree(self._tr_lines_by_net_layer[key])
            self._tr_trees_by_net_layer[key] = tree
        pt = Point(x_mm, y_mm)
        search = box(
            x_mm - max_search_dist_mm,
            y_mm - max_search_dist_mm,
            x_mm + max_search_dist_mm,
            y_mm + max_search_dist_mm,
        )
        hits = tree.query(search)
        if len(hits) == 0:
            return None
        lines = self._tr_lines_by_net_layer[key]
        best: TraceSegment | None = None
        best_key: tuple[float, float, float, float, float, float] | None = None
        for idx in hits:
            i = int(idx)
            dist = float(lines[i].distance(pt))
            if dist > max_search_dist_mm:
                continue
            tr = traces[i]
            cand_key = (
                round(dist, 6),
                round(tr.width_mm, 4),
                round(tr.start_mm[0], 4),
                round(tr.start_mm[1], 4),
                round(tr.end_mm[0], 4),
                round(tr.end_mm[1], 4),
            )
            if best_key is None or cand_key < best_key:
                best_key = cand_key
                best = tr
        return best


def _check_via_free_space(
    index: _BoardSpatialIndex,
    *,
    x_mm: float,
    y_mm: float,
    net: str,
    pad_mm: float,
    layers: Sequence[str],
    constraints: PatchConstraints,
    placed_vias: Sequence[tuple[float, float, float]] = (),
) -> tuple[bool, str]:
    """Verify snapped via against keepouts, foreign copper, inner antipads, and via spacing."""
    outer_layers = index.outer_layers if len(index.ordered_layers) >= 2 else set(layers)

    ok_v, via_reason = index.check_existing_via_spacing(
        x_mm, y_mm, net, pad_mm, constraints.clearance_mm
    )
    if not ok_v:
        return False, via_reason

    for px, py, p_pad in placed_vias:
        min_center_dist = (p_pad + pad_mm) / 2.0 + constraints.clearance_mm
        if math.hypot(px - x_mm, py - y_mm) < min_center_dist - 1.0e-6:
            return False, "candidate_via_overlap"

    pt = Point(x_mm, y_mm)
    annular_clearance_geom = pt.buffer(pad_mm / 2.0 + constraints.clearance_mm)
    antipad_geom = pt.buffer(pad_mm / 2.0 + constraints.antipad_clearance_mm)

    for layer in layers:
        if index.intersects_keepout(layer, annular_clearance_geom):
            return False, f"keepout_region:{layer}"

        is_inner = layer not in outer_layers
        check_geom = antipad_geom if is_inner else annular_clearance_geom
        if index.intersects_foreign_non_poly(layer, net, check_geom):
            return False, (
                f"inner_plane_antipad_conflict:{layer}"
                if is_inner
                else f"foreign_copper_clearance:{layer}"
            )

        if is_inner and constraints.allow_inner_plane_antipad:
            if (
                index.intersects_foreign_polygon(layer, net, antipad_geom)
                and index.intersects_adjacent_hs_trace(layer, antipad_geom)
            ):
                return False, f"inner_plane_antipad_return_path:{layer}"
        elif index.intersects_foreign_polygon(layer, net, annular_clearance_geom):
            return False, f"foreign_copper_clearance:{layer}"

    return True, "ok"


def _check_widen_trace_free_space(
    index: _BoardSpatialIndex,
    trace: TraceSegment,
    new_width_mm: float,
    constraints: PatchConstraints,
) -> tuple[bool, str]:
    """Verify full swept widened trace `buffer(w'/2)` on both sides against obstacles."""
    seg = LineString([trace.start_mm, trace.end_mm])
    if seg.length <= 1.0e-6:
        return False, "degenerate_trace"

    if new_width_mm < constraints.min_trace_width_mm - 1.0e-6:
        return False, "below_min_trace_width_rule"
    if new_width_mm > constraints.max_trace_width_mm + 1.0e-6:
        return False, "exceeds_max_trace_width_rule"

    orig_body = seg.buffer(max(trace.width_mm, 0.05) / 2.0, cap_style="round")
    trace_body = seg.buffer(new_width_mm / 2.0, cap_style="round")
    if (
        not index.violates_board_edge_clearance(orig_body, constraints.board_edge_clearance_mm)
        and index.violates_board_edge_clearance(trace_body, constraints.board_edge_clearance_mm)
    ):
        return False, f"board_edge_clearance:{trace.layer}"

    swept = seg.buffer(new_width_mm / 2.0 + constraints.clearance_mm, cap_style="round")

    if index.intersects_keepout(trace.layer, swept):
        return False, f"keepout_region:{trace.layer}"

    if index.intersects_foreign_non_poly(trace.layer, trace.net, swept):
        return False, f"foreign_copper_clearance:{trace.layer}"

    if index.intersects_foreign_polygon(trace.layer, trace.net, swept):
        return False, f"foreign_copper_clearance:{trace.layer}"

    return True, "ok"


def verify_patch_clearance(
    board: BoardGeometry,
    patch: AdditivePatch,
    constraints: PatchConstraints | None = None,
) -> tuple[bool, str]:
    """Independently verify whether `patch` satisfies Shapely free-space clearance rules."""
    cfg = constraints or PatchConstraints()
    index = _BoardSpatialIndex(board)
    if is_unassigned_net_name(patch.net):
        return False, "unassigned_net"
    if patch.kind == PatchKind.FIT_MLCC:
        from eprjphys.patching.virtual_apply import apply_patches_to_geometry

        _, check = apply_patches_to_geometry(board, [patch])
        if check.skipped_patches:
            return False, check.skipped_patches[0][1]
        return True, "ok"
    if patch.kind == PatchKind.WIDEN_TRACE:
        start = tuple(patch.params["start_mm"])
        end = tuple(patch.params["end_mm"])
        target_w = float(patch.params["target_width_mm"])
        pseudo = TraceSegment(
            net=patch.net,
            layer=patch.layer,
            start_mm=(float(start[0]), float(start[1])),
            end_mm=(float(end[0]), float(end[1])),
            width_mm=float(patch.params.get("original_width_mm", target_w)),
        )
        return _check_widen_trace_free_space(index, pseudo, target_w, cfg)

    x_mm = float(patch.params["x_mm"])
    y_mm = float(patch.params["y_mm"])
    pad_mm = float(patch.params.get("pad_mm", cfg.thermal_via_pad_mm))
    layers = _copper_layer_span(
        index.ordered_layers,
        start_layer=patch.params.get("start_layer"),
        end_layer=patch.params.get("end_layer"),
    )
    return _check_via_free_space(
        index,
        x_mm=x_mm,
        y_mm=y_mm,
        net=patch.net,
        pad_mm=pad_mm,
        layers=layers,
        constraints=cfg,
    )


def _ring_candidates(
    center: Point2D,
    radii_mm: Sequence[float],
    angles: int = 12,
) -> list[Point2D]:
    pts: list[Point2D] = []
    step = (2.0 * math.pi) / float(max(angles, 4))
    for radius in radii_mm:
        for k in range(max(angles, 4)):
            angle = k * step
            pts.append((center[0] + radius * math.cos(angle), center[1] + radius * math.sin(angle)))
    return pts


def _score_via_candidate(
    index: _BoardSpatialIndex,
    *,
    x_mm: float,
    y_mm: float,
    anchor_mm: Point2D,
    net: str,
    pad_mm: float,
    check_layers: Sequence[str],
    connect_layers: Sequence[str],
    constraints: PatchConstraints,
    kind: PatchKind,
    ideal_radius_mm: float = 0.0,
) -> tuple[float, dict[str, Any]]:
    """Score an unobstructed via site by copper overlap and clearance.

    Higher score is better. Evaluates:
    1. Dual-layer / multi-layer same-net copper overlap (minimizes stub R and L).
    2. Extra parasitic clearance margin beyond DRC (minimizes via-to-foreign-net C_p).
    3. Spreading resistance for thermal and current vias.
    """
    pt = Point(x_mm, y_mm)
    # Preserve the legacy scoring of unmodelled power/thermal layers. A
    # stitching contact, however, must have evidence on each distinct layer.
    stitching = kind == PatchKind.ADD_STITCHING_VIA
    copper_hits = sum(
        index.point_on_same_net_copper(net, layer, pt, allow_unmodelled=not stitching)
        for layer in (dict.fromkeys(connect_layers) if stitching else connect_layers)
    )
    needed = 2 if stitching else min(2, len(connect_layers))
    dual_copper = bool(connect_layers) and copper_hits >= needed

    # Check extra 0.25 mm margin beyond minimum DRC clearance to reduce parasitic coupling C_p.
    margin_geom = pt.buffer(pad_mm / 2.0 + constraints.clearance_mm + 0.25)
    margin_clean_layers = 0
    for layer in check_layers:
        if not index.intersects_foreign_non_poly(layer, net, margin_geom):
            margin_clean_layers += 1
    parasitic_margin_ratio = (
        margin_clean_layers / float(len(check_layers)) if check_layers else 1.0
    )

    dist_mm = math.hypot(x_mm - anchor_mm[0], y_mm - anchor_mm[1])
    score = 0.0
    meta: dict[str, Any] = {
        "dual_layer_copper": dual_copper,
        "copper_layers_hit": copper_hits,
        "parasitic_margin_ratio": round(parasitic_margin_ratio, 3),
        "dist_mm": round(dist_mm, 3),
    }

    if kind == PatchKind.ADD_CURRENT_VIA:
        # Prefer dual-layer copper overlap + optimal parallel pitch (avoids current crowding
        # when placed too close while keeping sheet spreading resistance low) + low C_p margin.
        score += 60.0 if dual_copper else (20.0 * copper_hits)
        score += 18.0 * parasitic_margin_ratio
        pitch_err = abs(dist_mm - ideal_radius_mm)
        score -= 12.0 * pitch_err + 4.0 * dist_mm
        # Approximate spreading + barrel resistance reduction factor for parallel via.
        est_r_red_pct = round(
            min(48.0, (42.0 if dual_copper else 24.0) / (1.0 + 0.15 * dist_mm)), 1
        )
        meta["est_r_reduction_pct"] = est_r_red_pct
    elif kind == PatchKind.ADD_STITCHING_VIA:
        # Separate SI-study suggestions only. Ordinary repairs use the geodesic planner.
        score = (55.0 if dual_copper else 0.0) + 22.0 * parasitic_margin_ratio
    else:
        # ADD_THERMAL_VIA: maximize top/bottom copper spreader overlap & minimize spreading R_th.
        score += 50.0 if dual_copper else (18.0 * copper_hits)
        score += 12.0 * parasitic_margin_ratio
        score -= 14.0 * math.log1p(dist_mm / max(pad_mm * 0.5, 0.15))

    meta["rc_score"] = round(score, 2)
    return score, meta


def _select_best_via_candidate(
    index: _BoardSpatialIndex,
    *,
    candidates: Sequence[Point2D],
    anchor_mm: Point2D,
    net: str,
    pad_mm: float,
    check_layers: Sequence[str],
    connect_layers: Sequence[str],
    constraints: PatchConstraints,
    placed_vias: Sequence[tuple[float, float, float]],
    kind: PatchKind,
    ideal_radius_mm: float = 0.0,
) -> tuple[Point2D | None, dict[str, Any], str]:
    """Filter all candidates by Shapely DRC clearance and choose the optimal R/L/C site."""
    seen: set[Point2D] = set()
    best_pt: Point2D | None = None
    best_score = -math.inf
    best_meta: dict[str, Any] = {}
    last_reason = "no_free_space"

    for raw_pt in candidates:
        snapped = snap_point_to_mil_grid(raw_pt, constraints.grid_snap_mil)
        if snapped in seen:
            continue
        seen.add(snapped)
        ok, reason = _check_via_free_space(
            index,
            x_mm=snapped[0],
            y_mm=snapped[1],
            net=net,
            pad_mm=pad_mm,
            layers=check_layers,
            constraints=constraints,
            placed_vias=placed_vias,
        )
        if not ok:
            last_reason = reason
            continue

        score, meta = _score_via_candidate(
            index,
            x_mm=snapped[0],
            y_mm=snapped[1],
            anchor_mm=anchor_mm,
            net=net,
            pad_mm=pad_mm,
            check_layers=check_layers,
            connect_layers=connect_layers,
            constraints=constraints,
            kind=kind,
            ideal_radius_mm=ideal_radius_mm,
        )
        if best_pt is None or score > best_score + 1.0e-9:
            best_pt = snapped
            best_score = score
            best_meta = meta

    return best_pt, best_meta, last_reason


def _resolve_thermal_net(
    board: BoardGeometry,
    hotspot: ThermalHotspot,
    pads_by_ref: dict[str, list[Pad]],
    default_gnd: str,
) -> str:
    if hotspot.net is not None:
        return hotspot.net
    if hotspot.refdes:
        ref_pads = pads_by_ref.get(hotspot.refdes)
        if ref_pads:
            nearest = min(
                ref_pads,
                key=lambda p: (
                    round(math.hypot(p.x_mm - hotspot.x_mm, p.y_mm - hotspot.y_mm), 6),
                    p.refdes,
                    p.pin,
                    p.net,
                    round(p.x_mm, 4),
                    round(p.y_mm, 4),
                ),
            )
            return nearest.net
    return default_gnd


def generate_additive_patches(
    board: BoardGeometry,
    *,
    ir_hotspots: Sequence[IrDropHotspot] = (),
    thermal_hotspots: Sequence[ThermalHotspot] = (),
    overloaded_vias: Sequence[OverloadedViaSpec] = (),
    return_path_crossings: Sequence[BoardReturnPathCrossing] = (),
    constraints: PatchConstraints | None = None,
) -> PatchGenerationResult:
    """Generate Shapely-verified additive patches across all 4 kinds with downgrade advice."""
    cfg = constraints or PatchConstraints()
    index = _BoardSpatialIndex(board)
    patches: list[AdditivePatch] = []
    downgrades: list[DowngradedRecommendation] = []
    placed_vias: list[tuple[float, float, float]] = []
    widened_traces: set[tuple[str, str, Point2D, Point2D]] = set()

    pads_by_ref: dict[str, list[Pad]] = defaultdict(list)
    for pad in board.pads:
        if pad.refdes:
            pads_by_ref[pad.refdes].append(pad)
    default_gnd = next(
        (net_name for net_name, info in sorted(board.nets.items()) if info.is_ground),
        "GND",
    )

    # 1. WIDEN_TRACE from IR-Drop neckdown hotspots (ranked by |J| descending).
    ranked_ir = sorted(ir_hotspots, key=hotspot_sort_key)
    widen_count = 0
    for idx, hs in enumerate(ranked_ir, start=1):
        if widen_count >= cfg.max_patches_per_kind:
            break
        if is_unassigned_net_name(hs.net):
            continue
        trace = index.find_nearest_trace(hs.net, hs.layer, hs.x_mm, hs.y_mm)
        if trace is None:
            downgrades.append(
                DowngradedRecommendation(
                    candidate_id=f"widen_{idx:02d}",
                    kind=PatchKind.WIDEN_TRACE,
                    net=hs.net,
                    layer=hs.layer,
                    x_mm=quantize_float(hs.x_mm, PREC_MM) or 0.0,
                    y_mm=quantize_float(hs.y_mm, PREC_MM) or 0.0,
                    blocking_reason="no_matching_trace",
                    advice=(
                        f"No modifiable trace segment near ({hs.x_mm:.2f}, {hs.y_mm:.2f}) mm "
                        f"on {hs.net}/{hs.layer}; consider thickening copper pour or weight."
                    ),
                )
            )
            continue

        trace_key = (trace.net, trace.layer, trace.start_mm, trace.end_mm)
        if trace_key in widened_traces:
            continue

        # Collect the full continuous trace chain so we widen the whole route, not one stub segment
        chain = index.collect_trace_chain(trace)
        chain_keys = [(t.net, t.layer, t.start_mm, t.end_mm) for t in chain]
        if any(k in widened_traces for k in chain_keys):
            continue

        if hs.suggested_width_mm is not None:
            desired = min(
                max(hs.suggested_width_mm, cfg.min_trace_width_mm),
                cfg.max_trace_width_mm,
            )
        else:
            desired = trace.width_mm * cfg.widen_factor
            target_j = cfg.widen_target_j_a_per_mm2
            if target_j and hs.current_density_a_per_mm2 > target_j:
                # Same current through a wider strip: J scales with 1 / width.
                desired = max(desired, trace.width_mm * hs.current_density_a_per_mm2 / target_j)
            desired = min(max(desired, cfg.min_trace_width_mm), cfg.max_trace_width_mm)
        span_w = desired - trace.width_mm
        trial_widths = [
            snap_mm_to_mil_grid(desired, cfg.grid_snap_mil),
            snap_mm_to_mil_grid(trace.width_mm + 0.65 * span_w, cfg.grid_snap_mil),
            snap_mm_to_mil_grid(trace.width_mm + 0.35 * span_w, cfg.grid_snap_mil),
        ]
        unique_widths: list[float] = []
        for w in trial_widths:
            if (
                w >= max(trace.width_mm + cfg.min_trace_widen_delta_mm, cfg.min_trace_width_mm)
                and w <= cfg.max_trace_width_mm + 1.0e-6
                and w not in unique_widths
            ):
                unique_widths.append(w)

        accepted_width: float | None = None
        accepted_chain: list[TraceSegment] = chain
        last_reason = "insufficient_widen_delta"
        for cand_w in unique_widths:
            # Prefer widening the entire chain; if a far segment hits DRC, fall back to seed
            all_ok = True
            for seg_item in chain:
                ok_s, reason_s = _check_widen_trace_free_space(index, seg_item, cand_w, cfg)
                if not ok_s:
                    all_ok = False
                    last_reason = reason_s
                    break
            if all_ok:
                accepted_width = cand_w
                accepted_chain = chain
                break
            ok_seed, reason_seed = _check_widen_trace_free_space(index, trace, cand_w, cfg)
            if ok_seed:
                # Collect maximal contiguous DRC-safe sub-chain containing `trace`
                safe_chain = [
                    seg_item
                    for seg_item in chain
                    if _check_widen_trace_free_space(index, seg_item, cand_w, cfg)[0]
                ]
                accepted_width = cand_w
                accepted_chain = safe_chain or [trace]
                break
            last_reason = reason_seed

        if accepted_width is not None:
            for seg_item in accepted_chain:
                widened_traces.add(
                    (seg_item.net, seg_item.layer, seg_item.start_mm, seg_item.end_mm)
                )
            widen_count += 1
            snapped_start = snap_point_to_mil_grid(accepted_chain[0].start_mm, cfg.grid_snap_mil)
            snapped_end = snap_point_to_mil_grid(accepted_chain[-1].end_mm, cfg.grid_snap_mil)
            snapped_segments = [
                [
                    snap_point_to_mil_grid(seg_item.start_mm, cfg.grid_snap_mil),
                    snap_point_to_mil_grid(seg_item.end_mm, cfg.grid_snap_mil),
                ]
                for seg_item in accepted_chain
            ]
            patches.append(
                AdditivePatch(
                    patch_id=f"p_widen_{widen_count:02d}",
                    kind=PatchKind.WIDEN_TRACE,
                    net=trace.net,
                    layer=trace.layer,
                    params={
                        "start_mm": snapped_start,
                        "end_mm": snapped_end,
                        "segments_mm": snapped_segments,
                        "segment_count": len(snapped_segments),
                        "original_width_mm": quantize_float(trace.width_mm, PREC_MM) or 0.0,
                        "target_width_mm": accepted_width,
                    },
                    rationale=(
                        f"Widen bottleneck trace on {trace.net} ({trace.layer}) from "
                        f"{trace.width_mm:.2f} mm to {accepted_width:.2f} mm "
                        f"(|J|={hs.current_density_a_per_mm2:.1f} A/mm^2)."
                    ),
                    fallback_advice=(
                        f"If DRC blocks trace widening on {trace.net}/{trace.layer}, "
                        "increase copper weight (e.g. 2 oz) or parallel-route on an adjacent plane."
                    ),
                )
            )
        else:
            downgrades.append(
                DowngradedRecommendation(
                    candidate_id=f"widen_{idx:02d}",
                    kind=PatchKind.WIDEN_TRACE,
                    net=trace.net,
                    layer=trace.layer,
                    x_mm=quantize_float(hs.x_mm, PREC_MM) or 0.0,
                    y_mm=quantize_float(hs.y_mm, PREC_MM) or 0.0,
                    blocking_reason=last_reason,
                    advice=(
                        f"Cannot widen {trace.net} trace on {trace.layer} at "
                        f"({hs.x_mm:.2f}, {hs.y_mm:.2f}) mm ({last_reason}); "
                        "increase copper weight to 2 oz or add a parallel power pour/layer."
                    ),
                )
            )

    # 2. ADD_THERMAL_VIA from thermal hotspots (ranked by temp_c descending).
    ranked_th = sorted(thermal_hotspots, key=thermal_hotspot_sort_key)
    all_copper_layers = _copper_layer_span(index.ordered_layers)
    thermal_count = 0
    for idx, hs in enumerate(ranked_th, start=1):
        if thermal_count >= cfg.max_patches_per_kind:
            break
        net = _resolve_thermal_net(board, hs, pads_by_ref, default_gnd)
        if is_unassigned_net_name(net):
            downgrades.append(
                DowngradedRecommendation(
                    candidate_id=f"tvia_{idx:02d}",
                    kind=PatchKind.ADD_THERMAL_VIA,
                    net=net or "",
                    layer=hs.layer,
                    x_mm=hs.x_mm,
                    y_mm=hs.y_mm,
                    blocking_reason="unassigned_net",
                    advice="Assign a net to the hot pad before adding thermal vias.",
                )
            )
            continue
        candidates = [
            (hs.x_mm, hs.y_mm),
            *_ring_candidates((hs.x_mm, hs.y_mm), (0.8, 1.2, 1.6, 2.0)),
        ]

        chosen, chosen_meta, last_reason = _select_best_via_candidate(
            index,
            candidates=candidates,
            anchor_mm=(hs.x_mm, hs.y_mm),
            net=net,
            pad_mm=cfg.thermal_via_pad_mm,
            check_layers=all_copper_layers,
            connect_layers=[all_copper_layers[0], all_copper_layers[-1]],
            constraints=cfg,
            placed_vias=placed_vias,
            kind=PatchKind.ADD_THERMAL_VIA,
        )

        if chosen is not None:
            thermal_count += 1
            placed_vias.append((chosen[0], chosen[1], cfg.thermal_via_pad_mm))
            tvia_params: dict[str, Any] = {
                "x_mm": chosen[0],
                "y_mm": chosen[1],
                "drill_mm": quantize_float(cfg.thermal_via_drill_mm, PREC_MM) or 0.0,
                "pad_mm": quantize_float(cfg.thermal_via_pad_mm, PREC_MM) or 0.0,
                "start_layer": all_copper_layers[0],
                "end_layer": all_copper_layers[-1],
                "rc_score": chosen_meta.get("rc_score", 0.0),
                "dual_layer_copper": bool(chosen_meta.get("dual_layer_copper", False)),
            }
            if hs.refdes:
                tvia_params["refdes"] = hs.refdes
            patches.append(
                AdditivePatch(
                    patch_id=f"p_tvia_{thermal_count:02d}",
                    kind=PatchKind.ADD_THERMAL_VIA,
                    net=net,
                    layer=hs.layer,
                    params=tvia_params,
                    rationale=(
                        f"Add thermal via on {net} near hot spot ({hs.temp_c:.1f} C) "
                        f"at ({chosen[0]:.2f}, {chosen[1]:.2f}) mm to lower through-plane R_th."
                    ),
                    fallback_advice=(
                        f"Thermal via blocked near {hs.refdes or hs.layer}; expand top/bottom "
                        "copper heat-spreader area or attach a thermal pad/heatsink."
                    ),
                )
            )
        else:
            downgrades.append(
                DowngradedRecommendation(
                    candidate_id=f"tvia_{idx:02d}",
                    kind=PatchKind.ADD_THERMAL_VIA,
                    net=net,
                    layer=hs.layer,
                    x_mm=quantize_float(hs.x_mm, PREC_MM) or 0.0,
                    y_mm=quantize_float(hs.y_mm, PREC_MM) or 0.0,
                    blocking_reason=last_reason,
                    advice=(
                        f"No free via site around thermal hotspot "
                        f"({hs.x_mm:.2f}, {hs.y_mm:.2f}) mm ({last_reason}); "
                        "widen copper heat-spreader or add chassis thermal pad."
                    ),
                )
            )

    # 3. ADD_CURRENT_VIA from overloaded vias (ranked by utilization descending).
    ranked_vias = sorted(overloaded_vias, key=via_sort_key)
    current_via_count = 0
    for idx, ov in enumerate(ranked_vias, start=1):
        if current_via_count >= cfg.max_patches_per_kind:
            break
        if is_unassigned_net_name(ov.net):
            continue
        span_layers = _copper_layer_span(index.ordered_layers, ov.start_layer, ov.end_layer)
        pad_mm = max(cfg.current_via_pad_mm, ov.pad_mm)
        drill_mm = max(cfg.current_via_drill_mm, ov.drill_mm)
        min_r = pad_mm + cfg.clearance_mm + 0.15
        candidates = _ring_candidates(
            (ov.x_mm, ov.y_mm),
            (min_r, min_r + 0.4, min_r + 0.8, min_r + 1.2),
        )

        chosen, chosen_meta, last_reason = _select_best_via_candidate(
            index,
            candidates=candidates,
            anchor_mm=(ov.x_mm, ov.y_mm),
            net=ov.net,
            pad_mm=pad_mm,
            check_layers=span_layers,
            connect_layers=[ov.start_layer, ov.end_layer],
            constraints=cfg,
            placed_vias=placed_vias,
            kind=PatchKind.ADD_CURRENT_VIA,
            ideal_radius_mm=min_r + 0.35,
        )
        if chosen is not None:
            current_via_count += 1
            placed_vias.append((chosen[0], chosen[1], pad_mm))
            est_red = chosen_meta.get("est_r_reduction_pct", 0.0)
            patches.append(
                AdditivePatch(
                    patch_id=f"p_cvia_{current_via_count:02d}",
                    kind=PatchKind.ADD_CURRENT_VIA,
                    net=ov.net,
                    layer=f"{ov.start_layer}->{ov.end_layer}",
                    params={
                        "x_mm": chosen[0],
                        "y_mm": chosen[1],
                        "drill_mm": quantize_float(drill_mm, PREC_MM) or 0.0,
                        "pad_mm": quantize_float(pad_mm, PREC_MM) or 0.0,
                        "start_layer": ov.start_layer,
                        "end_layer": ov.end_layer,
                        "rc_score": chosen_meta.get("rc_score", 0.0),
                        "dual_layer_copper": bool(chosen_meta.get("dual_layer_copper", False)),
                        "est_r_reduction_pct": est_red,
                    },
                    rationale=(
                        f"Add DRC-safe RC-optimized parallel current via on {ov.net} "
                        f"({ov.start_layer}->{ov.end_layer}) near overloaded via "
                        f"({ov.current_a:.2f} A, {ov.utilization_ratio * 100:.0f}% util, "
                        f"est. ΔR -{est_red:.0f}%)."
                    ),
                    fallback_advice=(
                        f"Parallel current via blocked near ({ov.x_mm:.2f}, {ov.y_mm:.2f}) mm; "
                        "enlarge via drill/plating or relocate layer transition to open copper."
                    ),
                )
            )
        else:
            downgrades.append(
                DowngradedRecommendation(
                    candidate_id=f"cvia_{idx:02d}",
                    kind=PatchKind.ADD_CURRENT_VIA,
                    net=ov.net,
                    layer=f"{ov.start_layer}->{ov.end_layer}",
                    x_mm=quantize_float(ov.x_mm, PREC_MM) or 0.0,
                    y_mm=quantize_float(ov.y_mm, PREC_MM) or 0.0,
                    blocking_reason=last_reason,
                    advice=(
                        f"Cannot place parallel current via for overloaded {ov.net} via at "
                        f"({ov.x_mm:.2f}, {ov.y_mm:.2f}) mm ({last_reason}); "
                        "increase barrel plating/drill or split current across another zone."
                    ),
                )
            )

    # 4. Only forward-verified repairs belong in the automatic stitching list.
    if return_path_crossings:
        rules = board.design_rules
        # Include the native editor's drill and annular minima before checking geometry.
        drill = max(
            cfg.stitching_via_drill_mm,
            (rules.min_via_drill_mm if rules else None) or 0,
            4 * MIL_TO_MM,
        )
        pad = max(
            cfg.stitching_via_pad_mm,
            (rules.min_via_pad_mm if rules else None) or 0,
            drill + 4 * MIL_TO_MM,
        )
        clearance = max(cfg.clearance_mm, (rules.min_clearance_mm if rules else None) or 0)
        stitch_cfg = replace(
            cfg,
            clearance_mm=clearance,
            antipad_clearance_mm=max(clearance, cfg.antipad_clearance_mm),
        )

        def clear(net: str, xy: Point2D) -> bool:
            return _check_via_free_space(
                index,
                x_mm=xy[0],
                y_mm=xy[1],
                net=net,
                pad_mm=pad,
                layers=all_copper_layers,
                constraints=stitch_cfg,
                placed_vias=placed_vias,
            )[0]

        if 0 < drill < pad:
            patches.extend(
                plan_verified_returns(
                    board,
                    return_path_crossings,
                    size=(pad, drill),
                    clearance=clearance,
                    edge=cfg.board_edge_clearance_mm,
                    snap=lambda x, y: snap_point_to_mil_grid((x, y), cfg.grid_snap_mil),
                    clear=clear,
                    max_count=cfg.max_patches_per_kind,
                )
            )

    return PatchGenerationResult(patches=patches, downgrade_advice=downgrades)


def signal_patches(board, study, constraints=None):
    """Read-only SI candidates. Keep clearance and both copper contacts mandatory."""
    cfg = constraints or PatchConstraints()
    index = _BoardSpatialIndex(board)
    patches = []
    occupied = []
    layers = [layer.name for layer in board.copper_layers()]
    ground = next((n for n, v in board.nets.items() if v.is_ground), None)
    for row in study.get("single_ended", []):
        target = row.get("suggested_width_mm")
        if (
            not target
            or row["passed"]
            or not row.get("accuracy", {}).get("level", "").startswith("field_2d")
        ):
            continue
        trace = index.find_nearest_trace(row["net"], row["layer"], *row["worst_point_mm"])
        if not trace or not trace.width_mm < target <= cfg.max_trace_width_mm:
            continue
        if _check_widen_trace_free_space(index, trace, target, cfg)[0]:
            patches.append(
                AdditivePatch(
                    f"si_width_{len(patches)}",
                    PatchKind.WIDEN_TRACE,
                    trace.net,
                    trace.layer,
                    dict(
                        start_mm=trace.start_mm,
                        end_mm=trace.end_mm,
                        original_width_mm=trace.width_mm,
                        target_width_mm=target,
                    ),
                    "High field-solved impedance. Recheck impedance and coupling after widening.",
                )
            )
    for row in study.get("segments", []):
        if (
            not ground
            or not row["warning"]
            or len(layers) < 2
            or len(occupied) >= cfg.max_patches_per_kind
        ):
            continue
        anchor = tuple((a + b) / 2 for a, b in zip(row["start_mm"], row["end_mm"], strict=True))
        chosen, meta, _ = _select_best_via_candidate(
            index,
            candidates=list(_ring_candidates(anchor, (0.5, 0.9, 1.3))),
            anchor_mm=anchor,
            net=ground,
            pad_mm=cfg.stitching_via_pad_mm,
            check_layers=layers,
            connect_layers=[layers[0], layers[-1]],
            constraints=cfg,
            placed_vias=occupied,
            kind=PatchKind.ADD_STITCHING_VIA,
        )
        if chosen and meta.get("dual_layer_copper"):
            occupied.append((*chosen, cfg.stitching_via_pad_mm))
            patches.append(
                AdditivePatch(
                    f"si_stitch_{len(patches)}",
                    PatchKind.ADD_STITCHING_VIA,
                    ground,
                    layers[0],
                    dict(
                        x_mm=chosen[0],
                        y_mm=chosen[1],
                        drill_mm=cfg.stitching_via_drill_mm,
                        pad_mm=cfg.stitching_via_pad_mm,
                        start_layer=layers[0],
                        end_layer=layers[-1],
                        signal_net=row["victim"],
                    ),
                    "Increase separation first. Evaluate this ground stitch.",
                )
            )
    return [p.to_compact_dict(include_rationale=True) for p in patches]
