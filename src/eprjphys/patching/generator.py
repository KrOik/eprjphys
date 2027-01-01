"""Shapely-verified free-space additive layout patch generator.

Generates non-destructive `AdditivePatch` proposals:
- `WIDEN_TRACE`: widen traces symmetrically when possible
- `SHOVE_TRACE`: retain terminal joins while shifting toward the free side
- `ADD_COPPER_STRAP`: reinforce a verified throat between two copper banks
- `ADD_THERMAL_VIA`: place thermal vias around hot pads / thermal hotspots
- `ADD_CURRENT_VIA`: place parallel current vias near overloaded layer transitions
- `ADD_STITCHING_VIA`: repair verified layer transitions on connected ground copper

Snap requested widths and via positions before clearance checks. Preserve
exact route offsets and original pad anchors; rounding them for display can
break connectivity or consume the last clearance margin. Check against
`KeepoutRegion`s (`REGION`), foreign-net copper/pads/vias, and inner-plane
antipad clearances. Uses per-layer
`shapely.STRtree` indices and prepared geometries (`shapely.prepare`) for fast
local bounding-box queries on dense multi-layer boards. Blocked candidates are
downgraded into non-destructive engineering advice (`DowngradedRecommendation`).
"""

from __future__ import annotations

import math
import threading
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field, replace
from typing import Any

import numpy as np
from shapely import STRtree, clip_by_rect, from_wkb, linestrings, make_valid, points, prepare
from shapely import box as boxes_vec
from shapely.geometry import LineString, Point, Polygon, box
from shapely.geometry.base import BaseGeometry

from eprjphys.core.dc_precheck import EnvelopePolicy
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
from eprjphys.core.pcb_geometry import via_layer_range
from eprjphys.core.telemetry import get_telemetry_tracker
from eprjphys.core.units import MIL_TO_MM
from eprjphys.patching.copper_routes import strap_patch, widen_patch
from eprjphys.patching.corridor import Feature, Scene, pad_shape
from eprjphys.patching.line_edits import is_line_plan, parse_routes
from eprjphys.patching.models import AdditivePatch, PatchKind, widening_disabled
from eprjphys.patching.return_repair import plan_verified_returns
from eprjphys.solvers.layout_copper import get_clean_board_polygons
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
    hole_clearance_mm: float = 0.0
    antipad_clearance_mm: float = 0.20
    allow_inner_plane_antipad: bool = True
    grid_snap_mil: float = 1.0
    widen_factor: float = 1.5
    # Target a generous low-resistance current density when widening a bottleneck trace
    # so IR drop is reduced decisively without false-alarming normal traces.
    widen_target_j_a_per_mm2: float | None = 30.0
    default_trace_width_mm: float | None = None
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
    j_error_a_mm2: float | None = None
    via_target_temp_rise_c: float | None = None

    def effective_hole_clearance_mm(self) -> float:
        """Return explicit hole_clearance_mm if positive, otherwise fall back to clearance_mm."""
        return (
            float(self.hole_clearance_mm)
            if self.hole_clearance_mm > 0.0
            else float(self.clearance_mm)
        )

    def to_envelope_policy(self, *, max_trace_rise_c: float = 20.0) -> EnvelopePolicy:
        """Build an EnvelopePolicy reflecting j_error_a_mm2 and via_target_temp_rise_c."""
        return EnvelopePolicy(
            max_trace_rise_c=max_trace_rise_c,
            max_via_rise_c=(
                float(self.via_target_temp_rise_c)
                if self.via_target_temp_rise_c is not None
                else 10.0
            ),
            max_density_a_mm2=self.j_error_a_mm2,
        )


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
        return {fid: (p.params["x_mm"], p.params["y_mm"]) for fid, p in self.return_fixes().items()}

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
                    "merged_count": c.merged_count,
                    "antipad_vias": [asdict(v) for v in c.antipad_vias],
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
            "patches": [p.to_compact_dict(include_rationale=include_prose) for p in kept_p],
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


def _keepout_blocks_via(prohibit_types: Sequence[str]) -> bool:
    return not prohibit_types or any(
        t.strip().upper() in {"VIA", "VIAS", "ALL", "*"} for t in prohibit_types
    )


def _pad_true_geom(pad: Pad) -> BaseGeometry:
    if pad.copper_polygons:
        parts: list[BaseGeometry] = []
        for item in pad.copper_polygons:
            if hasattr(item, "exterior_mm"):
                g = _clean_poly(item.exterior_mm, getattr(item, "holes_mm", ()))
            elif isinstance(item, (list, tuple)) and len(item) >= 3:
                g = _clean_poly(item)
            else:
                g = None
            if g is not None:
                parts.append(g)
        if parts:
            if len(parts) == 1:
                return parts[0]
            from shapely import union_all

            merged = union_all(parts)
            if not merged.is_empty:
                prepare(merged)
                return merged
    return pad_shape(pad)


def _is_global_layer(layer: str) -> bool:
    return layer.strip().lower().replace("-", "").replace(" ", "") in {
        "all", "*", "multilayer", "alllayers"
    }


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


class _BoardSpatialIndex:
    """Per-layer `shapely.STRtree` index built once for O(log N) clearance checks."""

    def __init__(self, board: BoardGeometry) -> None:
        self.board = board
        self.ordered_layers: list[str] = [layer.name for layer in board.copper_layers()]
        self.layer_idx: dict[str, int] = {name: idx for idx, name in enumerate(self.ordered_layers)}
        self.outer_layers: set[str] = (
            {self.ordered_layers[0], self.ordered_layers[-1]}
            if len(self.ordered_layers) >= 2
            else set(self.ordered_layers)
        )
        self.adj_layers_map: dict[str, tuple[str, ...]] = adjacent_copper_layers(board)

        # Global via spatial index (point tree + exact Euclidean radius lookup).
        self._vias: list[Via] = list(board.vias)
        self._via_ranges: list[tuple[int, int] | None] = [
            via_layer_range(v, self.layer_idx, board=board) for v in self._vias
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
            if not _keepout_blocks_via(ko.prohibit_types):
                continue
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

        tr_by_net_layer: dict[tuple[str, str], list[TraceSegment]] = defaultdict(list)
        tr_lines_by_net_layer: dict[tuple[str, str], list[LineString]] = defaultdict(list)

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

        self._tr_lines: dict[str, list[LineString]] = dict(tr_lines)
        self._tr_nets: dict[str, list[str]] = dict(tr_nets)
        self._tr_half_w: dict[str, list[float]] = dict(tr_half_w)
        self._tr_max_hw: dict[str, float] = dict(tr_max_hw)
        self._tr_trees: dict[str, STRtree | None] = {}

        self._hs_net_cache: dict[str, bool] = {}
        self._hs_lines: dict[str, list[LineString]] = {}
        self._hs_half_w: dict[str, list[float]] = {}
        self._hs_max_hw: dict[str, float] = {}
        self._hs_trees: dict[str, STRtree | None] = {}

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

        if board.pads:
            has_custom = any(bool(p.copper_polygons) for p in board.pads)
            if not has_custom:
                px = np.asarray([p.x_mm for p in board.pads], dtype=float)
                py = np.asarray([p.y_mm for p in board.pads], dtype=float)
                phx = np.maximum(
                    np.asarray([p.width_mm * 0.5 for p in board.pads], dtype=float), 1e-4
                )
                phy = np.maximum(
                    np.asarray([p.height_mm * 0.5 for p in board.pads], dtype=float), 1e-4
                )
                all_pboxes = boxes_vec(px - phx, py - phy, px + phx, py + phy).tolist()
            else:
                all_pboxes = [_pad_true_geom(p) for p in board.pads]
            for pad, pbox in zip(board.pads, all_pboxes, strict=True):
                if len({getattr(p, "layer", pad.layer) for p in pad.copper_polygons}) > 1:
                    # Asymmetric pad stacks have a distinct land on each layer.
                    # Projecting the union onto all layers can short or float a via.
                    for lname in self.ordered_layers or [pad.layer]:
                        parts = tuple(
                            p for p in pad.copper_polygons
                            if getattr(p, "layer", pad.layer) == lname
                            or _is_global_layer(getattr(p, "layer", pad.layer))
                        )
                        if parts:
                            land = _pad_true_geom(replace(pad, copper_polygons=parts))
                            pad_boxes[lname].append(land)
                            pad_nets[lname].append(pad.net)
                            self._same_net_layers.add((pad.net, lname))
                    continue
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
        self._pad_trees: dict[str, STRtree | None] = {}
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
        self._shrunk_outline_cache: dict[float, BaseGeometry] = {}
        if board.outline is not None and len(board.outline.exterior_mm) >= 3:
            self._outline_poly = _clean_poly(board.outline.exterior_mm, board.outline.cutouts_mm)
            if self._outline_poly is not None and not self._outline_poly.is_empty:
                prepare(self._outline_poly)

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
        same_w = [tr for tr in segs if abs(tr.width_mm - seed.width_mm) <= width_tol_mm]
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
        if self._outline_poly is None:
            return False
        if not self._outline_poly.covers(geom):
            return True
        if edge_clearance_mm <= 0.0:
            return False
        key = round(float(edge_clearance_mm), 6)
        shrunk = self._shrunk_outline_cache.get(key)
        if shrunk is None:
            shrunk = self._outline_poly.buffer(-edge_clearance_mm)
            if not shrunk.is_empty:
                prepare(shrunk)
            self._shrunk_outline_cache[key] = shrunk
        if shrunk.is_empty:
            return True
        return not shrunk.covers(geom)

    def _get_poly_geom(self, layer: str, idx: int) -> BaseGeometry | None:
        cache = self._poly_cache[layer]
        cached = cache[idx]
        if cached is not False:
            return cached  # type: ignore[return-value]
        raw = self._poly_raw[layer][idx]
        wkb_map = get_clean_board_polygons(self.board)
        raw_wkb = wkb_map.get(id(raw)) if wkb_map is not None else None
        geom = (
            from_wkb(raw_wkb) if raw_wkb is not None else _clean_poly(raw.exterior_mm, raw.holes_mm)
        )
        if geom is not None and not geom.is_empty:
            prepare(geom)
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
        if (
            self._ko_global_tree is not None
            and len(self._ko_global_tree.query(geom, predicate="intersects")) > 0
        ):
            return True
        tree = self._ko_layer_trees.get(layer)
        return tree is not None and len(tree.query(geom, predicate="intersects")) > 0

    def _get_tr_tree(self, layer: str) -> STRtree | None:
        if layer not in self._tr_trees:
            lines = self._tr_lines.get(layer)
            self._tr_trees[layer] = STRtree(lines) if lines else None
        return self._tr_trees[layer]

    def _get_pad_tree(self, layer: str) -> STRtree | None:
        if layer not in self._pad_trees:
            boxes_l = self._pad_boxes.get(layer)
            self._pad_trees[layer] = STRtree(boxes_l) if boxes_l else None
        return self._pad_trees[layer]

    def _get_hs_tree(self, layer: str) -> STRtree | None:
        if layer not in self._hs_trees:
            lines = self._tr_lines.get(layer, ())
            nets = self._tr_nets.get(layer, ())
            hws = self._tr_half_w.get(layer, ())
            hs_l: list[LineString] = []
            hs_hw: list[float] = []
            max_h = 0.0
            for ln, nt, hw in zip(lines, nets, hws, strict=True):
                flag = self._hs_net_cache.get(nt)
                if flag is None:
                    flag = is_high_speed_net(nt, self.board)
                    self._hs_net_cache[nt] = flag
                if flag:
                    hs_l.append(ln)
                    hs_hw.append(hw)
                    if hw > max_h:
                        max_h = hw
            self._hs_lines[layer] = hs_l
            self._hs_half_w[layer] = hs_hw
            self._hs_max_hw[layer] = max_h
            self._hs_trees[layer] = STRtree(hs_l) if hs_l else None
        return self._hs_trees[layer]

    def intersects_foreign_non_poly(
        self,
        layer: str,
        target_net: str,
        geom: BaseGeometry,
        *,
        skip_vias: bool = False,
    ) -> bool:
        # 1. Foreign traces on `layer` (exact distance to unbuffered LineString).
        tr_tree = self._get_tr_tree(layer)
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
        pad_tree = self._get_pad_tree(layer)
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
            hs_tree = self._get_hs_tree(adj_layer)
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
        *,
        drill_mm: float = 0.0,
        hole_clearance_mm: float | None = None,
    ) -> tuple[bool, str]:
        if self._via_tree is None:
            return True, "ok"
        eff_clr = max(clearance_mm, hole_clearance_mm or 0.0)
        max_r = self._max_via_half_pad + pad_mm / 2.0 + eff_clr + 1.0e-4
        search = box(x_mm - max_r, y_mm - max_r, x_mm + max_r, y_mm + max_r)
        hits = self._via_tree.query(search)
        for idx in hits:
            existing = self._vias[int(idx)]
            min_center_dist = (existing.pad_mm + pad_mm) / 2.0 + clearance_mm
            if hole_clearance_mm is not None and drill_mm > 0.0 and existing.drill_mm > 0.0:
                min_center_dist = max(
                    min_center_dist,
                    (existing.drill_mm + drill_mm) / 2.0 + hole_clearance_mm,
                )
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

        tr_tree = self._get_tr_tree(layer)
        if tr_tree is not None:
            radius = self._tr_max_hw[layer] + 1e-9
            lines = self._tr_lines[layer]
            nets = self._tr_nets[layer]
            hws = self._tr_half_w[layer]
            for idx in tr_tree.query(pt, predicate="dwithin", distance=radius):
                i = int(idx)
                if are_same_assigned_net(nets[i], net) and pt.distance(lines[i]) <= hws[i] + 1.0e-9:
                    return True

        pad_tree = self._get_pad_tree(layer)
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

    def could_have_narrow_throat(
        self, net: str, layer: str, xy: Point2D, max_width_mm: float
    ) -> bool:
        """Fast necessary condition for `strap_patch`: `xy` must be within 0.12 mm of
        same-net copper on `layer` AND not buried deep inside a wide solid pour of radius
        `>= max_width_mm / 2` (where every cross-section has width `>= max_width_mm`).
        """
        if (net, layer) not in self._same_net_layers:
            return False
        x, y = xy
        pt = Point(x, y)
        probe_box = box(x - 0.13, y - 0.13, x + 0.13, y + 0.13)
        half_max = max(0.01, max_width_mm * 0.5)
        near_any = False

        poly_tree = self._poly_trees.get(layer)
        if poly_tree is not None:
            raw_polys = self._poly_raw[layer]
            test_disk = None
            for idx in poly_tree.query(probe_box):
                i = int(idx)
                if not are_same_assigned_net(raw_polys[i].net, net):
                    continue
                poly_geom = self._get_poly_geom(layer, i)
                if poly_geom is None:
                    continue
                local_p = clip_by_rect(
                    poly_geom,
                    x - half_max - 0.15,
                    y - half_max - 0.15,
                    x + half_max + 0.15,
                    y + half_max + 0.15,
                )
                if local_p.is_empty:
                    continue
                if local_p.distance(pt) <= 0.12 + 1e-6:
                    near_any = True
                    if test_disk is None:
                        test_disk = pt.buffer(half_max, quad_segs=4)
                    if local_p.covers(test_disk):
                        return False

        if not near_any:
            tr_tree = self._get_tr_tree(layer)
            if tr_tree is not None:
                max_hw = self._tr_max_hw[layer]
                lines = self._tr_lines[layer]
                nets = self._tr_nets[layer]
                hws = self._tr_half_w[layer]
                for idx in tr_tree.query(pt, predicate="dwithin", distance=max_hw + 0.13):
                    i = int(idx)
                    if are_same_assigned_net(nets[i], net) and (
                        pt.distance(lines[i]) <= hws[i] + 0.12 + 1e-6
                    ):
                        near_any = True
                        break
        if not near_any:
            pad_tree = self._get_pad_tree(layer)
            if pad_tree is not None:
                nets = self._pad_nets[layer]
                boxes_l = self._pad_boxes[layer]
                for idx in pad_tree.query(probe_box):
                    i = int(idx)
                    if are_same_assigned_net(nets[i], net) and boxes_l[i].distance(pt) <= 0.121:
                        near_any = True
                        break
        if not near_any and self._pad_global_tree is not None:
            for idx in self._pad_global_tree.query(probe_box):
                i = int(idx)
                if (
                    are_same_assigned_net(self._pad_global_nets[i], net)
                    and self._pad_global_boxes[i].distance(pt) <= 0.121
                ):
                    near_any = True
                    break
        return near_any


_CACHE_LOCK = threading.RLock()
_BOARD_INDEX_CACHE: list[tuple[tuple[Any, ...], BoardGeometry, _BoardSpatialIndex]] = []
_BOARD_SCENE_CACHE: list[tuple[tuple[Any, ...], BoardGeometry, PatchConstraints, Scene]] = []
_RETURN_PATCH_CACHE: list[tuple[tuple[Any, ...], BoardGeometry, list[AdditivePatch]]] = []
_RAIL_BASE_PATCH_CACHE: list[tuple[tuple[Any, ...], BoardGeometry, Any]] = []


def _board_cache_sig(board: BoardGeometry) -> tuple[Any, ...]:
    return (
        id(board),
        board.outline,
        board.design_rules,
        len(board.traces),
        id(board.traces[0]) if board.traces else 0,
        id(board.traces[-1]) if board.traces else 0,
        len(board.pads),
        id(board.pads[0]) if board.pads else 0,
        id(board.pads[-1]) if board.pads else 0,
        len(board.vias),
        id(board.vias[0]) if board.vias else 0,
        id(board.vias[-1]) if board.vias else 0,
        len(board.polygons),
        id(board.polygons[0]) if board.polygons else 0,
        id(board.polygons[-1]) if board.polygons else 0,
        len(board.keepouts),
        id(board.keepouts[0]) if board.keepouts else 0,
        id(board.keepouts[-1]) if board.keepouts else 0,
    )


def _get_cached_spatial_index(board: BoardGeometry) -> _BoardSpatialIndex:
    if len(board.traces) + len(board.pads) + len(board.vias) < 512:
        return _BoardSpatialIndex(board)
    sig = _board_cache_sig(board)
    with _CACHE_LOCK:
        for c_sig, c_board, c_idx in _BOARD_INDEX_CACHE:
            if c_sig == sig and c_board is board:
                return c_idx
    idx = _BoardSpatialIndex(board)
    with _CACHE_LOCK:
        for c_sig, c_board, c_idx in _BOARD_INDEX_CACHE:
            if c_sig == sig and c_board is board:
                return c_idx
        if len(_BOARD_INDEX_CACHE) >= 4:
            _BOARD_INDEX_CACHE.pop(0)
        _BOARD_INDEX_CACHE.append((sig, board, idx))
    return idx


def _get_cached_scene(board: BoardGeometry, cfg: PatchConstraints) -> Scene:
    if len(board.traces) + len(board.pads) + len(board.vias) < 512:
        return Scene(board, cfg)
    sig = _board_cache_sig(board)
    with _CACHE_LOCK:
        for c_sig, c_board, c_cfg, c_scene in _BOARD_SCENE_CACHE:
            if c_sig == sig and c_board is board and c_cfg == cfg:
                return c_scene
    sc = Scene(board, cfg)
    with _CACHE_LOCK:
        for c_sig, c_board, c_cfg, c_scene in _BOARD_SCENE_CACHE:
            if c_sig == sig and c_board is board and c_cfg == cfg:
                return c_scene
        if len(_BOARD_SCENE_CACHE) >= 4:
            _BOARD_SCENE_CACHE.pop(0)
        _BOARD_SCENE_CACHE.append((sig, board, cfg, sc))
    return sc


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
    drill_mm: float = 0.0,
    extra_lines_by_layer: dict[str, list[tuple[LineString, str, float]]] | None = None,
) -> tuple[bool, str]:
    """Verify snapped via against board outline, keepouts, foreign copper, antipads, and spacing."""
    pt = Point(x_mm, y_mm)
    via_pad_geom = pt.buffer(max(pad_mm, drill_mm, 1.0e-4) / 2.0)
    if index.violates_board_edge_clearance(via_pad_geom, constraints.board_edge_clearance_mm):
        return False, "board_edge_clearance"

    outer_layers = index.outer_layers if len(index.ordered_layers) >= 2 else set(layers)
    hole_clr = constraints.hole_clearance_mm if constraints.hole_clearance_mm > 0.0 else None

    ok_v, via_reason = index.check_existing_via_spacing(
        x_mm,
        y_mm,
        net,
        pad_mm,
        constraints.clearance_mm,
        drill_mm=drill_mm,
        hole_clearance_mm=hole_clr,
    )
    if not ok_v:
        return False, via_reason

    for px, py, p_pad in placed_vias:
        min_center_dist = (p_pad + pad_mm) / 2.0 + constraints.clearance_mm
        if hole_clr is not None and drill_mm > 0.0:
            min_center_dist = max(min_center_dist, drill_mm + hole_clr)
        if math.hypot(px - x_mm, py - y_mm) < min_center_dist - 1.0e-6:
            return False, "candidate_via_overlap"

    keepout_r = pad_mm / 2.0 + constraints.clearance_mm
    if hole_clr is not None and drill_mm > 0.0:
        keepout_r = max(keepout_r, drill_mm / 2.0 + hole_clr)
    annular_clearance_geom = pt.buffer(keepout_r)
    antipad_geom = pt.buffer(max(keepout_r, pad_mm / 2.0 + constraints.antipad_clearance_mm))

    for layer in layers:
        if index.intersects_keepout(layer, via_pad_geom):
            return False, f"keepout_region:{layer}"

        is_inner = layer not in outer_layers
        check_geom = antipad_geom if is_inner else annular_clearance_geom
        if extra_lines_by_layer:
            for e_ln, e_net, e_hw in extra_lines_by_layer.get(layer, ()):
                if not are_same_assigned_net(e_net, net) and (
                    check_geom.distance(e_ln) <= e_hw + 1.0e-9
                ):
                    return False, (
                        f"inner_plane_antipad_conflict:{layer}"
                        if is_inner
                        else f"foreign_copper_clearance:{layer}"
                    )
        if index.intersects_foreign_non_poly(layer, net, check_geom):
            return False, (
                f"inner_plane_antipad_conflict:{layer}"
                if is_inner
                else f"foreign_copper_clearance:{layer}"
            )

        if is_inner and constraints.allow_inner_plane_antipad:
            if index.intersects_foreign_polygon(
                layer, net, antipad_geom
            ) and index.intersects_adjacent_hs_trace(layer, antipad_geom):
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
    """Centered baseline with the exact same rules as the asymmetric planner."""
    reason = Scene(index.board, constraints).centered(trace, new_width_mm)
    return (False, reason) if reason else (True, "ok")


def _parse_pad_via_stubs(
    patch: AdditivePatch,
    x_mm: float,
    y_mm: float,
    via_layers: Sequence[str],
) -> tuple[list[TraceSegment], str | None]:
    """Parse and validate `ADD_PAD_VIA` stub segments matching `_apply_add_via` rules."""
    params = patch.params
    raw_pts = params.get("stub_points_mm")
    raw_w = params.get("stub_width_mm")
    stub_layer = params.get("stub_layer")
    if isinstance(raw_w, bool):
        stub_w = None
    else:
        try:
            stub_w = float(raw_w) if raw_w is not None else None
        except (TypeError, ValueError):
            stub_w = None
    endpoint_layers = {via_layers[0], via_layers[-1]} if via_layers else set()
    if (
        not isinstance(raw_pts, (list, tuple))
        or len(raw_pts) not in (2, 3)
        or stub_w is None
        or not math.isfinite(stub_w)
        or not (0.2 <= stub_w <= 0.4)
        or not isinstance(stub_layer, str)
        or stub_layer not in endpoint_layers
    ):
        return [], "invalid_stub"

    points: list[Point2D] = []
    for pt in raw_pts:
        if not isinstance(pt, (list, tuple)) or len(pt) != 2:
            return [], "invalid_stub"
        if isinstance(pt[0], bool) or isinstance(pt[1], bool):
            return [], "invalid_stub"
        try:
            px, py = float(pt[0]), float(pt[1])
        except (TypeError, ValueError):
            return [], "invalid_stub"
        if not (math.isfinite(px) and math.isfinite(py)):
            return [], "invalid_stub"
        points.append((px, py))

    if math.dist(points[-1], (x_mm, y_mm)) > 1e-5:
        return [], "invalid_stub"

    segments: list[TraceSegment] = []
    for a, b in zip(points[:-1], points[1:], strict=True):
        dx, dy = abs(b[0] - a[0]), abs(b[1] - a[1])
        if max(dx, dy) < 1e-6 or min(dx, dy, abs(dx - dy)) > 1e-5:
            return [], "invalid_stub"
        segments.append(TraceSegment(patch.net, stub_layer, a, b, stub_w))
    return segments, None


def verify_patch_clearance(
    board: BoardGeometry,
    patch: AdditivePatch,
    constraints: PatchConstraints | None = None,
) -> tuple[bool, str]:
    """Independently verify whether `patch` satisfies Shapely free-space clearance rules."""
    cfg = constraints or PatchConstraints()
    if is_unassigned_net_name(patch.net):
        return False, "unassigned_net"
    if is_line_plan(patch):
        try:
            Scene(board, constraints, params=patch.params).validate(parse_routes(patch))
        except (TypeError, ValueError) as exc:
            return False, str(exc)
        return True, "ok"
    if patch.kind == PatchKind.FIT_MLCC:
        from eprjphys.patching.virtual_apply import apply_patches_to_geometry

        _, check = apply_patches_to_geometry(board, [patch])
        if check.skipped_patches:
            return False, check.skipped_patches[0][1]
        return True, "ok"
    index = _get_cached_spatial_index(board)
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
    drill_mm = float(patch.params.get("drill_mm", cfg.thermal_via_drill_mm))
    layers = _copper_layer_span(
        index.ordered_layers,
        start_layer=patch.params.get("start_layer"),
        end_layer=patch.params.get("end_layer"),
    )
    ok_space, space_reason = _check_via_free_space(
        index,
        x_mm=x_mm,
        y_mm=y_mm,
        net=patch.net,
        pad_mm=pad_mm,
        layers=layers,
        constraints=cfg,
        drill_mm=drill_mm,
    )
    if not ok_space:
        return False, space_reason
    if patch.kind == PatchKind.ADD_PAD_VIA:
        stub_segs, stub_err = _parse_pad_via_stubs(patch, x_mm, y_mm, layers)
        if stub_err is not None:
            return False, stub_err
        scene = _get_cached_scene(board, cfg)
        for seg in stub_segs:
            stub_reason = scene.centered(seg, seg.width_mm)
            if stub_reason:
                return False, stub_reason
    if patch.kind == PatchKind.ADD_THERMAL_VIA:
        pt = Point(x_mm, y_mm)
        anchor_ly = patch.layer if patch.layer and "->" not in patch.layer else None
        if anchor_ly and (patch.net, anchor_ly) in index._same_net_layers:
            if not index.point_on_same_net_copper(
                patch.net, anchor_ly, pt, allow_unmodelled=False
            ):
                return False, f"no_same_net_copper:{anchor_ly}"
        elif any((patch.net, ly) in index._same_net_layers for ly in layers) and not any(
            index.point_on_same_net_copper(patch.net, ly, pt, allow_unmodelled=False)
            for ly in layers
        ):
            return False, "no_same_net_copper"
    return True, "ok"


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
    extra_lines_by_layer: dict[str, list[tuple[LineString, str, float]]] | None = None,
) -> tuple[float, dict[str, Any]]:
    """Score an unobstructed via site by copper overlap and clearance.

    Higher score is better. Evaluates:
    1. Dual-layer / multi-layer same-net copper overlap (minimizes stub R and L).
    2. Extra parasitic clearance margin beyond DRC (minimizes via-to-foreign-net C_p).
    3. Spreading resistance for thermal and current vias.
    """
    pt = Point(x_mm, y_mm)
    stitching = kind == PatchKind.ADD_STITCHING_VIA
    unique_connect_layers = tuple(dict.fromkeys(connect_layers))
    copper_hits = 0
    for layer in unique_connect_layers:
        on_extra = bool(
            extra_lines_by_layer
            and any(
                are_same_assigned_net(e_net, net) and pt.distance(e_ln) <= e_hw + 1.0e-9
                for e_ln, e_net, e_hw in extra_lines_by_layer.get(layer, ())
            )
        )
        if on_extra or index.point_on_same_net_copper(
            net, layer, pt, allow_unmodelled=False
        ):
            copper_hits += 1
    needed = 2 if stitching else min(2, len(unique_connect_layers))
    dual_copper = bool(unique_connect_layers) and copper_hits >= needed

    # Check extra 0.25 mm margin beyond minimum DRC clearance to reduce parasitic coupling C_p.
    margin_geom = pt.buffer(pad_mm / 2.0 + constraints.clearance_mm + 0.25)
    foreign_vias_in_margin: list[int] = []
    if index._via_tree is not None:
        vhits = index._via_tree.query(
            margin_geom, predicate="dwithin", distance=index._max_via_half_pad + 1e-9
        )
        for v_idx in vhits:
            vi = int(v_idx)
            v_obj = index._vias[vi]
            if not are_same_assigned_net(v_obj.net, net):
                vhalf = max(v_obj.pad_mm / 2.0, 1.0e-4)
                if margin_geom.distance(index._via_tree.geometries[vi]) <= vhalf + 1.0e-9:
                    foreign_vias_in_margin.append(vi)
    margin_clean_layers = 0
    for layer in check_layers:
        via_blocks = any(index._via_spans(vi, layer) for vi in foreign_vias_in_margin)
        extra_blocks = bool(
            extra_lines_by_layer
            and any(
                not are_same_assigned_net(e_net, net)
                and margin_geom.distance(e_ln) <= e_hw + 1.0e-9
                for e_ln, e_net, e_hw in extra_lines_by_layer.get(layer, ())
            )
        )
        if (
            not via_blocks
            and not extra_blocks
            and not index.intersects_foreign_non_poly(layer, net, margin_geom, skip_vias=True)
        ):
            margin_clean_layers += 1
    parasitic_margin_ratio = margin_clean_layers / float(len(check_layers)) if check_layers else 1.0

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
    drill_mm: float = 0.0,
    extra_lines_by_layer: dict[str, list[tuple[LineString, str, float]]] | None = None,
    anchor_layer: str | None = None,
) -> tuple[Point2D | None, dict[str, Any], str]:
    """Filter all candidates by Shapely DRC clearance and choose the optimal R/L/C site."""
    seen: set[Point2D] = set()
    best_pt: Point2D | None = None
    best_score = -math.inf
    best_meta: dict[str, Any] = {}
    last_reason = "no_free_space"

    def _layer_has_modeled_copper(layer: str) -> bool:
        if (net, layer) in index._same_net_layers:
            return True
        return bool(
            extra_lines_by_layer
            and any(
                are_same_assigned_net(e_net, net)
                for _, e_net, _ in extra_lines_by_layer.get(layer, ())
            )
        )

    def _pt_hits_real_copper(pt: Point, layer: str) -> bool:
        on_extra = bool(
            extra_lines_by_layer
            and any(
                are_same_assigned_net(e_net, net) and pt.distance(e_ln) <= e_hw + 1.0e-9
                for e_ln, e_net, e_hw in extra_lines_by_layer.get(layer, ())
            )
        )
        return on_extra or index.point_on_same_net_copper(net, layer, pt, allow_unmodelled=False)

    require_anchor_copper = (
        kind == PatchKind.ADD_THERMAL_VIA
        and anchor_layer is not None
        and _layer_has_modeled_copper(anchor_layer)
    )
    require_any_copper = (
        kind == PatchKind.ADD_THERMAL_VIA
        and not require_anchor_copper
        and any(_layer_has_modeled_copper(ly) for ly in check_layers)
    )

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
            drill_mm=drill_mm,
            extra_lines_by_layer=extra_lines_by_layer,
        )
        if not ok:
            last_reason = reason
            continue

        if require_anchor_copper or require_any_copper:
            pt = Point(snapped[0], snapped[1])
            has_landing = (
                _pt_hits_real_copper(pt, anchor_layer)
                if require_anchor_copper and anchor_layer is not None
                else any(_pt_hits_real_copper(pt, ly) for ly in check_layers)
            )
            if not has_landing:
                last_reason = "no_same_net_copper"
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
            extra_lines_by_layer=extra_lines_by_layer,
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


def _repair_neck(scene, index, hs, trace, cfg, patch_id, reserved):
    minimum = scene.limits.minimum
    xy = (hs.x_mm, hs.y_mm)
    near = trace is not None and trace.editable
    if near:
        gap = LineString([trace.start_mm, trace.end_mm]).distance(Point(xy))
        near = gap <= trace.width_mm / 2 + 0.20
    if near and widening_disabled(PatchKind.WIDEN_TRACE):
        return None, "unsupported_kind"
    default_w = cfg.default_trace_width_mm
    base = trace.width_mm if near else max(default_w if default_w is not None else 0.2, minimum)
    desired = hs.suggested_width_mm
    if desired is None:
        desired = base * cfg.widen_factor if near else max(default_w or 0.5, 2 * base)
        if default_w is not None:
            desired = max(desired, default_w)
        target_j = cfg.widen_target_j_a_per_mm2
        if cfg.j_error_a_mm2 is not None and cfg.j_error_a_mm2 > 0.0:
            target_j = min(target_j, cfg.j_error_a_mm2) if target_j else cfg.j_error_a_mm2
        if target_j:
            desired = max(desired, base * hs.current_density_a_per_mm2 / target_j)
    desired = min(max(desired, minimum), cfg.max_trace_width_mm)

    def trials(start, target):
        return dict.fromkeys(
            snap_mm_to_mil_grid(start + part * (target - start), cfg.grid_snap_mil)
            for part in (1, 0.65, 0.35)
        )

    reason = "no_matching_trace"
    if near:
        chain = index.collect_trace_chain(trace)
        reason = "insufficient_widen_delta"
        for width in trials(base, desired):
            if width < max(base + cfg.min_trace_widen_delta_mm, minimum):
                continue
            patch, reason = widen_patch(scene, chain, trace, width, patch_id, reserved=reserved)
            if patch:
                return patch, "ok"
    # A filled polygon or a thermal spoke is NOT an editable LINE. Require
    # two real copper banks and an unbroken conductor under the proposed strap.
    if index.could_have_narrow_throat(hs.net, hs.layer, xy, desired):
        for width in trials(minimum, desired):
            patch = strap_patch(scene, hs.net, hs.layer, xy, width, patch_id)
            if patch:
                return patch, "ok"
    return None, reason


def generate_additive_patches(
    board: BoardGeometry,
    *,
    ir_hotspots: Sequence[IrDropHotspot] = (),
    thermal_hotspots: Sequence[ThermalHotspot] = (),
    overloaded_vias: Sequence[OverloadedViaSpec] = (),
    return_path_crossings: Sequence[BoardReturnPathCrossing] = (),
    constraints: PatchConstraints | None = None,
    via_audit: Any = None,
) -> PatchGenerationResult:
    """Generate Shapely-verified additive patches with downgrade advice for blocked sites."""
    cfg = constraints or PatchConstraints()
    index = _get_cached_spatial_index(board)
    all_copper_layers = _copper_layer_span(index.ordered_layers)
    use_rail_cache = len(board.traces) + len(board.pads) + len(board.vias) >= 512
    rail_sig = (
        (
            _board_cache_sig(board),
            cfg,
            widening_disabled(PatchKind.WIDEN_TRACE),
            tuple(ir_hotspots),
            tuple(thermal_hotspots),
            tuple(overloaded_vias),
        )
        if use_rail_cache
        else None
    )
    cached_rail_state = None
    if rail_sig is not None:
        with _CACHE_LOCK:
            for r_sig, r_board, r_state in reversed(_RAIL_BASE_PATCH_CACHE):
                if r_sig == rail_sig and r_board is board:
                    cached_rail_state = r_state
                    break

    if cached_rail_state is not None:
        c_p, c_d, c_pv, c_el = cached_rail_state
        patches = list(c_p)
        downgrades = list(c_d)
        placed_vias = list(c_pv)
        extra_lines_by_layer = defaultdict(list, {k: list(v) for k, v in c_el.items()})
    else:
        patches = []
        downgrades = []
        placed_vias = []
        widened_traces: set[TraceSegment] = set()

        pads_by_ref: dict[str, list[Pad]] = defaultdict(list)
        if thermal_hotspots:
            for pad in board.pads:
                if pad.refdes:
                    pads_by_ref[pad.refdes].append(pad)
        default_gnd = next(
            (net_name for net_name, info in sorted(board.nets.items()) if info.is_ground),
            "GND",
        )

        # Reserve each accepted route in the same geometric scene. Otherwise a
        # second proposal (or a later via search) could consume its free side.
        extra_lines_by_layer = defaultdict(list)
    if cached_rail_state is None and ir_hotspots:
        scene = _get_cached_scene(board, cfg)
        extra: list[TraceSegment] = []
        shoulders: list[CopperPolygon] = []
        for idx, hs in enumerate(sorted(ir_hotspots, key=hotspot_sort_key), start=1):
            if len(patches) >= cfg.max_patches_per_kind:
                break
            if is_unassigned_net_name(hs.net):
                continue
            trace = index.find_nearest_trace(hs.net, hs.layer, hs.x_mm, hs.y_mm)
            if trace in widened_traces and (
                LineString([trace.start_mm, trace.end_mm]).distance(Point(hs.x_mm, hs.y_mm))
                <= trace.width_mm / 2 + 0.20
            ):
                continue
            patch_id = f"p_widen_{len(patches) + 1:02d}"
            patch, reason = _repair_neck(scene, index, hs, trace, cfg, patch_id, widened_traces)
            if patch is None and widening_disabled(PatchKind.WIDEN_TRACE):
                continue
            if patch is None:
                downgrades.append(
                    DowngradedRecommendation(
                        candidate_id=f"widen_{idx:02d}",
                        kind=PatchKind.WIDEN_TRACE,
                        net=hs.net,
                        layer=hs.layer,
                        x_mm=quantize_float(hs.x_mm, PREC_MM) or 0.0,
                        y_mm=quantize_float(hs.y_mm, PREC_MM) or 0.0,
                        blocking_reason=reason,
                        advice=(
                            f"{hs.net}（{hs.layer}）在 ({hs.x_mm:.2f}, {hs.y_mm:.2f}) mm "
                            "没有能安全加宽或补强的铜路。请在相邻层并联供电，或调整铺铜边界。"
                        ),
                    )
                )
                continue
            patches.append(patch)
            prev_extra_len = len(extra)
            previous_shoulders = len(shoulders)
            for route in parse_routes(patch):
                if route.source:
                    widened_traces.add(route.source)
                if not route.is_fill_only:
                    extra.extend(route.pieces)
                for ring in route.chamfers:
                    shoulders.append(CopperPolygon(patch.net, patch.layer, (*ring, ring[0])))
                    extra_lines_by_layer[patch.layer].append((Polygon(ring), patch.net, 0.0))
            new_pieces = extra[prev_extra_len:]
            for piece in new_pieces:
                if (
                    abs(piece.start_mm[0] - piece.end_mm[0]) > 1e-7
                    or abs(piece.start_mm[1] - piece.end_mm[1]) > 1e-7
                ):
                    extra_lines_by_layer[piece.layer].append(
                        (
                            LineString((piece.start_mm, piece.end_mm)),
                            piece.net,
                            max(piece.width_mm * 0.5, 1.0e-4),
                        )
                    )
            base_idx = len(board.traces) + prev_extra_len
            next_scene = Scene(
                replace(board, traces=board.traces + extra, polygons=board.polygons + shoulders),
                cfg,
            )
            for lyr_k, (old_items, old_tree, old_r) in scene._layers.items():
                added_f = [
                    Feature(
                        LineString((t.start_mm, t.end_mm)),
                        t.net,
                        t.width_mm * 0.5,
                        trace_index=base_idx + k_i,
                    )
                    for k_i, t in enumerate(new_pieces)
                    if (t.layer == lyr_k or t.layer.strip().lower() in {"all", "*", "multilayer"})
                    and (
                        abs(t.start_mm[0] - t.end_mm[0]) > 1e-7
                        or abs(t.start_mm[1] - t.end_mm[1]) > 1e-7
                    )
                ]
                added_f.extend(
                    Feature(Polygon(p.exterior_mm), p.net)
                    for p in shoulders[previous_shoulders:]
                    if p.layer == lyr_k
                )
                if not added_f:
                    next_scene._layers[lyr_k] = (old_items, old_tree, old_r)
                else:
                    merged_f = [*old_items, *added_f]
                    next_scene._layers[lyr_k] = (
                        merged_f,
                        STRtree([f.shape for f in merged_f]),
                        max(old_r, *(f.radius for f in added_f)),
                    )
            scene = next_scene
        get_telemetry_tracker().track("solver.copper_routes", surface="solver", status="ok")

    # 2. ADD_THERMAL_VIA from thermal hotspots (ranked by temp_c descending).
    ranked_th = (
        sorted(thermal_hotspots, key=thermal_hotspot_sort_key) if cached_rail_state is None else ()
    )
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
            connect_layers=all_copper_layers,
            constraints=cfg,
            placed_vias=placed_vias,
            kind=PatchKind.ADD_THERMAL_VIA,
            drill_mm=cfg.thermal_via_drill_mm,
            extra_lines_by_layer=extra_lines_by_layer or None,
            anchor_layer=hs.layer,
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
    ranked_vias = sorted(overloaded_vias, key=via_sort_key) if cached_rail_state is None else ()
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
            drill_mm=drill_mm,
            extra_lines_by_layer=extra_lines_by_layer or None,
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
    if cached_rail_state is None and rail_sig is not None:
        with _CACHE_LOCK:
            if len(_RAIL_BASE_PATCH_CACHE) >= 4:
                _RAIL_BASE_PATCH_CACHE.pop(0)
            _RAIL_BASE_PATCH_CACHE.append(
                (
                    rail_sig,
                    board,
                    (
                        list(patches),
                        list(downgrades),
                        list(placed_vias),
                        {k: list(v) for k, v in extra_lines_by_layer.items()},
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

        extra_influenced = False

        def clear(net: str, xy: Point2D) -> bool:
            nonlocal extra_influenced
            base_ok = _check_via_free_space(
                index,
                x_mm=xy[0],
                y_mm=xy[1],
                net=net,
                pad_mm=pad,
                layers=all_copper_layers,
                constraints=stitch_cfg,
                placed_vias=(),
                drill_mm=drill,
                extra_lines_by_layer=None,
            )[0]
            if not base_ok:
                return False
            if not placed_vias and not extra_lines_by_layer:
                return True
            full_ok = _check_via_free_space(
                index,
                x_mm=xy[0],
                y_mm=xy[1],
                net=net,
                pad_mm=pad,
                layers=all_copper_layers,
                constraints=stitch_cfg,
                placed_vias=placed_vias,
                drill_mm=drill,
                extra_lines_by_layer=extra_lines_by_layer or None,
            )[0]
            if not full_ok:
                extra_influenced = True
            return full_ok

        if 0 < drill < pad:
            use_rp_cache = len(board.traces) + len(board.pads) + len(board.vias) >= 512
            rp_sig = (
                (
                    _board_cache_sig(board),
                    tuple(
                        c.finding_id
                        for c in return_path_crossings
                        if c.kind.value == "layer_transition"
                    ),
                    round(pad, 6),
                    round(drill, 6),
                    round(clearance, 6),
                    round(cfg.board_edge_clearance_mm, 6),
                    round(cfg.grid_snap_mil, 6),
                    int(cfg.max_patches_per_kind),
                )
                if use_rp_cache
                else None
            )
            reused_rp: list[AdditivePatch] | None = None
            if rp_sig is not None:
                with _CACHE_LOCK:
                    candidates_rp = [
                        c_patches
                        for c_sig, c_board, c_patches in reversed(_RETURN_PATCH_CACHE)
                        if c_sig == rp_sig and c_board is board
                    ]
                for c_patches in candidates_rp:
                    if all(
                        clear(sp.net, (float(sp.params["x_mm"]), float(sp.params["y_mm"])))
                        for sp in c_patches
                    ):
                        reused_rp = list(c_patches)
                    break
            if reused_rp is None:
                extra_influenced = False
                reused_rp = plan_verified_returns(
                    board,
                    return_path_crossings,
                    size=(pad, drill),
                    clearance=clearance,
                    edge=cfg.board_edge_clearance_mm,
                    snap=lambda x, y: snap_point_to_mil_grid((x, y), cfg.grid_snap_mil),
                    clear=clear,
                    max_count=cfg.max_patches_per_kind,
                    via_audit=via_audit,
                )
                if rp_sig is not None and not extra_influenced:
                    with _CACHE_LOCK:
                        if len(_RETURN_PATCH_CACHE) >= 3:
                            _RETURN_PATCH_CACHE.pop(0)
                        _RETURN_PATCH_CACHE.append((rp_sig, board, list(reused_rp)))
            patches.extend(reused_rp)

    return PatchGenerationResult(patches=patches, downgrade_advice=downgrades)


def signal_patches(board, study, constraints=None):
    """Read-only SI candidates. Keep clearance and both copper contacts mandatory."""
    cfg = constraints or PatchConstraints()
    index = _get_cached_spatial_index(board)
    patches = []
    occupied = []
    layers = [layer.name for layer in board.copper_layers()]
    ground = next((n for n, v in board.nets.items() if v.is_ground), None)
    for row in study.get("single_ended", []):
        if widening_disabled(PatchKind.WIDEN_TRACE):
            break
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
        patch, _ = widen_patch(
            _get_cached_scene(board, cfg), [trace], trace, target, f"si_width_{len(patches)}"
        )
        if patch:
            patches.append(patch)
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
            drill_mm=cfg.stitching_via_drill_mm,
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
