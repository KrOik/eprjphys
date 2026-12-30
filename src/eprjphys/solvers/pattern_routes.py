"""Read-only, same-layer local fanout trials on a frozen BoardGeometry."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations, pairwise, product

import shapely as sh
from shapely.errors import GEOSException

from eprjphys.core.ir import BoardGeometry
from eprjphys.core.net_classification import (
    are_same_assigned_net,
    is_ground_like_net,
    paired_routing_nets,
)
from eprjphys.core.pcb_geometry import (
    canonical_layer,
    ordered_copper_layers,
    pad_copper_polygon,
    pad_drill_polygon,
    pad_layers,
    via_layers,
)

from .copper_dfm import resolve_dfm_rules
from .padcheck_2d import physical_vias
from .routing_search import _bend, _outline

_EPS = 1e-9


@dataclass(frozen=True)
class _Obstacle:
    kind: str
    geom: sh.Geometry
    net: str = ""
    radius: float = 0.0
    pin: str = ""


def _pin(pad):
    return f"{pad.refdes}.{pad.pin}"


def _obstacles(board, layer):
    """Keep strokes as centrelines for exact round-cap clearance distances."""
    layers = ordered_copper_layers(board)

    def applies(name):
        return canonical_layer(name, board=board) in {layer, "Multi-Layer", "*.Cu", "*"}

    for pad in board.pads:
        if pad.is_placeholder:
            raise ValueError("Missing physical pad geometry")
        if pad.drill_outline_mm:
            yield _Obstacle("hole", pad_drill_polygon(pad))
        elif pad.drill_mm:
            yield _Obstacle("hole", sh.Point(pad.x_mm, pad.y_mm), radius=pad.drill_mm / 2)
        if layer in pad_layers(pad, layers, board=board):
            if pad.copper_polygons:
                # Do not merge different layer lands or silently substitute a bounding
                # box for an invalid explicit contour when authoring new metal.
                parts = [
                    sh.Polygon(cp.exterior_mm, cp.holes_mm)
                    for cp in pad.copper_polygons
                    if applies(cp.layer or pad.layer)
                ]
                if not parts or any(g.is_empty or not g.is_valid for g in parts):
                    raise ValueError("Missing or invalid land")
                geom = parts[0] if len(parts) == 1 else sh.union_all(parts)
            else:
                geom = pad_copper_polygon(pad)
            if geom is None and pad.drill_mm > 0 and not pad.plated:
                continue
            yield _Obstacle("pad", geom, pad.net, pin=_pin(pad))
    for via in physical_vias(board):
        if layer in via_layers(via, layers, board=board):
            center = sh.Point(via.x_mm, via.y_mm)
            yield _Obstacle("via", center, via.net, via.pad_mm / 2)
            yield _Obstacle("hole", center, radius=via.drill_mm / 2)
    for trace in board.traces:
        if applies(trace.layer):
            a, b = trace.start_mm, trace.end_mm
            geom = sh.Point(a) if a == b else sh.LineString([a, b])
            yield _Obstacle("trace", geom, trace.net, trace.width_mm / 2)
    for fill in board.polygons:
        if applies(fill.layer):
            yield _Obstacle("fill", sh.Polygon(fill.exterior_mm, fill.holes_mm), fill.net)
    for region in board.keepouts:
        if region.blocks_tracks and applies(region.layer):
            yield _Obstacle("keepout", sh.Polygon(region.exterior_mm))


class _Scene:
    def __init__(self, board, layer):
        self.items = list(_obstacles(board, layer))
        for obj in self.items:
            if (
                obj.geom is None
                or obj.geom.is_empty
                or not obj.geom.is_valid
                or not math.isfinite(obj.radius)
                or obj.radius < 0
                or (obj.kind in {"trace", "via"} and obj.radius == 0)
            ):
                raise ValueError("Invalid obstacle geometry")
        self.tree = sh.STRtree([obj.geom for obj in self.items])
        self.max_radius = max(obj.radius for obj in self.items)
        self.pads = {obj.pin: obj for obj in self.items if obj.kind == "pad"}

    def nearby(self, geom, margin):
        for i in self.tree.query(geom, predicate="dwithin", distance=margin + self.max_radius):
            obj = self.items[i]
            yield int(i), obj, geom.distance(obj.geom) - obj.radius

    def existing(self, start, end):
        """Follow only actual same-layer copper. Pour requests do not establish contact."""
        a, b = self.pads[start], self.pads[end]
        queue = [a]
        seen = set()
        while queue:
            current = queue.pop()
            for i, obj, gap in self.nearby(current.geom, current.radius + _EPS):
                if i in seen or obj.net != a.net or gap > current.radius + _EPS:
                    continue
                if obj is b and current is not a:
                    return "already_connected"
                if obj.kind in {"trace", "via", "fill"}:
                    seen.add(i)
                    queue.append(obj)
        if (
            seen
            or a.geom.intersects(b.geom)
            or any(
                obj.net == b.net and obj is not b and gap <= _EPS
                for _, obj, gap in self.nearby(b.geom, _EPS)
            )
        ):
            return "blocked"
        return "open"


def _trials(a, b, min_angle):
    # Two octilinear bends in opposite orders, then two orthogonal alternatives.
    options = [_bend(a, b, first) for first in (True, False)]
    if a[0] != b[0] and a[1] != b[1]:
        options.extend(([a, (a[0], b[1]), b], [a, (b[0], a[1]), b]))
    for n, points in enumerate(options):
        if len(points) < 2 or any(math.dist(p, q) < 1e-6 for p, q in pairwise(points)):
            continue
        if len(points) > 2 and min_angle > (135 if n < 2 else 90):
            continue
        yield sh.LineString(points)


def plan_local_links(
    board: BoardGeometry,
    links: list[tuple[str, str]],
    *,
    width_mm: float,
    clearance_mm: float | None = None,
) -> dict:
    """Return an atomic layout-copy lines array for one or two explicit SMD links."""
    return _plan(board, [links], width_mm, clearance_mm, joint=False)


def plan_group_links(
    board: BoardGeometry,
    groups: list,
    *,
    width_mm: float,
    clearance_mm: float | None = None,
) -> dict:
    """Check up to four groups together. Only a confirmed ground pin can branch."""
    return _plan(board, groups, width_mm, clearance_mm, joint=True)


def _compatible(a, b, shared, scene, xy, distance):
    if not shared:
        return a.distance(b) + _EPS >= distance
    # Allow a junction only at the named land center, never along a common stroke.
    land = scene.pads[shared].geom
    cross = a.intersection(b)
    if (
        cross.is_empty
        or cross.geom_type != "Point"
        or not land.contains(cross)
        or cross.distance(sh.Point(xy[shared])) > 1e-6
        or not a.boundary.covers(cross)
        or not b.boundary.covers(cross)
    ):
        return False
    exits = []
    for path in (a, b):
        outside = path.difference(land)
        if outside.is_empty or outside.geom_type != "LineString":
            return False
        exits.append(outside)
    return exits[0].distance(exits[1]) + _EPS >= distance


def _choose(links, options, scene, xy, distance):
    # Precompute at most C(8,2)*16 geometry tests. The bounded product below
    # compares integer indices only, preserving the original bend order on ties.
    checks = []
    for i, j in combinations(range(len(links)), 2):
        shared = next(iter(set(links[i]) & set(links[j])), None)
        allowed = {
            (u, v)
            for u, a in enumerate(options[i])
            for v, b in enumerate(options[j])
            if _compatible(a, b, shared, scene, xy, distance)
        }
        if not allowed:
            return None
        if len(allowed) < len(options[i]) * len(options[j]):
            checks.append((i, j, allowed))
    if not checks and len(links) > 2:
        return [min(paths, key=lambda p: (p.length, len(p.coords))) for paths in options]
    costs = [[(p.length, len(p.coords)) for p in paths] for paths in options]
    best = score = None
    for order in product(*(range(len(paths)) for paths in options)):
        if any((order[i], order[j]) not in allowed for i, j, allowed in checks):
            continue
        cost = (
            sum(costs[i][k][0] for i, k in enumerate(order)),
            sum(costs[i][k][1] for i, k in enumerate(order)),
        )
        if score is None or cost < score:
            best = [options[i][k] for i, k in enumerate(order)]
            score = cost
    return best


def _plan(board, groups, width_mm, clearance_mm, *, joint):
    result = {
        "status": "unknown",
        "lines": [],
        "reasons": [],
        "scope": "Same-layer SMD geometry preview on existing copper only. "
        "No repour, differential matching or full DRC. Recheck after refill.",
    }

    def stop(status, *reasons):
        return {**result, "status": status, "reasons": sorted(set(reasons))}

    if joint:
        result["scope"] += (
            " Joint search: 1-4 groups of 1-2 links, up to four paths per link, "
            "at most 65536 combinations. Only two groups may share a ground endpoint."
        )
    if not isinstance(groups, (list, tuple)) or not 1 <= len(groups) <= 4:
        return stop("unknown", "expected_one_to_four_groups")
    links = []
    for group in groups:
        if (
            not isinstance(group, (list, tuple))
            or len(group) not in (1, 2)
            or any(not isinstance(pair, (list, tuple)) or len(pair) != 2 for pair in group)
        ):
            return stop("unknown", "expected_one_or_two_links")
        links.extend(group)
    pins = [pin for pair in links for pin in pair]
    if any(not isinstance(p, str) or not all(p.rpartition(".")) for p in pins):
        return stop("unknown", "expected_distinct_pins")
    if any(len(set(p for pair in group for p in pair)) != 2 * len(group) for group in groups):
        return stop("unknown", "expected_distinct_pins")
    shared = {pin for pin in pins if pins.count(pin) > 1}
    if any(pins.count(pin) > 2 for pin in shared) or len(
        {frozenset(pair) for pair in links}
    ) != len(links):
        return stop("unknown", "unsupported_shared_endpoint")
    if (
        type(width_mm) not in (int, float)
        or not 0.0001 <= width_mm <= 100
        or (
            clearance_mm is not None
            and (
                type(clearance_mm) not in (float, int)
                or not math.isfinite(clearance_mm)
                or clearance_mm < 0
            )
        )
    ):
        return stop("unknown", "invalid_dimensions")
    cfg = resolve_dfm_rules(board)
    gap = max(clearance_mm or 0, cfg.clearance_mm)
    track_gap = max(clearance_mm or 0, cfg.track_to_track_mm or gap)
    hole_gap = max(gap, (board.design_rules and board.design_rules.hole_clearance_mm) or 0)
    result["rules"] = {
        **cfg.to_dict(),
        "clearance_mm": gap,
        "track_to_track_mm": track_gap,
        "hole_clearance_mm": hole_gap,
    }
    if width_mm + _EPS < cfg.track_width_mm:
        return stop("blocked", "minimum_trace_width")
    by_pin = defaultdict(list)
    for pad in board.pads:
        by_pin[_pin(pad)].append(pad)
    if any(len(by_pin[pin]) != 1 for pin in pins):
        return stop("unknown", "missing_or_ambiguous_pin")
    pads = {pin: by_pin[pin][0] for pin in pins}
    if any(
        not p.is_conductive
        or p.drill_mm
        or p.drill_outline_mm
        or not all(-1e5 <= v <= 1e5 for v in (p.x_mm, p.y_mm))
        for p in pads.values()
    ):
        return stop("unknown", "requires_physical_smd_pads")
    if any(
        not are_same_assigned_net(pads[a].net, pads[b].net) or pads[a].net not in board.nets
        for a, b in links
    ):
        return stop("unknown", "unconfirmed_net")
    if paired_routing_nets(board).intersection(p.net for p in pads.values()):
        return stop("blocked", "paired_signal_use_patch_plan_route")
    if any(
        not (board.nets[pads[p].net].is_ground or is_ground_like_net(pads[p].net)) for p in shared
    ):
        return stop("unknown", "unsupported_shared_endpoint")
    layers = {canonical_layer(p.layer, board=board) for p in pads.values()}
    if len(layers) != 1:
        return stop("blocked", "different_layers")
    layer = layers.pop()
    names = [s for s in board.copper_layers() if canonical_layer(s.name, board=board) == layer]
    if len(names) != 1 or names[0].layer_id is None or layer == "Multi-Layer":
        return stop("unknown", "unresolved_copper_layer")
    try:
        outline = _outline(board)
        if outline is None:
            return stop("unknown", "missing_or_invalid_outline")
        scene = _Scene(board, layer)
        xy = {k: (p.x_mm, p.y_mm) for k, p in pads.items()}
        if any(
            k not in scene.pads or not scene.pads[k].geom.contains(sh.Point(pt))
            for k, pt in xy.items()
        ):
            return stop("unknown", "pad_center_outside_copper")
        states = {scene.existing(a, b) for a, b in links}
        if states == {"already_connected"}:
            return stop("already_connected", "existing_copper_path")
        if states != {"open"}:
            return stop("blocked", "existing_endpoint_contact")

        radius = width_mm / 2
        edge = radius + cfg.edge_clearance_mm
        margin = radius + max(gap, track_gap, hole_gap)
        options = []
        for a, b in links:
            valid = []
            rejected = set()
            for path in _trials(xy[a], xy[b], cfg.min_angle_deg):
                if not outline.covers(path) or outline.boundary.distance(path) + _EPS < edge:
                    rejected.add("board_edge")
                    continue
                conflicts = set()
                for _, obj, distance in scene.nearby(path, margin):
                    if obj.pin in (a, b):
                        continue
                    limit = {"trace": track_gap, "hole": hole_gap}.get(obj.kind, gap)
                    if distance + _EPS < radius + limit:
                        conflicts.add(obj.kind)
                if conflicts:
                    rejected.update(conflicts)
                else:
                    valid.append(path)
            if not valid:
                return stop("blocked", *(rejected or {"no_legal_bend"}))
            options.append(valid)
        best = _choose(links, options, scene, xy, width_mm + track_gap)
    except (ValueError, GEOSException):
        return stop("unknown", "invalid_geometry")

    if not best:
        return stop("blocked", "link_to_link_clearance")
    result["status"] = "candidate"
    result["lines"] = [
        {
            "net": pads[a].net,
            "layer": names[0].name,
            "width_mm": width_mm,
            "points_mm": [list(pt) for pt in path.coords],
        }
        for (a, _), path in zip(links, best, strict=True)
    ]
    return result
