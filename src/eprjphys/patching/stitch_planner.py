"""Cascaded LC EDA fanout, power stitching, return vias and ground stitching."""

from __future__ import annotations

import heapq
import math
from collections import defaultdict
from dataclasses import dataclass, field, replace
from itertools import islice

import numpy as np
import shapely as shp
from shapely import LineString, Point, Polygon

from eprjphys.core.ir import BoardGeometry, Via
from eprjphys.patching.models import AdditivePatch, PatchKind
from eprjphys.patching.virtual_apply import _apply_add_via
from eprjphys.solvers.geodesic_2d import exact_edt_mm, geodesic_distance_mm
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.stitch_coverage import (
    CopperScene,
    iter_pour_batches,
    measure_board_return_vias,
    pad_shape,
)
from eprjphys.solvers.stitch_progress import advance, complete

STEPS = ("pad", "power", "return", "ground")
SIZES = ((0.60, 0.30), (0.45, 0.25))
CLEARANCE = 0.15


@dataclass(frozen=True)
class UnfixableSpot:
    step: str
    net: str
    x_mm: float
    y_mm: float
    reason: str
    layer: str = ""


@dataclass
class StitchPlan:
    patches: list[AdditivePatch] = field(default_factory=list)
    blocked: list[UnfixableSpot] = field(default_factory=list)
    stages: dict = field(default_factory=dict)
    board: BoardGeometry | None = None
    effective_rules: dict = field(default_factory=dict)


def resolve_stitch_rules(
    board: BoardGeometry,
    *,
    min_via_drill_mm: float | None = None,
    min_via_pad_mm: float | None = None,
    clearance_mm: float | None = None,
    hole_clearance_mm: float | None = None,
    default_via_drill_mm: float | None = None,
    default_via_pad_mm: float | None = None,
    default_trace_width_mm: float | None = None,
    min_trace_width_mm: float | None = None,
    max_trace_width_mm: float | None = None,
) -> tuple[tuple[tuple[float, float], ...], float, float, dict]:
    """Resolve DRC-compliant via size ladder and clearances from board rules + overrides."""
    rules = getattr(board, "design_rules", None)
    rule_source = "default"
    if rules is not None:
        rule_source = rules.source

    eff_min_drill = (
        float(min_via_drill_mm)
        if min_via_drill_mm is not None
        else (rules.min_via_drill_mm if rules is not None else None)
    )
    eff_min_pad = (
        float(min_via_pad_mm)
        if min_via_pad_mm is not None
        else (rules.min_via_pad_mm if rules is not None else None)
    )
    eff_clearance = (
        float(clearance_mm)
        if clearance_mm is not None
        else max(
            CLEARANCE,
            float(rules.min_clearance_mm)
            if (rules is not None and rules.min_clearance_mm is not None)
            else CLEARANCE,
        )
    )
    eff_hole_clearance = (
        float(hole_clearance_mm)
        if hole_clearance_mm is not None
        else (
            float(rules.hole_clearance_mm)
            if (rules is not None and rules.hole_clearance_mm is not None)
            else 0.0
        )
    )
    if any(
        v is not None
        for v in (
            min_via_drill_mm,
            min_via_pad_mm,
            clearance_mm,
            hole_clearance_mm,
            default_via_drill_mm,
            default_via_pad_mm,
            default_trace_width_mm,
            min_trace_width_mm,
            max_trace_width_mm,
        )
    ):
        rule_source = "override"

    eps = 1e-6
    candidates: list[tuple[float, float]] = []
    if default_via_pad_mm is not None and default_via_drill_mm is not None:
        ov_pad = round(float(default_via_pad_mm), 4)
        ov_drill = round(float(default_via_drill_mm), 4)
        if (eff_min_pad is None or ov_pad >= eff_min_pad - eps) and (
            eff_min_drill is None or ov_drill >= eff_min_drill - eps
        ):
            candidates.append((ov_pad, ov_drill))
    if rules is not None and rules.default_via_pad_mm and rules.default_via_drill_mm:
        def_pad = round(float(rules.default_via_pad_mm), 4)
        def_drill = round(float(rules.default_via_drill_mm), 4)
        if (eff_min_pad is None or def_pad >= eff_min_pad - eps) and (
            eff_min_drill is None or def_drill >= eff_min_drill - eps
        ):
            candidates.append((def_pad, def_drill))

    for pad, drill in SIZES:
        if (eff_min_pad is None or pad >= eff_min_pad - eps) and (
            eff_min_drill is None or drill >= eff_min_drill - eps
        ):
            candidates.append((pad, drill))

    if eff_min_pad is not None or eff_min_drill is not None:
        floor_drill = round(eff_min_drill if eff_min_drill is not None else 0.30, 4)
        floor_pad = round(
            max(eff_min_pad if eff_min_pad is not None else floor_drill + 0.20, floor_drill + 0.15),
            4,
        )
        candidates.append((floor_pad, floor_drill))

    # Deduplicate (preferring larger standard vias first)
    seen: set[tuple[float, float]] = set()
    sizes_list: list[tuple[float, float]] = []
    for pad, drill in candidates:
        key = (round(pad, 3), round(drill, 3))
        if key not in seen:
            seen.add(key)
            sizes_list.append((round(pad, 4), round(drill, 4)))
    sizes_list.sort(key=lambda s: (s[0], s[1]), reverse=True)
    sizes = tuple(sizes_list) if sizes_list else SIZES

    meta: dict = {
        "source": rule_source,
        "via_sizes_mm": [{"pad_mm": p, "drill_mm": d} for p, d in sizes],
        "clearance_mm": round(eff_clearance, 4),
        "hole_clearance_mm": round(eff_hole_clearance, 4),
    }
    if default_trace_width_mm is not None:
        meta["default_trace_width_mm"] = round(float(default_trace_width_mm), 4)
    if min_trace_width_mm is not None:
        meta["min_trace_width_mm"] = round(float(min_trace_width_mm), 4)
    if max_trace_width_mm is not None:
        meta["max_trace_width_mm"] = round(float(max_trace_width_mm), 4)
    return sizes, eff_clearance, eff_hole_clearance, meta


def _snap(x, y):
    return tuple(round(round(t / 0.0254) * 0.0254, 6) for t in (x, y))


def _cuts(geom, disc, radius):
    if not geom.intersects(disc):
        return False
    window = disc.centroid.buffer(3 * radius)
    if geom.covers(window):
        return False
    local = geom.intersection(window)

    def components(shape):
        return sum(g.area > 1e-10 for g in shp.get_parts(shape))

    return components(local.difference(disc)) > components(local)


def _splits_foreign_pour_neck(board, net, x_mm, y_mm, antipad_radius_mm=0.45):
    scene = board if isinstance(board, CopperScene) else CopperScene(board)
    disc = Point(x_mm, y_mm).buffer(antipad_radius_mm)
    return any(_cuts(g, disc, antipad_radius_mm) for (n, _), g in scene.fill.items() if n != net)


class _Placement:
    """Query solid primitives by spatial index. Track new holes and lines immediately."""

    def __init__(
        self,
        scene,
        step,
        *,
        min_via_drill_mm=None,
        min_via_pad_mm=None,
        clearance_mm=None,
        hole_clearance_mm=None,
        default_via_drill_mm=None,
        default_via_pad_mm=None,
        default_trace_width_mm=None,
        min_trace_width_mm=None,
        max_trace_width_mm=None,
    ):
        self.scene, self.step = scene, step
        (
            self.sizes,
            self.clearance,
            self.hole_clearance,
            self.effective_rules,
        ) = resolve_stitch_rules(
            scene.board,
            min_via_drill_mm=min_via_drill_mm,
            min_via_pad_mm=min_via_pad_mm,
            clearance_mm=clearance_mm,
            hole_clearance_mm=hole_clearance_mm,
            default_via_drill_mm=default_via_drill_mm,
            default_via_pad_mm=default_via_pad_mm,
            default_trace_width_mm=default_trace_width_mm,
            min_trace_width_mm=min_trace_width_mm,
            max_trace_width_mm=max_trace_width_mm,
        )
        self.plan = StitchPlan(effective_rules=self.effective_rules)
        self.extra = defaultdict(list)
        self.voids = defaultdict(list)
        board = scene.board
        solids = [(pad_shape(p), p.net, p.layer, True) for p in board.pads]
        solids += [
            (Point(v.x_mm, v.y_mm).buffer(v.pad_mm / 2), v.net, None, True) for v in scene.holes
        ]
        # Virtual edits append only. Reuse the exact same GEOS buffers at later stages.
        if not hasattr(scene, "trace_obstacles"):
            scene.trace_obstacles = []
        for i in range(len(scene.trace_obstacles), len(board.traces)):
            if i % 512 == 0:
                check_solver_cancelled()
            t = board.traces[i]
            scene.trace_obstacles.append(
                (LineString([t.start_mm, t.end_mm]).buffer(t.width_mm / 2), t.net, t.layer, False)
            )
        solids.extend(scene.trace_obstacles[: len(board.traces)])
        solids += [
            (Polygon(k.exterior_mm).buffer(0), None, None, True)
            for k in board.keepouts
            if len(k.exterior_mm) >= 3
        ]
        self.solids = solids
        self._owners = None
        self._trace_nets = np.asarray(
            [None if hard else owner for _, owner, _, hard in solids], dtype=object
        )
        self._codes = {}
        self._free_mask = None
        self._fill_keys = list(scene.fill)
        self._fill_tree = shp.STRtree(list(scene.fill.values()))
        self.tree = shp.STRtree([s[0] for s in solids])
        for shape in scene.fill.values():
            shp.prepare(shape)

    def via_keepout_radius(self, size):
        pad_r = size[0] / 2 + self.clearance
        hole_r = size[1] / 2 + self.hole_clearance if self.hole_clearance > 0 else 0.0
        return max(pad_r, hole_r)

    @staticmethod
    def _bucket(xy):
        # A stub extends at most 1.2 mm, a neck check at most 3 * 0.45 mm.
        return math.floor(xy[0] / 4), math.floor(xy[1] / 4)

    def blocking(self, indices, net):
        return self._trace_nets[indices] != net

    def _raster_owners(self):
        """Classify original cell centres once. 0 = empty, -1 = hard or mixed.

        A cell inside traces of only one net is exempt exclusively for that net.
        Keep the exact snapped disc/line and copper-neck tests in clear().
        """
        grid = self.scene.grid
        owners = np.zeros(grid.shape, dtype=np.int32)
        codes = np.array(
            [
                -1 if hard else self._codes.setdefault(net, len(self._codes) + 1)
                for _, net, _, hard in self.solids
            ],
            dtype=np.int32,
        )
        stride = max(1, 16384 // grid.shape[1])
        for row in range(0, grid.shape[0], stride):
            check_solver_cancelled()
            part = owners[row : row + stride]
            x, y = grid.xy(np.arange(row, row + len(part))[:, None], np.arange(grid.shape[1]))
            x, y = np.broadcast_arrays(x, y)
            hits, shapes = self.tree.query(shp.points(x.ravel(), y.ravel()), predicate="within")
            cell = part.ravel()
            cell[hits] = codes[shapes]
            cell[hits[cell[hits] != codes[shapes]]] = -1
        if self.scene.outline is not None:
            owners[~grid.mask(self.scene.outline)] = -1
        self._owners = owners

    def clearance_mask(self, net):
        if self._owners is None:
            self._raster_owners()
        code = self._codes.get(net)
        if code is None and self._free_mask is not None:
            return self._free_mask
        free = self._owners == 0
        if code is not None:
            free |= self._owners == code
        depth = exact_edt_mm(free, self.scene.grid.pixel_mm)
        snap = math.sqrt(2) * 0.0254 / 2
        min_radius = min(self.via_keepout_radius(s) for s in self.sizes)
        valid = depth >= min_radius - snap
        if code is None:
            self._free_mask = valid
        return valid

    def _foreign(self, disc, net):
        for idx in self._fill_tree.query(disc):
            key = self._fill_keys[idx]
            if key[0] != net and self.scene.fill[key].intersects(disc):
                yield key, self.scene.fill[key]

    def clear(self, net, xy, size, line=None):
        radius = self.via_keepout_radius(size)
        pt = Point(xy)
        disc = pt.buffer(radius)
        if self.scene.outline is not None and not self.scene.outline.covers(disc):
            return False
        checks = [(disc, None)]
        if line:
            path, layer, width = line
            trace = LineString(path).buffer(width / 2 + self.clearance)
            if self.scene.outline is not None and not self.scene.outline.covers(trace):
                return False
            checks.append((trace, layer))
        i, j = self._bucket(xy)
        neighbors = [(r, c) for r in range(i - 1, i + 2) for c in range(j - 1, j + 2)]
        for shape, layer in checks:
            for idx in self.tree.query(shape, predicate="intersects"):
                _, other, on_layer, hard = self.solids[idx]
                if layer and on_layer and on_layer != layer:
                    continue
                if other != net or (not layer and hard):
                    return False
            if any(
                (owner != net or (not layer and hole)) and shape.intersects(g)
                for cell in neighbors
                for g, owner, hole in self.extra.get(cell, ())
            ):
                return False
        for key, g in self._foreign(disc, net):
            nearby = [
                v
                for cell in neighbors
                for v in self.voids.get((key, cell), ())
                if v.distance(pt) < 3 * radius
            ]
            if nearby:
                g = g.difference(shp.union_all(nearby))
            if _cuts(g, disc, radius):
                return False
        return True

    def add(self, net, xy, size, **params):
        x, y = xy
        top, bottom = self.scene.layers[0], self.scene.layers[-1]
        kind = PatchKind.ADD_STITCHING_VIA
        if "stub_points_mm" in params:
            kind = PatchKind.ADD_PAD_VIA
            params["stub_layer_id"] = self.scene.board.layer_name_to_id().get(
                params["stub_layer"], 1 if params["stub_layer"] == top else 2
            )
            stub = LineString(params["stub_points_mm"]).buffer(params["stub_width_mm"] / 2)
            self.extra[self._bucket(xy)].append((stub, net, False))
        self.extra[self._bucket(xy)].append((Point(xy).buffer(size[0] / 2), net, True))
        disc = Point(xy).buffer(self.via_keepout_radius(size))
        for key, _ in self._foreign(disc, net):
            self.voids[key, self._bucket(xy)].append(disc)
        patch = AdditivePatch(
            f"stitch-{self.step}-{len(self.plan.patches) + 1:05d}",
            kind,
            net,
            f"{top}->{bottom}",
            dict(
                x_mm=x,
                y_mm=y,
                pad_mm=size[0],
                drill_mm=size[1],
                start_layer=top,
                end_layer=bottom,
                **params,
            ),
        )
        self.plan.patches.append(patch)
        return Via(net, x, y, size[1], size[0], top, bottom)

    def block(self, net, xy, reason, layer=""):
        self.plan.blocked.append(UnfixableSpot(self.step, net, *xy, reason, layer))


def _doglegs(a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = min(abs(dx), abs(dy))
    if min(length, abs(abs(dx) - abs(dy))) < 1e-7:
        yield [a, b]
        return
    sx, sy = math.copysign(length, dx), math.copysign(length, dy)
    yield [a, (a[0] + sx, a[1] + sy), b]
    yield [a, (b[0] - sx, b[1] - sy), b]


_DIRECTIONS = [(math.cos(math.tau * i / 48), math.sin(math.tau * i / 48)) for i in range(48)]
_FANOUT_OFFSETS = np.array(
    [(step * 0.05 * u, step * 0.05 * v) for u, v in _DIRECTIONS for step in range(1, 25)]
)


def _fanout(p, comp, place, landing, size, width):
    outward = (p.x_mm - comp.x_mm, p.y_mm - comp.y_mm) if comp else (0.0, 0.0)
    norm = math.hypot(*outward)
    shape = pad_shape(p)
    # Use one mil grid at both ends. An off-grid pad centre otherwise creates
    # a spurious micrometre-long dogleg inside the pad on nearly axial fanouts.
    center = _snap(p.x_mm, p.y_mm)
    if not shape.covers(Point(center)):
        center = (p.x_mm, p.y_mm)
    candidates = []
    # Positions are whole mils (exact multiples of 254 ten-thousandths of a mm).
    # Using the integer numerator avoids double rounding decimal half cases.
    coords = np.rint((_FANOUT_OFFSETS + (p.x_mm, p.y_mm)) / 0.0254) * 254 / 10000
    valid = np.zeros(len(coords), dtype=bool)
    for plane in landing:
        valid |= shp.intersects_xy(plane, *coords.T)
    if not valid.any():
        return False
    ids = np.flatnonzero(valid)
    pts = shp.points(coords[ids])
    radius = place.via_keepout_radius(size)
    feasible = shp.distance(shape, pts) >= radius
    # Inscribed circle is only a rejection filter. Exact disc + stubs follow.
    possible = np.flatnonzero(feasible)
    hits, obstacles = place.tree.query(pts[possible], predicate="dwithin", distance=radius * 0.998)
    feasible[possible[hits[place.blocking(obstacles, p.net)]]] = False
    for idx in ids[feasible]:
        xy = tuple(coords[idx].tolist())
        u, v = _DIRECTIONS[idx // 24]
        align = (outward[0] * u + outward[1] * v) / norm if norm else 1.0
        for points in _doglegs(center, xy):
            if any(
                math.dist(a, b) < 0.0254 - 1e-7
                for a, b in zip(points[:-1], points[1:], strict=True)
            ):
                continue
            length = LineString(points).length
            if length <= 1.2:
                score = 2 * length - math.dist(center, xy) + 0.4 * (1 - align)
                candidates.append((score, xy, points))
    for _, xy, points in sorted(candidates, key=lambda c: c[0]):
        if place.clear(p.net, xy, size, (points, p.layer, width)):
            place.add(
                p.net,
                xy,
                size,
                stub_layer=p.layer,
                stub_width_mm=width,
                stub_points_mm=points,
                refdes=p.refdes,
                pin=p.pin,
            )
            return True
    return False


def _pad_connected(traces, tree, center, nearby):
    parts = shp.get_parts(shp.union_all(traces))
    targets = [Point(v.x_mm, v.y_mm) for v in nearby]
    reached = set(np.flatnonzero(shp.covers(parts, center)))
    if tree is None:
        return any(
            parts[i].distance(point) <= v.pad_mm / 2
            for i in reached
            for point, v in zip(targets, nearby, strict=True)
        )
    hits = set(tree.query(center, predicate="covered_by"))
    through = set()
    for point, v in zip(targets, nearby, strict=True):
        through.update(tree.query(point, predicate="dwithin", distance=v.pad_mm / 2))
    if hits & through:
        return True
    links = defaultdict(set)
    for i, j in tree.query(parts, predicate="intersects").T:
        area = tree.geometries[j]
        if area.touches(parts[i]) and not area.relate_pattern(parts[i], "****1****"):
            continue
        links[i].add(j)
    seen = set()
    while True:
        seen.update(reached)
        for i in reached:
            hits.update(links[i])
            if hits & through or any(
                parts[i].distance(point) <= v.pad_mm / 2
                for point, v in zip(targets, nearby, strict=True)
            ):
                return True
        extra = {i for i, ids in links.items() if ids & hits} - seen
        if not extra:
            return False
        reached = extra


def plan_pad_vias(
    board,
    *,
    nets=None,
    scene=None,
    min_via_drill_mm=None,
    min_via_pad_mm=None,
    clearance_mm=None,
    hole_clearance_mm=None,
    default_via_drill_mm=None,
    default_via_pad_mm=None,
    default_trace_width_mm=None,
    min_trace_width_mm=None,
    max_trace_width_mm=None,
    max_patches_per_kind=None,
):
    scene = scene or CopperScene(board)
    place = _Placement(
        scene,
        "pad",
        min_via_drill_mm=min_via_drill_mm,
        min_via_pad_mm=min_via_pad_mm,
        clearance_mm=clearance_mm,
        hole_clearance_mm=hole_clearance_mm,
        default_via_drill_mm=default_via_drill_mm,
        default_via_pad_mm=default_via_pad_mm,
        default_trace_width_mm=default_trace_width_mm,
        min_trace_width_mm=min_trace_width_mm,
        max_trace_width_mm=max_trace_width_mm,
    )
    comps = {c.refdes: c for c in board.components}
    domains = {}
    inset = {}
    plane_trees = {}

    def order(p):
        return (not p.refdes.upper().startswith("C"), p.refdes, p.pin, p.x_mm, p.y_mm)

    holes = defaultdict(list)
    for v, ends in scene.connected.items():
        if len(ends) >= 2:
            holes[v.net, place._bucket((v.x_mm, v.y_mm))].append((v, ends))
    for index, p in enumerate(sorted(board.pads, key=order)):
        if index % 16 == 0:
            advance(
                "pad", f"{p.refdes} · 焊盘 {index + 1}/{len(board.pads)}", index, len(board.pads)
            )
        if (
            p.drill_mm > 0
            or len(scene.layers) < 2
            or p.layer not in (scene.layers[0], scene.layers[-1])
            or p.net not in (scene.multilayer if nets is None else nets)
        ):
            continue
        comp = comps.get(p.refdes)
        if comp and comp.dnp:
            continue
        center = p.x_mm, p.y_mm
        row, col = place._bucket(center)
        nearby = [
            v
            for i in range(row - 1, row + 2)
            for j in range(col - 1, col + 2)
            for v, ends in holes.get((p.net, (i, j)), ())
            if p.layer in ends and math.dist(center, (v.x_mm, v.y_mm)) <= 1.0
        ]
        if nearby:
            tree = scene.contacts[p.net, p.layer]
            pt = Point(center)
            pieces = tree.geometries[tree.query(pt.buffer(1.5))]
            plane = scene.fill.get((p.net, p.layer))
            traces = [g for g in pieces if g is not plane]
            # Polygons merge through a shared edge or overlapping interiors,
            # never a lone point. Walk just those components, avoiding a new
            # full-plane union for every pad on the same net.
            key = (p.net, p.layer)
            if len(traces) < len(pieces) and key not in plane_trees:
                parts = shp.get_parts(plane)
                shp.prepare(parts)
                plane_trees[key] = shp.STRtree(parts)
            if _pad_connected(traces, plane_trees.get(key), pt, nearby):
                continue
        if max_patches_per_kind is not None and len(place.plan.patches) >= int(
            max_patches_per_kind
        ):
            break
        width = round(min(15, max(8, round(min(p.width_mm, p.height_mm) / 0.0254))) * 0.0254, 5)
        if default_trace_width_mm is not None:
            width = max(width, float(default_trace_width_mm))
        if min_trace_width_mm is not None:
            width = max(width, float(min_trace_width_mm))
        if max_trace_width_mm is not None:
            width = min(width, float(max_trace_width_mm))
        width = round(width, 5)
        for size in place.sizes:
            key = p.net, p.layer, size
            if key not in domains:
                domains[key] = []
                for (n, layer_name), g in scene.fill.items():
                    if n != p.net or layer_name == p.layer:
                        continue
                    check_solver_cancelled()
                    tag = (n, layer_name, size[0])
                    if tag not in inset:
                        inset[tag] = g.buffer(-size[0] / 2)
                        shp.prepare(inset[tag])
                    if not inset[tag].is_empty:
                        domains[key].append(inset[tag])
            landing = domains[key]
            if landing and _fanout(p, comp, place, landing, size, width):
                break
        else:
            place.block(p.net, center, "no_clear_fanout_or_solid_landing", p.layer)
    return place.plan


def _hotspots(net, dc, report, threshold, via_warn_utilization=0.8):
    if isinstance(dc, dict):
        dc = dc.get(net)
    if isinstance(report, dict):
        report = report.get(net)
    return [
        (h.x_mm, h.y_mm)
        for h in getattr(dc, "hotspots", ())
        if h.current_density_a_per_mm2 > threshold
    ] + [
        (v.x_mm, v.y_mm)
        for v in getattr(report, "assessments", ())
        if v.net == net and v.utilization > via_warn_utilization
    ]


def _update(field, grid, via):
    radius = field.target_mm
    sl = grid.window(via.x_mm, via.y_mm, 1.5 * radius + via.pad_mm)
    dist = grid.offsets(via.x_mm, via.y_mm, sl)
    mask = field.fill_mask[sl]
    seeds = mask & (dist <= via.pad_mm / 2 + grid.pixel_mm)
    if not seeds.any():
        return
    local = geodesic_distance_mm(
        mask,
        seeds,
        grid.pixel_mm,
        initial_offsets=np.maximum(0, dist[seeds] - via.drill_mm / 2),
        limit_mm=1.5 * radius,
    )
    np.minimum(field.dist_map_mm[sl], local, out=field.dist_map_mm[sl])


def _stitch_net(place, fields, index, hot, total=1):
    scene = place.scene
    grid = scene.grid
    net, radius = fields[0].net, fields[0].target_mm
    px = grid.pixel_mm
    shared = np.logical_or.reduce([f.eligible for f in fields])
    goals = np.full(grid.shape, radius)
    for x, y in hot:
        sl = grid.window(x, y, 5.0)
        goals[sl][grid.offsets(x, y, sl) <= 5] = min(radius, 3.0)
    if not shared.any():
        return
    usable = shared & place.clearance_mask(net)

    def attempt(rc):
        if not usable[rc]:
            return False
        xy = _snap(*grid.xy(*rc))
        point = Point(xy)
        touched = [f for f in fields if f.eligible[rc] and scene.fill[net, f.layer].covers(point)]
        if len(touched) >= 2:
            for size in place.sizes:
                if place.clear(net, xy, size):
                    via = place.add(net, xy, size, stitch_role=place.step + "_pour")
                    for f in touched:
                        _update(f, grid, via)
                    sl = grid.window(*xy, 0.58)
                    usable[sl][grid.offsets(*xy, sl) < 0.58] = False
                    return True
        usable[rc] = False
        return False

    pitch = max(1, int(round(math.sqrt(2) * radius / px)))
    start = (pitch // 2 + index * (pitch // 2)) % pitch
    for r in range(start, grid.shape[0], pitch):
        advance(
            place.step,
            f"{net} · 搜索孔位 · 已规划 {len(place.plan.patches)} 孔",
            fraction=(index + 0.25 + 0.25 * r / grid.shape[0]) / total,
        )
        for c in range(start, grid.shape[1], pitch):
            if any(f.eligible[r, c] and f.dist_map_mm[r, c] > goals[r, c] + 1e-10 for f in fields):
                attempt((r, c))

    # An unreachable finger may need a via at its root. Search backwards on the
    # same copper, never across a slot, and suppress only provably blocked regions.
    pending = [f.fill_mask & ~f.unstitchable for f in fields]
    # Distances and pending sets only shrink. Stale row-block maxima are
    # upper bounds. Refresh lazily, preserving field and row-major tie order.
    pending_heap = []
    # A failed placement used to run a full-board multi-source Dijkstra after
    # every rejection. Save that exact seed set instead. When its next maximum
    # comes up, examine only that tile plus a full distance-limit halo.
    last_seeds = {}
    checked_tiles = {}
    halo = math.ceil(radius / px) + 1
    tile = max(32, min(128, 2 * halo))
    probes = 0

    def refresh(i, start):
        rows = slice(start, start + 16)
        d = fields[i].dist_map_mm[rows]
        pending[i][rows] &= d > goals[rows] + 1e-10
        if pending[i][rows].any():
            scores = np.where(pending[i][rows], d, -1.0)
            j = int(scores.argmax())
            heapq.heappush(pending_heap, (-scores.flat[j], i, start, j))

    for i in range(len(fields)):
        for start in range(0, grid.shape[0], 16):
            refresh(i, start)
    initial_blocks = max(len(pending_heap), 1)
    while pending_heap:
        check_solver_cancelled()
        neg, i, start, j = heapq.heappop(pending_heap)
        rc = (start + j // grid.shape[1], j % grid.shape[1])
        if not pending[i][rc] or fields[i].dist_map_mm[rc] != -neg:
            refresh(i, start)
            continue
        probes += 1
        if probes % 32 == 0:
            advance(
                place.step,
                f"{net} · 补查盲区 {probes} 处 · 已规划 {len(place.plan.patches)} 孔",
                fraction=(index + 1 - 0.5 * len(pending_heap) / initial_blocks) / total,
            )
        if i in last_seeds and not last_seeds[i][rc]:
            corner = tuple(n // tile * tile for n in rc)
            if corner not in checked_tiles[i]:
                checked_tiles[i].add(corner)
                window = tuple(slice(max(0, n - halo), n + tile + halo) for n in corner)
                inside = tuple(
                    slice(n - w.start, n - w.start + tile)
                    for n, w in zip(corner, window, strict=True)
                )
                distance = geodesic_distance_mm(
                    fields[i].fill_mask[window], last_seeds[i][window], px, limit_mm=radius
                )
                pending[i][window][inside] &= np.isfinite(distance[inside])
            if not pending[i][rc]:
                refresh(i, start)
                continue
        heapq.heappush(pending_heap, (neg, i, start, j))
        if attempt(rc):
            pending[i][rc] = False
            continue
        f = fields[i]
        xy = grid.xy(*rc)
        limit = goals[rc]
        sl = grid.window(*xy, limit)
        origin = tuple(np.subtract(rc, [s.start for s in sl]))
        reach = geodesic_distance_mm(f.fill_mask[sl], [origin], px, limit_mm=limit)
        options = np.argwhere(usable[sl] & f.eligible[sl] & np.isfinite(reach))
        order = np.argsort(reach[tuple(options.T)], kind="stable")
        for j in order:
            candidate = tuple(options[j] + [s.start for s in sl])
            if attempt(candidate):
                break
        else:
            place.block(net, xy, "no_legal_stitch", f.layer)
            pending[i][rc] = False
            last_seeds[i] = f.eligible & usable
            checked_tiles[i] = set()
            if not last_seeds[i].any():
                pending[i][:] = False


def plan_pour_stitching(
    board,
    *,
    stitch_class="ground",
    nets=None,
    scene=None,
    ground_nets=None,
    dc_ir_result=None,
    via_check_report=None,
    current_limit_a_mm2=50.0,
    j_error_a_mm2=None,
    via_target_temp_rise_c=None,
    via_warn_utilization=None,
    pixel_mm=0.1,
    min_via_drill_mm=None,
    min_via_pad_mm=None,
    clearance_mm=None,
    hole_clearance_mm=None,
    default_via_drill_mm=None,
    default_via_pad_mm=None,
    max_patches_per_kind=None,
    **distances,
):
    if stitch_class not in ("power", "ground"):
        raise ValueError("Unknown stitching class")
    scene = scene or CopperScene(board, pixel_mm, ground_nets)
    place = _Placement(
        scene,
        stitch_class,
        min_via_drill_mm=min_via_drill_mm,
        min_via_pad_mm=min_via_pad_mm,
        clearance_mm=clearance_mm,
        hole_clearance_mm=hole_clearance_mm,
        default_via_drill_mm=default_via_drill_mm,
        default_via_pad_mm=default_via_pad_mm,
    )
    eff_current_limit = (
        float(j_error_a_mm2) if j_error_a_mm2 is not None else float(current_limit_a_mm2)
    )
    eff_via_warn = float(via_warn_utilization) if via_warn_utilization is not None else 0.8
    if j_error_a_mm2 is not None:
        place.plan.effective_rules["j_error_a_mm2"] = round(float(j_error_a_mm2), 4)
    if via_target_temp_rise_c is not None:
        place.plan.effective_rules["via_target_temp_rise_c"] = round(
            float(via_target_temp_rise_c), 4
        )
    selected = [
        n
        for n in scene.multilayer
        if (nets is None or n in nets) and (n in scene.grounds) == (stitch_class == "ground")
    ]
    batches = iter_pour_batches(scene, selected, stage=stitch_class, **distances)
    for index, fields in enumerate(batches):
        net = selected[index]
        hot = _hotspots(net, dc_ir_result, via_check_report, eff_current_limit, eff_via_warn)
        _stitch_net(place, fields, index, hot, len(selected))
    if max_patches_per_kind is not None:
        place.plan.patches = place.plan.patches[: max(0, int(max_patches_per_kind))]
    return place.plan


def iter_joint_stitch_sites(scene: CopperScene, net: str, **rule_kwargs):
    """Use the existing pour-spacing planner only to propose physical sites.

    The caller rechecks and rescores the proposals on the untouched source, not a
    four-step intermediate with speculative fanout stubs and already-inserted holes.
    """
    kind = "ground" if net in scene.grounds else "power"
    plan = plan_pour_stitching(
        scene.board, scene=scene, stitch_class=kind, nets=[net], **rule_kwargs
    )
    for patch in plan.patches:
        yield {
            "net": net,
            **{
                k: patch.params[k]
                for k in ("x_mm", "y_mm", "drill_mm", "pad_mm", "start_layer", "end_layer")
            },
        }


def _return_distance(scene, v, refs, distance):
    """Reciprocity: solve once per missing reference from the signal's void edge."""
    grid = scene.grid
    sl = grid.window(v.x_mm, v.y_mm, distance + v.pad_mm + 1.0)
    origin = [s.start for s in sl]
    fields = []
    for key in refs:
        rc, costs = scene.entries(key, v)
        mask = scene.mask(key)[sl]
        d = geodesic_distance_mm(
            mask,
            rc - origin,
            grid.pixel_mm,
            initial_offsets=costs,
            limit_mm=distance + 0.6 + grid.pixel_mm,
        )
        fields.append(d)

    def worst_path(xy, size):
        # Use the same cell centres, annulus and barrel offsets as CopperScene.entries.
        # Broadcast over a batch of sites, enumerating only each pad's neighbourhood.
        points = np.asarray(xy)
        x, y = np.atleast_2d(points).T
        radius = size[0] / 2 + grid.pixel_mm
        r = math.ceil(radius / grid.pixel_mm)
        height, width = (min(2 * r + 1, s.stop - s.start) for s in sl)
        if height <= 0 or width <= 0:
            return math.inf if points.ndim == 1 else np.full(len(x), np.inf)
        # Bound scratch arrays even for oversized board rules or a fine grid.
        batch = max(1, 1_000_000 // (height * width))
        if len(x) > batch:
            return np.concatenate(
                [worst_path(points[i : i + batch], size) for i in range(0, len(x), batch)]
            )

        def cells(coords, start, window, count):
            first = np.floor((coords - start) / grid.pixel_mm - r)
            first = first.clip(window.start, window.stop - count).astype(int)
            return first[:, None] + np.arange(count)

        rows = cells(y, grid.y_min_mm, sl[0], height)
        cols = cells(x, grid.x_min_mm, sl[1], width)
        xx, yy = grid.xy(rows, cols)
        dist = np.hypot((xx - x[:, None])[:, None, :], (yy - y[:, None])[:, :, None])
        hop = np.where(dist <= radius, np.maximum(0, dist - size[1] / 2), np.inf)
        worst = np.zeros(len(x))
        for d in fields:
            values = d[rows[:, :, None] - origin[0], cols[:, None, :] - origin[1]]
            worst = np.maximum(worst, (values + hop).min(axis=(1, 2)))
        return float(worst[0]) if points.ndim == 1 else worst

    return worst_path


def _return_sites(v, distance, sizes, snap=_snap):
    for step in range(
        max(1, int((v.pad_mm / 2 + 0.35) / 0.05)),
        math.ceil((distance + v.drill_mm / 2 + 0.35) / 0.05) + 1,
    ):
        for size in sizes:
            for i in range(36):
                a = math.tau * i / 36
                yield (
                    snap(
                        v.x_mm + step * 0.05 * math.cos(a),
                        v.y_mm + step * 0.05 * math.sin(a),
                    ),
                    size,
                )


def _valid_return_sites(v, distance, place, refs, path, limit, net):
    # Test in small batches, then visit feasible sites in original radial order.
    sites = _return_sites(v, distance, place.sizes)
    while batch := list(islice(sites, 128)):
        check_solver_cancelled()
        keep = np.zeros(len(batch), dtype=bool)
        for size in place.sizes:
            ids = [
                i
                for i, (xy, sz) in enumerate(batch)
                if sz == size
                and math.dist((v.x_mm, v.y_mm), xy) >= v.pad_mm / 2 + place.via_keepout_radius(size)
            ]
            if not ids:
                continue
            points = np.asarray([batch[i][0] for i in ids])
            valid = np.ones(len(ids), dtype=bool)
            for key in refs:
                valid &= shp.intersects_xy(place.scene.fill[key], *points.T)
            if valid.any():
                # Reject only points strictly inside the inscribed disc. A surviving
                # site still goes through clear(), in exact candidate order.
                idx = np.flatnonzero(valid)
                hits, obs = place.tree.query(
                    shp.points(points[idx]),
                    predicate="dwithin",
                    distance=place.via_keepout_radius(size) * 0.998,
                )
                valid[idx[hits[place.blocking(obs, net)]]] = False
            if valid.any():
                keep[np.array(ids)[valid]] = path(points[valid], size) <= limit
        for i in np.flatnonzero(keep):
            yield batch[i]


def plan_return_vias(
    board,
    *,
    scene=None,
    ground_nets=None,
    pixel_mm=0.1,
    target_distance_mm=1.5,
    scope="all_non_ground",
    nets=None,
    min_via_drill_mm=None,
    min_via_pad_mm=None,
    clearance_mm=None,
    hole_clearance_mm=None,
    default_via_drill_mm=None,
    default_via_pad_mm=None,
    max_patches_per_kind=None,
):
    scene = scene or CopperScene(board, pixel_mm, ground_nets)
    place = _Placement(
        scene,
        "return",
        min_via_drill_mm=min_via_drill_mm,
        min_via_pad_mm=min_via_pad_mm,
        clearance_mm=clearance_mm,
        hole_clearance_mm=hole_clearance_mm,
        default_via_drill_mm=default_via_drill_mm,
        default_via_pad_mm=default_via_pad_mm,
    )
    audit = measure_board_return_vias(
        board, scene=scene, target_distance_mm=target_distance_mm, scope=scope, nets=nets
    )
    placed = defaultdict(list)
    unserved = audit.unserved
    for index, target in enumerate(unserved):
        advance(
            "return",
            f"{target.via.net} · 待补孔 {index + 1}/{len(unserved)}",
            index,
            len(unserved),
            fraction=0.2 + 0.8 * index / len(unserved),
        )
        v = target.via
        center = (v.x_mm, v.y_mm)
        groups = defaultdict(list)
        for end in target.ends:
            if not end.served and end.ground_net:
                groups[end.ground_net].append((end.ground_net, end.ref_layer))
        if any(e.ground_net is None for e in target.ends):
            place.block(v.net, center, "OUTSIDE_GROUND")
        for net, missing in groups.items():
            refs = list(dict.fromkeys(missing))
            path = _return_distance(scene, v, refs, target_distance_mm)
            limit = target_distance_mm + scene.grid.pixel_mm
            if any(
                path(xy, size) <= limit
                for xy, size in placed[net]
                if math.dist(center, xy) < target_distance_mm + 1
            ):
                continue
            for xy, size in _valid_return_sites(
                v, target_distance_mm, place, refs, path, limit, net
            ):
                if place.clear(net, xy, size):
                    place.add(
                        net,
                        xy,
                        size,
                        stitch_role="return_via",
                        signal_net=v.net,
                        signal_pad_mm=v.pad_mm,
                        signal_xy_mm=center,
                        signal_layers=target.connected_layers,
                        reference_layers=list(
                            dict.fromkeys(e.ref_layer for e in target.ends if e.ground_net == net)
                        ),
                    )
                    placed[net].append((xy, size))
                    break
            else:
                place.block(net, center, "no_common_return_site", refs[0][1])
    if max_patches_per_kind is not None:
        place.plan.patches = place.plan.patches[: max(0, int(max_patches_per_kind))]
    return place.plan


def append_stitch_batch(board, patches):
    """Only vias and short stubs are appended. Keep input lists untouched."""
    if not patches:
        return board
    updated = replace(board, traces=list(board.traces), vias=list(board.vias))
    for patch in patches:
        check_solver_cancelled()
        if patch.kind not in (PatchKind.ADD_PAD_VIA, PatchKind.ADD_STITCHING_VIA):
            raise ValueError("Expected stitching vias")
        reason = _apply_add_via(updated, patch)
        if reason:
            raise ValueError(f"Invalid virtual batch {patch.patch_id}: {reason}")
    return updated


def plan_four_step_stitch(
    board,
    *,
    steps=STEPS,
    scene=None,
    power_nets=None,
    ground_nets=None,
    nets=None,
    scope="all_non_ground",
    pixel_mm=0.1,
    target_distance_mm=1.5,
    dc_ir_result=None,
    via_check_report=None,
    before_power=None,
    min_via_drill_mm=None,
    min_via_pad_mm=None,
    clearance_mm=None,
    hole_clearance_mm=None,
    default_via_drill_mm=None,
    default_via_pad_mm=None,
    default_trace_width_mm=None,
    min_trace_width_mm=None,
    max_trace_width_mm=None,
    j_error_a_mm2=None,
    via_target_temp_rise_c=None,
    via_warn_utilization=None,
    max_patches_per_kind=None,
    **distances,
):
    if isinstance(steps, str):
        steps = [s.strip() for s in steps.split(",")]
    if not steps or not set(steps) <= set(STEPS):
        raise ValueError("Choose one or more of pad,power,return,ground")
    via_rule_kwargs = dict(
        min_via_drill_mm=min_via_drill_mm,
        min_via_pad_mm=min_via_pad_mm,
        clearance_mm=clearance_mm,
        hole_clearance_mm=hole_clearance_mm,
        default_via_drill_mm=default_via_drill_mm,
        default_via_pad_mm=default_via_pad_mm,
    )
    trace_rule_kwargs = dict(
        default_trace_width_mm=default_trace_width_mm,
        min_trace_width_mm=min_trace_width_mm,
        max_trace_width_mm=max_trace_width_mm,
    )
    _, _, _, effective_rules = resolve_stitch_rules(board, **via_rule_kwargs, **trace_rule_kwargs)
    if j_error_a_mm2 is not None:
        effective_rules["j_error_a_mm2"] = round(float(j_error_a_mm2), 4)
    if via_target_temp_rise_c is not None:
        effective_rules["via_target_temp_rise_c"] = round(float(via_target_temp_rise_c), 4)
    plan = StitchPlan(board=board, effective_rules=effective_rules)
    scene = scene or CopperScene(board, pixel_mm, ground_nets)
    for step in STEPS:
        if step not in steps:
            continue
        if step != "power" or not before_power:
            advance(step, "建立候选位置索引")
        scene = scene.after_stitch(plan.board)
        if step == "pad":
            batch = plan_pad_vias(
                plan.board,
                scene=scene,
                nets=nets,
                max_patches_per_kind=max_patches_per_kind,
                **via_rule_kwargs,
                **trace_rule_kwargs,
            )
        elif step == "return":
            batch = plan_return_vias(
                plan.board,
                scene=scene,
                target_distance_mm=target_distance_mm,
                scope=scope,
                nets=nets,
                max_patches_per_kind=max_patches_per_kind,
                **via_rule_kwargs,
            )
        else:
            if step == "power" and before_power:
                dc_ir_result, via_check_report = before_power(scene)
                advance(step, "建立候选位置索引")
            batch = plan_pour_stitching(
                plan.board,
                scene=scene,
                stitch_class=step,
                nets=power_nets if step == "power" and power_nets is not None else nets,
                dc_ir_result=dc_ir_result if step == "power" else None,
                via_check_report=via_check_report if step == "power" else None,
                j_error_a_mm2=j_error_a_mm2 if step == "power" else None,
                via_target_temp_rise_c=via_target_temp_rise_c if step == "power" else None,
                via_warn_utilization=via_warn_utilization if step == "power" else None,
                max_patches_per_kind=max_patches_per_kind,
                **via_rule_kwargs,
                **distances,
            )
        before = plan.board
        plan.board = append_stitch_batch(before, batch.patches)
        complete(step)
        plan.stages[step] = (before, plan.board, batch.patches)
        plan.patches.extend(batch.patches)
        plan.blocked.extend(batch.blocked)
    return plan
