"""Cascaded LC EDA fanout, power stitching, return vias and ground stitching."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np
import shapely as shp
from shapely import LineString, Point, Polygon

from eprjphys.core.ir import BoardGeometry, Via
from eprjphys.patching.models import AdditivePatch, PatchKind
from eprjphys.patching.virtual_apply import apply_patches_to_geometry
from eprjphys.solvers.geodesic_2d import exact_edt_mm, geodesic_distance_mm
from eprjphys.solvers.stitch_coverage import (
    CopperScene,
    measure_board_return_vias,
    measure_pour_stitch_coverage,
    pad_shape,
)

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
    local = geom.intersection(disc.centroid.buffer(3 * radius))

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
        solids += [
            (LineString([t.start_mm, t.end_mm]).buffer(t.width_mm / 2), t.net, t.layer, False)
            for t in board.traces
        ]
        solids += [
            (Polygon(k.exterior_mm).buffer(0), None, None, True)
            for k in board.keepouts
            if len(k.exterior_mm) >= 3
        ]
        self.solids = solids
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

    def clearance_mask(self, net):
        """Cull impossible sites cheaply. The exact snapped geometry is checked again."""
        grid = self.scene.grid
        free = (
            grid.mask(self.scene.outline)
            if self.scene.outline is not None
            else np.ones(grid.shape, dtype=bool)
        )
        obstacles = [shape for shape, owner, _, hard in self.solids if hard or owner != net]
        if obstacles:
            # Collection membership suffices. Avoid a polygon union of every trace.
            free &= ~grid.mask(shp.GeometryCollection(obstacles))
        if free.all():
            return free
        depth = exact_edt_mm(free, grid.pixel_mm)
        snap = math.sqrt(2) * 0.0254 / 2
        min_radius = min(self.via_keepout_radius(s) for s in self.sizes)
        return depth >= min_radius - snap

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
        for key, g in self.scene.fill.items():
            if key[0] == net or not g.intersects(disc):
                continue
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
        for key, g in self.scene.fill.items():
            if key[0] != net and g.intersects(disc):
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
    for i in range(48):
        angle = math.tau * i / 48
        u, v = math.cos(angle), math.sin(angle)
        align = (outward[0] * u + outward[1] * v) / norm if norm else 1.0
        for step in range(1, 25):
            xy = _snap(p.x_mm + step * 0.05 * u, p.y_mm + step * 0.05 * v)
            pt = Point(xy)
            if shape.distance(pt) < place.via_keepout_radius(size) or not landing.covers(pt):
                continue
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

    def order(p):
        return (not p.refdes.upper().startswith("C"), p.refdes, p.pin, p.x_mm, p.y_mm)

    for p in sorted(board.pads, key=order):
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
        nearby = [
            v
            for v, ends in scene.connected.items()
            if v.net == p.net
            and p.layer in ends
            and len(ends) >= 2
            and math.dist(center, (v.x_mm, v.y_mm)) <= 1.0
        ]
        if nearby:
            tree = scene.contacts[p.net, p.layer]
            copper = shp.union_all(tree.geometries[tree.query(Point(center).buffer(1.5))])
            if any(
                part.covers(Point(center))
                and any(part.distance(Point(v.x_mm, v.y_mm)) <= v.pad_mm / 2 for v in nearby)
                for part in shp.get_parts(copper)
            ):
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
                domains[key] = shp.union_all(
                    [
                        g.buffer(-size[0] / 2)
                        for (n, layer_name), g in scene.fill.items()
                        if n == p.net and layer_name != p.layer
                    ]
                )
                shp.prepare(domains[key])
            landing = domains[key]
            if not landing.is_empty and _fanout(p, comp, place, landing, size, width):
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


def _stitch_net(place, fields, index, hot):
    scene = place.scene
    grid = scene.grid
    net, radius = fields[0].net, fields[0].target_mm
    px = grid.pixel_mm
    shared = np.logical_or.reduce([f.eligible for f in fields])
    goals = np.full(grid.shape, radius)
    for x, y in hot:
        sl = grid.window(x, y, 5.0)
        goals[sl][grid.offsets(x, y, sl) <= 5] = min(radius, 3.0)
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
        for c in range(start, grid.shape[1], pitch):
            if any(f.eligible[r, c] and f.dist_map_mm[r, c] > goals[r, c] + 1e-10 for f in fields):
                attempt((r, c))

    # An unreachable finger may need a via at its root. Search backwards on the
    # same copper, never across a slot, and suppress only provably blocked regions.
    pending = [f.fill_mask & ~f.unstitchable for f in fields]
    while True:
        best = None
        for i, f in enumerate(fields):
            pending[i] &= f.dist_map_mm > goals + 1e-10
            if pending[i].any():
                scores = np.where(pending[i], f.dist_map_mm, -1.0)
                idx = scores.argmax()
                score = float(scores.flat[idx])
                if best is None or score > best[0]:
                    best = score, i, np.unravel_index(idx, grid.shape)
        if best is None:
            break
        _, i, rc = best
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
            # Recompute what remains reachable from any still available site.
            remaining = f.eligible & usable
            if remaining.any():
                pending[i] &= np.isfinite(
                    geodesic_distance_mm(f.fill_mask, remaining, px, limit_mm=radius)
                )
            else:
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
    for index, net in enumerate(selected):
        hot = _hotspots(net, dc_ir_result, via_check_report, eff_current_limit, eff_via_warn)
        fields = measure_pour_stitch_coverage(board, scene=scene, nets=[net], **distances)
        _stitch_net(place, fields, index, hot)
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
        yield {"net": net, **{k: patch.params[k] for k in (
            "x_mm", "y_mm", "drill_mm", "pad_mm", "start_layer", "end_layer"
        )}}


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
                yield snap(
                    v.x_mm + step * 0.05 * math.cos(a),
                    v.y_mm + step * 0.05 * math.sin(a),
                ), size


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
    for target in audit.unserved:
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
            for xy, size in _return_sites(v, target_distance_mm, place.sizes):
                if math.dist(center, xy) < v.pad_mm / 2 + place.via_keepout_radius(size):
                    continue
                if not all(scene.fill[k].covers(Point(xy)) for k in refs):
                    continue
                if path(xy, size) <= limit and place.clear(net, xy, size):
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


def plan_four_step_stitch(
    board,
    *,
    steps=STEPS,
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
    _, _, _, effective_rules = resolve_stitch_rules(
        board, **via_rule_kwargs, **trace_rule_kwargs
    )
    if j_error_a_mm2 is not None:
        effective_rules["j_error_a_mm2"] = round(float(j_error_a_mm2), 4)
    if via_target_temp_rise_c is not None:
        effective_rules["via_target_temp_rise_c"] = round(float(via_target_temp_rise_c), 4)
    plan = StitchPlan(board=board, effective_rules=effective_rules)
    for step in STEPS:
        if step not in steps:
            continue
        scene = CopperScene(plan.board, pixel_mm, ground_nets)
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
            batch = plan_pour_stitching(
                plan.board,
                scene=scene,
                stitch_class=step,
                nets=nets,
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
        plan.board, summary = apply_patches_to_geometry(before, batch.patches)
        if summary.skipped_patches:
            raise ValueError(f"Invalid virtual batch {summary.skipped_patches}")
        plan.stages[step] = (before, plan.board, batch.patches)
        plan.patches.extend(batch.patches)
        plan.blocked.extend(batch.blocked)
    return plan
