"""Pin-specific geodesics on the *fabricated* copper, not ratlines or requested zones.

A node belongs to one positive-area island on one layer. Only a plated barrel
introduces a vertical edge. On small islands the visibility graph includes all
reflex vertices; on large ones use a sparse triangulated visibility graph and
pull the recovered path taut. The latter is an upper bound, not a continuum
shortest-path certificate. All distances are in mm, with physical stackup Z.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from heapq import heappop, heappush
from itertools import combinations, pairwise

import numpy as np
import shapely as sh
from scipy.spatial import cKDTree
from shapely.geometry.polygon import orient

from eprjphys.core.ir import BoardGeometry, Pad, copper_layer_z_mm
from eprjphys.core.net_classification import is_unassigned_net_name

from .stitch_coverage import pad_shape, through_holes


def xy(p):
    return p.x_mm, p.y_mm


class InvalidCopperError(ValueError):
    """A malformed void cannot be ignored without inventing connectivity."""


def _polygon(ring, holes=()):
    if len(ring) < 3 or any(len(h) < 3 for h in holes):
        raise InvalidCopperError("Incomplete copper contour")
    raw = sh.Polygon(ring, holes)
    return raw if raw.is_valid else raw.buffer(0)


def _levels(board):
    heights = copper_layer_z_mm(board)
    if heights:
        return heights
    # Never invent intermediate layers or a blind span when a stack is absent.
    names = {t.layer for t in (*board.traces, *board.polygons)}
    names.update(p.layer for p in board.pads if not p.drill_mm)
    names.update(k for v in board.vias for k in (v.start_layer, v.end_layer))

    def rank(layer):
        s = layer.lower().replace(" ", "")
        return (
            -1
            if s in {"top", "f.cu", "toplayer"}
            else 1
            if s in {"bottom", "b.cu", "bottomlayer"}
            else 0,
            layer,
        )

    return {n: i * 1.6 / max(1, len(names) - 1) for i, n in enumerate(sorted(names, key=rank))}


def layout_pads(board):
    # Archive adapters may mark multiple unresolved pins at a single component
    # centre. Such synthetic lands must never create a shortcut in a plane.
    nets = defaultdict(set)
    for p in board.pads:
        if not p.copper_polygons:
            nets[p.refdes, p.layer, xy(p)].add(p.net)
    return [
        p
        for p in board.pads
        if p.width_mm > 0
        and p.height_mm > 0
        and (not p.drill_mm or p.plated)
        and not is_unassigned_net_name(p.net)
        and (p.copper_polygons or len(nets[p.refdes, p.layer, xy(p)]) == 1)
    ]


@dataclass(frozen=True)
class Route:
    length: float
    points: tuple[tuple[float, float, float], ...]
    layers: tuple[str, ...]
    sparse: bool

    @property
    def hops(self):
        return sum(a != b for a, b in pairwise(self.layers))

    def reversed(self):
        return Route(self.length, self.points[::-1], self.layers[::-1], self.sparse)


class CopperAtlas:
    """Shared, lazy physical layer masks for the audit; no global state or file IO."""

    def __init__(self, board: BoardGeometry, pads: list[Pad]):
        self.z = _levels(board)
        self.layers = list(self.z)
        self.pads = defaultdict(list)
        self.contacts = defaultdict(list)
        self.fills = defaultdict(list)
        self.lines = defaultdict(list)
        self.spans = defaultdict(list)
        self.nets = set()
        self._solids = {}
        self._planes = {}
        self._routes = {}
        self.holes = through_holes(board, self.layers)
        self.outline = None
        if board.outline and len(board.outline.exterior_mm) >= 3:
            self.outline = _polygon(board.outline.exterior_mm, board.outline.cutouts_mm)
        drills = [
            _polygon(p.drill_outline_mm)
            if p.drill_outline_mm
            else sh.Point(xy(p)).buffer(p.drill_mm / 2)
            for p in board.pads
            if p.drill_mm > 0 and not p.plated
        ]
        self.void = sh.union_all(drills) if drills else None
        for poly in board.polygons:
            if not is_unassigned_net_name(poly.net) and poly.layer in self.z:
                self.fills[poly.net, poly.layer].append(_polygon(poly.exterior_mm, poly.holes_mm))
        for t in board.traces:
            if t.width_mm > 0 and t.layer in self.z and not is_unassigned_net_name(t.net):
                self.lines[t.net, t.layer].append(
                    sh.LineString([t.start_mm, t.end_mm]).buffer(t.width_mm / 2, quad_segs=6)
                )
        for p in pads:
            try:
                g = pad_shape(p)
            except ValueError as exc:
                raise InvalidCopperError("Incomplete pad contour") from exc
            if not g.is_valid:
                g = g.buffer(0)
            for layer in self.layers if p.drill_mm else [p.layer]:
                if layer not in self.z:
                    continue
                self.contacts[p.net, layer].append(g)
                self.pads[p.net, layer].append(p)
        for v in self.holes:
            if (
                v.start_layer not in self.z
                or v.end_layer not in self.z
                or v.drill_mm <= 0
                or v.pad_mm < v.drill_mm
                or v.plating_m <= 0
            ):
                continue
            a, b = sorted((self.layers.index(v.start_layer), self.layers.index(v.end_layer)))
            if a == b:
                continue
            levels = self.layers[a : b + 1]
            self.spans[v.net].append((v, levels))
            for layer in levels:
                self.contacts[v.net, layer].append(sh.Point(xy(v)).buffer(v.pad_mm / 2))
        self.nets = {n for n, _ in self.fills.keys() | self.lines.keys() | self.contacts.keys()}

    def clip(self, geometry):
        if self.outline is not None:
            geometry = geometry.intersection(self.outline)
        if self.void is not None:
            geometry = geometry.difference(self.void)
        return geometry

    def solid(self, net, layer):
        key = net, layer
        if key not in self._solids:
            self._solids[key] = self.clip(
                sh.union_all(
                    [
                        *self.lines.get(key, ()),
                        *self.fills.get(key, ()),
                        *self.contacts.get(key, ()),
                    ]
                )
            )
        return self._solids[key]

    def plane(self, net, layer):
        key = net, layer
        if key not in self._planes:
            self._planes[key] = self.clip(sh.union_all(self.fills.get(key, ())))
        return self._planes[key]

    def route(self, start, end):
        if start.net != end.net or start.net not in self.nets:
            return None
        net = start.net
        if net not in self._routes:
            self._routes[net] = _Network(self, net)
        return self._routes[net].route(start, end)


def _visibility(poly, points, pairs):
    """Test full segments, not a few sample points which could skip a slot."""
    for first in range(0, len(pairs), 1024):
        batch = np.asarray(pairs[first : first + 1024], dtype=int)
        lines = sh.linestrings(points[batch])
        yield from batch[sh.covers(poly, lines)]


def _vertices(poly, reflex_only):
    for ring in (poly.exterior, *poly.interiors):
        points = list(ring.coords)[:-1]
        for a, b, c in zip(points[-1:] + points[:-1], points, points[1:] + points[:1], strict=True):
            if not reflex_only or (
                (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]) < -1e-14
            ):
                yield b


def _mesh_edges(poly, coords, anchors):
    """Inside diagonals give connectivity even in a long meander with many holes."""
    where = {p: i for i, p in enumerate(coords)}
    for ring in (poly.exterior, *poly.interiors):
        for p, q in pairwise(ring.coords):
            yield where[p], where[q]
    if hasattr(sh, "constrained_delaunay_triangles"):
        triangles = sh.get_parts(sh.constrained_delaunay_triangles(poly))
        for tri in sh.get_coordinates(triangles).reshape(-1, 4, 2):
            for a, b in pairwise(tri):
                yield where[tuple(a)], where[tuple(b)]
        tree = sh.STRtree(triangles)
        for p in anchors:
            hits = tree.query(sh.Point(p), predicate="intersects")
            if len(hits):
                for q in list(triangles[hits.min()].exterior.coords)[:3]:
                    yield where[p], where[q]
    else:
        # Shapely 2.0: unconstrained chords must still be checked against the fill.
        edges = sh.delaunay_triangles(sh.MultiPoint(coords), only_edges=True)
        for a, b in sh.get_coordinates(
            sh.get_parts(edges)[sh.covers(poly, sh.get_parts(edges))]
        ).reshape(-1, 2, 2):
            yield where[tuple(a)], where[tuple(b)]


class _Network:
    def __init__(self, atlas, net):
        self.edges = defaultdict(dict)
        self.ports = defaultdict(list)
        self.xyz = []
        self.level = []
        self.island = []
        self.sparse = set()
        self.cache = {}
        self.roots = {}
        barrels = defaultdict(list)
        for v, span in atlas.spans[net]:
            for layer in span:
                barrels[layer].append(v)
        drilled = {}
        for layer in atlas.layers:
            pads = atlas.pads[net, layer]
            if not pads and not barrels[layer]:
                continue
            anchors = sorted({xy(p) for p in (*pads, *barrels[layer])})
            pts = sh.points(anchors)
            pieces = [g for g in sh.get_parts(atlas.solid(net, layer)) if g.geom_type == "Polygon"]
            nodes = {}
            for piece in pieces:
                if piece.area < 1e-12:
                    continue
                sh.prepare(piece)
                ids = np.flatnonzero(sh.covers(piece, pts))
                if len(ids) < 1:
                    continue
                attach = [anchors[i] for i in ids]
                poly = orient(piece, sign=1)
                sh.prepare(poly)
                idx = self._island(poly, layer, atlas.z[layer], attach)
                nodes.update(idx)
            for pad in pads:
                if xy(pad) in nodes:
                    self.ports[pad].append(nodes[xy(pad)])
            for v in barrels[layer]:
                if xy(v) in nodes:
                    drilled[v, layer] = nodes[xy(v)]
        for v, levels in atlas.spans[net]:
            for a, b in pairwise(levels):
                if (v, a) in drilled and (v, b) in drilled:
                    self._link(drilled[v, a], drilled[v, b])

    def _link(self, a, b):
        if a != b:
            self.edges[a][b] = self.edges[b][a] = math.dist(self.xyz[a], self.xyz[b])

    def _island(self, poly, layer, z, anchors):
        # Individual islands avoid a graph edge across coincident corners.
        start = len(self.xyz)
        exact = len(anchors) <= 100
        coords = list(dict.fromkeys([*anchors, *_vertices(poly, True)]))
        exact = exact and len(coords) <= 128
        if not exact:
            coords = list(dict.fromkeys([*anchors, *_vertices(poly, False)]))
        if len(anchors) == 1:
            coords, exact = anchors, True
        for x, y in coords:
            self.xyz.append((x, y, z))
            self.level.append(layer)
            self.island.append(poly)
        points = np.asarray(coords)
        if exact:
            pairs = list(combinations(range(len(coords)), 2))
        else:
            self.sparse.update(range(start, start + len(coords)))
            for i, j in _mesh_edges(poly, coords, anchors):
                self._link(start + i, start + j)
            # Add visible local chords; include direct port pairs even when the
            # many sampled points on a circular clearance crowd out neighbours.
            nearby = cKDTree(points).query(points, k=min(12, len(coords)))[1]
            pairs = {
                (min(i, j), max(i, j))
                for i, row in enumerate(nearby)
                for j in row
                if i != j and start + j not in self.edges[start + i]
            }
            if len(anchors) <= 96:
                pairs.update(combinations(range(len(anchors)), 2))
            pairs = sorted(pairs)
        for a, b in _visibility(poly, points, pairs):
            self._link(start + int(a), start + int(b))
        return {point: start + i for i, point in enumerate(anchors)}

    def _search(self, start):
        if start in self.roots:
            return self.roots[start]
        dist = {node: 0.0 for node in self.ports[start]}
        prev = {}
        queue = [(0.0, k) for k in sorted(dist)]
        while queue:
            length, a = heappop(queue)
            if length > dist[a]:
                continue
            for b, weight in self.edges[a].items():
                value = length + weight
                if value < dist.get(b, math.inf) - 1e-12:
                    dist[b], prev[b] = value, a
                    heappush(queue, (value, b))
        if len(self.roots) >= 12:
            self.roots.pop(next(iter(self.roots)))
        self.roots[start] = dist, prev
        return dist, prev

    def _pull(self, path):
        i = 0
        yield path[0]
        while i < len(path) - 1:
            j = i + 1
            poly = self.island[path[i]]
            while j + 1 < len(path) and self.island[path[j + 1]] is poly:
                j += 1
            while j > i + 1:
                line = sh.LineString([self.xyz[path[i]][:2], self.xyz[path[j]][:2]])
                if poly.covers(line):
                    break
                j -= 1
            yield path[j]
            i = j

    def route(self, start, end):
        if (start, end) in self.cache:
            return self.cache[start, end]
        dist, prev = self._search(start)
        candidates = [(dist[k], k) for k in self.ports[end] if k in dist]
        if not candidates:
            return None
        _, node = min(candidates)
        path = [node]
        while node in prev:
            node = prev[node]
            path.append(node)
        path.reverse()
        sparse = not self.sparse.isdisjoint(path)
        if sparse:
            path = list(self._pull(path))
        points = tuple(self.xyz[k] for k in path)
        length = sum(math.dist(a, b) for a, b in pairwise(points))
        route = Route(length, points, tuple(self.level[k] for k in path), sparse)
        self.cache[start, end] = route
        self.cache[end, start] = route.reversed()
        return route
