"""Nested Cartesian copper pieces and conservative trace geometry.

Coordinates in this module are in mm. A node is one *connected* piece, never merely
a raster location. Opening IDs belong to a pair of pieces and an interval of positive
length. In particular no electrode/trace is synthesized at the edge of the board.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, NamedTuple

import numpy as np
import shapely
from scipy.sparse import coo_matrix, csr_matrix
from shapely.geometry import Polygon, box

from eprjphys.solvers.cut_cell_2d import _clean_parts, _ring_edges, open_face_operator
from eprjphys.solvers.dc_types import RoiBox
from eprjphys.solvers.mesh_25d import via_stencils
from eprjphys.solvers.mesh_geometry import CachedViaMeta

if TYPE_CHECKING:
    from eprjphys.solvers.dc_ir_core import CachedDCIRModel


class Window(NamedTuple):
    """Half-open coarse raster indices, across all layers."""

    r0: int
    c0: int
    r1: int
    c1: int

    def overlaps(self, other: Window) -> bool:
        return (
            self.r0 < other.r1 and other.r0 < self.r1 and self.c0 < other.c1 and other.c0 < self.c1
        )

    def union(self, other: Window) -> Window:
        return Window(
            min(self.r0, other.r0),
            min(self.c0, other.c0),
            max(self.r1, other.r1),
            max(self.c1, other.c1),
        )

    def contains(self, coords: np.ndarray) -> np.ndarray:
        _, r, c = coords.T
        return (r >= self.r0) & (r < self.r1) & (c >= self.c0) & (c < self.c1)

    @property
    def cells(self) -> int:
        return (self.r1 - self.r0) * (self.c1 - self.c0)


def merge_windows(windows: list[Window], footprints: list[Window]) -> list[Window]:
    """Grow until no barrel/contact is cut; one expansion can intersect another ROI."""
    out: list[Window] = []
    for w in windows:
        while True:
            prev = w
            for footprint in footprints:
                if w.overlaps(footprint):
                    w = w.union(footprint)
            for earlier in out.copy():
                if w.overlaps(earlier):
                    w = w.union(earlier)
                    out.remove(earlier)
            if prev == w:
                break
        out.append(w)
    return out


@dataclass(slots=True)
class CopperGrid:
    """Active physical nodes, with an exact map to the original coarse copper node."""

    xs: np.ndarray
    ys: np.ndarray
    dx: float
    dy: float
    coords: np.ndarray
    parent: np.ndarray
    cut: dict[int, Polygon]
    vias: dict[int, CachedViaMeta]
    layer_count: int

    def __post_init__(self) -> None:
        if not len(self.coords):
            raise ValueError("ROI does not contain active copper.")

    @property
    def shape(self) -> tuple[int, int, int]:
        return (self.layer_count, len(self.ys), len(self.xs))

    @property
    def x0(self) -> float:
        return float(self.xs[0]) - self.dx * 0.5

    @property
    def y0(self) -> float:
        return float(self.ys[0]) - self.dy * 0.5

    def snap(self, roi: RoiBox) -> Window:
        r0 = max(0, math.floor((roi.ymin_mm - self.y0) / self.dy + 1e-9))
        r1 = min(len(self.ys), math.ceil((roi.ymax_mm - self.y0) / self.dy - 1e-9))
        c0 = max(0, math.floor((roi.xmin_mm - self.x0) / self.dx + 1e-9))
        c1 = min(len(self.xs), math.ceil((roi.xmax_mm - self.x0) / self.dx - 1e-9))
        if r0 >= r1 or c0 >= c1:
            raise ValueError("ROI outside the copper grid.")
        return Window(r0, c0, r1, c1)

    def roi_box(self, w: Window, reason: str) -> RoiBox:
        return RoiBox(
            self.x0 + self.dx * w.c0,
            self.y0 + self.dy * w.r0,
            self.x0 + self.dx * w.c1,
            self.y0 + self.dy * w.r1,
            reason=reason,
        )

    def polygon(self, node: int) -> Polygon:
        if node in self.cut:
            return self.cut[node]
        _, r, c = self.coords[node]
        x, y = self.xs[c], self.ys[r]
        return box(x - self.dx / 2, y - self.dy / 2, x + self.dx / 2, y + self.dy / 2)

    @classmethod
    def coarse(cls, model: CachedDCIRModel) -> CopperGrid:
        ids = np.flatnonzero(model.active_copper_flags)
        remap = np.full(model.n_copper, -1, dtype=np.int64)
        remap[ids] = np.arange(len(ids))
        cut = {
            int(remap[n]): p
            for pieces in model.mesh.cut_cells.values()
            for n, p, _ in pieces
            if remap[n] >= 0
        }
        vias = {}
        for i, meta in enumerate(model.via_meta):
            segments = []
            for seg in meta.segments:
                u, v = remap[seg.u_cells], remap[seg.v_cells]
                live = (u >= 0) & (v >= 0)
                if np.any(live):
                    segments.append(replace(seg, u_cells=u[live], v_cells=v[live]))
            if segments:
                vias[i] = replace(meta, segments=tuple(segments))
        return cls(
            model.x_coords_mm,
            model.y_coords_mm,
            model.dx_mm,
            model.dy_mm,
            model.copper_coords[ids],
            ids,
            cut,
            vias,
            model.n_layers,
        )

    def refine(
        self,
        model: CachedDCIRModel,
        w: Window,
        factor: int,
        via_ids: list[int],
    ) -> CopperGrid:
        """Subdivide each retained piece, preserving separate parents at split cells."""
        dx, dy = self.dx / factor, self.dy / factor
        x0, y0 = self.x0 + w.c0 * self.dx, self.y0 + w.r0 * self.dy
        xs = x0 + (np.arange((w.c1 - w.c0) * factor) + 0.5) * dx
        ys = y0 + (np.arange((w.r1 - w.r0) * factor) + 0.5) * dy
        coords, parent = [], []
        cut: dict[int, Polygon] = {}
        sub_r, sub_c = np.indices((factor, factor)).reshape(2, -1)
        for i in np.flatnonzero(w.contains(self.coords)):
            layer, row, col = self.coords[i]
            rr, cc = (row - w.r0) * factor + sub_r, (col - w.c0) * factor + sub_c
            if i not in self.cut:
                coords.extend((layer, r, c) for r, c in zip(rr, cc, strict=True))
                parent.extend([self.parent[i]] * len(rr))
                continue
            boxes = shapely.box(x0 + cc * dx, y0 + rr * dy, x0 + (cc + 1) * dx, y0 + (rr + 1) * dy)
            intersections = shapely.intersection(self.cut[i], boxes)
            for r, c, geom in zip(rr, cc, intersections, strict=True):
                for p in _clean_parts(geom, 1e-10 * dx * dy):
                    if p.area < (1.0 - 1e-10) * dx * dy:
                        cut[len(coords)] = p
                    coords.append((layer, r, c))
                    parent.append(self.parent[i])
        grid = CopperGrid(
            xs,
            ys,
            dx,
            dy,
            np.asarray(coords, dtype=np.int64),
            np.asarray(parent, dtype=np.int64),
            cut,
            {},
            self.layer_count,
        )
        if via_ids:
            lookup = np.full(grid.shape, -1, dtype=np.int64)
            lookup[tuple(grid.coords.T)] = np.arange(len(coords))
            pieces = defaultdict(list)
            for i, poly in cut.items():
                pieces[tuple(coords[i])].append((i, poly, poly.area))
            _, _, metadata = via_stencils(
                [self.vias[i].via for i in via_ids],
                model.layer_names,
                model.layer_z_mm,
                xs,
                ys,
                dx,
                dy,
                lookup >= 0,
                lookup,
                pieces=pieces,
            )
            for i, via in zip(via_ids, metadata, strict=True):
                if [(s.l_a, s.l_b) for s in via.segments] != [
                    (s.l_a, s.l_b) for s in self.vias[i].segments
                ]:
                    raise ValueError("Via connectivity changed: inspect pad and copper geometry.")
                grid.vias[i] = via
        return grid


class Openings(NamedTuple):
    left: np.ndarray
    right: np.ndarray
    axis: np.ndarray
    lo: np.ndarray
    hi: np.ndarray


class Boundary(NamedTuple):
    """The coarse opening as seen from one of the two subdomains."""

    parent: int
    side: int
    lo: float
    hi: float


@dataclass(slots=True)
class TraceMesh:
    grid: CopperGrid
    openings: Openings
    # Each open half-face has a difference row (trace - cell).
    owner: np.ndarray
    trace: np.ndarray
    offsets: np.ndarray
    areas: np.ndarray
    unit: csr_matrix
    # C restricted to planar degrees of freedom (cells, traces).
    mean: csr_matrix

    def interface(self, inside: np.ndarray) -> tuple[np.ndarray, list[Boundary]]:
        a, b, axis, lo, hi = self.openings
        positions = np.flatnonzero(inside[a] != inside[b])
        records = []
        for i in positions:
            low = inside[a[i]]
            node = a[i] if low else b[i]
            records.append(
                Boundary(int(self.grid.parent[node]), 2 * int(axis[i]) + int(low), lo[i], hi[i])
            )
        return positions + len(self.grid.coords), records


# Side 0/1 is left/right, 2/3 is bottom/top. Polygon rings are copper-CCW.
def _point(grid: CopperGrid, r: int, c: int, side: int, t: float) -> tuple[float, float]:
    if side < 2:
        return (grid.x0 + (c + side) * grid.dx, t)
    return (t, grid.y0 + (r + side - 2) * grid.dy)


def _sides(grid: CopperGrid, idx: int, tol: float):
    """Return side intervals plus non-axial insulating edges and interior hole walls."""
    _, r, c = grid.coords[idx]
    x0, y0 = grid.x0, grid.y0
    limits = (
        x0 + c * grid.dx,
        x0 + (c + 1) * grid.dx,
        y0 + r * grid.dy,
        y0 + (r + 1) * grid.dy,
    )
    if idx not in grid.cut:
        return [[limits[2:]], [limits[2:]], [limits[:2]], [limits[:2]]], []
    p, q = _ring_edges(grid.cut[idx])
    walls = []
    sides = [[], [], [], []]
    for a, b in zip(p, q, strict=True):
        for side, level in enumerate(limits):
            k = side // 2
            if abs(a[k] - level) <= tol and abs(b[k] - level) <= tol:
                lo, hi = sorted((a[1 - k], b[1 - k]))
                if hi - lo > tol:
                    sides[side].append((lo, hi))
                break
        else:
            walls.append((a, b))
    return sides, walls


def _piece_block(grid, node, sides, walls, entries, tol):
    _, r, c = grid.coords[node]
    if node in grid.cut:
        poly = grid.cut[node]
        area = poly.area
        center = np.asarray(poly.centroid.coords[0])
    else:
        area = grid.dx * grid.dy
        center = np.asarray([grid.xs[c], grid.ys[r]])

    def segment(s, lo, hi):
        # Positive y on right, negative y on left; x is opposite on top vs bottom.
        if s in (0, 3):
            lo, hi = hi, lo
        return _point(grid, r, c, s, lo), _point(grid, r, c, s, hi)

    opened = [segment(s, lo, hi) for s, lo, hi, _ in entries]
    insulated = list(walls)
    for s in range(4):
        same = sorted((lo, hi) for side, lo, hi, _ in entries if side == s)
        for start, end in sides[s]:
            cursor = start
            for lo, hi in same:
                if hi <= start + tol or lo >= end - tol:
                    continue
                if lo > cursor + tol:
                    insulated.append(segment(s, cursor, lo))
                cursor = min(end, hi)
            if end > cursor + tol:
                insulated.append(segment(s, cursor, end))
    edges = np.asarray(opened + insulated)
    offsets = edges[: len(opened)].mean(axis=1) - center
    kinds = (np.arange(len(edges)) < len(opened)).astype(np.int8)
    block = open_face_operator(edges[:, 0], edges[:, 1], area, center, kinds)
    return area, offsets, (block + block.T) * 0.5


def _openings(grid: CopperGrid, geometry: dict, tol: float) -> Openings:
    """Vectorize ordinary faces. Only interfaces touching a cut piece need intersections."""
    dense = np.full(grid.shape, -1, dtype=np.int64)
    dense[tuple(grid.coords.T)] = np.arange(len(grid.coords))
    cut_lookup = defaultdict(list)
    for i in grid.cut:
        cell = tuple(grid.coords[i])
        dense[cell] = -1
        cut_lookup[cell].append(i)

    regular = []
    for axis, (a, b) in enumerate(
        (
            (dense[:, :, :-1], dense[:, :, 1:]),
            (dense[:, :-1, :], dense[:, 1:, :]),
        )
    ):
        live = (a >= 0) & (b >= 0)
        left, right = a[live], b[live]
        if axis:
            col = grid.coords[left, 2]
            lo, hi = grid.x0 + col * grid.dx, grid.x0 + (col + 1) * grid.dx
        else:
            row = grid.coords[left, 1]
            lo, hi = grid.y0 + row * grid.dy, grid.y0 + (row + 1) * grid.dy
        regular.append(Openings(left, right, np.full(len(left), axis, dtype=np.int8), lo, hi))

    # Full/full pairs are done. Visit cut/cut once and cut/full in either direction.
    partial = []
    _, ny, nx = grid.shape
    for a in grid.cut:
        layer, r, c = grid.coords[a]
        for side, (rr, cc) in enumerate(((r, c - 1), (r, c + 1), (r - 1, c), (r + 1, c))):
            if not (0 <= rr < ny and 0 <= cc < nx):
                continue
            nb = (layer, rr, cc)
            full = int(dense[nb])
            if full < 0 and side % 2 == 0:
                continue
            for b in [full] if full >= 0 else cut_lookup.get(nb, ()):
                if b not in geometry:
                    geometry[b] = _sides(grid, b, tol)
                left, right = (a, b) if side % 2 else (b, a)
                axis = side // 2
                for x, y in geometry[left][0][2 * axis + 1]:
                    for u, v in geometry[right][0][2 * axis]:
                        lo, hi = max(x, u), min(y, v)
                        if hi - lo > tol:
                            partial.append((left, right, axis, lo, hi))
    if partial:
        regular.append(Openings(*(np.asarray(v) for v in zip(*partial, strict=True))))
    rows = [np.concatenate(parts) for parts in zip(*regular, strict=True)]
    order = np.lexsort((rows[1], rows[2], rows[0]))
    return Openings(*(values[order] for values in rows))


def _boundary_segments(grid, faces, geometry, tol, first):
    # Fine traces remain independent. Only their overlap-weighted means are tied to
    # the coarse model; retain gaps, and do not share voltage across split openings.
    by_parent = defaultdict(list)
    for j, face in enumerate(faces):
        by_parent[face.parent].append((j, face))
    entries = []
    rows, vals = [], []
    for a in np.flatnonzero(np.isin(grid.parent, list(by_parent))):
        _, r, c = grid.coords[a]
        for j, (_, side, lo, hi) in by_parent[grid.parent[a]]:
            if (c, c, r, r)[side] != (0, len(grid.xs) - 1, 0, len(grid.ys) - 1)[side]:
                continue
            if a not in geometry:
                geometry[a] = _sides(grid, a, tol)
            for x, y in geometry[a][0][side]:
                start, end = max(x, lo), min(y, hi)
                if end - start > tol:
                    entries.append((a, side, start, end))
                    rows.append(j)
                    vals.append((end - start) / (hi - lo))
    cols = first + np.arange(len(rows))
    mean = coo_matrix((vals, (rows, cols)), shape=(len(faces), first + len(rows))).tocsr()
    sums = np.asarray(mean.sum(axis=1))
    if not np.allclose(sums, 1.0, rtol=0, atol=1.0e-7):
        raise ValueError("Coarse/fine copper openings disagree; enlarge the ROI.")
    if faces:
        mean = mean.multiply(1.0 / sums).tocsr()
    return entries, mean


def build_traces(grid: CopperGrid, boundary: list[Boundary] | None = None) -> TraceMesh:
    """One trace per common opening; vectorize regular half-cells, condense insulation."""
    n = len(grid.coords)
    span = max(
        1.0,
        float(np.max(np.abs(grid.xs))) + grid.dx,
        float(np.max(np.abs(grid.ys))) + grid.dy,
    )
    tol = max(1.0e-9 * min(grid.dx, grid.dy), 1.0e-11 * span)
    geometry = {i: _sides(grid, i, tol) for i in grid.cut}
    opened = _openings(grid, geometry, tol)
    left, right, axis, lo, hi = opened
    side = np.concatenate((2 * axis + 1, 2 * axis))
    owner = np.concatenate((left, right))
    trace = n + np.tile(np.arange(len(left)), 2)
    lower, upper = np.tile(lo, 2), np.tile(hi, 2)
    external, mean = _boundary_segments(grid, boundary or [], geometry, tol, n + len(left))
    if external:
        ids, sides, starts, ends = zip(*external, strict=True)
        owner = np.concatenate((owner, ids))
        side = np.concatenate((side, sides))
        lower, upper = np.concatenate((lower, starts)), np.concatenate((upper, ends))
        trace = np.concatenate((trace, n + len(left) + np.arange(len(ids))))

    axis = side // 2
    half_width = np.where(axis, grid.dy, grid.dx) * 0.5
    offsets = np.zeros((len(owner), 2))
    offsets[np.arange(len(owner)), axis] = np.where(side % 2, half_width, -half_width)
    lengths = upper - lower
    diagonal = lengths / half_width
    whole = np.where(axis, grid.dx, grid.dy)
    special = np.zeros(n, dtype=bool)
    areas = np.full(n, grid.dx * grid.dy, dtype=float)
    for i, poly in grid.cut.items():
        areas[i] = poly.area
        special[i] = True
    special[owner[np.abs(lengths - whole) > tol]] = True
    groups = defaultdict(list)
    for pos in np.flatnonzero(special[owner]):
        groups[owner[pos]].append(pos)
    # A rectangular neighbour with even one partial opening also needs the full
    # local block. Its other faces must not retain duplicate two-point terms.
    rows, cols, vals = [], [], []
    for node, positions in groups.items():
        channels = [(int(side[p]), lower[p], upper[p], trace[p]) for p in positions]
        polygon_sides, walls = geometry[node]
        area, delta, block = _piece_block(grid, node, polygon_sides, walls, channels, tol)
        areas[node] = area
        offsets[positions] = delta
        diagonal[positions] = 0.0
        selected = np.asarray(positions)
        row, col = np.nonzero(block)
        rows.extend(selected[row])
        cols.extend(selected[col])
        vals.extend(block[row, col])
    m = len(owner)
    unit = csr_matrix((diagonal, np.arange(m), np.arange(m + 1)), shape=(m, m))
    if rows:
        unit = unit + coo_matrix((vals, (rows, cols)), shape=(m, m)).tocsr()
    return TraceMesh(grid, opened, owner, trace, offsets, areas, unit, mean)
