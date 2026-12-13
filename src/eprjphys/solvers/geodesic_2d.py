"""Cell-centred Y-up copper rasters. Distances and coordinates are in millimetres."""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

import numpy as np
import shapely
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra

BoolMap = np.ndarray


@dataclass(frozen=True)
class RasterGrid2D:
    x_min_mm: float
    y_min_mm: float
    pixel_mm: float
    shape: tuple[int, int]

    @classmethod
    def from_bounds(cls, bounds, pixel_mm=0.1, max_cells=1_000_000):
        x, y, right, top = bounds
        w, h = right - x, top - y
        if not math.isfinite(pixel_mm) or pixel_mm <= 0 or max_cells < 4:
            raise ValueError("Invalid raster resolution")
        pitch = max(pixel_mm, math.sqrt(w * h / max_cells), max(w, h) / max_cells)
        while True:
            rows, cols = max(1, math.ceil(h / pitch)), max(1, math.ceil(w / pitch))
            if rows * cols <= max_cells:
                return cls(x, y, pitch, (rows, cols))
            pitch *= max(1.001, math.sqrt(rows * cols / max_cells))

    def rc(self, x, y):
        return (
            math.floor((y - self.y_min_mm) / self.pixel_mm),
            math.floor((x - self.x_min_mm) / self.pixel_mm),
        )

    def xy(self, row, col):
        return (
            self.x_min_mm + (col + 0.5) * self.pixel_mm,
            self.y_min_mm + (row + 0.5) * self.pixel_mm,
        )

    def window(self, x, y, radius):
        i, j = self.rc(x, y)
        size = math.ceil(radius / self.pixel_mm) + 1
        return tuple(
            slice(max(0, v - size), max(0, min(n, v + size + 1)))
            for v, n in zip((i, j), self.shape, strict=True)
        )

    def offsets(self, x, y, window):
        i, j = window
        xx, yy = self.xy(np.arange(i.start, i.stop)[:, None], np.arange(j.start, j.stop))
        return np.hypot(xx - x, yy - y)

    def mask(self, geometry):
        shapely.prepare(geometry)
        xx, yy = self.xy(np.arange(self.shape[0])[:, None], np.arange(self.shape[1]))
        return shapely.contains_xy(geometry, xx, yy)


def _envelope(f):
    """Squared transform along the last axis, independent row stacks in parallel."""
    m, n = f.shape
    rows = np.arange(m)
    vertices = np.zeros((m, n), dtype=np.int32)
    cuts = np.full((m, n), -np.inf)
    k = np.zeros(m, dtype=np.int32)
    for q in range(1, n):
        active = rows
        while active.size:
            pos = k[active]
            v = vertices[active, pos]
            cross = (f[active, q] - f[active, v]) / (2 * (q - v)) + (q + v) * 0.5
            push = cross > cuts[active, pos]
            a = active[push]
            k[a] += 1
            vertices[a, k[a]] = q
            cuts[a, k[a]] = cross[push]
            active = active[~push]
            k[active] -= 1
    out = np.empty_like(f)
    for q in reversed(range(n)):
        while np.any(back := (cuts[rows, k] > q)):
            k[back] -= 1
        v = vertices[rows, k]
        out[:, q] = (q - v).astype(float) ** 2 + f[rows, v]
    return out


def exact_edt_mm(mask, pixel_mm=0.1):
    """Distance to the nearest false pixel. Pad explicitly for exterior obstacles."""
    mask = np.asarray(mask, dtype=bool)
    if mask.all():
        return np.full(mask.shape, np.inf)
    far = float(sum(n * n for n in mask.shape) + 1)
    return np.sqrt(_envelope(_envelope(np.where(mask, far, 0.0)).T).T) * pixel_mm


def flood_void_boundary(fill_mask, window_disc, center_rc):
    """Return (row, column) copper entries of the centre's four-connected void."""
    seen = ~np.asarray(window_disc, bool).copy()
    i, j = center_rc
    h, w = seen.shape
    if not (0 <= i < h and 0 <= j < w) or seen[i, j]:
        return np.empty((0, 2), int)
    todo = deque([center_rc])
    seen[i, j] = True
    entries = []
    while todo:
        i, j = todo.popleft()
        if fill_mask[i, j]:
            entries.append((i, j))
            continue
        for r, c in ((i - 1, j), (i + 1, j), (i, j - 1), (i, j + 1)):
            if 0 <= r < h and 0 <= c < w and not seen[r, c]:
                seen[r, c] = True
                todo.append((r, c))
    return np.asarray(entries, int).reshape(-1, 2)


def geodesic_distance_mm(fill_mask, seeds, pixel_mm=0.1, *, initial_offsets=None, limit_mm=None):
    """Shortest paths on copper only. An explicit zero-cost edge remains a valid edge."""
    mask = np.asarray(fill_mask, bool)
    out = np.full(mask.shape, np.inf)
    seeds = np.asarray(seeds)
    if seeds.dtype == bool:
        seeds = np.argwhere(seeds)
    seeds = seeds.astype(int).reshape(-1, 2)
    if not seeds.size or not mask.any():
        return out
    valid = np.all((seeds >= 0) & (seeds < mask.shape), axis=1)
    valid[valid] &= mask[tuple(seeds[valid].T)]
    seeds = seeds[valid]
    if not seeds.size:
        return out
    offsets = None
    if initial_offsets is not None:
        offsets = np.broadcast_to(initial_offsets, valid.shape)[valid]
        if not np.all(np.isfinite(offsets) & (offsets >= 0)):
            raise ValueError("Offsets must be finite and non-negative")
    limit = np.inf if limit_mm is None else limit_mm
    if np.isfinite(limit):
        radius = math.ceil(limit / pixel_mm)
        # Include exact radial boundaries despite accumulated floating-point roundoff.
        limit += 1e-10 * max(1.0, limit)
        lo = np.maximum(0, seeds.min(axis=0) - radius)
        hi = seeds.max(axis=0) + radius + 1
        sl = (slice(lo[0], hi[0]), slice(lo[1], hi[1]))
        mask, seeds = mask[sl], seeds - lo
    else:
        sl = np.s_[:, :]
    n = int(mask.sum())
    ids = np.full(mask.shape, -1, np.int32)
    ids[mask] = np.arange(n, dtype=np.int32)
    sources = ids[tuple(seeds.T)]
    if offsets is None and sources.size == n and len(np.unique(sources)) == n:
        out[sl][mask] = 0
        return out
    starts, ends, weights = [], [], []
    for dr, dc in ((0, 1), (1, 0), (1, 1), (1, -1)):
        a = ids[: len(ids) - dr, max(0, -dc) : ids.shape[1] - max(0, dc)]
        b = ids[dr:, max(0, dc) : ids.shape[1] - max(0, -dc)]
        ok = (a >= 0) & (b >= 0)
        if dr and dc:
            # Two islands touching at a single corner have no copper cross-section.
            ok &= (
                (ids[1:, :-1] >= 0) | (ids[:-1, 1:] >= 0)
                if dc == 1
                else ((ids[:-1, :-1] >= 0) | (ids[1:, 1:] >= 0))
            )
        starts.append(a[ok])
        ends.append(b[ok])
        weights.append(np.full(starts[-1].size, pixel_mm * math.hypot(dr, dc)))
    if offsets is not None:
        # CSR sums duplicate edges. Retain the shortest hop at each entry.
        costs = np.full(n, np.inf)
        np.minimum.at(costs, sources, offsets)
        ends.append(np.flatnonzero(np.isfinite(costs)).astype(np.int32))
        starts.append(np.full(ends[-1].size, n, np.int32))
        weights.append(costs[ends[-1]])
        sources = [n]
    size = n + int(offsets is not None)
    graph = csr_matrix(
        (np.concatenate(weights), (np.concatenate(starts), np.concatenate(ends))),
        shape=(size, size),
    )
    out[sl][mask] = dijkstra(graph, directed=False, indices=sources, min_only=True, limit=limit)[:n]
    return out
