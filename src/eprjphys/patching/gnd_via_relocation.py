"""Shared standalone GND stitching-via safety checks, relocation search, and patch construction."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import TYPE_CHECKING

import shapely as shp
from shapely.geometry import LineString, Point
from shapely.geometry.base import BaseGeometry

from eprjphys.core.ir import BoardGeometry, Point2D, TraceSegment, Via
from eprjphys.core.net_classification import is_ground_like_net, is_unassigned_net_name
from eprjphys.patching.corridor import Scene, on_layer, region
from eprjphys.patching.models import AdditivePatch, PatchKind
from eprjphys.solvers.stitch_coverage import pad_shape

if TYPE_CHECKING:
    from eprjphys.patching.meander_common import KeepoutZone, MeanderConfig

STANDALONE_VIA_PAD_CLEAR_MM = 0.85
RELOCATED_VIA_OBSTACLE_CLEAR_MM = 0.80
REDUNDANT_GND_VIA_RADIUS_MM = 4.0

__all__ = [
    "REDUNDANT_GND_VIA_RADIUS_MM",
    "RELOCATED_VIA_OBSTACLE_CLEAR_MM",
    "STANDALONE_VIA_PAD_CLEAR_MM",
    "build_gnd_via_relocation_patch",
    "find_gnd_via_relocation_or_delete",
    "gnd_pour_union_by_layer",
    "is_standalone_gnd_via",
]


def _is_ground_net(board: BoardGeometry, net: str) -> bool:
    if not net or is_unassigned_net_name(net):
        return False
    ni = board.nets.get(net)
    if ni is not None and ni.is_ground:
        return True
    return is_ground_like_net(net)


def is_standalone_gnd_via(board: BoardGeometry, via: Via) -> bool:
    """True when `via` is a standalone GND stitching via (not near pads, not on traces)."""
    if via.is_tht_pad or not _is_ground_net(board, via.net):
        return False
    vpt = Point(via.x_mm, via.y_mm)
    for pad in board.pads:
        if pad.is_placeholder:
            continue
        if math.hypot(via.x_mm - pad.x_mm, via.y_mm - pad.y_mm) < STANDALONE_VIA_PAD_CLEAR_MM:
            return False
        if pad.width_mm > 0.0 and pad.height_mm > 0.0 and pad_shape(pad).distance(vpt) < 0.35:
            return False
    ep_tol = max(0.5 * via.pad_mm, 0.15)
    for tr in board.traces:
        if (
            math.hypot(via.x_mm - tr.start_mm[0], via.y_mm - tr.start_mm[1]) <= ep_tol
            or math.hypot(via.x_mm - tr.end_mm[0], via.y_mm - tr.end_mm[1]) <= ep_tol
        ):
            return False
        if tr.net == via.net and LineString((tr.start_mm, tr.end_mm)).distance(vpt) <= max(
            0.5 * tr.width_mm, 0.08
        ):
            return False
    return True


def gnd_pour_union_by_layer(board: BoardGeometry, gnd_net: str) -> dict[str, BaseGeometry]:
    """Collect explicit same-net GND pour/polygon unions per copper layer."""
    cu_names = [ly.name for ly in board.copper_layers()] or sorted(
        {p.layer for p in board.polygons} | {p.layer for p in board.pours}
    )
    by_layer: dict[str, BaseGeometry] = {}
    for ly in cu_names:
        geoms: list[BaseGeometry] = []
        for poly in board.polygons:
            if poly.net == gnd_net and on_layer(ly, poly.layer):
                geoms.append(region(poly.exterior_mm, poly.holes_mm))
        for pour in board.pours:
            if pour.net == gnd_net and on_layer(ly, pour.layer) and len(pour.exterior_mm) >= 3:
                geoms.append(region(pour.exterior_mm))
        if geoms:
            merged = shp.union_all(geoms)
            if not merged.is_empty:
                by_layer[ly] = merged
    return by_layer


def find_gnd_via_relocation_or_delete(
    board_free: BoardGeometry,
    scene_free: Scene,
    via: Via,
    meander_geom: BaseGeometry,
    seg: TraceSegment,
    nominal_w: float,
    side: int,
    amplitude_mm: float,
    config: MeanderConfig,
    si_keepouts: Sequence[KeepoutZone],
    gnd_pours: dict[str, BaseGeometry],
    already_placed: Sequence[Point2D],
) -> tuple[str, Point2D | None] | None:
    """Find a legal `(action, to_mm)` (`"move"` or `"delete"`) for a blocking standalone GND via."""
    seg_len = math.hypot(seg.end_mm[0] - seg.start_mm[0], seg.end_mm[1] - seg.start_mm[1])
    ux = (seg.end_mm[0] - seg.start_mm[0]) / seg_len
    uy = (seg.end_mm[1] - seg.start_mm[1]) / seg_len
    nx, ny = -uy * side, ux * side

    via_rad = 0.5 * via.pad_mm
    half_w = 0.5 * nominal_w
    min_drc = max(scene_free.limits.copper, scene_free.limits.hole) + config.clearance_margin_mm
    obs_clear = max(RELOCATED_VIA_OBSTACLE_CLEAR_MM, via_rad + min_drc)
    pad_clear = (via_rad + min_drc) if config.allow_via_between_pads else obs_clear

    cu_names = [ly.name for ly in board_free.copper_layers()]
    if cu_names and via.start_layer in cu_names and via.end_layer in cu_names:
        lo, hi = sorted((cu_names.index(via.start_layer), cu_names.index(via.end_layer)))
        spanned_layers = set(cu_names[lo : hi + 1])
    else:
        spanned_layers = set(cu_names) or {seg.layer}

    # Build candidate relocation points sorted by shortest displacement from `(via.x_mm, via.y_mm)`.
    cand_pts: list[Point2D] = []
    proj_t = (via.x_mm - seg.start_mm[0]) * ux + (via.y_mm - seg.start_mm[1]) * uy
    base_d = amplitude_mm + half_w + obs_clear + 0.05
    for d_off in (0.0, 0.3, 0.6, 1.0, 1.5, 2.0, 2.6):
        d_lat = base_d + d_off
        for dt in (0.0, -0.6, 0.6, -1.2, 1.2, -2.0, 2.0):
            t_pos = proj_t + dt
            cand_pts.append(
                (
                    round(seg.start_mm[0] + t_pos * ux + d_lat * nx, 3),
                    round(seg.start_mm[1] + t_pos * uy + d_lat * ny, 3),
                )
            )
    # Also sample polar rings around original via location (including opposite side of trunk).
    for rad in (0.9, 1.25, 1.6, 2.0, 2.5, 3.0, 3.5):
        for k in range(16):
            ang = (2.0 * math.pi * k) / 16.0
            cand_pts.append(
                (
                    round(via.x_mm + rad * math.cos(ang), 3),
                    round(via.y_mm + rad * math.sin(ang), 3),
                )
            )

    seen_pts: set[Point2D] = set()
    unique_cands: list[Point2D] = []
    for pt in cand_pts:
        if pt not in seen_pts:
            seen_pts.add(pt)
            unique_cands.append(pt)
    unique_cands.sort(key=lambda pt: math.hypot(pt[0] - via.x_mm, pt[1] - via.y_mm))

    relevant_pours = {ly: geom for ly, geom in gnd_pours.items() if ly in spanned_layers}

    for cx, cy in unique_cands:
        pt = Point(cx, cy)
        # 1. Board outline & edge clearance.
        if scene_free.outline is not None:
            if not scene_free.outline.covers(pt):
                continue
            if pt.distance(scene_free.outline.boundary) < scene_free.limits.edge + via_rad - 1.0e-9:
                continue

        # 2. Must lie on same-net GND pour wherever explicit GND pours exist on spanned layers.
        if relevant_pours:
            via_disk = pt.buffer(via_rad, quad_segs=16)
            if not all(pour_geom.covers(via_disk) for pour_geom in relevant_pours.values()):
                continue

        # 3. Outside planned meander envelope + >= 0.8 mm obstacle clearance.
        if meander_geom.distance(pt) - half_w < obs_clear - 1.0e-9:
            continue

        # 4. Keepouts (board keepouts + SI crystal keepouts).
        ko_blocked = False
        for ko in board_free.keepouts:
            if (
                any(on_layer(ly, ko.layer) for ly in spanned_layers)
                and region(ko.exterior_mm).distance(pt) < via_rad + config.clearance_margin_mm
            ):
                ko_blocked = True
                break
        if ko_blocked:
            continue
        for kz in si_keepouts:
            if ("xtal" in kz.reason.lower() or "晶振" in kz.reason) and kz.geometry.distance(
                pt
            ) < via_rad:
                ko_blocked = True
                break
        if ko_blocked:
            continue

        # 5. Distance from existing/placed vias.
        via_blocked = False
        for px, py in already_placed:
            if math.hypot(cx - px, cy - py) < max(
                RELOCATED_VIA_OBSTACLE_CLEAR_MM, 2.0 * via_rad + min_drc
            ):
                via_blocked = True
                break
        if via_blocked:
            continue
        for ov in board_free.vias:
            dist_center = math.hypot(cx - ov.x_mm, cy - ov.y_mm)
            if ov.net == via.net:
                if dist_center < max(
                    RELOCATED_VIA_OBSTACLE_CLEAR_MM,
                    via_rad + 0.5 * ov.pad_mm + scene_free.limits.hole,
                ):
                    via_blocked = True
                    break
            else:
                if dist_center - 0.5 * ov.pad_mm < obs_clear - 1.0e-9:
                    via_blocked = True
                    break
        if via_blocked:
            continue

        # 6. Distance from traces across spanned layers (excluding `seg`).
        tr_blocked = False
        for tr in board_free.traces:
            if tr.layer not in spanned_layers:
                continue
            if tr is seg:
                continue
            d_edge = LineString((tr.start_mm, tr.end_mm)).distance(pt) - 0.5 * tr.width_mm
            req = (via_rad + min_drc) if tr.net == via.net else obs_clear
            if d_edge < req - 1.0e-9:
                tr_blocked = True
                break
        if tr_blocked:
            continue

        # 7. Distance from component pads.
        pad_blocked = False
        for pad in board_free.pads:
            if pad.is_placeholder:
                continue
            on_spanned = (pad.plated and pad.drill_mm > 0.0) or any(
                on_layer(ly, pad.layer) for ly in spanned_layers
            )
            if not on_spanned or pad.width_mm <= 0.0 or pad.height_mm <= 0.0:
                continue
            req = (via_rad + min_drc) if pad.net == via.net else pad_clear
            if pad_shape(pad).distance(pt) < req - 1.0e-9:
                pad_blocked = True
                break
        if pad_blocked:
            continue

        # 8. Foreign copper polygons on spanned layers.
        poly_blocked = False
        for poly in board_free.polygons:
            if poly.net == via.net:
                continue
            if (
                any(on_layer(ly, poly.layer) for ly in spanned_layers)
                and region(poly.exterior_mm, poly.holes_mm).distance(pt) < obs_clear - 1.0e-9
            ):
                poly_blocked = True
                break
        if poly_blocked:
            continue

        return ("move", (cx, cy))

    # Fallback: delete if surrounded by other same-net GND stitching vias within 4.0 mm.
    nearby_same_gnd = sum(
        1
        for ov in board_free.vias
        if ov.net == via.net
        and math.hypot(ov.x_mm - via.x_mm, ov.y_mm - via.y_mm) <= REDUNDANT_GND_VIA_RADIUS_MM
    )
    if nearby_same_gnd >= 2:
        return ("delete", None)
    return None


def build_gnd_via_relocation_patch(
    *,
    patch_id: str,
    via: Via,
    action: str,
    to_pt: Point2D | None,
    rationale: str,
    fallback_layer: str | None = None,
    round_digits: int | None = None,
) -> AdditivePatch:
    """Build a canonical `MOVE_STITCHING_VIA` patch for a standalone GND via."""
    if fallback_layer is None or (
        via.start_layer and via.end_layer and via.start_layer != via.end_layer
    ):
        via_layer = f"{via.start_layer}->{via.end_layer}"
    else:
        via_layer = via.start_layer or fallback_layer

    def _fmt(val: float) -> float:
        return round(val, round_digits) if round_digits is not None else val

    return AdditivePatch(
        patch_id=patch_id,
        kind=PatchKind.MOVE_STITCHING_VIA,
        net=via.net,
        layer=via_layer,
        params={
            "action": action,
            "from_mm": [_fmt(via.x_mm), _fmt(via.y_mm)],
            "to_mm": [_fmt(to_pt[0]), _fmt(to_pt[1])] if to_pt is not None else None,
            "drill_mm": _fmt(via.drill_mm),
            "pad_mm": _fmt(via.pad_mm),
        },
        rationale=rationale,
    )
