"""Local eight-way path search. All returned paths require exact geometry checks."""

from __future__ import annotations

import heapq
import math

import numpy as np
import shapely as sh


def _walk(start, end, valid, cost):
    h, w = valid.shape
    if not valid[start] or not valid[end]:
        return []
    queue = [(0.0, 0.0, start)]
    best = {start: 0.0}
    prev = {}
    while queue:
        _, d, q = heapq.heappop(queue)
        if q == end:
            points = [q]
            while q != start:
                q = prev[q]
                points.append(q)
            return points[::-1]
        if best[q] < d:
            continue
        i, j = q
        for di, dj in ((1, 0), (0, 1), (-1, 0), (0, -1), (1, 1), (-1, 1), (1, -1), (-1, -1)):
            r, s = i + di, j + dj
            if not (0 <= r < h and 0 <= s < w and valid[r, s] and valid[i, s] and valid[r, j]):
                continue
            new = d + math.hypot(di, dj) * cost[r, s]
            if q in prev and prev[q] != (i - di, j - dj):
                new += 0.65
            if new < best.get((r, s), math.inf):
                best[r, s] = new
                prev[r, s] = q
                heapq.heappush(queue, (new + math.hypot(r - end[0], s - end[1]), new, (r, s)))
    return []


class LocalGrid:
    """Rasterized guide with bounded memory. Refine terminals to exact coordinates."""

    def __init__(self, ends, width, clearance):
        x, y = zip(*ends, strict=True)
        margin = max(6 * (width + clearance), math.dist(*ends) * 0.35)
        self.x0 = min(x) - margin
        self.y0 = min(y) - margin
        self.step = max(width * 0.5, (max(max(x) - min(x), max(y) - min(y)) + 2 * margin) / 180)
        self.x, self.y = np.meshgrid(
            np.arange(self.x0, max(x) + margin, self.step),
            np.arange(self.y0, max(y) + margin, self.step),
        )
        self.ends = ends
        self.points = sh.points(self.x, self.y)
        self.window = sh.box(self.x0, self.y0, max(x) + margin, max(y) + margin)

    def cell(self, p):
        return round((p[1] - self.y0) / self.step), round((p[0] - self.x0) / self.step)

    def free(self, obs, net, radius, boundary):
        tree, names = obs
        valid = np.ones(self.x.shape, dtype=bool)
        if boundary is not None:
            valid &= sh.contains_xy(boundary.buffer(-radius), self.x, self.y)
        ids = tree.query(self.window.buffer(radius))
        obstacles = [tree.geometries[i].buffer(radius) for i in ids if names[i] != net]
        if obstacles:
            block = sh.union_all(obstacles)
            sh.prepare(block)
            valid &= ~sh.intersects_xy(block, self.x, self.y)
        return valid

    def solve(self, mask, *, through=None, follow=None, pitch=None):
        valid = mask.copy()
        cost = np.ones(self.x.shape)
        if follow is not None:
            dist = sh.distance(self.points, follow)
            valid &= dist >= pitch - 1e-7
            cost += np.minimum(3.0, np.abs(dist - pitch) / pitch)
        a, b = map(self.cell, self.ends)
        if through is None:
            cells = _walk(a, b, valid, cost)
        else:
            if not valid.any():
                return []
            nearest = np.where(
                valid, (self.x - through[0]) ** 2 + (self.y - through[1]) ** 2, np.inf
            )
            k = tuple(map(int, np.unravel_index(nearest.argmin(), valid.shape)))
            left, right = _walk(a, k, valid, cost), _walk(k, b, valid, cost)
            if not left or not right:
                return []
            cells = left + right[1:]
        if len(cells) < 2:
            return []
        keep = [
            c
            for i, c in enumerate(cells)
            if i == 0
            or i == len(cells) - 1
            or any(2 * c[m] != cells[i - 1][m] + cells[i + 1][m] for m in (0, 1))
        ]
        return [(float(self.x[k]), float(self.y[k])) for k in keep]
