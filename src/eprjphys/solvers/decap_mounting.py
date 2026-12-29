"""Local fanout extraction and coupled partial inductance for two-terminal decaps.

The extraction is deliberately local. A missing route is not replaced with a
Euclidean jumper through an observed split. No geometry leaves this solver.
"""

from __future__ import annotations

import heapq
import math
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, replace
from itertools import combinations

import numpy as np
import shapely
from scipy.spatial import cKDTree
from scipy.spatial.distance import cdist
from shapely.geometry import LineString, MultiPoint, Point, box
from shapely.ops import nearest_points, unary_union

from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.units import CU_ALPHA_20C, CU_RHO_20C

from .copper_inputs import CopperInputs
from .frequency_stage import frequency_stage
from .mesh_25d import ViaClearances
from .mesh_geometry import to_polygon_geom
from .peec_25d import mirror_z
from .progressive_hooks import check_solver_cancelled

_SEARCH_MM = 6.0
_MAX_PER_SIDE = 4
_X, _W = np.polynomial.legendre.leggauss(5)


@dataclass(frozen=True)
class Fanout:
    """One pad-to-plane path. All lengths and points are in mm."""

    points: tuple
    widths: tuple
    drill: float
    contact: tuple
    depth: float
    landing: str
    method: str

    @property
    def length(self):
        return sum(math.dist(a, b) for a, b in zip(self.points, self.points[1:], strict=False))

    def summary(self, weight):
        return dict(
            contact=self.contact,
            fanout_mm=self.length,
            path_mm=self.points,
            width_mm=self.widths,
            depth_mm=self.depth,
            drill_mm=self.drill,
            landing=self.landing,
            method=self.method,
            current_fraction=float(weight),
        )


@dataclass(frozen=True, slots=True)
class PlaneShort:
    """Ideal circular shorting port between adjacent, continuous plane sheets."""

    x_mm: float
    y_mm: float
    radius_mm: float

    def __post_init__(self):
        if not all(math.isfinite(v) for v in (self.x_mm, self.y_mm, self.radius_mm)) or (
            self.radius_mm <= 0
        ):
            raise ValueError("Expected finite plane short coordinates and a positive radius")


def _reflex(poly):
    """Visibility vertices: concave exterior and convex hole vertices."""
    for ring in (poly.exterior, *poly.interiors):
        points = np.asarray(ring.coords)[:-1]
        a, b = points - np.roll(points, 1, axis=0), np.roll(points, -1, axis=0) - points
        turn = a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]
        # Normalized exterior runs counterclockwise, holes clockwise.
        yield from map(tuple, points[turn < -1e-12].tolist())


def _route(poly, start, ends, guides):
    """Dijkstra on visible copper chords, with an exact centerline first pass.

    A via disk is a terminal, not a bridge across separate islands. Restrict
    every chord (including its interior) to the actual filled polygon.
    """
    shapely.prepare(poly)
    paths = {}
    pending = set(ends)
    if start in pending:
        pending.remove(start)
        paths[start] = (start,)
    if pending:
        ordered = sorted(pending)
        lines = shapely.linestrings([(start, end) for end in ordered])
        for end, covered in zip(ordered, shapely.covers(poly, lines), strict=True):
            if covered:
                paths[end] = (start, end)
                pending.remove(end)
    if not pending:
        return paths

    # The caller keeps the nearest paths within 2.5 mm of the shortest
    # and needs one extra path to flag truncation. A straight-line distance
    # is a lower bound even when a trace bends around a void.
    lengths = sorted(math.dist(start, end) for end in paths)
    lower_bound = {end: math.dist(start, end) for end in pending}

    def distance_limit():
        limit = min(_SEARCH_MM, lengths[0] + 2.5) if lengths else _SEARCH_MM
        if len(lengths) > _MAX_PER_SIDE:
            limit = min(limit, lengths[_MAX_PER_SIDE])
        return limit + 1e-9

    def search(vertices):
        limit = distance_limit()
        if min(lower_bound[end] for end in pending) > limit:
            return
        pend_list = sorted(pending)
        p_xy = np.asarray(pend_list, dtype=float)
        start_xy = np.asarray(start, dtype=float)
        cand_list = list(set(vertices) - {start} - pending)
        if len(cand_list) >= 16:
            c_xy = np.asarray(cand_list, dtype=float)
            keep_mask = (
                np.linalg.norm(c_xy - start_xy, axis=1) + cdist(c_xy, p_xy).min(axis=1)
            ) <= limit + 1e-9
            kept = [cand_list[k] for k in np.flatnonzero(keep_mask)]
        else:
            kept = cand_list
        nodes = [start, *sorted(set(kept).union(pending) - {start})]
        xy = np.asarray(nodes, dtype=float)
        d_to_pend = cdist(xy, p_xy) if len(nodes) >= 8 else None
        active_pend = np.ones(len(pend_list), dtype=bool)
        pend_col = {pt: k for k, pt in enumerate(pend_list)}
        remaining = d_to_pend.min(axis=1) if d_to_pend is not None else np.zeros(len(nodes))

        active_poly = poly
        clipped_limit = _SEARCH_MM + 1.0
        n_holes = (
            len(poly.interiors)
            if poly.geom_type == "Polygon"
            else sum(len(g.interiors) for g in shapely.get_parts(poly) if g.geom_type == "Polygon")
        )
        if n_holes > 24:
            # Every chord between kept nodes lies inside their convex bounding box.
            bminx, bminy, bmaxx, bmaxy = poly.bounds
            nx0, ny0 = float(xy[:, 0].min()) - 0.02, float(xy[:, 1].min()) - 0.02
            nx1, ny1 = float(xy[:, 0].max()) + 0.02, float(xy[:, 1].max()) + 0.02
            if limit < _SEARCH_MM - 0.5:
                r_clip = limit + 0.05
                nx0 = max(nx0, start[0] - r_clip)
                ny0 = max(ny0, start[1] - r_clip)
                nx1 = min(nx1, start[0] + r_clip)
                ny1 = min(ny1, start[1] + r_clip)
                clipped_limit = limit
            poly_area = max((bmaxx - bminx) * (bmaxy - bminy), 1e-12)
            box_area = max((nx1 - nx0) * (ny1 - ny0), 0.0)
            if box_area < 0.85 * poly_area:
                active_poly = poly.intersection(box(nx0, ny0, nx1, ny1))
                shapely.prepare(active_poly)

        dist = np.full(len(nodes), np.inf)
        dist[0] = 0.0
        prev = np.zeros(len(nodes), int)
        queue = [(float(remaining[0]), 0.0, 0)]
        while queue and pending:
            check_solver_cancelled()
            f_est, d, i = heapq.heappop(queue)
            if d > limit or f_est > limit + 1e-9:
                break
            if d > dist[i]:
                continue
            if d_to_pend is not None and d + remaining[i] > limit + 1e-9:
                continue
            if nodes[i] in pending:
                chain = [nodes[i]]
                j = i
                while j:
                    j = prev[j]
                    chain.append(nodes[j])
                paths[nodes[i]] = tuple(reversed(chain))
                pending.remove(nodes[i])
                lengths.append(d)
                lengths.sort()
                limit = distance_limit()
                if not pending or min(lower_bound[end] for end in pending) > limit:
                    break
                if d_to_pend is not None:
                    active_pend[pend_col[nodes[i]]] = False
                    remaining = d_to_pend[:, active_pend].min(axis=1)
                if n_holes > 24 and limit < clipped_limit - 0.75:
                    r_clip = limit + 0.05
                    active_poly = poly.intersection(
                        box(
                            start[0] - r_clip,
                            start[1] - r_clip,
                            start[0] + r_clip,
                            start[1] + r_clip,
                        )
                    )
                    shapely.prepare(active_poly)
                    clipped_limit = limit
            trial = d + np.linalg.norm(xy - xy[i], axis=1)
            idx = np.flatnonzero((trial < dist - 1e-10) & (trial <= min(limit, _SEARCH_MM)))
            if d_to_pend is not None and len(idx):
                idx = idx[trial[idx] + remaining[idx] <= limit + 1e-9]
            if len(idx) > 128 and len(nodes) > 256:
                # Bound work on dense exports without relaxing copper containment.
                score = trial[idx] + (remaining[idx] if d_to_pend is not None else 0.0)
                top = idx[np.argpartition(score, 128)[:128]]
                pend_in_idx = [k for k in idx if nodes[k] in pending]
                idx = np.union1d(top, pend_in_idx).astype(int) if pend_in_idx else top
            if len(idx) and n_holes > 8 and len(idx) >= 8:
                # Exact necessary condition: every interior point of a covered chord
                # must intersect active_poly. Vectorized C intersects_xy eliminates
                # ~95% of blocked chords on hatched pours before building LineStrings.
                p0 = xy[i]
                p1 = xy[idx]
                mid = 0.5 * (p0 + p1)
                idx = idx[shapely.intersects_xy(active_poly, mid[:, 0], mid[:, 1])]
                if len(idx) >= 8:
                    p1 = xy[idx]
                    q1 = 0.75 * p0 + 0.25 * p1
                    idx = idx[shapely.intersects_xy(active_poly, q1[:, 0], q1[:, 1])]
                if len(idx) >= 8:
                    p1 = xy[idx]
                    q3 = 0.25 * p0 + 0.75 * p1
                    idx = idx[shapely.intersects_xy(active_poly, q3[:, 0], q3[:, 1])]
            if len(idx):
                edges = shapely.linestrings(
                    np.stack([np.broadcast_to(xy[i], (len(idx), 2)), xy[idx]], axis=1)
                )
                for j in idx[shapely.covers(active_poly, edges)]:
                    prev[j] = i
                    dist[j] = trial[j]
                    h_j = float(remaining[j]) if d_to_pend is not None else 0.0
                    heapq.heappush(queue, (float(dist[j]) + h_j, float(dist[j]), int(j)))

    # Trace endpoints include actual bends. Do not route along the inside edge
    # of a narrow elbow when an unambiguous centerline path is available.
    if guides:
        search(guides)
    if pending and min(lower_bound[end] for end in pending) <= distance_limit():
        search([*guides, *_reflex(poly)])
    return paths


def _split_trace_steps(points, tree):
    """Preserve width steps and shared trunks on otherwise straight chords."""
    split = [points[0]]
    for a, b in zip(points, points[1:], strict=False):
        chord = LineString([a, b])
        inner = set()
        for idx in tree.query(chord, predicate="dwithin", distance=1e-7):
            for pt in tree.geometries[idx].coords:
                if math.dist(pt, a) > 1e-7 and math.dist(pt, b) > 1e-7 and chord.covers(Point(pt)):
                    inner.add(pt)
        split.extend(sorted(inner, key=lambda pt: math.dist(pt, a)))
        split.append(b)
    return tuple(split)


def _land(pad):
    shapes = [to_polygon_geom(p) for p in pad.copper_polygons if p.layer == pad.layer]
    return (
        unary_union(shapes)
        if shapes
        else to_polygon_geom((pad.x_mm, pad.y_mm, pad.width_mm, pad.height_mm))
    )


class MountingIndex:
    """Lazy, per-board copper/landing index; never share across board revisions."""

    def __init__(self, board, z_mm, *, plane_images=True):
        self.z = z_mm
        self.plane_images = plane_images
        self.inputs = CopperInputs.current(board)
        self.traces = defaultdict(list)
        self.pours = defaultdict(list)
        self.vias = defaultdict(list)
        self.pads = defaultdict(list)
        self._net_vias = defaultdict(list)
        self._planes = {}
        self._trace_trees = {}
        self._copper = {}
        self._fanout_copper = {}
        self._via_points = {}
        self._landings = {}
        self._landing_trees = {}
        self._rings = {}
        self._pending = {}
        self._disks = {}
        self._boundaries = {}
        self.clearance = getattr(board.design_rules, "min_clearance_mm", None) or 0.1
        for v in board.vias:
            if v.start_layer not in self.z or v.end_layer not in self.z:
                continue
            lo, hi = sorted((self.z[v.start_layer], self.z[v.end_layer]))
            for layer, z in self.z.items():
                if lo <= z <= hi:
                    self.vias[layer].append(v)
                    self._net_vias[v.net, layer].append(v)
        for t in board.traces:
            if t.width_mm > 0 and t.start_mm != t.end_mm:
                self.traces[t.net, t.layer].append(t)
        for p in board.polygons:
            self.pours[p.net, p.layer].append(p)
        for p in board.pads:
            self.pads[p.net, p.layer].append(p)

    def _plane(self, net, layer):
        key = net, layer
        if key not in self._planes:
            pours = [
                self.inputs.polygon(p, to_polygon_geom) if self.inputs else to_polygon_geom(p)
                for p in self.pours[key]
            ]
            plane = unary_union(pours)
            if pours:
                if layer not in self._via_points:
                    self._via_points[layer] = ViaClearances(self.vias[layer], self.clearance)
                plane = self._via_points[layer].subtract(plane, net, quad_segs=8)
            shapely.prepare(plane)
            self._planes[key] = plane
        return self._planes[key]

    def _trace_shapes(self, key):
        traces = self.traces[key]
        if not traces:
            return [], []
        lines = shapely.linestrings([(t.start_mm, t.end_mm) for t in traces])
        strips = shapely.buffer(
            lines, [t.width_mm / 2 for t in traces], quad_segs=4 if len(traces) > 400 else 6
        )
        return lines, strips

    def _layer(self, net, layer):
        key = net, layer
        if key not in self._copper:
            plane = self._plane(net, layer)
            if key in self._trace_trees:
                lines, tree = self._trace_trees.pop(key)
                strips = tree.geometries
            else:
                lines, strips = self._trace_shapes(key)
            pads = [_land(p) for p in self.pads[key]]
            strips = unary_union(strips)
            shapely.prepare(strips)
            self._copper[key] = plane, strips, shapely.STRtree(lines), unary_union(pads)
        return self._copper[key]

    def _trace_contact(self, net, layer, annulus):
        key = net, layer
        if not self.traces[key]:
            return False
        if key not in self._copper and len(self.traces[key]) >= 64:
            # Landing-only layers need no board-wide union. Index the actual
            # buffered strips so even a wide trace with a distant axis is found.
            if key not in self._trace_trees:
                lines, strips = self._trace_shapes(key)
                self._trace_trees[key] = lines, shapely.STRtree(strips)
            _, tree = self._trace_trees[key]
            hits = tree.query(annulus, predicate="intersects")
            if not len(hits):
                return False
            # One substantial overlap proves contact. For tangencies and tiny
            # overlaps use the original union: disjoint slivers can add up.
            if np.any(shapely.area(shapely.intersection(tree.geometries[hits], annulus)) > 1e-9):
                return True
        traces = self._layer(net, layer)[1]
        return traces.intersects(annulus) and traces.intersection(annulus).area > 1e-10

    def _contacts(self, net, layer):
        key = net, layer
        if key in self._landings:
            return self._landings[key]
        candidates = {}
        layers = sorted(self.z, key=lambda x: abs(self.z[x] - self.z[layer]))
        vias = [v for v in self._net_vias[key] if v.pad_mm > v.drill_mm > 0]
        # A through via can be queried from both sides. Build each ring once,
        # with the same 16 segments per quadrant as Point.buffer.
        missing = [v for v in vias if id(v) not in self._rings]
        for start in range(0, len(missing), 256):
            check_solver_cancelled()
            batch = missing[start : start + 256]
            points = shapely.points([(v.x_mm, v.y_mm) for v in batch])
            outer = shapely.buffer(points, [v.pad_mm / 2 for v in batch], quad_segs=16)
            inner = shapely.buffer(points, [v.drill_mm / 2 for v in batch], quad_segs=16)
            self._rings.update(zip(map(id, batch), shapely.difference(outer, inner), strict=True))
        for via in vias:
            check_solver_cancelled()
            lo, hi = sorted((self.z[via.start_layer], self.z[via.end_layer]))
            annulus = self._rings[id(via)]
            for target in layers:
                if target == layer or not lo <= self.z[target] <= hi:
                    continue
                plane = self._plane(net, target)
                # Real exports often remove the drill disk from a copper fill.
                # An overlap with the annulus counts, a tangent does not.
                if (
                    annulus.area > 1e-10
                    and plane.intersects(annulus)
                    and (plane.covers(annulus) or plane.intersection(annulus).area > 1e-10)
                ):
                    kind = "pour"
                elif self._trace_contact(net, target, annulus):
                    kind = "trace"
                else:
                    continue
                xy = via.x_mm, via.y_mm
                depth = abs(self.z[target] - self.z[layer])
                if xy not in candidates or depth < candidates[xy][0]:
                    candidates[xy] = depth, target, via, kind
                break
        if len(candidates) >= 64:
            coords = list(candidates)
            self._landing_trees[key] = (cKDTree(coords), coords)
        self._landings[key] = candidates
        return candidates

    def _window(self, pad, pool=None):
        start = pad.x_mm, pad.y_mm
        landings = self._contacts(pad.net, pad.layer)
        coords = landings
        spatial = self._landing_trees.get((pad.net, pad.layer))
        if spatial:
            lookup, all_xy = spatial
            # Keep board order for ties. The enlarged box is only a broad phase.
            coords = (
                all_xy[i]
                for i in sorted(lookup.query_ball_point(start, _SEARCH_MM + 1e-7, p=np.inf))
            )
        nearby = {xy: landings[xy] for xy in coords if math.dist(start, xy) <= _SEARCH_MM}
        if not nearby:
            return landings, nearby, None
        plane, strips, tree, pads = self._layer(pad.net, pad.layer)
        x, y = start
        r = _SEARCH_MM + 0.01
        bounds = box(x - r, y - r, x + r, y + r)
        disks = []
        # Adjacent decaps share many of the same terminals. Keep exactly the
        # same disk and union order, including coincident vias of different sizes.
        for xy, (_, _, v, _) in nearby.items():
            disk_key = xy, v.pad_mm
            if disk_key not in self._disks:
                self._disks[disk_key] = Point(xy).buffer(v.pad_mm / 2, 8)
            disks.append(self._disks[disk_key])
        # Only immutable operands cross threads. Each worker prepares and
        # queries its own clipped polygon, never the shared plane index.
        key = pad.net, pad.layer
        copper = (plane, strips, pads)
        if spatial:
            # Adjacent windows share the static copper. Index its separate
            # islands once. Via lands still depend on the exact search radius.
            if key not in self._fanout_copper:
                self._fanout_copper[key] = shapely.STRtree(shapely.get_parts(copper))
            index = self._fanout_copper[key]
            copper = index.geometries[np.sort(index.query(bounds))]
        args = (start, bounds, copper, disks, tree, list(nearby))
        local = (
            self._paths(*args)
            if pool is None
            else pool.submit(copy_context().run, self._paths, *args)
        )
        return landings, nearby, local

    def _paths(self, start, bounds, copper_layers, disks, tree, coords):
        check_solver_cancelled()
        part = self._island(start, bounds, copper_layers, disks)
        if part is None:
            return {}
        shapely.prepare(part)
        ends = [coords[i] for i in np.flatnonzero(shapely.covers(part, shapely.points(coords)))]
        if not ends:
            return {}
        points = shapely.get_coordinates(tree.geometries[tree.query(bounds)])
        guides = {
            tuple(pt)
            for pt in points[shapely.covers(part, shapely.points(points))].tolist()
            if math.dist(pt, start) < _SEARCH_MM + 0.01
        }
        return _route(part, start, ends, guides)

    @staticmethod
    def _island(start, bounds, copper_layers, disks):
        if isinstance(copper_layers, np.ndarray):
            # Clip before connectivity: an off-window bridge must not connect
            # two local routes. Skip unrelated pads and vias in dense BGAs.
            shapes = list(shapely.get_parts(shapely.intersection(copper_layers, bounds)))
            shapes.extend(disks)
            tree = shapely.STRtree(shapes)
            frontier = tree.query(Point(start), predicate="intersects")
            if not len(frontier):
                return None
            visited = np.zeros(len(shapes), dtype=bool)
            while len(frontier):
                visited[frontier] = True
                hits = tree.query(tree.geometries[frontier], predicate="intersects")[1]
                frontier = np.unique(hits[~visited[hits]])
            shapes = tree.geometries[visited]
        else:
            shapes = [g.intersection(bounds) for g in copper_layers if not g.is_empty]
            shapes.extend(disks)
        copper = unary_union(shapes)
        pieces = shapely.get_parts(copper)
        for i in np.flatnonzero(shapely.covers(pieces, Point(start))):
            if pieces[i].geom_type == "Polygon":
                return shapely.geometry.polygon.orient(pieces[i])
        return None

    def fanouts(self, pad):
        if pad.layer not in self.z:
            return [], "unsupported_pad_layer"
        start = pad.x_mm, pad.y_mm
        ready = self._pending.pop(id(pad), None)
        landings, nearby, paths = ready or self._window(pad)
        if ready and paths is not None:
            paths = paths.result()
        key = pad.net, pad.layer
        missing_routing = not self.pours[key] and not self.traces[key]
        if not nearby:
            if not landings:
                return [], "no_landing"
            if not missing_routing:
                return [], "outside_search"
            # Preserve comparisons on abstract pad-only coupons. The estimated
            # jumper is not a copper route and may lie outside the local window.
            xy = min(landings, key=lambda p: (math.dist(start, p), p))
            depth, target, via, kind = landings[xy]
            width = max(0.02, min(pad.width_mm, pad.height_mm, via.pad_mm))
            return [
                Fanout(
                    (start, xy),
                    (width,),
                    via.drill_mm,
                    (target, *xy),
                    depth,
                    kind,
                    "missing_routing_estimate",
                )
            ], "remote_estimate"
        plane, strips, tree, _ = self._layer(pad.net, pad.layer)
        fallback = not paths and missing_routing
        if fallback:
            # Legacy abstract coupons may omit all pad-layer routing. Only
            # that absence permits a clearly labelled one-via estimate.
            xy = min(nearby, key=lambda p: (math.dist(start, p), p))
            paths = {xy: (start, xy)}
        if not paths:
            return [], "disconnected_copper"
        result = []
        for end, points in paths.items():
            depth, target, via, landing = nearby[end]
            points = _split_trace_steps(points, tree)
            widths = []
            kinds = set()
            for a, b in zip(points, points[1:], strict=False):
                mid = Point((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
                if plane.covers(mid):
                    if key not in self._boundaries:
                        self._boundaries[key] = plane.boundary
                    width = max(0.1, min(1.5, 2 * self._boundaries[key].distance(mid)))
                    kinds.add("pour")
                elif strips.covers(mid):
                    j = tree.nearest(mid)
                    width = self.traces[pad.net, pad.layer][j].width_mm
                    kinds.add("trace")
                else:
                    width = min(pad.width_mm, pad.height_mm, via.pad_mm)
                    kinds.add("land")
                widths.append(max(width, 0.02))
            method = "missing_routing_estimate" if fallback else "+".join(sorted(kinds)) or "land"
            result.append(
                Fanout(points, tuple(widths), via.drill_mm, (target, *end), depth, landing, method)
            )
        result.sort(key=lambda p: (p.length, p.contact))
        # Do not count arbitrarily distant returns on a connected plane.
        keep = [p for p in result if p.length <= result[0].length + 2.5]
        return keep[:_MAX_PER_SIDE], "limited" if len(keep) > _MAX_PER_SIDE else "ok"

    def reference_plane(self, power, ground, p, g):
        """Require one continuous ground landing under the entire local loop."""
        if not self.plane_images or any(
            path.method == "missing_routing_estimate" for path in p + g
        ):
            return None
        layer = g[0].contact[0]
        if any(path.landing != "pour" or path.contact[0] != layer for path in g):
            return None
        plane = self._plane(ground.net, layer)
        height = abs(self.z[layer] - self.z[ground.layer])
        if not height or plane.is_empty:
            return None
        hull = MultiPoint([pt for path in p + g for pt in path.points]).convex_hull
        footprint = hull.buffer(
            max(height, max((w for path in p + g for w in path.widths), default=0) / 2)
        )
        if plane.covers(footprint):
            return layer
        # A through barrel necessarily pierces the reference. Exempt only
        # the local via clearances, never a slot or a missing return island.
        for pad, paths in ((power, p), (ground, g)):
            contacts = self._contacts(pad.net, pad.layer)
            for path in paths:
                xy = path.contact[1:]
                via = contacts[xy][2]
                lo, hi = sorted((self.z[pad.layer], self.z[path.contact[0]]))
                if lo <= self.z[layer] <= hi:
                    r = via.pad_mm / 2 + self.clearance if pad is power else via.drill_mm / 2
                    footprint = footprint.difference(Point(xy).buffer(r + 1e-7, quad_segs=8))
        if not footprint.is_empty and plane.covers(footprint):
            return layer
        return None

    def coplanar_contact(self, pad, *, allow_traces: bool = False):
        """Resolve a same-layer connected pour (or ground trace) contact without jumping gaps."""
        if pad.layer not in self.z:
            return None
        plane, strips, _, pads = self._layer(pad.net, pad.layer)
        if plane.is_empty and (not allow_traces or strips.is_empty):
            if (
                allow_traces
                and not self.pours[pad.net, pad.layer]
                and not self.traces[pad.net, pad.layer]
            ):
                return (pad.layer, pad.x_mm, pad.y_mm)
            return None
        x, y = pad.x_mm, pad.y_mm
        pt = Point(x, y)
        if plane.covers(pt) or (allow_traces and strips.covers(pt)):
            return (pad.layer, x, y)
        r = _SEARCH_MM + 0.01
        bounds = box(x - r, y - r, x + r, y + r)
        local = [g.intersection(bounds) for g in (plane, strips, pads)]
        copper = unary_union(local)
        part = next(
            (p for p in shapely.get_parts(copper) if p.geom_type == "Polygon" and p.covers(pt)),
            None,
        )
        if part is None:
            return None
        target = unary_union(local[:2]) if allow_traces else local[0]
        hit = target.intersection(part)
        if hit.is_empty:
            return None
        near = nearest_points(hit, pt)[0]
        return (pad.layer, float(near.x), float(near.y))


def _samples(path, sign, z, plane_z_mm=None):
    """Oriented filament quadrature. Shared trunk samples stay fully correlated."""
    pts = np.array([(*xy, z) for xy in path.points] + [(*path.contact[1:], z + sign * path.depth)])
    # Geometric mean distances for a strip and a thin cylindrical shell.
    radii = [max(0.01, 0.2235 * w) for w in path.widths] + [path.drill / 2]
    if plane_z_mm is not None and 0 < sign * (plane_z_mm - z) < path.depth - 1e-12:
        # Split before quadrature. Classifying whole panels by their centres
        # would jump as the plane moves through a long barrel.
        pts = np.insert(pts, -1, (*path.contact[1:], plane_z_mm), axis=0)
        radii.append(radii[-1])
    result = []
    for start, dl, radius in zip(pts[:-1], np.diff(pts, axis=0), radii, strict=True):
        length = np.linalg.norm(dl)
        if not length:
            continue
        panels = min(48, max(1, math.ceil(length / (2.75 * radius))))
        offsets = ((np.arange(panels)[:, None] + (_X + 1) / 2) / panels).ravel()
        weights = np.tile(_W / (2 * panels), panels)
        result.append(
            np.column_stack(
                (
                    start + offsets[:, None] * dl,
                    weights[:, None] * dl,
                    np.full(len(weights), radius),
                )
            )
        )
    return np.vstack(result)


def partial_matrix_nh(paths, z, layer, *, plane_z_mm=None):
    """Regularized Neumann integral, same orientation pad -> plane on both rails.

    The varying-radius kernel uses (a_i²+a_j²)/2. Its Gaussian mixture
    representation is positive semidefinite even for unequal widths; use
    identical tensor quadrature for self and mutual terms. mm -> nH gives 0.1.
    """
    samples = [
        _samples(path, math.copysign(1, z[path.contact[0]] - z[layer]), z[layer], plane_z_mm)
        for path in paths
    ]
    images = None
    if plane_z_mm is not None:
        if not math.isfinite(plane_z_mm) or plane_z_mm == z[layer]:
            raise ValueError("Reference plane must be separated from the mounting layer")
        images = [mirror_z(b[:, :3], plane_z_mm) for b in samples]
    matrix = np.empty((len(paths), len(paths)))
    for i, a in enumerate(samples):
        for j, b in enumerate(samples[: i + 1]):
            value = 0.0
            for start in range(0, len(a), 128):
                x = a[start : start + 128]
                regularizer = (x[:, 6, None] ** 2 + b[None, :, 6] ** 2) / 2
                dist2 = cdist(x[:, :3], b[:, :3], "sqeuclidean") + regularizer
                dot = np.einsum("ij,kj->ik", x[:, 3:6], b[:, 3:6])
                kernel = dot / np.sqrt(dist2)
                if images is not None:
                    # The infinite PEC separates two half-spaces. Opposite
                    # tangential images, same-sign normal (barrel) images.
                    image2 = cdist(x[:, :3], images[j], "sqeuclidean") + regularizer
                    image_dot = 2 * x[:, 5, None] * b[None, :, 5] - dot
                    kernel += image_dot / np.sqrt(image2)
                    kernel[(x[:, 2, None] < plane_z_mm) != (b[None, :, 2] < plane_z_mm)] = 0
                value += kernel.sum()
            matrix[i, j] = matrix[j, i] = 0.1 * value
    return matrix


def split_currents(inductance, count):
    """Minimise magnetic energy subject to unit supply and return, no backflow.

    With at most four paths on each side, enumerate faces only when the
    interior solution violates non-negativity. Avoid lossy pairwise L/N rules.
    """
    n = len(inductance)
    port = np.arange(n) < count
    constraints = np.stack([port, ~port]).astype(float)
    signed = np.where(port, 1.0, -1.0)
    loop = inductance * np.outer(signed, signed)
    best = None
    for size in range(n, 1, -1):
        for active in combinations(range(n), size):
            idx = list(active)
            c = constraints[:, idx]
            if np.any(c.sum(axis=1) == 0):
                continue
            kkt = np.block([[loop[np.ix_(idx, idx)], c.T], [c, np.zeros((2, 2))]])
            rhs = np.r_[np.zeros(size), 1.0, 1.0]
            sol = np.linalg.lstsq(kkt, rhs, rcond=1e-13)[0]
            if min(sol[:size]) < -1e-10:
                continue
            w = np.zeros(n)
            w[idx] = np.maximum(sol[:size], 0)
            w[:count] /= w[:count].sum()
            w[count:] /= w[count:].sum()
            energy = float(w @ loop @ w)
            if best is None or energy < best[0]:
                best = energy, w
            if min(loop @ w + constraints.T @ sol[-2:]) >= -1e-9:
                return energy, w
    return best


def _copper_skin_multiplier(thickness_m: float, freq_hz: float, rho: float) -> float:
    if freq_hz <= 0.0 or thickness_m <= 0.0:
        return 1.0
    mu0 = 4.0e-7 * math.pi
    delta = math.sqrt(rho / (math.pi * freq_hz * mu0))
    u = thickness_m / max(delta, 1.0e-12)
    if u > 25.0:
        return u
    if u < 1.0e-3:
        return 1.0
    # Re((1+j)u / tanh((1+j)u)) = u * (sinh(2u) + sin(2u)) / (cosh(2u) - cos(2u))
    u2 = 2.0 * u
    denom = math.cosh(u2) - math.cos(u2)
    if denom <= 1.0e-30:
        return 1.0
    return u * (math.sinh(u2) + math.sin(u2)) / denom


def path_resistances_ohm(
    paths,
    freq_hz: float = 0.0,
    *,
    cu_thickness_m: float = 35.0e-6,
    plating_m: float = 20.0e-6,
    temp_c: float = 25.0,
) -> np.ndarray:
    """Per-path fanout trace + cylindrical via barrel AC/DC resistance (Ohm)."""
    rho = CU_RHO_20C * (1.0 + CU_ALPHA_20C * (float(temp_c) - 20.0))
    t_cu = max(float(cu_thickness_m), 1.0e-6)
    t_pl = max(float(plating_m), 1.0e-6)
    mult_trace = _copper_skin_multiplier(t_cu, float(freq_hz), rho)
    mult_via = _copper_skin_multiplier(t_pl, float(freq_hz), rho)
    out = np.empty(len(paths), dtype=float)
    for idx, path in enumerate(paths):
        r_trace = 0.0
        for (a, b), w_mm in zip(
            zip(path.points, path.points[1:], strict=False), path.widths, strict=False
        ):
            seg_len_mm = math.dist(a, b)
            if seg_len_mm > 0.0:
                squares = seg_len_mm / max(float(w_mm), 0.02)
                r_trace += squares * (rho / t_cu) * mult_trace
        r_via = 0.0
        if path.depth > 0.0:
            d_m = max(float(path.drill) * 1.0e-3, 5.0e-5)
            r_outer = 0.5 * d_m
            r_inner = max(r_outer - t_pl, 0.0)
            area_m2 = max(math.pi * (r_outer * r_outer - r_inner * r_inner), 1.0e-12)
            r_via = (rho * float(path.depth) * 1.0e-3 / area_m2) * mult_via
        out[idx] = max(r_trace + r_via, 1.0e-7)
    return out


def split_currents_complex(
    inductance_nh,
    resistance_ohm,
    count: int,
    freq_hz: float,
) -> tuple[complex, np.ndarray, np.ndarray]:
    """Frequency-dependent complex RL+M multi-via current sharing with exact KCL.

    Solves the parallel branch KKT system with ``Z_loop(f) = diag(R(f)) + j*w*L_loop``
    subject to unit total supply current (``sum(i[:count]) == 1``) and unit total
    return current (``sum(i[count:]) == 1``).

    - At ``freq_hz == 0``: recovers exact resistive parallel-conductance sharing.
    - As ``freq_hz -> inf``: converges to ``split_currents`` mutual-inductive ``q^T L q``.
    Returns ``(z_mount_ohm, complex_branch_currents, magnitude_normalized_shares)``.
    """
    l_mat = np.asarray(inductance_nh, dtype=float)
    r_vec = np.asarray(resistance_ohm, dtype=float)
    n = len(l_mat)
    if r_vec.shape != (n,) or not (0 < count < n) or freq_hz < 0.0:
        raise ValueError("Invalid RL+M multi-via branch dimensions or frequency")
    port = np.arange(n) < count
    constraints = np.stack([port, ~port]).astype(float)
    signed = np.where(port, 1.0, -1.0)
    l_loop_h = (l_mat * 1.0e-9) * np.outer(signed, signed)
    w = 2.0 * math.pi * float(freq_hz)
    z_loop = np.diag(np.maximum(r_vec, 1.0e-9)).astype(np.complex128) + 1j * w * l_loop_h

    if freq_hz == 0.0:
        gp = 1.0 / np.maximum(r_vec[:count], 1.0e-9)
        gg = 1.0 / np.maximum(r_vec[count:], 1.0e-9)
        ip = gp / gp.sum()
        ig = gg / gg.sum()
        ic = np.r_[ip, ig].astype(np.complex128)
        z_eq = complex(float(1.0 / gp.sum() + 1.0 / gg.sum()), 0.0)
        return z_eq, ic, np.r_[ip, ig]

    # Solve full complex KKT; prune reverse-real-current branches only if extreme HF
    # proximity effect drives Re(i_k) < 0 so HF limit matches active-set split_currents.
    active_mask = np.ones(n, dtype=bool)
    ic = np.zeros(n, dtype=np.complex128)
    for _ in range(n):
        idx = np.flatnonzero(active_mask)
        c = constraints[:, idx]
        kkt = np.block(
            [
                [z_loop[np.ix_(idx, idx)], c.T.astype(np.complex128)],
                [c.astype(np.complex128), np.zeros((2, 2), dtype=np.complex128)],
            ]
        )
        rhs = np.r_[np.zeros(len(idx), dtype=np.complex128), 1.0 + 0.0j, 1.0 + 0.0j]
        sol = np.linalg.lstsq(kkt, rhs, rcond=1.0e-13)[0]
        cur = sol[: len(idx)]
        ic = np.zeros(n, dtype=np.complex128)
        ic[idx] = cur
        # Check if any side with >1 active path has genuine real backflow
        bad_idx = -1
        bad_val = -1.0e-9
        for side_mask in (port & active_mask, (~port) & active_mask):
            if int(np.count_nonzero(side_mask)) <= 1:
                continue
            for k in np.flatnonzero(side_mask):
                if ic[k].real < bad_val:
                    bad_val = float(ic[k].real)
                    bad_idx = int(k)
        if bad_idx < 0:
            break
        active_mask[bad_idx] = False

    # Enforce exact KCL normalization on complex currents
    ic[:count] /= ic[:count].sum()
    ic[count:] /= ic[count:].sum()
    z_eq = complex(np.vdot(ic, z_loop @ ic))
    mag = np.abs(ic)
    shares = np.empty(n, dtype=float)
    shares[:count] = mag[:count] / max(float(mag[:count].sum()), 1.0e-18)
    shares[count:] = mag[count:] / max(float(mag[count:].sum()), 1.0e-18)
    return z_eq, ic, shares


def _area(p, g):
    """Diagnostic area, not used to infer L. Include the actual fanout bends."""
    xy = np.asarray([*p.points, *reversed(g.points), p.points[0]])
    cross = np.dot(xy[:-1, 0], xy[1:, 1]) - np.dot(xy[1:, 0], xy[:-1, 1])
    return (abs(cross) + math.dist(p.points[-1], g.points[-1]) * (p.depth + g.depth)) / 2


def _fixture_lead(index, pad, path, depth):
    """Start at the ideal pin boundary and include the finite width of the via land."""
    via = index._contacts(pad.net, pad.layer)[path.contact[1:]][2]
    pin = _land(pad)
    land = Point(path.contact[1:]).buffer(via.pad_mm / 2)
    points = []
    widths = []
    for a, b, width in zip(path.points[:-1], path.points[1:], path.widths, strict=True):
        line = LineString([a, b])
        if line.length < 1e-12:
            continue
        cuts = {0.0, line.length}
        for shape in (pin, land):
            for xy in shapely.get_coordinates(line.intersection(shape.boundary)):
                cuts.add(line.project(Point(xy)))
        cuts = sorted(cuts)
        for start, end in zip(cuts, cuts[1:], strict=False):
            if end - start < 1e-10:
                continue
            mid = line.interpolate((start + end) / 2)
            if pin.covers(mid):
                # The current can leave anywhere on the equipotential pin.
                points.clear()
                widths.clear()
                continue
            points.append(line.interpolate(start).coords[0])
            widths.append(max(width, via.pad_mm) if land.covers(mid) else width)
    points.append(path.contact[1:])
    return replace(path, points=tuple(points), widths=tuple(widths), depth=depth)


def _shorted_pair(index, power, ground, p, g, ref, short):
    """Magnetic energy above the reference plus a two-plane radial current sheet.

    Between PEC sheets the repeated normal images give the 1/r field of a
    long wire. Integrating between disjoint circular contacts i and the common
    short s gives Lii = mu0*h/(2*pi) * log(d_is²/(r_i*r_s)). Polarization
    gives Lij with d_is*d_js in the numerator and d_ij*r_s below. Use the
    plane land radius as the sheet injection radius. The lower barrel is
    replaced by this term, so adding plane spreading again would double count.
    """
    target = p[0].contact[0]
    z0, zp = index.z[power.layer], index.z[target]
    if (
        ref is None
        or not min(z0, zp) < index.z[ref] < max(z0, zp)
        or any(path.landing != "pour" or path.contact[0] != target for path in p)
        or any(min(index.z[ref], zp) < z < max(index.z[ref], zp) for z in index.z.values())
    ):
        raise ValueError("Plane short needs a continuous reference next to the power plane")
    center = (short.x_mm, short.y_mm)
    port = Point(center).buffer(short.radius_mm)
    xy = [path.contact[1:] for path in p]
    ground_xy = {path.contact[1:] for path in g}
    vias = [index._contacts(power.net, power.layer)[pt][2] for pt in xy]
    radii = np.asarray([via.pad_mm / 2 for via in vias])
    gap = abs(zp - index.z[ref])
    footprint = MultiPoint([*xy, center]).convex_hull.buffer(max(gap, short.radius_mm, *radii))
    for pad, layer in ((power, target), (ground, ref)):
        plane = index._plane(pad.net, layer)
        region = footprint
        for via in index.vias[layer]:
            pt = (via.x_mm, via.y_mm)
            if via.net == power.net and pt in xy:
                r = via.drill_mm / 2 if pad is power else via.pad_mm / 2 + index.clearance
            elif via.net == ground.net and pt in ground_xy:
                r = via.drill_mm / 2 if pad is ground else via.pad_mm / 2 + index.clearance
            else:
                continue
            region = region.difference(Point(pt).buffer(r + 1e-7, quad_segs=8))
        if region.is_empty or not plane.covers(port) or not plane.covers(region):
            raise ValueError("Plane short requires intact copper around the return path")
    distances = np.asarray([math.dist(pt, center) for pt in xy])
    separation = cdist(xy, xy)
    np.fill_diagonal(separation, np.inf)
    if np.any(distances <= radii + short.radius_mm) or np.any(
        separation <= radii[:, None] + radii[None, :]
    ):
        raise ValueError("Overlapping plane contacts are outside the radial sheet model")
    np.fill_diagonal(separation, radii)
    spreading = 0.2 * gap * np.log(np.outer(distances, distances) / (separation * short.radius_mm))
    depth = abs(index.z[ref] - z0)
    leads = [_fixture_lead(index, power, path, depth) for path in p]
    leads.extend(_fixture_lead(index, ground, path, depth) for path in g)
    matrix = partial_matrix_nh(leads, index.z, power.layer, plane_z_mm=index.z[ref])
    matrix[: len(p), : len(p)] += spreading
    return matrix, spreading


def extract_mounting(index, power, ground, *, plane_short: PlaneShort | None = None):
    """Return loop H, area, primary power/ground contacts and audit diagnostics.

    Supply a plane short only for a short-circuit fixture with equipotential
    component pins. Board PDN assembly resolves its own plane return separately.
    """
    p, ps = index.fanouts(power)
    g, gs = index.fanouts(ground)
    details = dict(
        power_status=ps,
        ground_status=gs,
        method="package_only",
        search_mm=_SEARCH_MM,
        max_vias_per_side=_MAX_PER_SIDE,
    )
    if not p or not g or power.layer != ground.layer:
        if plane_short is not None:
            raise ValueError("Plane short requires both routed fanouts on one mounting layer")
        if power.layer == ground.layer:
            details["power_contact"] = p[0].contact if p else index.coplanar_contact(power)
            details["ground_contact"] = index.coplanar_contact(ground, allow_traces=True) or (
                g[0].contact if g else None
            )
        return 0.0, 0.0, None, None, details
    ref = index.reference_plane(power, ground, p, g)
    if plane_short is None:
        matrix = partial_matrix_nh(
            p + g, index.z, power.layer, plane_z_mm=index.z[ref] if ref is not None else None
        )
    else:
        matrix, spreading = _shorted_pair(index, power, ground, p, g, ref, plane_short)
    value, weights = split_currents(matrix, len(p))
    wp, wg = weights[: len(p)], weights[len(p) :]
    if plane_short is not None:
        details.update(
            plane_short_mm=(plane_short.x_mm, plane_short.y_mm, plane_short.radius_mm),
            plane_spreading_nh=float(wp @ spreading @ wp),
            plane_matrix_nh=spreading.tolist(),
        )
    area = sum(wp[i] * wg[j] * _area(a, b) for i, a in enumerate(p) for j, b in enumerate(g))
    estimated = any(x.method == "missing_routing_estimate" for x in p + g)
    details.update(
        method="estimated_fanout" if estimated else "coupled_copper",
        magnetic_model="pec_images" if ref is not None else "free_space",
        reference_layer=ref,
        partial_inductance_nh=matrix.tolist(),
        power=[path.summary(w) for path, w in zip(p, wp, strict=True)],
        ground=[path.summary(w) for path, w in zip(g, wg, strict=True)],
        uncoupled_nh=float((weights**2) @ matrix.diagonal()),
        mutual_nh=float(value - (weights**2) @ matrix.diagonal()),
    )
    if plane_short is not None:
        details["magnetic_model"] = "pec_images_shorted_plane_pair"
    return (
        max(0.0, value) * 1e-9,
        float(area),
        p[np.argmax(wp)].contact,
        g[np.argmax(wg)].contact,
        details,
    )


_active_mountings = ContextVar("active_mountings", default=None)


class MountingCache:
    """Share physical paths for one immutable board, never electrical bias or DNP values."""

    def __init__(self):
        self._lock = threading.Lock()
        self._board = self._layers = self._index = None
        self._paths = {}
        self.inputs = CopperInputs()

    @contextmanager
    def scope(self, board):
        token = _active_mountings.set((board, self))
        try:
            with self.inputs.scope(board):
                yield
        finally:
            _active_mountings.reset(token)

    def resolve(self, board, z, pairs, progress):
        # A target-impedance sweep and a full return scan often overlap
        # without selecting the same set of capacitors. Reuse only paths
        # on the same immutable board and physical layer stack.
        layers = tuple(z.items())
        keys = [(id(p), id(g)) for p, g in pairs]
        while not self._lock.acquire(timeout=0.05):
            check_solver_cancelled()
        try:
            check_solver_cancelled()
            if board is not self._board or layers != self._layers:
                self._index = None
                self._board, self._layers = board, layers
                self._paths.clear()
            missing = {
                key: pair for key, pair in zip(keys, pairs, strict=True) if key not in self._paths
            }
            if missing:

                def report(done, total):
                    progress(len(keys) - total + done, len(keys))

                index = self._index or MountingIndex(board, z)
                # Only the owner under the cancellable lock may extend the index.
                # Failed or cancelled preparations never leave pending windows.
                self._index = None
                results = _extract_mountings(
                    board, z, list(missing.values()), report if progress else None, index=index
                )
                check_solver_cancelled()
                index._pending.clear()
                self._index = index
                self._paths.update(zip(missing, results, strict=True))
            elif progress and pairs:
                progress(len(pairs), len(pairs))
            return [self._paths[key] for key in keys]
        finally:
            self._lock.release()


def extract_mountings(board, z, pairs, *, progress=None):
    active = _active_mountings.get()
    if active and active[0] is board:
        return active[1].resolve(board, z, pairs, progress)
    return _extract_mountings(board, z, pairs, progress)


def _extract_mountings(board, z, pairs, progress, *, index=None):
    with frequency_stage("decap_mounting", len(pairs)):
        index = index or MountingIndex(board, z)
        result = []

        def solve(pair):
            check_solver_cancelled()
            result.append(extract_mounting(index, *pair))
            if progress:
                progress(len(result), len(pairs))

        budget = current_performance_budget()
        if (
            not budget
            or budget.cpu_threads < 2
            or len(pairs) < 24
            or min(budget.memory_limit_mb, budget.available_ram_mb) < 1800
        ):
            for pair in pairs:
                solve(pair)
            return result

        workers = min(4, budget.cpu_threads)
        groups = defaultdict(dict)
        for pair in pairs:
            for pad in pair:
                if pad.layer in z:
                    groups[pad.net][pad.layer] = None

        def prepare(net, layers):
            # Each net owns its prepared copper for the entire setup pass.
            for layer in layers:
                check_solver_cancelled()
                index._contacts(net, layer)
                index._layer(net, layer)

        def build_layer(key):
            check_solver_cancelled()
            if key[1] in groups[key[0]]:
                index._layer(*key)
            else:
                index._plane(*key)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            for layer in z:
                if layer not in index._via_points:
                    index._via_points[layer] = ViaClearances(index.vias[layer], index.clearance)
            # Large reference nets dominate preparation. Build their distinct
            # layers concurrently before any thread queries prepared copper.
            heavy = {}
            for net, layers in groups.items():
                if len(index._net_vias[net, next(iter(layers))]) >= 128:
                    keys = [
                        (net, layer)
                        for layer in z
                        if (net, layer) not in index._copper
                        and (index.pours[net, layer] or index.traces[net, layer])
                    ]
                    if keys:
                        heavy[net] = keys
            # Start the most expensive layer unions first. Unrelated networks
            # may prepare contacts while the final layer finishes.
            layer_jobs = []
            for keys in heavy.values():
                keys.sort(
                    key=lambda key: sum(
                        len(p.exterior_mm) + sum(map(len, p.holes_mm)) for p in index.pours[key]
                    ),
                    reverse=True,
                )
                layer_jobs.extend(pool.submit(copy_context().run, build_layer, key) for key in keys)
            builds = [
                pool.submit(copy_context().run, prepare, n, layers)
                for n, layers in groups.items()
                if n not in heavy
            ]
            for future in layer_jobs:
                future.result()
            builds.extend(pool.submit(copy_context().run, prepare, n, groups[n]) for n in heavy)
            for future in builds:
                future.result()

            # Bound speculative work and memory, then solve and publish in
            # board order. The next windows overlap the current path search.
            ahead = 0
            for i, pair in enumerate(pairs):
                while ahead < min(len(pairs), i + workers * 2):
                    check_solver_cancelled()
                    for pad in pairs[ahead]:
                        if pad.layer in z and id(pad) not in index._pending:
                            index._pending[id(pad)] = index._window(pad, pool)
                    ahead += 1
                solve(pair)
        return result
