"""Non-destructive, in-memory "what-if" application of additive patches.

`apply_patches_to_geometry` clones a `BoardGeometry`, applies each `AdditivePatch` to the
clone, and reports exactly which patches landed. The caller's board is never mutated,
so solvers can be re-run on the patched clone for before/after comparisons without
touching the EDA project on disk.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

import shapely as shp
from shapely.geometry import Polygon

from eprjphys.core.ir import (
    BoardGeometry,
    CopperPolygon,
    KeepoutRegion,
    Point2D,
    TraceSegment,
    Via,
)
from eprjphys.core.net_classification import are_same_assigned_net, is_ground_like_net
from eprjphys.core.passive_fields import matches_capacitor_site
from eprjphys.patching.corridor import Scene, _on_layer
from eprjphys.patching.gate import invalidated_models_for_patch
from eprjphys.patching.line_edits import is_line_plan, parse_routes, same_line
from eprjphys.patching.models import AdditivePatch, PatchKind, widening_disabled
from eprjphys.solvers.stitch_coverage import via_antipad

DEFAULT_VIA_DRILL_MM = 0.3
DEFAULT_VIA_PAD_MM = 0.6
DUPLICATE_VIA_TOL_MM = 0.05
# Endpoint tolerance when matching `start_mm`/`end_mm` to an existing segment.
ENDPOINT_MATCH_TOL_MM = 0.05
_ENDPOINT_MATCH_TOL_MM = ENDPOINT_MATCH_TOL_MM
# Maximum probe-to-segment distance for nearest-neighbor fallback in `find_trace_index`.
DEFAULT_FALLBACK_TRACE_DIST_MM = 0.25

_VIA_KINDS: frozenset[PatchKind] = frozenset(
    {
        PatchKind.ADD_CURRENT_VIA,
        PatchKind.ADD_THERMAL_VIA,
        PatchKind.ADD_STITCHING_VIA,
        PatchKind.ADD_PAD_VIA,
    }
)


@dataclass(frozen=True, slots=True)
class VirtualPatchSummary:
    """Outcome of a virtual patch run: which patches applied and what they changed."""

    applied_patch_ids: tuple[str, ...]
    skipped_patches: tuple[tuple[str, str], ...]  # (patch_id, reason)
    added_vias: int
    widened_traces: int
    invalidated_models: tuple[str, ...]
    added_stub_segments: int = 0
    added_route_segments: int = 0
    added_straps: int = 0


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _as_point(value: Any) -> Point2D | None:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    x = _as_float(value[0])
    y = _as_float(value[1])
    if x is None or y is None:
        return None
    return (x, y)


def point_segment_distance(p: Point2D, a: Point2D, b: Point2D) -> float:
    ax, ay = a
    dx = b[0] - ax
    dy = b[1] - ay
    seg_len2 = dx * dx + dy * dy
    if seg_len2 <= 1.0e-18:
        return math.hypot(p[0] - ax, p[1] - ay)
    t = max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / seg_len2))
    return math.hypot(p[0] - (ax + t * dx), p[1] - (ay + t * dy))


_point_segment_distance = point_segment_distance


def endpoint_mismatch(seg: TraceSegment, start: Point2D, end: Point2D) -> float:
    """Return the worst endpoint distance, accepting either segment direction."""
    fwd = max(math.dist(seg.start_mm, start), math.dist(seg.end_mm, end))
    rev = max(math.dist(seg.start_mm, end), math.dist(seg.end_mm, start))
    return min(fwd, rev)


_endpoint_mismatch = endpoint_mismatch


def find_trace_index(
    traces: Sequence[TraceSegment],
    net: str,
    layer: str,
    params: Mapping[str, Any],
    *,
    max_fallback_dist_mm: float = DEFAULT_FALLBACK_TRACE_DIST_MM,
) -> int | None:
    candidates = [i for i, t in enumerate(traces) if t.net == net and t.layer == layer]
    if not candidates:
        return None

    start = _as_point(params.get("start_mm"))
    end = _as_point(params.get("end_mm"))
    if start is not None and end is not None:
        best = min(candidates, key=lambda i: (_endpoint_mismatch(traces[i], start, end), i))
        if _endpoint_mismatch(traces[best], start, end) <= _ENDPOINT_MATCH_TOL_MM:
            return best

    x = _as_float(params.get("x_mm"))
    y = _as_float(params.get("y_mm"))
    probe: Point2D | None = (x, y) if x is not None and y is not None else None
    if probe is None and start is not None and end is not None:
        # Endpoints given but no exact match: fall back to the segment nearest the midpoint.
        probe = (0.5 * (start[0] + end[0]), 0.5 * (start[1] + end[1]))
    if probe is None:
        return None
    pt = probe
    best = min(
        candidates,
        key=lambda i: (_point_segment_distance(pt, traces[i].start_mm, traces[i].end_mm), i),
    )
    if _point_segment_distance(pt, traces[best].start_mm, traces[best].end_mm) > max_fallback_dist_mm:
        return None
    return best


_find_trace_index = find_trace_index


def _resolve_via_layers(
    patch: AdditivePatch,
    copper_names: Sequence[str],
) -> tuple[str, str] | None:
    start = patch.params.get("start_layer")
    end = patch.params.get("end_layer")
    if isinstance(start, str) and start and isinstance(end, str) and end:
        return start, end
    if "->" in patch.layer:
        lhs, rhs = (part.strip() for part in patch.layer.split("->", 1))
        if lhs and rhs:
            return lhs, rhs
    if len(copper_names) >= 2:
        return copper_names[0], copper_names[-1]
    if len(copper_names) == 1:
        return copper_names[0], copper_names[0]
    return None


def _board_pour_clearance_mm(board: BoardGeometry) -> float:
    return (
        float(board.design_rules.min_clearance_mm)
        if board.design_rules and board.design_rules.min_clearance_mm is not None
        else 0.2
    )


def _is_repourable_polygon(board: BoardGeometry, poly: CopperPolygon) -> bool:
    ni = board.nets.get(poly.net)
    if (ni is not None and ni.is_ground) or is_ground_like_net(poly.net):
        return True
    return any(
        pr.net == poly.net and (_on_layer(pr.layer, poly.layer) or _on_layer(poly.layer, pr.layer))
        for pr in board.pours
    )


def _repour_foreign_polygons(
    board: BoardGeometry,
    *,
    traces: Sequence[TraceSegment] = (),
    vias: Sequence[Via] = (),
    polygons: Sequence[CopperPolygon] = (),
) -> None:
    """Clear repourable foreign copper polygons around newly added/widened copper."""
    if not board.polygons or (not traces and not vias and not polygons):
        return
    pour_clear = _board_pour_clearance_mm(board)
    cuts_by_layer_net: dict[tuple[str, str], list[Any]] = {}

    for seg in traces:
        if seg.start_mm == seg.end_mm:
            continue
        cuts_by_layer_net.setdefault((seg.layer, seg.net), []).append(
            shp.LineString((seg.start_mm, seg.end_mm)).buffer(
                0.5 * seg.width_mm + pour_clear, quad_segs=8
            )
        )

    copper_names = [ly.name for ly in board.copper_layers()] if vias else []
    for via in vias:
        disc, span = via_antipad(via, copper_names, pour_clear)
        for ly in span:
            cuts_by_layer_net.setdefault((ly, via.net), []).append(disc)

    for cp in polygons:
        if len(cp.exterior_mm) >= 3:
            g = Polygon(cp.exterior_mm, cp.holes_mm)
            if not g.is_valid:
                g = shp.make_valid(g)
            if not g.is_empty:
                cuts_by_layer_net.setdefault((cp.layer, cp.net), []).append(
                    g.buffer(pour_clear, quad_segs=8)
                )

    if not cuts_by_layer_net:
        return

    repoured = list(board.polygons)
    for (cut_layer, cut_net), geoms in cuts_by_layer_net.items():
        merged = shp.union_all(geoms)
        if merged.is_empty:
            continue
        parts = (
            [merged]
            if isinstance(merged, Polygon)
            else [
                p for p in shp.get_parts(merged) if isinstance(p, Polygon) and not p.is_empty
            ]
        )
        for part in parts:
            nxt: list[CopperPolygon] = []
            for poly in repoured:
                if (
                    _is_repourable_polygon(board, poly)
                    and not are_same_assigned_net(poly.net, cut_net)
                    and (_on_layer(cut_layer, poly.layer) or _on_layer(poly.layer, cut_layer))
                ):
                    nxt.extend(_subtract_polygon_from_copper(poly, part))
                else:
                    nxt.append(poly)
            repoured = nxt
    board.polygons = repoured


def _apply_widen_trace(board: BoardGeometry, patch: AdditivePatch) -> str | None:
    params = patch.params
    new_width: float | None = None
    for key in ("new_width_mm", "target_width_mm", "width_mm"):
        if key in params:
            new_width = _as_float(params[key])
            break
    if new_width is None or new_width <= 0.0:
        return "invalid_width"

    raw_segments = params.get("segments_mm")
    if isinstance(raw_segments, (list, tuple)) and len(raw_segments) > 1:
        matched_indices: list[int] = []
        seen: set[int] = set()
        for seg in raw_segments:
            if not isinstance(seg, (list, tuple)) or len(seg) < 2:
                continue
            seg_params = {"start_mm": seg[0], "end_mm": seg[1]}
            seg_idx = _find_trace_index(board.traces, patch.net, patch.layer, seg_params)
            if seg_idx is not None and seg_idx not in seen:
                seen.add(seg_idx)
                matched_indices.append(seg_idx)
        if matched_indices:
            updated_segs: list[TraceSegment] = []
            for seg_idx in matched_indices:
                old = board.traces[seg_idx]
                updated = replace(old, width_mm=new_width)
                board.traces[seg_idx] = updated
                updated_segs.append(updated)
            _repour_foreign_polygons(board, traces=updated_segs)
            return None

    idx = _find_trace_index(board.traces, patch.net, patch.layer, params)
    if idx is None:
        return "trace_not_found"
    old = board.traces[idx]
    updated = replace(old, width_mm=new_width)
    board.traces[idx] = updated
    _repour_foreign_polygons(board, traces=(updated,))
    return None


def _via_spans_overlap(
    a_layers: tuple[str, str],
    b_layers: tuple[str, str],
    copper_names: Sequence[str],
) -> bool:
    if copper_names and all(ly in copper_names for ly in (*a_layers, *b_layers)):
        a0, a1 = sorted((copper_names.index(a_layers[0]), copper_names.index(a_layers[1])))
        b0, b1 = sorted((copper_names.index(b_layers[0]), copper_names.index(b_layers[1])))
        return a0 <= b1 and b0 <= a1
    return True


def _apply_add_via(board: BoardGeometry, patch: AdditivePatch) -> str | None:
    params = patch.params
    x = _as_float(params.get("x_mm"))
    y = _as_float(params.get("y_mm"))
    if x is None or y is None:
        return "missing_coordinates"
    drill = _as_float(params.get("drill_mm", DEFAULT_VIA_DRILL_MM))
    pad = _as_float(params.get("pad_mm", DEFAULT_VIA_PAD_MM))
    if drill is None or drill <= 0.0 or pad is None or pad < drill:
        return "invalid_via_size"

    copper_names = [layer.name for layer in board.copper_layers()]
    layers = _resolve_via_layers(patch, copper_names)
    if layers is None:
        return "no_copper_layers"
    if copper_names and (layers[0] not in copper_names or layers[1] not in copper_names):
        return "unknown_via_layer"

    for via in board.vias:
        dist = math.hypot(via.x_mm - x, via.y_mm - y)
        if are_same_assigned_net(via.net, patch.net):
            if dist <= DUPLICATE_VIA_TOL_MM:
                return "duplicate_via"
        elif _via_spans_overlap(
            (via.start_layer, via.end_layer), layers, copper_names
        ) and dist < max((via.pad_mm + pad) / 2.0, DUPLICATE_VIA_TOL_MM):
            return "foreign_via_conflict"

    stub_segments: list[TraceSegment] = []
    if patch.kind == PatchKind.ADD_PAD_VIA:
        raw = params.get("stub_points_mm")
        width = _as_float(params.get("stub_width_mm"))
        layer = params.get("stub_layer")
        if (
            not isinstance(raw, (list, tuple))
            or len(raw) not in (2, 3)
            or not width
            or not 0.2 <= width <= 0.4
            or layer not in layers
        ):
            return "invalid_stub"
        points = [_as_point(pt) for pt in raw]
        if None in points or math.dist(points[-1], (x, y)) > 1e-5:
            return "invalid_stub"
        for a, b in zip(points[:-1], points[1:], strict=True):
            dx, dy = abs(b[0] - a[0]), abs(b[1] - a[1])
            if max(dx, dy) < 1e-6 or min(dx, dy, abs(dx - dy)) > 1e-5:
                return "invalid_stub"
            stub_segments.append(TraceSegment(patch.net, layer, a, b, width))
        board.traces.extend(stub_segments)

    added_via = Via(
        net=patch.net,
        x_mm=x,
        y_mm=y,
        drill_mm=drill,
        pad_mm=pad,
        start_layer=layers[0],
        end_layer=layers[1],
    )
    board.vias.append(added_via)
    _repour_foreign_polygons(board, traces=stub_segments, vias=(added_via,))
    return None


def _apply_mlcc(board: BoardGeometry, patch: AdditivePatch) -> str | None:
    """A population ECO never invents footprints, copper, or a connection to a new net."""
    p = patch.params
    matches = [i for i, c in enumerate(board.components) if c.refdes == p.get("refdes")]
    if len(matches) != 1:
        return "ambiguous_bom_site"
    idx = matches[0]
    old = board.components[idx]
    pads = [pad for pad in board.pads if pad.refdes == old.refdes]
    if (
        p.get("component_id") != old.component_id
        or old.value != p.get("original_value")
        or p.get("action") != ("populate" if old.dnp else "replace")
        or not matches_capacitor_site(old, p.get("package"))
        or len(pads) != 2
        or {q.net for q in pads} != {patch.net, p.get("gnd_net")}
        or not all(p.get(k) for k in ("mpn", "manufacturer", "value", "dielectric", "rated_v"))
    ):
        return "stale_bom_site"
    # Preserve unrelated fields; do not carry the previous procurement code to a new MPN.
    attrs = {
        k: v
        for k, v in old.attributes.items()
        if k.lower().replace(" ", "").replace("_", "")
        not in {
            "model",
            "partname",
            "title",
            "mpn",
            "manufacturerpart",
            "manufacturerpartnumber",
            "supplierpart",
            "lcsc",
            "lcscpart",
            "lcscpartnumber",
            "manufacturer",
            "supplier",
            "value",
            "dielectric",
            "ratedvoltage",
            "voltage",
            "description",
            "dnp",
            "bom",
            "型号",
            "品牌",
            "供应商编号",
            "耐压",
            "描述",
        }
    }
    attrs.update(
        {
            "model": p["mpn"],
            "manufacturer": p["manufacturer"],
            "value": p["value"],
            "dielectric": p["dielectric"],
            "rated_voltage": f"{p['rated_v']}V",
        }
    )
    board.components[idx] = replace(old, attributes=attrs, value=p["value"], dnp=False)
    return None


def _discretize_arc_with_meta_mm(
    start: Point2D,
    end: Point2D,
    arc_angle_deg: float,
    segments: int = 8,
) -> tuple[list[tuple[Point2D, Point2D]], Point2D, float]:
    """Discretize a circular arc in Y-up mm, returning ``(chords, arc_mid_mm, arc_len_mm)``."""
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    chord = math.hypot(dx, dy)
    mid_chord = (0.5 * (start[0] + end[0]), 0.5 * (start[1] + end[1]))
    if chord <= 1.0e-9:
        return [], mid_chord, 0.0
    theta = math.radians(arc_angle_deg)
    sin_half = math.sin(abs(theta) * 0.5)
    if abs(theta) <= 1.0e-9 or sin_half <= 1.0e-9:
        return [(start, end)], mid_chord, chord

    radius = chord / (2.0 * sin_half)
    tan_half = math.tan(theta * 0.5)
    h = 0.0 if abs(tan_half) > 1.0e12 else (chord * 0.5) / tan_half
    mx, my = mid_chord
    nx = -dy / chord
    ny = dx / chord
    cx = mx + h * nx
    cy = my + h * ny

    n_segs = max(2, min(int(segments), 64))
    a1 = math.atan2(start[1] - cy, start[0] - cx)
    a_mid = a1 + 0.5 * theta
    arc_mid = (cx + radius * math.cos(a_mid), cy + radius * math.sin(a_mid))
    arc_len = radius * abs(theta)
    pts: list[Point2D] = [start]
    for k in range(1, n_segs):
        ak = a1 + theta * (k / n_segs)
        pts.append((cx + radius * math.cos(ak), cy + radius * math.sin(ak)))
    pts.append(end)
    chords = [
        (a, b)
        for a, b in zip(pts, pts[1:], strict=False)
        if math.hypot(b[0] - a[0], b[1] - a[1]) > 1.0e-9
    ]
    return chords, arc_mid, arc_len


def _discretize_arc_mm(
    start: Point2D,
    end: Point2D,
    arc_angle_deg: float,
    segments: int = 8,
) -> list[tuple[Point2D, Point2D]]:
    """Discretize a circular arc in Y-up mm (CCW positive angle) into chord segments."""
    return _discretize_arc_with_meta_mm(start, end, arc_angle_deg, segments)[0]


def _next_arc_id(traces: Sequence[TraceSegment]) -> int:
    return max((t.arc_id for t in traces if t.arc_id is not None), default=0) + 1


def _apply_meander_trace(board: BoardGeometry, patch: AdditivePatch) -> tuple[str | None, int]:
    """Atomically replace original trunk segment(s) with meander lines and discretized arcs."""
    raw_edits = patch.params.get("meander_edits")
    if not isinstance(raw_edits, (list, tuple)) or not raw_edits:
        return "missing_meander_edits", 0

    raw_arc_segs = patch.params.get("arc_segments", 8)
    arc_segments = int(raw_arc_segs) if isinstance(raw_arc_segs, int) and raw_arc_segs >= 2 else 8

    remove_indices: list[int] = []
    seen_indices: set[int] = set()
    new_segments: list[TraceSegment] = []
    next_arc_id = _next_arc_id(board.traces)

    for edit in raw_edits:
        if not isinstance(edit, Mapping):
            return "invalid_meander_edit", 0
        orig = edit.get("original_mm")
        if not isinstance(orig, (list, tuple)) or len(orig) != 5:
            return "invalid_meander_original", 0
        vals = [_as_float(v) for v in orig]
        if any(v is None for v in vals):
            return "invalid_meander_original", 0
        osx, osy, oex, oey, ow = (float(v) for v in vals)  # type: ignore[arg-type]
        if ow <= 0.0:
            return "invalid_meander_original", 0

        target_seg = TraceSegment(patch.net, patch.layer, (osx, osy), (oex, oey), ow)
        matched_idx: int | None = None
        for idx, tr in enumerate(board.traces):
            if idx in seen_indices:
                continue
            if same_line(tr, target_seg):
                matched_idx = idx
                break
        if matched_idx is None:
            # Fallback to tight endpoint + width tolerance when coordinates were rounded.
            best_idx: int | None = None
            best_err = _ENDPOINT_MATCH_TOL_MM
            for idx, tr in enumerate(board.traces):
                if idx in seen_indices or tr.net != patch.net or tr.layer != patch.layer:
                    continue
                if abs(tr.width_mm - ow) > 0.005:
                    continue
                err = _endpoint_mismatch(tr, (osx, osy), (oex, oey))
                if err <= best_err:
                    best_err = err
                    best_idx = idx
            matched_idx = best_idx
        if matched_idx is None:
            return "meander_trace_not_found", 0

        lines_raw = edit.get("lines_mm", ())
        arcs_raw = edit.get("arcs_mm", ())
        if not isinstance(lines_raw, (list, tuple)) or not isinstance(arcs_raw, (list, tuple)):
            return "invalid_meander_primitives", 0
        if not lines_raw and not arcs_raw:
            return "empty_meander_primitives", 0

        edit_segments: list[TraceSegment] = []
        for item in lines_raw:
            if not isinstance(item, (list, tuple)) or len(item) != 5:
                return "invalid_meander_line", 0
            lvals = [_as_float(v) for v in item]
            if any(v is None for v in lvals):
                return "invalid_meander_line", 0
            lsx, lsy, lex, ley, lw = (float(v) for v in lvals)  # type: ignore[arg-type]
            if lw <= 0.0:
                return "invalid_meander_line", 0
            if math.hypot(lex - lsx, ley - lsy) > 1.0e-9:
                edit_segments.append(
                    TraceSegment(
                        net=patch.net,
                        layer=patch.layer,
                        start_mm=(lsx, lsy),
                        end_mm=(lex, ley),
                        width_mm=lw,
                        editable=False,
                    )
                )

        for item in arcs_raw:
            if not isinstance(item, (list, tuple)) or len(item) != 6:
                return "invalid_meander_arc", 0
            avals = [_as_float(v) for v in item]
            if any(v is None for v in avals):
                return "invalid_meander_arc", 0
            asx, asy, aex, aey, angle_deg, aw = (float(v) for v in avals)  # type: ignore[arg-type]
            if aw <= 0.0 or abs(angle_deg) <= 1.0e-6 or abs(angle_deg) >= 360.0:
                return "invalid_meander_arc", 0
            chords, arc_mid, arc_len = _discretize_arc_with_meta_mm(
                (asx, asy), (aex, aey), angle_deg, arc_segments
            )
            if not chords:
                continue
            aid = next_arc_id
            next_arc_id += 1
            per_chord_len = arc_len / len(chords)
            for ca, cb in chords:
                edit_segments.append(
                    TraceSegment(
                        net=patch.net,
                        layer=patch.layer,
                        start_mm=ca,
                        end_mm=cb,
                        width_mm=aw,
                        editable=False,
                        is_arc=True,
                        arc_id=aid,
                        arc_mid_mm=arc_mid,
                        arc_length_mm=per_chord_len,
                    )
                )

        if not edit_segments:
            return "empty_meander_primitives", 0
        seen_indices.add(matched_idx)
        remove_indices.append(matched_idx)
        new_segments.extend(edit_segments)

    remove_set = set(remove_indices)
    board.traces = [tr for idx, tr in enumerate(board.traces) if idx not in remove_set]
    board.traces.extend(new_segments)

    # Simulate EDA `rebuildAllCopperRegions()` by clearing repourable foreign polygons
    # around new meander copper.
    _repour_foreign_polygons(board, traces=new_segments)

    return None, len(new_segments) - len(remove_indices)


def _apply_move_stitching_via(board: BoardGeometry, patch: AdditivePatch) -> str | None:
    """Move or delete an existing standalone stitching via."""
    params = patch.params
    from_pt = _as_point(params.get("from_mm"))
    if from_pt is None:
        return "missing_from_mm"
    action = str(params.get("action") or "move").strip().lower()
    if action not in ("move", "delete"):
        return "invalid_via_action"

    match_tol = max(DUPLICATE_VIA_TOL_MM, 0.08)
    best_idx: int | None = None
    best_dist = match_tol
    for idx, via in enumerate(board.vias):
        if patch.net and via.net != patch.net:
            continue
        dist = math.hypot(via.x_mm - from_pt[0], via.y_mm - from_pt[1])
        if dist <= best_dist:
            best_dist = dist
            best_idx = idx
    if best_idx is None:
        return "via_not_found"

    if action == "delete":
        board.vias.pop(best_idx)
        return None

    to_pt = _as_point(params.get("to_mm"))
    if to_pt is None:
        return "missing_to_mm"
    old_via = board.vias[best_idx]
    drill = _as_float(params.get("drill_mm", old_via.drill_mm))
    pad = _as_float(params.get("pad_mm", old_via.pad_mm))
    if drill is None or drill <= 0.0 or pad is None or pad < drill:
        return "invalid_via_size"

    for idx, via in enumerate(board.vias):
        if idx == best_idx:
            continue
        if via.net == old_via.net and math.hypot(via.x_mm - to_pt[0], via.y_mm - to_pt[1]) <= (
            DUPLICATE_VIA_TOL_MM
        ):
            return "duplicate_via"

    board.vias[best_idx] = replace(
        old_via,
        x_mm=to_pt[0],
        y_mm=to_pt[1],
        drill_mm=drill,
        pad_mm=pad,
    )
    return None


def _subtract_polygon_from_copper(poly: CopperPolygon, cutout: Polygon) -> list[CopperPolygon]:
    """Subtract `cutout` from a `CopperPolygon`, returning 0..N remaining `CopperPolygon`s."""
    src = Polygon(poly.exterior_mm, poly.holes_mm)
    if not src.is_valid:
        src = shp.make_valid(src)
    if src.is_empty or not src.intersects(cutout):
        return [poly]
    diff = src.difference(cutout)
    if not diff.is_valid:
        diff = shp.make_valid(diff)
    if diff.is_empty or diff.area <= 1.0e-9:
        return []

    out: list[CopperPolygon] = []
    for part in shp.get_parts(diff):
        for sub in shp.get_parts(part) if not isinstance(part, Polygon) else (part,):
            if not isinstance(sub, Polygon) or sub.is_empty or sub.area <= 1.0e-9:
                continue
            ext = tuple((float(x), float(y)) for x, y in sub.exterior.coords)
            holes = tuple(
                tuple((float(x), float(y)) for x, y in ring.coords)
                for ring in sub.interiors
                if len(ring.coords) >= 3
            )
            if len(ext) >= 3:
                out.append(
                    CopperPolygon(
                        net=poly.net,
                        layer=poly.layer,
                        exterior_mm=ext,
                        holes_mm=holes,
                    )
                )
    return out


def _apply_add_keepout_region(board: BoardGeometry, patch: AdditivePatch) -> str | None:
    """Add `KeepoutRegion`(s), delete listed internal vias, and subtract from `board.polygons`."""
    params = patch.params
    raw_layers = params.get("layers")
    layers: list[str] = []
    if isinstance(raw_layers, (list, tuple)):
        layers = [str(ly).strip() for ly in raw_layers if isinstance(ly, str) and ly.strip()]
    elif isinstance(patch.layer, str) and patch.layer.strip():
        if "->" in patch.layer:
            layers = [p.strip() for p in patch.layer.split("->") if p.strip()]
        else:
            layers = [patch.layer.strip()]
    if not layers:
        return "missing_keepout_layers"

    raw_poly = params.get("polygon_mm")
    if not isinstance(raw_poly, (list, tuple)) or len(raw_poly) < 3:
        return "invalid_keepout_polygon"
    pts: list[Point2D] = []
    for item in raw_poly:
        pt = _as_point(item)
        if pt is None:
            return "invalid_keepout_polygon"
        pts.append(pt)

    cutout = Polygon(pts)
    if not cutout.is_valid:
        cutout = shp.make_valid(cutout)
    if not isinstance(cutout, Polygon):
        polys = [p for p in shp.get_parts(cutout) if isinstance(p, Polygon) and p.area > 1.0e-9]
        if not polys:
            return "invalid_keepout_polygon"
        cutout = max(polys, key=lambda p: p.area)
    if cutout.is_empty or cutout.area <= 1.0e-9:
        return "invalid_keepout_polygon"

    raw_prohibit = params.get("prohibit_types", ("copper_pour", "via"))
    if isinstance(raw_prohibit, (list, tuple)):
        prohibit_types = tuple(str(x).strip() for x in raw_prohibit if str(x).strip())
    else:
        prohibit_types = ("copper_pour", "via")

    refdes = str(params.get("refdes") or "").strip()
    reason = str(params.get("reason") or (f"xtal_keepout:{refdes}" if refdes else "keepout"))
    exterior_tuple = tuple((float(x), float(y)) for x, y in cutout.exterior.coords)

    for ly in layers:
        new_ko = KeepoutRegion(
            layer=ly,
            exterior_mm=exterior_tuple,
            reason=reason,
            prohibit_types=prohibit_types,
        )
        if new_ko not in board.keepouts:
            board.keepouts.append(new_ko)

    raw_remove_vias = params.get("remove_vias_mm", ())
    if isinstance(raw_remove_vias, (list, tuple)) and raw_remove_vias:
        rm_pts = [pt for item in raw_remove_vias if (pt := _as_point(item)) is not None]
        if rm_pts:
            via_tol = max(DUPLICATE_VIA_TOL_MM, 0.08)
            board.vias = [
                v
                for v in board.vias
                if not any(math.hypot(v.x_mm - rx, v.y_mm - ry) <= via_tol for rx, ry in rm_pts)
            ]

    # Subtract keepout polygon from matching copper polygons on target layers.
    next_polygons: list[CopperPolygon] = []
    for poly in board.polygons:
        if any(_on_layer(ly, poly.layer) or _on_layer(poly.layer, ly) for ly in layers):
            next_polygons.extend(_subtract_polygon_from_copper(poly, cutout))
        else:
            next_polygons.append(poly)
    board.polygons = next_polygons
    return None


def _apply_split_esd_bypass(board: BoardGeometry, patch: AdditivePatch) -> tuple[str | None, int]:
    """Delete PCB trace segments illegally bridging flow-through ESD same-net pins."""
    raw_segs = patch.params.get("segments_mm")
    if not isinstance(raw_segs, (list, tuple)) or not raw_segs:
        return "missing_segments_mm", 0

    remove_indices: set[int] = set()
    for item in raw_segs:
        if not isinstance(item, (list, tuple)) or len(item) != 5:
            return "invalid_bypass_segment", 0
        vals = [_as_float(v) for v in item]
        if any(v is None for v in vals):
            return "invalid_bypass_segment", 0
        sx, sy, ex, ey, w = (float(v) for v in vals)  # type: ignore[arg-type]
        if w <= 0.0:
            return "invalid_bypass_segment", 0

        matched_idx: int | None = None
        for idx, tr in enumerate(board.traces):
            if idx in remove_indices:
                continue
            if patch.net and tr.net != patch.net:
                continue
            if patch.layer and patch.layer != "*" and tr.layer != patch.layer:
                continue
            target_seg = TraceSegment(tr.net, tr.layer, (sx, sy), (ex, ey), w)
            if same_line(tr, target_seg):
                matched_idx = idx
                break
        if matched_idx is None:
            best_idx: int | None = None
            best_err = _ENDPOINT_MATCH_TOL_MM
            for idx, tr in enumerate(board.traces):
                if idx in remove_indices:
                    continue
                if patch.net and tr.net != patch.net:
                    continue
                if patch.layer and patch.layer != "*" and tr.layer != patch.layer:
                    continue
                if abs(tr.width_mm - w) > 0.01:
                    continue
                err = _endpoint_mismatch(tr, (sx, sy), (ex, ey))
                if err <= best_err:
                    best_err = err
                    best_idx = idx
            matched_idx = best_idx
        if matched_idx is None:
            return "bypass_segment_not_found", 0
        remove_indices.add(matched_idx)

    board.traces = [tr for idx, tr in enumerate(board.traces) if idx not in remove_indices]
    return None, -len(remove_indices)


def _apply_add_teardrop_pour(board: BoardGeometry, patch: AdditivePatch) -> tuple[str | None, int]:
    """Add tapered teardrop `CopperPolygon` and/or fan `TraceSegment`s connecting a via/pad."""
    if not patch.net:
        return "missing_net", 0
    params = patch.params
    layer = str(params.get("layer") or patch.layer or "").strip()
    if not layer:
        return "missing_layer", 0
    copper_names = [ly.name for ly in board.copper_layers()]
    if copper_names and layer not in copper_names:
        return "unknown_copper_layer", 0

    raw_poly = params.get("polygon_mm", ())
    raw_lines = params.get("lines_mm", ())
    if not isinstance(raw_poly, (list, tuple)) or not isinstance(raw_lines, (list, tuple)):
        return "invalid_teardrop_primitives", 0
    if not raw_poly and not raw_lines:
        return "empty_teardrop_primitives", 0

    added_poly: CopperPolygon | None = None
    if raw_poly:
        if len(raw_poly) < 3:
            return "invalid_teardrop_polygon", 0
        pts: list[Point2D] = []
        for item in raw_poly:
            pt = _as_point(item)
            if pt is None:
                return "invalid_teardrop_polygon", 0
            pts.append(pt)
        poly = Polygon(pts)
        if not poly.is_valid:
            poly = shp.make_valid(poly)
        if not isinstance(poly, Polygon):
            parts = [p for p in shp.get_parts(poly) if isinstance(p, Polygon) and p.area > 1.0e-9]
            if not parts:
                return "invalid_teardrop_polygon", 0
            poly = max(parts, key=lambda p: p.area)
        if poly.is_empty or poly.area <= 1.0e-9:
            return "invalid_teardrop_polygon", 0
        ext = tuple((float(x), float(y)) for x, y in poly.exterior.coords)
        added_poly = CopperPolygon(net=patch.net, layer=layer, exterior_mm=ext)

    new_segs: list[TraceSegment] = []
    for item in raw_lines:
        if not isinstance(item, (list, tuple)) or len(item) != 5:
            return "invalid_teardrop_line", 0
        vals = [_as_float(v) for v in item]
        if any(v is None for v in vals):
            return "invalid_teardrop_line", 0
        sx, sy, ex, ey, w = (float(v) for v in vals)  # type: ignore[arg-type]
        if w <= 0.0:
            return "invalid_teardrop_line", 0
        if math.hypot(ex - sx, ey - sy) > 1.0e-9:
            new_segs.append(
                TraceSegment(
                    net=patch.net,
                    layer=layer,
                    start_mm=(sx, sy),
                    end_mm=(ex, ey),
                    width_mm=w,
                    editable=False,
                )
            )

    if added_poly is None and not new_segs:
        return "empty_teardrop_primitives", 0
    if added_poly is not None:
        board.polygons.append(added_poly)
    if new_segs:
        board.traces.extend(new_segs)
    _repour_foreign_polygons(
        board,
        traces=new_segs,
        polygons=(added_poly,) if added_poly is not None else (),
    )
    return None, len(new_segs)


def _apply_route_anchor_span(
    board: BoardGeometry, patch: AdditivePatch
) -> tuple[str | None, int, int]:
    """Apply a locked anchor-to-anchor routed span (tracks, arcs, vias, optional replacement)."""
    params = patch.params
    locked = bool(params.get("lock", True))
    replace_existing = bool(params.get("replace_existing_span", False))
    raw_arc_segs = params.get("arc_segments", 8)
    arc_segments = int(raw_arc_segs) if isinstance(raw_arc_segs, int) and raw_arc_segs >= 2 else 8

    raw_tracks = params.get("tracks_mm", ())
    raw_vias = params.get("vias_mm", ())
    if not isinstance(raw_tracks, (list, tuple)) or not isinstance(raw_vias, (list, tuple)):
        return "invalid_anchor_span_payload", 0, 0

    copper_names = [ly.name for ly in board.copper_layers()]
    new_segments: list[TraceSegment] = []
    track_nets: set[str] = set()
    track_layers: set[str] = set()
    next_arc_id = _next_arc_id(board.traces)

    for track in raw_tracks:
        if not isinstance(track, Mapping):
            return "invalid_anchor_span_track", 0, 0
        t_net = str(track.get("net") or patch.net or "").strip()
        t_layer = str(track.get("layer") or patch.layer or "").strip()
        t_width = _as_float(track.get("width_mm"))
        if not t_net or not t_layer or t_width is None or t_width <= 0.0:
            return "invalid_anchor_span_track", 0, 0
        if copper_names and t_layer not in copper_names:
            return "unknown_copper_layer", 0, 0
        lines_raw = track.get("lines_mm", ())
        arcs_raw = track.get("arcs_mm", ())
        if not isinstance(lines_raw, (list, tuple)) or not isinstance(arcs_raw, (list, tuple)):
            return "invalid_anchor_span_primitives", 0, 0

        for item in lines_raw:
            if not isinstance(item, (list, tuple)) or len(item) not in (4, 5):
                return "invalid_anchor_span_line", 0, 0
            vals = [_as_float(v) for v in item]
            if any(v is None for v in vals):
                return "invalid_anchor_span_line", 0, 0
            sx, sy, ex, ey = (float(vals[0]), float(vals[1]), float(vals[2]), float(vals[3]))  # type: ignore[arg-type]
            lw = float(vals[4]) if len(vals) == 5 else t_width  # type: ignore[arg-type]
            if lw <= 0.0:
                return "invalid_anchor_span_line", 0, 0
            if math.hypot(ex - sx, ey - sy) > 1.0e-9:
                new_segments.append(
                    TraceSegment(
                        net=t_net,
                        layer=t_layer,
                        start_mm=(sx, sy),
                        end_mm=(ex, ey),
                        width_mm=lw,
                        editable=not locked,
                    )
                )

        for item in arcs_raw:
            if not isinstance(item, (list, tuple)) or len(item) not in (5, 6):
                return "invalid_anchor_span_arc", 0, 0
            vals = [_as_float(v) for v in item]
            if any(v is None for v in vals):
                return "invalid_anchor_span_arc", 0, 0
            asx, asy, aex, aey, angle_deg = (
                float(vals[0]),  # type: ignore[arg-type]
                float(vals[1]),  # type: ignore[arg-type]
                float(vals[2]),  # type: ignore[arg-type]
                float(vals[3]),  # type: ignore[arg-type]
                float(vals[4]),  # type: ignore[arg-type]
            )
            aw = float(vals[5]) if len(vals) == 6 else t_width  # type: ignore[arg-type]
            if aw <= 0.0 or abs(angle_deg) <= 1.0e-6 or abs(angle_deg) >= 360.0:
                return "invalid_anchor_span_arc", 0, 0
            chords, arc_mid, arc_len = _discretize_arc_with_meta_mm(
                (asx, asy), (aex, aey), angle_deg, arc_segments
            )
            if not chords:
                continue
            aid = next_arc_id
            next_arc_id += 1
            per_chord_len = arc_len / len(chords)
            for ca, cb in chords:
                new_segments.append(
                    TraceSegment(
                        net=t_net,
                        layer=t_layer,
                        start_mm=ca,
                        end_mm=cb,
                        width_mm=aw,
                        editable=False,
                        is_arc=True,
                        arc_id=aid,
                        arc_mid_mm=arc_mid,
                        arc_length_mm=per_chord_len,
                    )
                )
        track_nets.add(t_net)
        track_layers.add(t_layer)

    new_vias: list[Via] = []
    for via_item in raw_vias:
        if not isinstance(via_item, Mapping):
            return "invalid_anchor_span_via", 0, 0
        v_net = str(via_item.get("net") or patch.net or "").strip()
        vx = _as_float(via_item.get("x_mm"))
        vy = _as_float(via_item.get("y_mm"))
        if not v_net or vx is None or vy is None:
            return "invalid_anchor_span_via", 0, 0
        drill = _as_float(via_item.get("drill_mm", DEFAULT_VIA_DRILL_MM))
        pad = _as_float(via_item.get("pad_mm", DEFAULT_VIA_PAD_MM))
        if drill is None or drill <= 0.0 or pad is None or pad < drill:
            return "invalid_via_size", 0, 0
        start_l = str(via_item.get("start_layer") or "").strip()
        end_l = str(via_item.get("end_layer") or "").strip()
        if not start_l or not end_l:
            if len(copper_names) >= 2:
                start_l, end_l = copper_names[0], copper_names[-1]
            elif len(copper_names) == 1:
                start_l, end_l = copper_names[0], copper_names[0]
            else:
                return "no_copper_layers", 0, 0
        if copper_names and (start_l not in copper_names or end_l not in copper_names):
            return "unknown_via_layer", 0, 0
        if any(
            v.net == v_net and math.hypot(v.x_mm - vx, v.y_mm - vy) <= DUPLICATE_VIA_TOL_MM
            for v in (*board.vias, *new_vias)
        ):
            continue
        new_vias.append(
            Via(
                net=v_net,
                x_mm=vx,
                y_mm=vy,
                drill_mm=drill,
                pad_mm=pad,
                start_layer=start_l,
                end_layer=end_l,
            )
        )

    if not new_segments and not new_vias:
        return "empty_anchor_span_primitives", 0, 0

    removed_count = 0
    if replace_existing:
        raw_old = params.get("old_segments_mm", ())
        if isinstance(raw_old, (list, tuple)) and raw_old:
            remove_indices: set[int] = set()
            for item in raw_old:
                if not isinstance(item, (list, tuple)) or len(item) not in (4, 5):
                    continue
                vals = [_as_float(v) for v in item]
                if any(v is None for v in vals):
                    continue
                osx, osy, oex, oey = (
                    float(vals[0]),  # type: ignore[arg-type]
                    float(vals[1]),  # type: ignore[arg-type]
                    float(vals[2]),  # type: ignore[arg-type]
                    float(vals[3]),  # type: ignore[arg-type]
                )
                best_idx: int | None = None
                best_err = _ENDPOINT_MATCH_TOL_MM
                for idx, tr in enumerate(board.traces):
                    if idx in remove_indices:
                        continue
                    if track_nets and tr.net not in track_nets:
                        continue
                    if track_layers and tr.layer not in track_layers:
                        continue
                    err = _endpoint_mismatch(tr, (osx, osy), (oex, oey))
                    if err <= best_err:
                        best_err = err
                        best_idx = idx
                if best_idx is not None:
                    remove_indices.add(best_idx)
            if remove_indices:
                board.traces = [
                    tr for idx, tr in enumerate(board.traces) if idx not in remove_indices
                ]
                removed_count = len(remove_indices)

    board.traces.extend(new_segments)
    board.vias.extend(new_vias)

    # Simulate EDA `rebuildAllCopperRegions()` by clearing repourable foreign polygons
    # around new route tracks and layer-transition vias.
    _repour_foreign_polygons(board, traces=new_segments, vias=new_vias)

    return None, len(new_segments) - removed_count, len(new_vias)


def _clone_board_for_patch(board: BoardGeometry) -> BoardGeometry:
    """Fast structural clone of `BoardGeometry` preserving full isolation from the original.

    All geometric primitives (`TraceSegment`, `Via`, `Pad`, `CopperPolygon`,
    `KeepoutRegion`, `PourRegion`, `StackupLayer`, `NetInfo`, `NetClassSpec`,
    `SilkscreenText`, `BoardOutline`, `BoardDesignRules`) are frozen immutable
    dataclasses, so only mutable containers and nested dicts need fresh copies.
    """
    return replace(
        board,
        stackup=list(board.stackup),
        nets=dict(board.nets),
        polygons=list(board.polygons),
        traces=list(board.traces),
        vias=list(board.vias),
        pads=list(board.pads),
        keepouts=list(board.keepouts),
        components=[
            replace(
                c,
                attributes=dict(c.attributes),
                pin_functions=dict(c.pin_functions),
                pin_types=dict(c.pin_types),
            )
            for c in board.components
        ],
        pours=list(board.pours),
        layer_id_to_name=dict(board.layer_id_to_name),
        parse_warnings=list(board.parse_warnings),
        stackup_detection=(
            copy.deepcopy(board.stackup_detection)
            if board.stackup_detection is not None
            else None
        ),
        net_classes=list(board.net_classes),
        variants=[
            replace(v, fields={k: dict(fv) for k, fv in v.fields.items()})
            for v in board.variants
        ]
        if board.variants
        else [],
        silkscreen_texts=list(board.silkscreen_texts),
        net_aliases=dict(board.net_aliases),
    )


def apply_patches_to_geometry(
    board: BoardGeometry,
    patches: Sequence[AdditivePatch],
) -> tuple[BoardGeometry, VirtualPatchSummary]:
    """Apply `patches` to a clone of `board` and return `(patched_board, summary)`.

    Patches are applied in order, so a later via patch sees vias added by earlier ones
    (duplicates within `DUPLICATE_VIA_TOL_MM` on the same net are skipped). Unusable
    patches are recorded in `summary.skipped_patches` instead of raising.
    """
    patched = _clone_board_for_patch(board)
    applied: list[str] = []
    skipped: list[tuple[str, str]] = []
    added_vias = 0
    widened = 0
    route_segments = straps = 0
    invalidated: set[str] = set()

    for patch in patches:
        if widening_disabled(patch.kind):
            skipped.append((patch.patch_id, "unsupported_kind"))
            continue
        if is_line_plan(patch):
            # Compile and bind the entire edit ledger before mutating the
            # clone. A stale third segment must not leave two partial edits.
            try:
                routes = parse_routes(patch)
                edits = Scene(patched, params=patch.params).validate(routes)
            except (TypeError, ValueError) as exc:
                reason = str(exc)
            else:
                added_chamfers: list[CopperPolygon] = []
                edited_lines: list[TraceSegment] = []
                for route in routes:
                    for points in route.chamfers:
                        cp = CopperPolygon(patch.net, patch.layer, (*points, points[0]))
                        patched.polygons.append(cp)
                        added_chamfers.append(cp)
                    if route.is_fill_only:
                        widened += 1
                for index, line in edits:
                    if index is None:
                        patched.traces.append(line)
                        route_segments += 1
                    else:
                        patched.traces[index] = line
                        widened += 1
                    edited_lines.append(line)
                if patch.kind != PatchKind.ADD_COPPER_STRAP:
                    _repour_foreign_polygons(
                        patched, traces=edited_lines, polygons=added_chamfers
                    )
                straps += int(patch.kind == PatchKind.ADD_COPPER_STRAP)
                reason = None
        elif patch.kind == PatchKind.MEANDER_TRACE:
            reason, meander_delta = _apply_meander_trace(patched, patch)
            if reason is None:
                route_segments += meander_delta
        elif patch.kind == PatchKind.MOVE_STITCHING_VIA:
            reason = _apply_move_stitching_via(patched, patch)
        elif patch.kind == PatchKind.ADD_KEEPOUT_REGION:
            reason = _apply_add_keepout_region(patched, patch)
        elif patch.kind == PatchKind.SPLIT_ESD_BYPASS:
            reason, esd_delta = _apply_split_esd_bypass(patched, patch)
            if reason is None:
                route_segments += esd_delta
        elif patch.kind == PatchKind.ADD_TEARDROP_POUR:
            reason, td_delta = _apply_add_teardrop_pour(patched, patch)
            if reason is None:
                route_segments += td_delta
        elif patch.kind == PatchKind.ROUTE_ANCHOR_SPAN:
            reason, span_seg_delta, span_vias = _apply_route_anchor_span(patched, patch)
            if reason is None:
                route_segments += span_seg_delta
                added_vias += span_vias
        elif patch.kind == PatchKind.WIDEN_TRACE:
            reason = _apply_widen_trace(patched, patch)
            if reason is None:
                widened += 1
        elif patch.kind == PatchKind.FIT_MLCC:
            reason = _apply_mlcc(patched, patch)
        elif patch.kind in _VIA_KINDS:
            reason = _apply_add_via(patched, patch)
            if reason is None:
                added_vias += 1
        else:  # pragma: no cover - future PatchKind values
            reason = f"unsupported_kind:{patch.kind}"

        if reason is None:
            applied.append(patch.patch_id)
            invalidated.update(invalidated_models_for_patch(patch))
        else:
            skipped.append((patch.patch_id, reason))

    summary = VirtualPatchSummary(
        applied_patch_ids=tuple(applied),
        skipped_patches=tuple(skipped),
        added_vias=added_vias,
        added_stub_segments=len(patched.traces) - len(board.traces) - route_segments,
        added_route_segments=route_segments,
        added_straps=straps,
        widened_traces=widened,
        invalidated_models=tuple(sorted(invalidated)),
    )
    return patched, summary
