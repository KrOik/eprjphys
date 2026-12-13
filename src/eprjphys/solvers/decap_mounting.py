"""Local fanout extraction and coupled partial inductance for two-terminal decaps.

The extraction is deliberately local. A missing route is not replaced with a
Euclidean jumper through an observed split. No geometry leaves this solver.
"""

from __future__ import annotations

import heapq
import math
from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations

import numpy as np
import shapely
from scipy.spatial.distance import cdist
from shapely.geometry import LineString, Point, box
from shapely.ops import nearest_points, unary_union

from .frequency_stage import frequency_stage
from .mesh_25d import _to_polygon_geom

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
    for end in sorted(pending):
        if poly.covers(LineString([start, end])):
            paths[end] = (start, end)
            pending.remove(end)
    if not pending:
        return paths

    def search(vertices):
        nodes = [start, *sorted(set(vertices).union(pending) - {start})]
        xy = np.asarray(nodes)
        dist = np.full(len(nodes), np.inf)
        dist[0] = 0
        prev = np.zeros(len(nodes), int)
        queue = [(0.0, 0)]
        while queue and pending:
            d, i = heapq.heappop(queue)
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
                if not pending:
                    break
            trial = d + np.linalg.norm(xy - xy[i], axis=1)
            idx = np.flatnonzero((trial < dist - 1e-10) & (trial <= _SEARCH_MM))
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
    if pending:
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

    def __init__(self, board, z_mm):
        self.z = z_mm
        self.traces = defaultdict(list)
        self.pours = defaultdict(list)
        self.vias = defaultdict(list)
        self.pads = defaultdict(list)
        self._copper = {}
        self._landings = {}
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
            pours = [_to_polygon_geom(p) for p in self.pours[key]]
            foreign = (
                [
                    Point(v.x_mm, v.y_mm).buffer(max(v.drill_mm, v.pad_mm) / 2 + self.clearance, 8)
                    for v in self.vias[layer]
                    if v.net != net
                ]
                if pours
                else []
            )
            plane = unary_union(pours)
            if foreign:
                plane = plane.difference(unary_union(foreign))
            traces = self.traces[key]
            lines = [LineString([t.start_mm, t.end_mm]) for t in traces]
            strips = [line.buffer(t.width_mm / 2, 6) for line, t in zip(lines, traces, strict=True)]
            pads = [_land(p) for p in self.pads[key]]
            self._copper[key] = (
                plane,
                unary_union(strips),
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
            lo, hi = sorted((self.z[via.start_layer], self.z[via.end_layer]))
            point = Point(via.x_mm, via.y_mm)
            if via.pad_mm <= via.drill_mm:
                continue
            annulus = point.buffer(via.pad_mm / 2).difference(point.buffer(via.drill_mm / 2))
            for target in layers:
                if target == layer or not lo <= self.z[target] <= hi:
                    continue
                plane, traces, _, _ = self._layer(net, target)
                # Real exports often remove the drill disk from a copper fill.
                # An overlap with the annulus counts, a tangent does not.
                if plane.intersects(annulus) and plane.intersection(annulus).area > 1e-10:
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
        self._landings[key] = candidates
        return candidates

    def fanouts(self, pad):
        if pad.layer not in self.z:
            return [], "unsupported_pad_layer"
        start = pad.x_mm, pad.y_mm
        landings = self._contacts(pad.net, pad.layer)
        nearby = {
            xy: record for xy, record in landings.items() if math.dist(start, xy) <= _SEARCH_MM
        }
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
        plane, strips, tree, pads = self._layer(pad.net, pad.layer)
        x, y = start
        r = _SEARCH_MM + 0.01
        bounds = box(x - r, y - r, x + r, y + r)
        shapes = [g.intersection(bounds) for g in (plane, strips, pads) if not g.is_empty]
        shapes.extend(Point(xy).buffer(v.pad_mm / 2, 8) for xy, (_, _, v, _) in nearby.items())
        copper = unary_union(shapes)
        part = next(
            (
                p
                for p in shapely.get_parts(copper)
                if p.geom_type == "Polygon" and p.covers(Point(start))
            ),
            None,
        )
        paths = {}
        if part is not None:
            part = shapely.geometry.polygon.orient(part)
            ends = [xy for xy in nearby if part.covers(Point(xy))]
            guides = {
                pt
                for j in tree.query(bounds)
                for pt in tree.geometries[j].coords
                if math.dist(pt, start) < r and part.covers(Point(pt))
            }
            paths = _route(part, start, ends, guides)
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
                    width = max(0.1, min(1.5, 2 * plane.boundary.distance(mid)))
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

    def coplanar_contact(self, pad, *, allow_traces: bool = False):
        """Resolve a same-layer connected pour (or ground trace) contact without jumping gaps."""
        if pad.layer not in self.z:
            return None
        plane, strips, _, pads = self._layer(pad.net, pad.layer)
        targets = [plane] + ([strips] if allow_traces else [])
        target = unary_union([g for g in targets if not g.is_empty])
        if target.is_empty:
            if (
                allow_traces
                and not self.pours[pad.net, pad.layer]
                and not self.traces[pad.net, pad.layer]
            ):
                return (pad.layer, pad.x_mm, pad.y_mm)
            return None
        x, y = pad.x_mm, pad.y_mm
        r = _SEARCH_MM + 0.01
        bounds = box(x - r, y - r, x + r, y + r)
        copper = unary_union(
            [g.intersection(bounds) for g in (plane, strips, pads) if not g.is_empty]
        )
        pt = Point(x, y)
        part = next(
            (p for p in shapely.get_parts(copper) if p.geom_type == "Polygon" and p.covers(pt)),
            None,
        )
        if part is None:
            return None
        hit = target.intersection(part)
        if hit.is_empty:
            return None
        near = nearest_points(hit, pt)[0]
        return (pad.layer, float(near.x), float(near.y))


def _samples(path, sign, z):
    """Oriented filament quadrature. Shared trunk samples stay fully correlated."""
    pts = np.array([(*xy, z) for xy in path.points] + [(*path.contact[1:], z + sign * path.depth)])
    # Geometric mean distances for a strip and a thin cylindrical shell.
    radii = [max(0.01, 0.2235 * w) for w in path.widths] + [path.drill / 2]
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


def partial_matrix_nh(paths, z, layer):
    """Regularized Neumann integral, same orientation pad -> plane on both rails.

    The varying-radius kernel uses (a_i²+a_j²)/2. Its Gaussian mixture
    representation is positive semidefinite even for unequal widths; use
    identical tensor quadrature for self and mutual terms. mm -> nH gives 0.1.
    """
    samples = [
        _samples(path, math.copysign(1, z[path.contact[0]] - z[layer]), z[layer]) for path in paths
    ]
    matrix = np.empty((len(paths), len(paths)))
    for i, a in enumerate(samples):
        for j, b in enumerate(samples[: i + 1]):
            value = 0.0
            for start in range(0, len(a), 128):
                x = a[start : start + 128]
                dist2 = cdist(x[:, :3], b[:, :3], "sqeuclidean")
                dist2 += (x[:, 6, None] ** 2 + b[None, :, 6] ** 2) / 2
                dot = np.einsum("ij,kj->ik", x[:, 3:6], b[:, 3:6])
                value += (dot / np.sqrt(dist2)).sum()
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
    matrix = partial_matrix_nh(p + g, index.z, power.layer)
    value, weights = split_currents(matrix, len(p))
    wp, wg = weights[: len(p)], weights[len(p) :]
    area = sum(wp[i] * wg[j] * _area(a, b) for i, a in enumerate(p) for j, b in enumerate(g))
    estimated = any(x.method == "missing_routing_estimate" for x in p + g)
    details.update(
        method="estimated_fanout" if estimated else "coupled_copper",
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


def extract_mountings(board, z, pairs):
    with frequency_stage("decap_mounting", len(pairs)):
        index = MountingIndex(board, z)
        return [extract_mounting(index, p, g) for p, g in pairs]
