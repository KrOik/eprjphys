"""Shapely-verified free-space additive layout patch generator.

Generates non-destructive `AdditivePatch` proposals for all four `PatchKind`s:
- `WIDEN_TRACE`: widen neckdown bottleneck traces within available clearance
- `ADD_THERMAL_VIA`: place thermal vias around hot pads / thermal hotspots
- `ADD_CURRENT_VIA`: place parallel current vias near overloaded layer transitions
- `ADD_STITCHING_VIA`: place return-path stitching vias near split/transition crossings

Every candidate coordinate and width is snapped to the board mil grid BEFORE
Shapely collision verification against `KeepoutRegion`s (`REGION`), foreign-net
copper/pads/vias, and inner-plane antipad clearances. Blocked candidates are
downgraded into non-destructive engineering advice (`DowngradedRecommendation`).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field

from shapely import make_valid
from shapely.geometry import LineString, Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from eprjphys.core.ir import BoardGeometry, Pad, Point2D, TraceSegment, Via
from eprjphys.core.units import MIL_TO_MM
from eprjphys.patching.models import AdditivePatch, PatchKind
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
    max_trace_width_mm: float = 3.0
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


@dataclass(slots=True)
class PatchGenerationResult:
    """Combined output of verified additive patches and downgraded advice."""

    patches: list[AdditivePatch] = field(default_factory=list)
    downgrade_advice: list[DowngradedRecommendation] = field(default_factory=list)


def snap_mm_to_mil_grid(value_mm: float, grid_snap_mil: float = 1.0) -> float:
    """Round a millimeter coordinate or dimension onto the board mil snap grid."""
    if grid_snap_mil <= 0.0:
        return float(value_mm)
    mils = float(value_mm) / MIL_TO_MM
    snapped_mils = round(mils / grid_snap_mil) * grid_snap_mil
    return round(snapped_mils * MIL_TO_MM, 6)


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
    cleaned = make_valid(poly)
    return None if cleaned.is_empty else cleaned


def _pad_box(pad: Pad) -> Polygon:
    hx = max(pad.width_mm / 2.0, 1.0e-4)
    hy = max(pad.height_mm / 2.0, 1.0e-4)
    return Polygon(
        [
            (pad.x_mm - hx, pad.y_mm - hy),
            (pad.x_mm + hx, pad.y_mm - hy),
            (pad.x_mm + hx, pad.y_mm + hy),
            (pad.x_mm - hx, pad.y_mm + hy),
        ]
    )


def _layer_matches(item_layer: str, target_layer: str) -> bool:
    low = item_layer.strip().lower()
    return item_layer == target_layer or low in {"all", "*", "multilayer"}


def _copper_layer_span(
    board: BoardGeometry,
    start_layer: str | None = None,
    end_layer: str | None = None,
) -> list[str]:
    ordered = [layer.name for layer in board.copper_layers()]
    if not ordered:
        layers = [name for name in (start_layer, end_layer) if name]
        return list(dict.fromkeys(layers)) or ["TopLayer"]
    if start_layer is None or end_layer is None:
        return ordered
    if start_layer in ordered and end_layer in ordered:
        i0, i1 = ordered.index(start_layer), ordered.index(end_layer)
        lo, hi = (i0, i1) if i0 <= i1 else (i1, i0)
        return ordered[lo : hi + 1]
    return ordered


def _via_spans_layer(via: Via, layer: str, ordered_layers: list[str]) -> bool:
    if via.start_layer == layer or via.end_layer == layer:
        return True
    if (
        via.start_layer in ordered_layers
        and via.end_layer in ordered_layers
        and layer in ordered_layers
    ):
        i0 = ordered_layers.index(via.start_layer)
        i1 = ordered_layers.index(via.end_layer)
        idx = ordered_layers.index(layer)
        lo, hi = (i0, i1) if i0 <= i1 else (i1, i0)
        return lo <= idx <= hi
    return True


def _keepout_obstacles(board: BoardGeometry, layer: str) -> BaseGeometry | None:
    geoms: list[BaseGeometry] = []
    for ko in board.keepouts:
        if _layer_matches(ko.layer, layer):
            cleaned = _clean_poly(ko.exterior_mm)
            if cleaned is not None:
                geoms.append(cleaned)
    return unary_union(geoms) if geoms else None


def _foreign_obstacles(
    board: BoardGeometry,
    target_net: str,
    layer: str,
    ordered_layers: list[str],
    *,
    include_polygons: bool = True,
) -> BaseGeometry | None:
    geoms: list[BaseGeometry] = []

    for trace in board.traces:
        if trace.layer == layer and trace.net != target_net:
            seg = LineString([trace.start_mm, trace.end_mm])
            if seg.length > 1.0e-6:
                geoms.append(seg.buffer(max(trace.width_mm / 2.0, 1.0e-4)))

    if include_polygons:
        for poly in board.polygons:
            if poly.layer == layer and poly.net != target_net:
                cleaned = _clean_poly(poly.exterior_mm, poly.holes_mm)
                if cleaned is not None:
                    geoms.append(cleaned)

    for pad in board.pads:
        if _layer_matches(pad.layer, layer) and pad.net != target_net:
            geoms.append(_pad_box(pad))

    for via in board.vias:
        if via.net != target_net and _via_spans_layer(via, layer, ordered_layers):
            geoms.append(Point(via.x_mm, via.y_mm).buffer(max(via.pad_mm / 2.0, 1.0e-4)))

    return unary_union(geoms) if geoms else None


def _same_net_copper_on_layer(
    board: BoardGeometry,
    target_net: str,
    layer: str,
) -> BaseGeometry | None:
    geoms: list[BaseGeometry] = []
    for poly in board.polygons:
        if poly.layer == layer and poly.net == target_net:
            cleaned = _clean_poly(poly.exterior_mm, poly.holes_mm)
            if cleaned is not None:
                geoms.append(cleaned)
    for trace in board.traces:
        if trace.layer == layer and trace.net == target_net:
            seg = LineString([trace.start_mm, trace.end_mm])
            if seg.length > 1.0e-6:
                geoms.append(seg.buffer(max(trace.width_mm / 2.0, 1.0e-4)))
    for pad in board.pads:
        if _layer_matches(pad.layer, layer) and pad.net == target_net:
            geoms.append(_pad_box(pad))
    return unary_union(geoms) if geoms else None


def _check_via_free_space(
    board: BoardGeometry,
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
    ordered_layers = [layer.name for layer in board.copper_layers()]
    outer_layers = (
        {ordered_layers[0], ordered_layers[-1]} if len(ordered_layers) >= 2 else set(layers)
    )
    adj_layers_map = adjacent_copper_layers(board)

    pt = Point(x_mm, y_mm)
    annular_clearance_geom = pt.buffer(pad_mm / 2.0 + constraints.clearance_mm)
    antipad_geom = pt.buffer(pad_mm / 2.0 + constraints.antipad_clearance_mm)

    # Check spacing against existing board vias (both same-net and foreign-net).
    for existing in board.vias:
        min_center_dist = (existing.pad_mm + pad_mm) / 2.0 + constraints.clearance_mm
        if math.hypot(existing.x_mm - x_mm, existing.y_mm - y_mm) < min_center_dist - 1.0e-6:
            reason = (
                "foreign_via_clearance" if existing.net != net else "existing_same_net_via_overlap"
            )
            return False, reason

    # Check spacing against already-accepted candidate vias in this batch.
    for px, py, p_pad in placed_vias:
        min_center_dist = (p_pad + pad_mm) / 2.0 + constraints.clearance_mm
        if math.hypot(px - x_mm, py - y_mm) < min_center_dist - 1.0e-6:
            return False, "candidate_via_overlap"

    for layer in layers:
        ko_geom = _keepout_obstacles(board, layer)
        if ko_geom is not None and ko_geom.intersects(annular_clearance_geom):
            return False, f"keepout_region:{layer}"

        is_inner = layer not in outer_layers
        foreign_non_poly = _foreign_obstacles(
            board, net, layer, ordered_layers, include_polygons=False
        )
        check_geom = antipad_geom if is_inner else annular_clearance_geom
        if foreign_non_poly is not None and foreign_non_poly.intersects(check_geom):
            return False, (
                f"inner_plane_antipad_conflict:{layer}"
                if is_inner
                else f"foreign_copper_clearance:{layer}"
            )

        if is_inner and constraints.allow_inner_plane_antipad:
            # An inner foreign pour receives an automatic antipad during repour,
            # provided that antipad does not punch a void under an adjacent high-speed trace.
            foreign_polys = [
                g
                for poly in board.polygons
                if poly.layer == layer and poly.net != net
                and (g := _clean_poly(poly.exterior_mm, poly.holes_mm)) is not None
            ]
            if foreign_polys and unary_union(foreign_polys).intersects(antipad_geom):
                adj_sig_layers = set(adj_layers_map.get(layer, ()))
                for tr in board.traces:
                    if tr.layer not in adj_sig_layers or not is_high_speed_net(tr.net, board):
                        continue
                    seg = LineString([tr.start_mm, tr.end_mm])
                    if seg.length > 1.0e-6 and seg.buffer(tr.width_mm / 2.0).intersects(
                        antipad_geom
                    ):
                        return False, f"inner_plane_antipad_return_path:{layer}"
        else:
            foreign_all = _foreign_obstacles(
                board, net, layer, ordered_layers, include_polygons=True
            )
            if foreign_all is not None and foreign_all.intersects(annular_clearance_geom):
                return False, f"foreign_copper_clearance:{layer}"

    return True, "ok"


def _check_widen_trace_free_space(
    board: BoardGeometry,
    trace: TraceSegment,
    new_width_mm: float,
    constraints: PatchConstraints,
) -> tuple[bool, str]:
    """Verify full swept widened trace `buffer(w'/2)` on both sides against obstacles."""
    ordered_layers = [layer.name for layer in board.copper_layers()]
    seg = LineString([trace.start_mm, trace.end_mm])
    if seg.length <= 1.0e-6:
        return False, "degenerate_trace"

    swept = seg.buffer(new_width_mm / 2.0 + constraints.clearance_mm, cap_style="round")

    ko_geom = _keepout_obstacles(board, trace.layer)
    if ko_geom is not None and ko_geom.intersects(swept):
        return False, f"keepout_region:{trace.layer}"

    foreign_geom = _foreign_obstacles(
        board,
        trace.net,
        trace.layer,
        ordered_layers,
        include_polygons=True,
    )
    if foreign_geom is not None and foreign_geom.intersects(swept):
        return False, f"foreign_copper_clearance:{trace.layer}"

    return True, "ok"


def verify_patch_clearance(
    board: BoardGeometry,
    patch: AdditivePatch,
    constraints: PatchConstraints | None = None,
) -> tuple[bool, str]:
    """Independently verify whether `patch` satisfies Shapely free-space clearance rules."""
    cfg = constraints or PatchConstraints()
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
        return _check_widen_trace_free_space(board, pseudo, target_w, cfg)

    x_mm = float(patch.params["x_mm"])
    y_mm = float(patch.params["y_mm"])
    pad_mm = float(patch.params.get("pad_mm", cfg.thermal_via_pad_mm))
    layers = _copper_layer_span(
        board,
        start_layer=patch.params.get("start_layer"),
        end_layer=patch.params.get("end_layer"),
    )
    return _check_via_free_space(
        board,
        x_mm=x_mm,
        y_mm=y_mm,
        net=patch.net,
        pad_mm=pad_mm,
        layers=layers,
        constraints=cfg,
    )


def _find_nearest_trace(
    board: BoardGeometry,
    hotspot: IrDropHotspot,
    max_search_dist_mm: float = 5.0,
) -> TraceSegment | None:
    pt = Point(hotspot.x_mm, hotspot.y_mm)
    best: TraceSegment | None = None
    best_dist = max_search_dist_mm
    for trace in board.traces:
        if trace.net != hotspot.net or trace.layer != hotspot.layer:
            continue
        seg = LineString([trace.start_mm, trace.end_mm])
        dist = float(seg.distance(pt))
        if dist <= best_dist:
            best_dist = dist
            best = trace
    return best


def _ring_candidates(center: Point2D, radii_mm: Sequence[float]) -> list[Point2D]:
    pts: list[Point2D] = []
    for radius in radii_mm:
        for k in range(8):
            angle = k * (math.pi / 4.0)
            pts.append((center[0] + radius * math.cos(angle), center[1] + radius * math.sin(angle)))
    return pts


def _resolve_thermal_net(board: BoardGeometry, hotspot: ThermalHotspot) -> str:
    if hotspot.net:
        return hotspot.net
    if hotspot.refdes:
        ref_pads = [p for p in board.pads if p.refdes == hotspot.refdes and p.net]
        if ref_pads:
            nearest = min(
                ref_pads,
                key=lambda p: math.hypot(p.x_mm - hotspot.x_mm, p.y_mm - hotspot.y_mm),
            )
            return nearest.net
    for net_name, info in board.nets.items():
        if info.is_ground:
            return net_name
    return "GND"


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
    patches: list[AdditivePatch] = []
    downgrades: list[DowngradedRecommendation] = []
    placed_vias: list[tuple[float, float, float]] = []
    widened_traces: set[tuple[str, str, Point2D, Point2D]] = set()

    # 1. WIDEN_TRACE from IR-Drop neckdown hotspots (ranked by |J| descending).
    ranked_ir = sorted(
        ir_hotspots,
        key=lambda h: (-h.current_density_a_per_mm2, -h.ir_drop_mv),
    )
    widen_count = 0
    for idx, hs in enumerate(ranked_ir, start=1):
        if widen_count >= cfg.max_patches_per_kind:
            break
        trace = _find_nearest_trace(board, hs)
        if trace is None:
            downgrades.append(
                DowngradedRecommendation(
                    candidate_id=f"widen_{idx:02d}",
                    kind=PatchKind.WIDEN_TRACE,
                    net=hs.net,
                    layer=hs.layer,
                    x_mm=hs.x_mm,
                    y_mm=hs.y_mm,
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

        desired = (
            min(hs.suggested_width_mm, cfg.max_trace_width_mm)
            if hs.suggested_width_mm is not None
            else min(trace.width_mm * cfg.widen_factor, cfg.max_trace_width_mm)
        )
        # Try full desired width, then progressive smaller widths (all snapped to mil grid).
        span_w = desired - trace.width_mm
        trial_widths = [
            snap_mm_to_mil_grid(desired, cfg.grid_snap_mil),
            snap_mm_to_mil_grid(trace.width_mm + 0.65 * span_w, cfg.grid_snap_mil),
            snap_mm_to_mil_grid(trace.width_mm + 0.35 * span_w, cfg.grid_snap_mil),
        ]
        # Deduplicate while preserving descending order.
        unique_widths: list[float] = []
        for w in trial_widths:
            if w >= trace.width_mm + cfg.min_trace_widen_delta_mm and w not in unique_widths:
                unique_widths.append(w)

        accepted_width: float | None = None
        last_reason = "insufficient_widen_delta"
        for cand_w in unique_widths:
            ok, reason = _check_widen_trace_free_space(board, trace, cand_w, cfg)
            if ok:
                accepted_width = cand_w
                break
            last_reason = reason

        if accepted_width is not None:
            widened_traces.add(trace_key)
            widen_count += 1
            snapped_start = snap_point_to_mil_grid(trace.start_mm, cfg.grid_snap_mil)
            snapped_end = snap_point_to_mil_grid(trace.end_mm, cfg.grid_snap_mil)
            patches.append(
                AdditivePatch(
                    patch_id=f"p_widen_{widen_count:02d}",
                    kind=PatchKind.WIDEN_TRACE,
                    net=trace.net,
                    layer=trace.layer,
                    params={
                        "start_mm": snapped_start,
                        "end_mm": snapped_end,
                        "original_width_mm": trace.width_mm,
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
                    x_mm=hs.x_mm,
                    y_mm=hs.y_mm,
                    blocking_reason=last_reason,
                    advice=(
                        f"Cannot widen {trace.net} trace on {trace.layer} at "
                        f"({hs.x_mm:.2f}, {hs.y_mm:.2f}) mm ({last_reason}); "
                        "increase copper weight to 2 oz or add a parallel power pour/layer."
                    ),
                )
            )

    # 2. ADD_THERMAL_VIA from thermal hotspots (ranked by temp_c descending).
    ranked_th = sorted(thermal_hotspots, key=lambda h: (-h.temp_c, -h.temp_rise_c))
    all_copper_layers = _copper_layer_span(board)
    thermal_count = 0
    for idx, hs in enumerate(ranked_th, start=1):
        if thermal_count >= cfg.max_patches_per_kind:
            break
        net = _resolve_thermal_net(board, hs)
        candidates = [
            (hs.x_mm, hs.y_mm),
            *_ring_candidates((hs.x_mm, hs.y_mm), (0.8, 1.2, 1.6, 2.0)),
        ]

        chosen: Point2D | None = None
        last_reason = "no_free_space"
        for raw_pt in candidates:
            sx, sy = snap_point_to_mil_grid(raw_pt, cfg.grid_snap_mil)
            ok, reason = _check_via_free_space(
                board,
                x_mm=sx,
                y_mm=sy,
                net=net,
                pad_mm=cfg.thermal_via_pad_mm,
                layers=all_copper_layers,
                constraints=cfg,
                placed_vias=placed_vias,
            )
            if ok:
                chosen = (sx, sy)
                break
            last_reason = reason

        if chosen is not None:
            thermal_count += 1
            placed_vias.append((chosen[0], chosen[1], cfg.thermal_via_pad_mm))
            patches.append(
                AdditivePatch(
                    patch_id=f"p_tvia_{thermal_count:02d}",
                    kind=PatchKind.ADD_THERMAL_VIA,
                    net=net,
                    layer=hs.layer,
                    params={
                        "x_mm": chosen[0],
                        "y_mm": chosen[1],
                        "drill_mm": cfg.thermal_via_drill_mm,
                        "pad_mm": cfg.thermal_via_pad_mm,
                        "start_layer": all_copper_layers[0],
                        "end_layer": all_copper_layers[-1],
                        "refdes": hs.refdes,
                    },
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
                    x_mm=hs.x_mm,
                    y_mm=hs.y_mm,
                    blocking_reason=last_reason,
                    advice=(
                        f"No free via site around thermal hotspot "
                        f"({hs.x_mm:.2f}, {hs.y_mm:.2f}) mm ({last_reason}); "
                        "widen copper heat-spreader or add chassis thermal pad."
                    ),
                )
            )

    # 3. ADD_CURRENT_VIA from overloaded vias (ranked by utilization descending).
    ranked_vias = sorted(
        overloaded_vias,
        key=lambda v: (-v.utilization_ratio, -abs(v.current_a)),
    )
    current_via_count = 0
    for idx, ov in enumerate(ranked_vias, start=1):
        if current_via_count >= cfg.max_patches_per_kind:
            break
        span_layers = _copper_layer_span(board, ov.start_layer, ov.end_layer)
        pad_mm = max(cfg.current_via_pad_mm, ov.pad_mm)
        drill_mm = max(cfg.current_via_drill_mm, ov.drill_mm)
        min_r = pad_mm + cfg.clearance_mm + 0.15
        candidates = _ring_candidates(
            (ov.x_mm, ov.y_mm),
            (min_r, min_r + 0.4, min_r + 0.8, min_r + 1.2),
        )

        start_cu = _same_net_copper_on_layer(board, ov.net, ov.start_layer)
        end_cu = _same_net_copper_on_layer(board, ov.net, ov.end_layer)

        best_on_copper: Point2D | None = None
        best_any: Point2D | None = None
        last_reason = "no_free_space"

        for raw_pt in candidates:
            sx, sy = snap_point_to_mil_grid(raw_pt, cfg.grid_snap_mil)
            ok, reason = _check_via_free_space(
                board,
                x_mm=sx,
                y_mm=sy,
                net=ov.net,
                pad_mm=pad_mm,
                layers=span_layers,
                constraints=cfg,
                placed_vias=placed_vias,
            )
            if not ok:
                last_reason = reason
                continue
            pt = Point(sx, sy)
            on_start = start_cu is None or start_cu.covers(pt)
            on_end = end_cu is None or end_cu.covers(pt)
            if on_start and on_end:
                best_on_copper = (sx, sy)
                break
            if best_any is None:
                best_any = (sx, sy)

        chosen = best_on_copper or best_any
        if chosen is not None:
            current_via_count += 1
            placed_vias.append((chosen[0], chosen[1], pad_mm))
            patches.append(
                AdditivePatch(
                    patch_id=f"p_cvia_{current_via_count:02d}",
                    kind=PatchKind.ADD_CURRENT_VIA,
                    net=ov.net,
                    layer=f"{ov.start_layer}->{ov.end_layer}",
                    params={
                        "x_mm": chosen[0],
                        "y_mm": chosen[1],
                        "drill_mm": drill_mm,
                        "pad_mm": pad_mm,
                        "start_layer": ov.start_layer,
                        "end_layer": ov.end_layer,
                    },
                    rationale=(
                        f"Add parallel current via on {ov.net} ({ov.start_layer}->{ov.end_layer}) "
                        f"near overloaded via ({ov.current_a:.2f} A, "
                        f"{ov.utilization_ratio * 100:.0f}% util)."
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
                    x_mm=ov.x_mm,
                    y_mm=ov.y_mm,
                    blocking_reason=last_reason,
                    advice=(
                        f"Cannot place parallel current via for overloaded {ov.net} via at "
                        f"({ov.x_mm:.2f}, {ov.y_mm:.2f}) mm ({last_reason}); "
                        "increase barrel plating/drill or split current across another zone."
                    ),
                )
            )

    # 4. ADD_STITCHING_VIA from return-path crossings (ranked by severity_score descending).
    ranked_rp = sorted(return_path_crossings, key=lambda c: -c.severity_score)
    stitch_count = 0
    for idx, cr in enumerate(ranked_rp, start=1):
        if stitch_count >= cfg.max_patches_per_kind:
            break
        stitch_net = cr.stitching_net or "GND"
        base_pt = cr.suggested_stitching_via_mm
        candidates = [base_pt, *_ring_candidates(base_pt, (0.5, 0.9, 1.3))]

        chosen = None
        last_reason = "no_free_space"
        for raw_pt in candidates:
            sx, sy = snap_point_to_mil_grid(raw_pt, cfg.grid_snap_mil)
            ok, reason = _check_via_free_space(
                board,
                x_mm=sx,
                y_mm=sy,
                net=stitch_net,
                pad_mm=cfg.stitching_via_pad_mm,
                layers=all_copper_layers,
                constraints=cfg,
                placed_vias=placed_vias,
            )
            if ok:
                chosen = (sx, sy)
                break
            last_reason = reason

        if chosen is not None:
            stitch_count += 1
            placed_vias.append((chosen[0], chosen[1], cfg.stitching_via_pad_mm))
            patches.append(
                AdditivePatch(
                    patch_id=f"p_svia_{stitch_count:02d}",
                    kind=PatchKind.ADD_STITCHING_VIA,
                    net=stitch_net,
                    layer=cr.ref_layer,
                    params={
                        "x_mm": chosen[0],
                        "y_mm": chosen[1],
                        "drill_mm": cfg.stitching_via_drill_mm,
                        "pad_mm": cfg.stitching_via_pad_mm,
                        "start_layer": all_copper_layers[0],
                        "end_layer": all_copper_layers[-1],
                        "signal_net": cr.net,
                        "crossing_kind": cr.kind.value,
                    },
                    rationale=(
                        f"Add {stitch_net} stitching via at ({chosen[0]:.2f}, {chosen[1]:.2f}) mm "
                        f"for {cr.net} {cr.kind.value} over {cr.ref_layer}."
                    ),
                    fallback_advice=(
                        f"Stitching via blocked for {cr.net}; reroute signal away from reference "
                        "plane split or bridge split with a local decoupling capacitor."
                    ),
                )
            )
        else:
            downgrades.append(
                DowngradedRecommendation(
                    candidate_id=f"svia_{idx:02d}",
                    kind=PatchKind.ADD_STITCHING_VIA,
                    net=stitch_net,
                    layer=cr.ref_layer,
                    x_mm=base_pt[0],
                    y_mm=base_pt[1],
                    blocking_reason=last_reason,
                    advice=(
                        f"Cannot place {stitch_net} stitching via for {cr.net} ({cr.kind.value}) "
                        f"near ({base_pt[0]:.2f}, {base_pt[1]:.2f}) mm ({last_reason}); "
                        "reroute high-speed trace over solid ground or add split-bridging cap."
                    ),
                )
            )

    return PatchGenerationResult(patches=patches, downgrade_advice=downgrades)
