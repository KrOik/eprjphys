"""Exact, layer-aware clearance queries for the LINE planner (all units mm).

The spatial index stores axes + *analytic* radii for tracks and circular
annuli/drills. Buffers approximate circles from the inside; using their facets
as a clearance certificate would miss a grazing obstacle between two vertices.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import shapely as shp
from shapely.geometry import LineString, Point, Polygon
from shapely.geometry.base import BaseGeometry

from eprjphys.core.ir import BoardGeometry, TraceSegment
from eprjphys.core.net_classification import are_same_assigned_net
from eprjphys.patching.line_edits import BIND_MM, Route, same_line
from eprjphys.solvers.stitch_coverage import pad_shape

__all__ = [
    "Feature",
    "Limits",
    "Scene",
    "Window",
    "on_layer",
    "region",
]


@dataclass(frozen=True, slots=True)
class Limits:
    copper: float
    hole: float
    edge: float
    minimum: float
    maximum: float

    @classmethod
    def resolve(cls, board, cfg=None, params=None):
        rules = board.design_rules
        saved = (params or {}).get("clearances_mm", {})
        if not isinstance(saved, dict):
            raise ValueError("invalid_clearances")

        def floor(key, default, board_key=""):
            raw = saved.get(key, default if cfg is None else 0.0)
            if type(raw) not in (int, float) or not math.isfinite(raw) or raw < 0:
                raise ValueError("invalid_clearances")
            return max(raw, getattr(cfg, key, 0), getattr(rules, board_key, None) or 0.0)

        copper = floor("clearance_mm", 0.15, "min_clearance_mm")
        return cls(
            copper,
            max(copper, floor("hole_clearance_mm", 0.0, "hole_clearance_mm")),
            floor("board_edge_clearance_mm", 0.25),
            floor("min_trace_width_mm", 0.15, "min_trace_width_mm"),
            getattr(cfg, "max_trace_width_mm", 3.0),
        )

    def params(self):
        return {
            "clearance_mm": self.copper,
            "hole_clearance_mm": self.hole,
            "board_edge_clearance_mm": self.edge,
            "min_trace_width_mm": self.minimum,
        }


@dataclass(frozen=True, slots=True)
class Feature:
    shape: BaseGeometry
    net: str
    radius: float = 0.0
    kind: str = "copper"
    trace_index: int | None = None


@dataclass(slots=True)
class Window:
    limits: Limits
    edge: BaseGeometry | None
    obstacles: list[tuple[Feature, float]]
    own: list[Feature]

    def slack(self, path: BaseGeometry, width: float) -> tuple[float, str]:
        """Signed free space at the worst feature. Zero is exactly legal."""
        margin, why = math.inf, "ok"
        r = width / 2
        for feature, reach in self.obstacles:
            gap = path.distance(feature.shape) - reach - r
            if feature.kind == "keepout" and gap < -1e-10:
                return gap, "keepout_region"
            if gap < margin:
                margin = gap
                why = "hole_clearance" if feature.kind == "hole" else "foreign_copper_clearance"
        if self.edge is not None:
            covers = self.edge.covers(path)
            if covers:
                edge_gap = path.distance(self.edge.boundary) - self.limits.edge - r
            else:
                outside = path.difference(self.edge)
                outside_depth = (
                    float(shp.hausdorff_distance(outside, self.edge.boundary))
                    if not outside.is_empty
                    else 1.0e-6
                )
                edge_gap = -max(outside_depth, 1.0e-6) - self.limits.edge - r
            if edge_gap < margin:
                return edge_gap, "board_edge_clearance"
        return margin, why

    def check(self, t: TraceSegment) -> str | None:
        if math.dist(t.start_mm, t.end_mm) < BIND_MM:
            return "degenerate_trace"
        if t.width_mm < self.limits.minimum - 1e-9:
            return "below_min_trace_width_rule"
        if t.width_mm > self.limits.maximum + 1e-9:
            return "exceeds_max_trace_width_rule"
        slack, reason = self.slack(LineString((t.start_mm, t.end_mm)), t.width_mm)
        return f"{reason}:{t.layer}" if slack < -1e-10 else None

    def metal(self, bounds: BaseGeometry) -> BaseGeometry:
        """Physical same-net sheet only, excluding holes and unpoured intent."""

        def solid(f):
            body = f.shape.buffer(f.radius, quad_segs=32) if f.radius else f.shape
            return body.intersection(bounds)

        copper = shp.union_all([solid(f) for f in self.own if f.kind != "hole"])
        holes = shp.union_all([solid(f) for f in self.own if f.kind == "hole"])
        return copper.difference(holes)

    def bind(self, board: BoardGeometry, t: TraceSegment) -> int:
        found = [
            f.trace_index
            for f in self.own
            if f.trace_index is not None and same_line(board.traces[f.trace_index], t)
        ]
        if len(found) != 1:
            raise ValueError("ambiguous_trace" if found else "stale_trace")
        if not board.traces[found[0]].editable:
            raise ValueError("non_editable_trace")
        return found[0]


def region(exterior, holes=()):
    poly = Polygon(exterior, holes)
    return poly if poly.is_valid else shp.make_valid(poly)


def on_layer(layer, name):
    normalized = name.strip().lower().replace("-", "").replace(" ", "")
    return layer == name or normalized in {"all", "*", "multilayer", "alllayers"}


class Scene:
    """Lazy per-layer spatial index; reuse it throughout a proposal batch."""

    def __init__(self, board: BoardGeometry, cfg=None, *, params=None):
        self.board = board
        self.limits = Limits.resolve(board, cfg, params)
        self.layers = [layer.name for layer in board.copper_layers()]
        self.outline = None
        if board.outline:
            self.outline = region(board.outline.exterior_mm, board.outline.cutouts_mm)
            shp.prepare(self.outline)
        self._layers = {}

    def _features(self, layer):
        b = self.board
        for k in b.keepouts:
            if k.blocks_tracks and on_layer(layer, k.layer):
                yield Feature(region(k.exterior_mm), "", kind="keepout")
        for i, t in enumerate(b.traces):
            if layer == t.layer:
                yield Feature(
                    LineString((t.start_mm, t.end_mm)), t.net, t.width_mm / 2, trace_index=i
                )
        for p in b.polygons:
            if on_layer(layer, p.layer):
                yield Feature(region(p.exterior_mm, p.holes_mm), p.net)
        for p in b.pads:
            if p.drill_mm > 0 or p.drill_outline_mm:
                net = p.net if p.plated else ""
                if len(p.drill_outline_mm) >= 3:
                    yield Feature(region(p.drill_outline_mm), net, kind="hole")
                else:
                    yield Feature(Point(p.x_mm, p.y_mm), net, p.drill_mm / 2, "hole")
            if p.copper_polygons:
                # An explicitly modelled pad stack takes precedence over the
                # footprint layer. Use a global outline for a plated through
                # pad exported with just one shape and no layer-specific stack.
                polys = [poly for poly in p.copper_polygons if on_layer(layer, poly.layer)]
                if not polys and p.plated and p.drill_mm > 0 and len(p.copper_polygons) == 1:
                    polys = p.copper_polygons
                for poly in polys:
                    yield Feature(region(poly.exterior_mm, poly.holes_mm), p.net, kind="pad")
            elif (p.plated and p.drill_mm > 0 or on_layer(layer, p.layer)) and (
                p.width_mm > 0 and p.height_mm > 0
            ):
                yield Feature(pad_shape(p), p.net, kind="pad")
        for v in b.vias:
            if all(name in self.layers for name in (layer, v.start_layer, v.end_layer)):
                lo, hi = sorted((self.layers.index(v.start_layer), self.layers.index(v.end_layer)))
                if not lo <= self.layers.index(layer) <= hi:
                    continue
            center = Point(v.x_mm, v.y_mm)
            yield Feature(center, v.net, v.pad_mm / 2, kind="via")
            yield Feature(center, v.net, v.drill_mm / 2, "hole")

    def window(self, net, layer, axis, reach):
        if layer not in self._layers:
            items = list(self._features(layer))
            tree = shp.STRtree([f.shape for f in items])
            self._layers[layer] = (items, tree, max((f.radius for f in items), default=0.0))
        items, tree, r = self._layers[layer]
        ids = tree.query(axis, predicate="dwithin", distance=reach + r + self.limits.hole + BIND_MM)
        own, obstacles = [], []
        for i in sorted(ids):
            f = items[i]
            if are_same_assigned_net(f.net, net):
                own.append(f)
            else:
                gap = (
                    0.0
                    if f.kind == "keepout"
                    else (self.limits.hole if f.kind == "hole" else self.limits.copper)
                )
                obstacles.append((f, gap + f.radius))
        return Window(self.limits, self.outline, obstacles, own)

    def centered(self, t, width):
        axis = LineString((t.start_mm, t.end_mm))
        win = self.window(t.net, t.layer, axis, width / 2)
        return win.check(TraceSegment(t.net, t.layer, t.start_mm, t.end_mm, width))

    def validate(self, routes: tuple[Route, ...]) -> list[tuple[int | None, TraceSegment]]:
        """Fail closed before any mutation, including prior duplicate/replay."""
        pending = []
        replaced = set()
        for r in routes:
            t = r.pieces[0]
            if self.layers and t.layer not in self.layers:
                raise ValueError("unknown_copper_layer")
            line = LineString([t.start_mm, *(p.end_mm for p in r.pieces)])
            chamfer_reach = max(
                (line.distance(Point(pt)) for ring in r.chamfers for pt in ring),
                default=0.0,
            )
            win = self.window(
                t.net,
                t.layer,
                line,
                max(max(p.width_mm for p in r.pieces), chamfer_reach + BIND_MM),
            )
            source = None
            own_pads = [f.shape for f in win.own if f.kind == "pad"]
            own_holes = [f for f in win.own if f.kind == "hole" and f.radius > 0.0]
            if r.source:
                source = win.bind(self.board, r.source)
                if source in replaced:
                    raise ValueError("duplicate_route")
                replaced.add(source)
                if r.chamfers:
                    width = max(max(p.width_mm for p in r.pieces), r.source.width_mm)
                    route_metal = shp.union_all(
                        [
                            LineString([p.start_mm, p.end_mm]).buffer(
                                p.width_mm / 2, quad_segs=16
                            )
                            for p in r.pieces
                        ]
                    )
                    touching_terms = [
                        f.shape.buffer(f.radius, quad_segs=16) if f.radius else f.shape
                        for f in win.own
                        if f.kind in {"pad", "via"}
                        and (
                            f.shape.distance(Point(r.source.start_mm))
                            <= r.source.width_mm / 2 + f.radius + 0.01
                            or f.shape.distance(Point(r.source.end_mm))
                            <= r.source.width_mm / 2 + f.radius + 0.01
                        )
                    ]
                    envelope_r = max(width / 2, self.limits.maximum / 2) + BIND_MM
                    local_hull = shp.union_all(
                        [line.buffer(envelope_r, cap_style="flat"), *touching_terms]
                    ).convex_hull.buffer(BIND_MM * 4)
                    for points in r.chamfers:
                        poly = Polygon(points)
                        if (
                            not poly.is_valid
                            or poly.is_empty
                            or poly.interiors
                            or poly.area <= 1e-7
                            or not local_hull.covers(poly)
                            or poly.distance(route_metal) > BIND_MM * 4
                            or win.slack(poly, 0)[0] < -1e-10
                            or any(poly.intersection(pad).area > 1e-10 for pad in own_pads)
                        ):
                            raise ValueError("invalid_chamfer")
            else:
                self._validate_strap(win, t, line, r.support)
            for p in r.pieces:
                if r.source and r.is_fill_only and p is r.main:
                    continue
                if (
                    r.source
                    and p.width_mm > r.source.width_mm
                    and any(
                        LineString([p.start_mm, p.end_mm]).distance(pad) < p.width_mm / 2 - 1e-9
                        for pad in own_pads
                    )
                ):
                    raise ValueError("fixed_pad")
                if own_holes:
                    seg_line = LineString([p.start_mm, p.end_mm])
                    for fh in own_holes:
                        # A trace that terminates at the via/pad center is a normal connection;
                        # an off-center trace whose copper body slices into a same-net drill
                        # hole destroys the drill wall / annular ring.
                        if (
                            fh.shape.distance(Point(p.start_mm)) <= fh.radius + BIND_MM
                            or fh.shape.distance(Point(p.end_mm)) <= fh.radius + BIND_MM
                        ):
                            continue
                        if seg_line.distance(fh.shape) < p.width_mm / 2 + fh.radius - 1e-9:
                            raise ValueError(f"hole_clearance:{p.layer}")
                problem = win.check(p)
                if problem:
                    raise ValueError(problem)
                if any(same_line(q, p) for _, q in pending) or any(
                    f.trace_index is not None
                    and f.trace_index != source
                    and same_line(self.board.traces[f.trace_index], p)
                    for f in win.own
                ):
                    raise ValueError("duplicate_line")
                if r.source and p is r.main and same_line(r.source, p):
                    continue
                pending.append((source if p is r.main else None, p))
        return pending

    @staticmethod
    def _validate_strap(win, t, line, support):
        metal = win.metal(line.envelope.buffer(t.width_mm * 2))
        # A strap may overhang a spoke, but never create a new connection
        # across an unrelated gap/slot. Both ends must land in real metal.
        # Revalidate the original, unshifted chord too: a narrow later slot
        # may leave the banks connected around it while severing the throat.
        if support is None or not metal.covers(LineString(support)):
            raise ValueError("missing_strap_support")
        if not metal.covers(Point(t.start_mm)) or not metal.covers(Point(t.end_mm)):
            raise ValueError("unanchored_strap")
        core = metal.buffer(-min(t.width_mm / 8, 0.04))
        if not core.covers(Point(t.start_mm)) or not core.covers(Point(t.end_mm)):
            raise ValueError("insufficient_strap_overlap")
        if not metal.buffer(t.width_mm / 2).covers(line) or not any(
            part.covers(Point(t.start_mm)) and part.covers(Point(t.end_mm))
            for part in shp.get_parts(metal)
        ):
            raise ValueError("disconnected_strap")
        if line.buffer(t.width_mm / 2).difference(metal).area < 1e-5:
            raise ValueError("redundant_strap")
