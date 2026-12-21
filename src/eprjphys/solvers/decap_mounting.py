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
from dataclasses import dataclass
from itertools import combinations

import numpy as np
import shapely
from scipy.spatial import cKDTree
from scipy.spatial.distance import cdist
from shapely.geometry import LineString, MultiPoint, Point, box
from shapely.ops import nearest_points, unary_union

from eprjphys.core.performance_mode import current_performance_budget

from .copper_inputs import CopperInputs
from .frequency_stage import frequency_stage
from .mesh_25d import ViaClearances, _to_polygon_geom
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
        nodes = [start, *sorted(set(vertices).union(pending) - {start})]
        xy = np.asarray(nodes)
        # Lower bound from each vertex to any outstanding terminal. Keep
        # dense searches unmodified because their ordered edge cap matters.
        remaining = None
        if 12 <= len(nodes) <= 512:
            remaining = cdist(xy, np.asarray(list(pending))).min(axis=1)
        dist = np.full(len(nodes), np.inf)
        dist[0] = 0
        prev = np.zeros(len(nodes), int)
        queue = [(0.0, 0)]
        while queue and pending:
            check_solver_cancelled()
            d, i = heapq.heappop(queue)
            if d > limit:
                break
            if d > dist[i]:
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
            trial = d + np.linalg.norm(xy - xy[i], axis=1)
            idx = np.flatnonzero((trial < dist - 1e-10) & (trial <= min(limit, _SEARCH_MM)))
            if remaining is not None:
                idx = idx[trial[idx] + remaining[idx] <= limit + 1e-9]
            if len(idx) > 128 and len(nodes) > 512:
                # Bound work on dense exports without relaxing copper containment.
                idx = np.union1d(
                    idx[np.argsort(trial[idx])[:128]], [k for k in idx if nodes[k] in pending]
                ).astype(int)
            if len(idx):
                edges = shapely.linestrings(
                    np.stack([np.broadcast_to(xy[i], (len(idx), 2)), xy[idx]], axis=1)
                )
                for j in idx[shapely.covers(poly, edges)]:
                    prev[j] = i
                    dist[j] = trial[j]
                    heapq.heappush(queue, (float(dist[j]), int(j)))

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
    shapes = [_to_polygon_geom(p) for p in pad.copper_polygons if p.layer == pad.layer]
    return (
        unary_union(shapes)
        if shapes
        else _to_polygon_geom((pad.x_mm, pad.y_mm, pad.width_mm, pad.height_mm))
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
        self._copper = {}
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
        for t in board.traces:
            if t.width_mm > 0 and t.start_mm != t.end_mm:
                self.traces[t.net, t.layer].append(t)
        for p in board.polygons:
            self.pours[p.net, p.layer].append(p)
        for p in board.pads:
            self.pads[p.net, p.layer].append(p)

    def _layer(self, net, layer):
        key = net, layer
        if key not in self._copper:
            pours = [
                self.inputs.polygon(p, _to_polygon_geom) if self.inputs else _to_polygon_geom(p)
                for p in self.pours[key]
            ]
            plane = unary_union(pours)
            if pours:
                if layer not in self._via_points:
                    self._via_points[layer] = ViaClearances(self.vias[layer], self.clearance)
                plane = self._via_points[layer].subtract(plane, net, quad_segs=8)
            traces = self.traces[key]
            lines = shapely.linestrings([(t.start_mm, t.end_mm) for t in traces]) if traces else []
            strips = (
                shapely.buffer(lines, [t.width_mm / 2 for t in traces], quad_segs=6)
                if traces
                else []
            )
            pads = [_land(p) for p in self.pads[key]]
            strips = unary_union(strips)
            shapely.prepare(plane)
            shapely.prepare(strips)
            self._copper[key] = (
                plane,
                strips,
                shapely.STRtree(lines),
                unary_union(pads),
            )
        return self._copper[key]

    def _contacts(self, net, layer):
        key = net, layer
        if key in self._landings:
            return self._landings[key]
        candidates = {}
        layers = sorted(self.z, key=lambda x: abs(self.z[x] - self.z[layer]))
        for via in self.vias[layer]:
            if via.net != net or via.drill_mm <= 0:
                continue
            check_solver_cancelled()
            lo, hi = sorted((self.z[via.start_layer], self.z[via.end_layer]))
            if via.pad_mm <= via.drill_mm:
                continue
            if id(via) not in self._rings:
                point = Point(via.x_mm, via.y_mm)
                self._rings[id(via)] = point.buffer(via.pad_mm / 2).difference(
                    point.buffer(via.drill_mm / 2)
                )
            annulus = self._rings[id(via)]
            for target in layers:
                if target == layer or not lo <= self.z[target] <= hi:
                    continue
                plane, traces, _, _ = self._layer(net, target)
                # Real exports often remove the drill disk from a copper fill.
                # An overlap with the annulus counts, a tangent does not.
                if (plane.covers(annulus) and annulus.area > 1e-10) or (
                    plane.intersects(annulus) and plane.intersection(annulus).area > 1e-10
                ):
                    kind = "pour"
                elif traces.intersects(annulus) and traces.intersection(annulus).area > 1e-10:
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
        args = (start, bounds, (plane, strips, pads), disks, tree, list(nearby))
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
        plane = self._layer(ground.net, layer)[0]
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
                if abs(self.z[layer] - self.z[pad.layer]) <= path.depth:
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


def _area(p, g):
    """Diagnostic area, not used to infer L. Include the actual fanout bends."""
    xy = np.asarray([*p.points, *reversed(g.points), p.points[0]])
    cross = np.dot(xy[:-1, 0], xy[1:, 1]) - np.dot(xy[1:, 0], xy[:-1, 1])
    return (abs(cross) + math.dist(p.points[-1], g.points[-1]) * (p.depth + g.depth)) / 2


def extract_mounting(index, power, ground):
    """Return loop H, area, primary power/ground contacts and audit diagnostics."""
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
        if power.layer == ground.layer:
            details["power_contact"] = p[0].contact if p else index.coplanar_contact(power)
            details["ground_contact"] = index.coplanar_contact(ground, allow_traces=True) or (
                g[0].contact if g else None
            )
        return 0.0, 0.0, None, None, details
    ref = index.reference_plane(power, ground, p, g)
    matrix = partial_matrix_nh(
        p + g, index.z, power.layer, plane_z_mm=index.z[ref] if ref is not None else None
    )
    value, weights = split_currents(matrix, len(p))
    wp, wg = weights[: len(p)], weights[len(p) :]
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
            index._layer(*key)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            for layer in z:
                if layer not in index._via_points:
                    index._via_points[layer] = ViaClearances(index.vias[layer], index.clearance)
            # Large reference nets dominate preparation. Build their distinct
            # layers concurrently before any thread queries prepared copper.
            heavy = {}
            for net, layers in groups.items():
                if sum(v.net == net for v in index.vias[next(iter(layers))]) >= 128:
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
