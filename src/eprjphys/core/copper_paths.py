"""Local 3-D copper centreline graph used by the deterministic intent draft.

Only drilled contacts can change layer. Fills contribute visibility edges inside
their *filled* rings, not the outline of a pour request. The graph is independent
of the coarser DC mesh, and a failure to find a path never implies a short.
"""

from __future__ import annotations

import math
from collections import defaultdict
from heapq import heappop, heappush
from itertools import combinations

from .ir import copper_layer_z_mm
from .power_components import supply_contacts


def _node(x, y, layer):
    return (round(x, 7), round(y, 7), layer)


def _crossing(p, q, a, b):
    """Parameter on p-q where two segments meet. Ignore collinear overlap."""
    x, y = q[0] - p[0], q[1] - p[1]
    u, v = b[0] - a[0], b[1] - a[1]
    det = x * v - y * u
    if abs(det) < 1e-12:
        return None
    dx, dy = a[0] - p[0], a[1] - p[1]
    t, s = (dx * v - dy * u) / det, (dx * y - dy * x) / det
    if -1e-8 <= t <= 1 + 1e-8 and -1e-8 <= s <= 1 + 1e-8:
        return max(0.0, min(1.0, t))
    return None


def _at(p, q, t):
    return _node(p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t, p[2])


class _Fill:
    """Even-odd scanline test including the boundary. Bins bound work on large planes."""

    def __init__(self, poly):
        self.rows = defaultdict(list)
        self.corners = set()
        self.layer = poly.layer
        ys = [p[1] for p in poly.exterior_mm] or [0]
        self.lo, self.hi = min(ys), max(ys)
        self.pitch = max(1.0, (self.hi - self.lo) / 256)
        for ring in (poly.exterior_mm, *poly.holes_mm):
            if len(ring) < 3:
                continue
            p = _node(*ring[-1], self.layer)
            for xy in ring:
                q = _node(*xy, self.layer)
                if p != q:
                    self.corners.add(p)
                    for row in self._rows(p, q):
                        self.rows[row].append((p, q))
                p = q

    def _rows(self, p, q):
        lo, hi = sorted((p[1], q[1]))
        return range(
            math.floor(max(self.lo, lo) / self.pitch), math.floor(min(self.hi, hi) / self.pitch) + 1
        )

    def contains(self, p):
        x, y, _ = p
        inside = False
        for (x1, y1, _), (x2, y2, _) in self.rows.get(math.floor(y / self.pitch), ()):
            if (
                min(y1, y2) - 1e-9 <= y <= max(y1, y2) + 1e-9
                and min(x1, x2) - 1e-9 <= x <= max(x1, x2) + 1e-9
                and abs((x - x1) * (y2 - y1) - (y - y1) * (x2 - x1)) < 1e-9
            ):
                return True
            if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
                inside = not inside
        return inside

    def cuts(self, p, q):
        left, right = sorted((p[0], q[0]))
        cuts = {0.0, 1.0}
        for row in self._rows(p, q):
            for a, b in self.rows.get(row, ()):
                if max(a[0], b[0]) < left or min(a[0], b[0]) > right:
                    continue
                t = _crossing(p, q, a, b)
                if t is not None:
                    cuts.add(t)
        return sorted(cuts)

    def visible(self, p, q):
        cuts = self.cuts(p, q)
        return all(
            self.contains(_at(p, q, (a + b) / 2))
            for a, b in zip(cuts, cuts[1:], strict=False)
            if b - a > 1e-8
        )


class CopperPaths:
    """Shortest paths between any contact of each requested reference on one net."""

    def __init__(self, board, net, refs):
        self.net = net
        self.z = copper_layer_z_mm(board)
        if not self.z:
            layers = {p.layer for p in board.pads if p.net == net}
            self.z = {s: 1.6 * i / max(1, len(layers) - 1) for i, s in enumerate(sorted(layers))}
        self.edges = defaultdict(dict)
        self.ports = defaultdict(dict)
        self.radius = defaultdict(float)
        contacts = supply_contacts(board)
        pads = [
            p
            for p in board.pads
            if p.net == net
            and p.refdes in refs
            and ((p.refdes, net) not in contacts or p.pin in contacts[p.refdes, net])
        ]
        if not pads:
            return
        levels = list(self.z)
        for p in pads:
            if p.drill_mm and not p.plated:
                continue
            layers = levels if p.drill_mm else [p.layer]
            for layer in layers:
                if layer in self.z:
                    key = _node(p.x_mm, p.y_mm, layer)
                    self.ports[p.refdes][key] = p.pin
                    self.radius[key] = min(p.width_mm, p.height_mm) / 2
        if not self.radius:
            return
        x, y, _ = zip(*self.radius, strict=True)
        box = (min(x) - 10, min(y) - 10, max(x) + 10, max(y) + 10)

        def local(p):
            return box[0] <= p[0] <= box[2] and box[1] <= p[1] <= box[3]

        for via in board.vias_on_net(net):
            if not local((via.x_mm, via.y_mm)):
                continue
            if via.start_layer not in self.z or via.end_layer not in self.z:
                continue
            i, j = sorted((levels.index(via.start_layer), levels.index(via.end_layer)))
            previous = None
            for layer in levels[i : j + 1]:
                p = _node(via.x_mm, via.y_mm, layer)
                self.radius[p] = max(self.radius[p], via.pad_mm / 2)
                if previous:
                    self._link(previous, p, math.pi * via.drill_mm * via.plating_m / 35e-6)
                previous = p

        for layer in levels:
            traces = [
                (_node(*t.start_mm, layer), _node(*t.end_mm, layer), t.width_mm)
                for t in board.traces_on_net(net)
                if t.layer == layer
                and t.width_mm > 0
                and (
                    max(t.start_mm[0], t.end_mm[0]) >= box[0]
                    and min(t.start_mm[0], t.end_mm[0]) <= box[2]
                    and max(t.start_mm[1], t.end_mm[1]) >= box[1]
                    and min(t.start_mm[1], t.end_mm[1]) <= box[3]
                )
            ]
            fills = [_Fill(p) for p in board.polygons_on_layer(layer, net)]
            self._layer(layer, traces, fills, local)

    def _link(self, p, q, width):
        if p == q or width <= 0:
            return
        length = math.hypot(p[0] - q[0], p[1] - q[1], self.z[p[2]] - self.z[q[2]])
        if length <= 0:
            return
        if q not in self.edges[p] or self.edges[p][q][1] < width:
            self.edges[p][q] = self.edges[q][p] = (length, width)

    def _layer(self, layer, traces, fills, local):
        nodes = {p for p in self.radius if p[2] == layer}
        # Via-in-pad/overlapping lands may not have a separate trace. Use only
        # inscribed circles here, never the diagonal of a rotated bounding box.
        for a, b in combinations(sorted(nodes), 2):
            if math.dist(a[:2], b[:2]) < self.radius[a] + self.radius[b]:
                self._link(a, b, 2 * min(self.radius[a], self.radius[b]))
        cuts = []
        for p, q, w in traces:
            nodes.update((p, q))
            self.radius[p] = max(self.radius[p], w / 2)
            self.radius[q] = max(self.radius[q], w / 2)
            cuts.append({p, q})
        # Trace centreline intersections, including mid-segment T-junctions.
        for i, j in combinations(range(len(traces)), 2):
            p, q, _ = traces[i]
            t = _crossing(p, q, *traces[j][:2])
            if t is not None:
                key = _at(p, q, t)
                cuts[i].add(key)
                cuts[j].add(key)
        for (p, q, w), points in zip(traces, cuts, strict=True):
            u, v = q[0] - p[0], q[1] - p[1]
            if not (u or v):
                continue
            for k in nodes:
                t = ((k[0] - p[0]) * u + (k[1] - p[1]) * v) / (u * u + v * v)
                foot = _at(p, q, max(0.0, min(1.0, t)))
                if math.dist(foot[:2], k[:2]) <= self.radius[k] + w / 2:
                    points.add(foot)
                    self._link(k, foot, w)
            for fill in fills:
                points.update(_at(p, q, t) for t in fill.cuts(p, q))
            ordered = sorted(points)
            for a, b in zip(ordered, ordered[1:], strict=False):
                self._link(a, b, w)
        for points in cuts:
            nodes.update(points)
        for fill in fills:
            inside = {p for p in nodes if local(p) and fill.contains(p)}
            if len(inside) < 2:
                continue
            # Bounded visibility graph: never take an unchecked straight-line shortcut
            # across a hole just because its corners were outside the local window.
            pins = {k for ports in self.ports.values() for k in ports}

            def rank(p, pins=pins):
                return (min(math.dist(p[:2], k[:2]) for k in pins), p)

            contact = sorted(inside, key=rank)[:160]
            corners = sorted((p for p in fill.corners if local(p)), key=rank)[:96]
            for a, b in combinations(sorted(set(contact + corners)), 2):
                if fill.visible(a, b):
                    # One 0.5 mm strip is the initial HF spreading-width estimate.
                    self._link(a, b, 0.5)

    def route(self, start, end):
        """Dijkstra from all start pads, with deterministic ties and explicit pin IDs."""
        queue = []
        prev = {}
        best = {}
        for p in self.ports[start]:
            heappush(queue, (0.0, p))
            best[p] = 0.0
        while queue:
            dist, p = heappop(queue)
            if dist > best[p]:
                continue
            if p in self.ports[end] and dist > 0:
                path = [p]
                while path[-1] in prev:
                    path.append(prev[path[-1]])
                path.reverse()
                widths = [self.edges[a][b][1] for a, b in zip(path, path[1:], strict=False)]
                return dict(
                    net=self.net,
                    start=start,
                    end=end,
                    start_pin=self.ports[start][path[0]],
                    end_pin=self.ports[end][p],
                    length_mm=round(dist, 7),
                    path_mm=[list(x) for x in path],
                    widths_mm=widths,
                    via_count=sum(a[2] != b[2] for a, b in zip(path, path[1:], strict=False)),
                )
            for q, (length, _) in self.edges[p].items():
                new = dist + length
                if new < best.get(q, math.inf):
                    prev[q] = p
                    best[q] = new
                    heappush(queue, (new, q))
        return None
