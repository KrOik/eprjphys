"""Cartesian cut-cell discretization of one copper layer with a hybrid mimetic face operator.

Each cell box is clipped against the layer's copper. Every positive-area connected piece of
copper inside a cell becomes its own node, so copper separated by a sub-cell moat is never
short-circuited. Full cells keep the classic two-point lattice stencil.

On every cut piece ``K`` the local hybrid mimetic matrix of ``docs/design/mesh-calibration.md``
section 1 is assembled on all boundary segments (unit sheet conductance)::

    T_K = N N^T / A_K + P^T W P,      S_K = [-1, I]^T T_K [-1, I]

Insulated segments carry zero flux and are condensed inside the piece. Face potentials on
openings towards a full cell are condensed against the full cell's half-cell conductance.
Face potentials shared by two cut pieces are reconstructed from the two piece potentials by
projecting the opening midpoint onto the two-centroid chord, keeping every node physical and
the stencil compact (2-node local) with second-order accuracy on general skewed cuts (exact on
axis-aligned linear patches where the face midpoint lies on the centroid line). The symmetric,
zero-row-sum local matrix is split into pairwise branches ``w_ab = -S_ab`` that may be negative.
The sum of one piece's branch powers is its non-negative local quadratic form, so it is credited
to that piece's cell.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import shapely
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from shapely.geometry import MultiPolygon, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.geometry.polygon import orient

from .parallel_pool import sweep_threads
from .progressive_hooks import check_solver_cancelled

__all__ = ["LayerCutDiscretization", "discretize_layer_cut_cells"]

# Pieces smaller than this fraction of a cell are numerically meaningless copper slivers.
PIECE_AREA_TOL = 1.0e-6
# Non-bridging pieces below this cell fraction are dropped (negligible copper, stiff blocks).
SLIVER_DROP_FRACTION = 1.0e-3
_LEAF_CELLS = 64
_FULL_TOL = 1.0e-9

# Side ids: 0 left (x = xl), 1 right (x = xh), 2 bottom (y = yl), 3 top (y = yh).
_OPPOSITE = (1, 0, 3, 2)
_NEIGHBOR = ((0, -1), (0, 1), (-1, 0), (1, 0))


@dataclass(frozen=True, slots=True)
class LayerCutDiscretization:
    """Local node numbering: full cells in raster order, then cut pieces.

    Branch factors are dimensionless and must be multiplied by ``sigma * t``.
    ``reg_*`` are full-to-full lattice faces, ``cut_*`` the condensed mimetic branches
    owned by one cut piece (local node index) and ``open_*`` positive lattice-aligned
    approximations of every opening that touches a cut piece (for inductive coupling and
    face current density).
    Axis 0 is an x-directed face, axis 1 a y-directed face; ``u`` is the left/bottom node.
    """

    full: np.ndarray
    piece_rows: np.ndarray
    piece_cols: np.ndarray
    piece_areas_mm2: np.ndarray
    piece_centroids_mm: np.ndarray
    piece_polygons: tuple[Polygon, ...]
    reg_u: np.ndarray
    reg_v: np.ndarray
    reg_axis: np.ndarray
    cut_u: np.ndarray
    cut_v: np.ndarray
    cut_w: np.ndarray
    cut_owner: np.ndarray
    open_u: np.ndarray
    open_v: np.ndarray
    open_factor: np.ndarray
    open_axis: np.ndarray
    open_lo_mm: np.ndarray  # exact tangent start; do not merge across insulating slots

    @property
    def n_full(self) -> int:
        return int(np.count_nonzero(self.full))

    @property
    def n_pieces(self) -> int:
        return len(self.piece_rows)


def _polygon_parts(geom: BaseGeometry | None) -> list[Polygon]:
    if geom is None or geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [geom]
    if isinstance(geom, MultiPolygon):
        return list(geom.geoms)
    if hasattr(geom, "geoms"):
        out: list[Polygon] = []
        for sub in geom.geoms:  # type: ignore[attr-defined]
            out.extend(_polygon_parts(sub))
        return out
    return []


def _as_polygonal(geom: BaseGeometry) -> BaseGeometry:
    parts = _polygon_parts(geom)
    if not parts:
        return Polygon()
    if len(parts) == 1:
        return parts[0]
    return MultiPolygon(parts)


def _canonical_ring_coords(ring: Any) -> Any:
    pts = np.asarray(ring.coords, dtype=np.float64)[:-1]
    if len(pts) <= 1:
        return ring
    k = int(np.lexsort((pts[:, 1], pts[:, 0]))[0])
    if k == 0:
        return ring
    return np.vstack((pts[k:], pts[:k], pts[k : k + 1]))


def _clean_parts(geom: BaseGeometry, min_area: float) -> list[Polygon]:
    out = []
    for p in _polygon_parts(geom):
        if p.area < min_area:
            continue
        q = shapely.remove_repeated_points(p, 1.0e-10)
        if isinstance(q, Polygon) and not q.is_empty and q.area >= min_area:
            oq = orient(q, sign=1.0)
            ext = _canonical_ring_coords(oq.exterior)
            holes = [_canonical_ring_coords(h) for h in oq.interiors]
            if ext is oq.exterior and all(
                h is orig for h, orig in zip(holes, oq.interiors, strict=True)
            ):
                out.append(oq)
            else:
                out.append(Polygon(ext, holes))
    return out


def _green_cell_areas(
    copper: BaseGeometry, x0: float, y0: float, dx: float, dy: float, ny: int, nx: int
) -> np.ndarray:
    """Exact cell coverage fractions in [0, 1] via Green's theorem line integral."""
    area = np.zeros((ny, nx), dtype=np.float64)
    if copper.is_empty or not nx or not ny:
        return area
    rings, parents = shapely.get_rings(shapely.get_parts(copper), return_index=True)
    if not len(rings):
        return area
    exterior = np.r_[True, parents[1:] != parents[:-1]]
    sign = np.where(shapely.is_ccw(rings) == exterior, 1.0, -1.0)
    points, ids = shapely.get_coordinates(rings, return_index=True)
    points[:, 0] = (points[:, 0] - x0) / dx
    points[:, 1] = (points[:, 1] - y0) / dy
    same_ring = (ids[1:] == ids[:-1]) & (points[1:, 0] != points[:-1, 0])
    edges = np.flatnonzero(same_ring)
    strips = np.zeros_like(area)
    for start in range(0, len(edges), 65536):
        check_solver_cancelled()
        e = edges[start : start + 65536]
        p = points[e]
        q = points[e + 1]
        delta = q - p
        sources = [np.arange(len(e))]
        params = [np.zeros(len(e))]
        for axis, limit in enumerate((nx, ny)):
            lo = np.minimum(p[:, axis], q[:, axis])
            hi = np.maximum(p[:, axis], q[:, axis])
            first = np.clip(np.floor(lo) + 1, 0, limit + 1).astype(np.intp)
            stop = np.clip(np.ceil(hi), 0, limit + 1).astype(np.intp)
            count = np.maximum(stop - first, 0)
            idx = np.repeat(sources[0], count)
            line = first[idx] + np.arange(len(idx)) - (np.cumsum(count) - count)[idx]
            sources.append(idx)
            params.append((line - p[idx, axis]) / delta[idx, axis])
        source, t = np.concatenate(sources), np.concatenate(params)
        order = np.lexsort((t, source))
        source, t = source[order], t[order]
        end = np.r_[t[1:], 1.0]
        end[:-1][source[:-1] != source[1:]] = 1.0
        mid = p[source] + (0.5 * (t + end))[:, None] * delta[source]
        inside = (mid[:, 0] >= 0) & (mid[:, 0] < nx) & (mid[:, 1] > 0)
        col = mid[inside, 0].astype(np.intp)
        height = np.minimum(mid[inside, 1], ny)
        row = np.ceil(height).astype(np.intp) - 1
        width = ((t - end) * delta[source, 0] * sign[ids[e[source]]])[inside]
        np.add.at(area, (row, col), width * (height - row))
        above = row > 0
        np.add.at(strips, (row[above] - 1, col[above]), width[above])
    np.cumsum(strips[::-1], axis=0, out=strips[::-1])
    area += strips
    return np.clip(area, 0.0, 1.0, out=area)


class _Classifier:
    """Green's theorem pre-classification + sparse bisection over partial cells only."""

    def __init__(self, x0: float, y0: float, dx: float, dy: float, ny: int, nx: int) -> None:
        self.x0, self.y0, self.dx, self.dy = x0, y0, dx, dy
        self.ny, self.nx = ny, nx
        self.full = np.zeros((ny, nx), dtype=bool)
        self.cut: dict[tuple[int, int], list[Polygon]] = {}
        self.min_area = PIECE_AREA_TOL * dx * dy

    def walk(self, geom: BaseGeometry, r0: int, r1: int, c0: int, c1: int) -> None:
        area = _green_cell_areas(
            geom, self.x0, self.y0, self.dx, self.dy, self.ny, self.nx
        )
        self.full[r0:r1, c0:c1] = area[r0:r1, c0:c1] >= (1.0 - _FULL_TOL)
        partial = (area > PIECE_AREA_TOL * 0.5) & ~self.full
        if not np.any(partial[r0:r1, c0:c1]):
            return
        x_edges = self.x0 + np.arange(self.nx + 1, dtype=np.float64) * self.dx
        y_edges = self.y0 + np.arange(self.ny + 1, dtype=np.float64) * self.dy
        cell_area = self.dx * self.dy
        clip_rect = getattr(getattr(shapely, "lib", None), "clip_by_rect", None)

        stack = [(geom, r0, r1, c0, c1)]
        while stack:
            check_solver_cancelled()
            g, a0, a1, b0, b1 = stack.pop()
            sub_p = partial[a0:a1, b0:b1]
            if not np.any(sub_p):
                continue
            n_cells = (a1 - a0) * (b1 - b0)
            n_partial = int(np.count_nonzero(sub_p))
            if n_cells <= _LEAF_CELLS or n_partial <= 16:
                rr, cc = np.nonzero(sub_p)
                rr_g = rr + a0
                cc_g = cc + b0
                if not g.is_valid:
                    g = _as_polygonal(
                        geom.intersection(
                            box(x_edges[b0], y_edges[a0], x_edges[b1], y_edges[a1])
                        )
                    )
                boxes = shapely.box(
                    x_edges[cc_g], y_edges[rr_g], x_edges[cc_g + 1], y_edges[rr_g + 1]
                )
                clipped = None
                if clip_rect is not None and n_partial >= 4:
                    try:
                        cand = clip_rect(
                            g,
                            x_edges[cc_g],
                            y_edges[rr_g],
                            x_edges[cc_g + 1],
                            y_edges[rr_g + 1],
                        )
                        ok = shapely.is_valid(cand) & (
                            np.abs(shapely.area(cand) / cell_area - area[rr_g, cc_g]) < 1.0e-10
                        )
                        if np.all(ok):
                            clipped = cand
                        elif np.any(ok):
                            clipped = cand.copy()
                            bad = ~ok
                            clipped[bad] = shapely.intersection(g, boxes[bad])
                    except (shapely.errors.GEOSException, TypeError):
                        clipped = None
                if clipped is None:
                    clipped = shapely.intersection(g, boxes)
                for r, c, piece in zip(rr_g.tolist(), cc_g.tolist(), clipped, strict=True):
                    parts = _clean_parts(piece, self.min_area)
                    if not parts:
                        continue
                    if len(parts) == 1 and parts[0].area >= cell_area * (1.0 - _FULL_TOL):
                        self.full[r, c] = True
                        continue
                    self.cut[(r, c)] = parts
                continue
            if (b1 - b0) >= (a1 - a0):
                bm = (b0 + b1) // 2
                halves = ((a0, a1, b0, bm), (a0, a1, bm, b1))
            else:
                am = (a0 + a1) // 2
                halves = ((a0, am, b0, b1), (am, a1, b0, b1))
            xmin_g, ymin_g, xmax_g, ymax_g = g.bounds
            for h0, h1, k0, k1 in halves:
                if not np.any(partial[h0:h1, k0:k1]):
                    continue
                left, bottom, right, top = x_edges[k0], y_edges[h0], x_edges[k1], y_edges[h1]
                if xmax_g <= left or xmin_g >= right or ymax_g <= bottom or ymin_g >= top:
                    continue
                try:
                    sub = shapely.clip_by_rect(g, left, bottom, right, top)
                except shapely.errors.GEOSException:
                    sub = None
                if sub is None or sub.is_empty:
                    sub = _as_polygonal(g.intersection(box(left, bottom, right, top)))
                if not sub.is_empty:
                    stack.append((sub, h0, h1, k0, k1))


def _ring_edges(poly: Polygon) -> tuple[np.ndarray, np.ndarray]:
    starts, ends = [], []
    for ring in (poly.exterior, *poly.interiors):
        pts = np.asarray(ring.coords, dtype=np.float64)
        if len(pts) < 4:
            continue
        starts.append(pts[:-1])
        ends.append(pts[1:])
    if not starts:
        return np.zeros((0, 2)), np.zeros((0, 2))
    return np.vstack(starts), np.vstack(ends)


def _interval_overlaps(
    lo: float, hi: float, intervals: list[tuple[float, float, int]], tol: float
) -> list[tuple[float, float, int]]:
    out = []
    for a, b, node in intervals:
        s, e = max(lo, a), min(hi, b)
        if e - s > tol:
            out.append((s, e, node))
    out.sort()
    return out


class _Layout:
    """Piece numbering, boundary edges and per-side copper intervals of one layer."""

    def __init__(
        self,
        cut: dict[tuple[int, int], list[Polygon]],
        full: np.ndarray,
        full_ids: np.ndarray,
        x0: float,
        y0: float,
        dx: float,
        dy: float,
        tol: float,
    ) -> None:
        self.full, self.full_ids = full, full_ids
        self.x0, self.y0, self.dx, self.dy = x0, y0, dx, dy
        self.ny, self.nx = full.shape
        self.n_full = n_full = int(np.count_nonzero(full))
        self.rows: list[int] = []
        self.cols: list[int] = []
        self.polys: list[Polygon] = []
        self.cell_pieces: dict[tuple[int, int], list[int]] = {}
        for key in sorted(cut):
            ids = []
            parts = cut[key]
            if len(parts) > 1:
                parts = sorted(parts, key=lambda q: -q.area)
            for p in parts:
                ids.append(n_full + len(self.polys))
                self.rows.append(key[0])
                self.cols.append(key[1])
                self.polys.append(p)
            self.cell_pieces[key] = ids
        polygons = np.asarray(self.polys, dtype=object)
        self.areas = shapely.area(polygons)
        self.centroids = shapely.get_coordinates(shapely.centroid(polygons))
        self.piece_edges: list[tuple[np.ndarray, np.ndarray, np.ndarray]] = []
        self.side_intervals: list[list[list[tuple[float, float]]]] = []
        if not self.polys:
            return

        # Remove just the closing point of each ring from the start indices.
        # In particular, never connect a hole to its shell or to the next hole.
        rings, owners = shapely.get_rings(polygons, return_index=True)
        counts = shapely.get_num_coordinates(rings)
        # Match _ring_edges: cleaning can leave a collapsed A-B-A hole.
        # Keep it in the polygon, but do not stamp two spurious insulating edges.
        valid = counts >= 4
        xy = shapely.get_coordinates(rings[valid])
        owners, counts = owners[valid], counts[valid]
        starts = np.ones(len(xy), dtype=bool)
        starts[counts.cumsum() - 1] = False
        idx = np.flatnonzero(starts)
        p, q = xy[idx], xy[idx + 1]
        piece = np.repeat(owners, counts - 1)
        rows = np.asarray(self.rows)[piece]
        cols = np.asarray(self.cols)[piece]
        side = np.full(len(p), -1, dtype=np.int8)
        for s, bound in enumerate(
            (x0 + cols * dx, x0 + (cols + 1) * dx, y0 + rows * dy, y0 + (rows + 1) * dy)
        ):
            axis = s // 2
            side[(np.abs(p[:, axis] - bound) < tol) & (np.abs(q[:, axis] - bound) < tol)] = s

        first = 0
        for last in np.bincount(piece).cumsum():
            self.piece_edges.append((p[first:last], q[first:last], side[first:last]))
            self.side_intervals.append([[], [], [], []])
            first = last
        for e in np.flatnonzero(side >= 0):
            s = int(side[e])
            axis = 1 - s // 2
            a, b = p[e, axis], q[e, axis]
            self.side_intervals[piece[e]][s].append((min(a, b), max(a, b)))

    def drop(self, dropped: list[int]) -> None:
        """Compact raster IDs without rebuilding geometry of surviving pieces."""
        keep = np.ones(len(self.polys), dtype=bool)
        keep[dropped] = False
        self.areas = self.areas[keep]
        self.centroids = self.centroids[keep]
        indices = np.flatnonzero(keep).tolist()
        self.rows = [self.rows[k] for k in indices]
        self.cols = [self.cols[k] for k in indices]
        self.polys = [self.polys[k] for k in indices]
        self.piece_edges = [self.piece_edges[k] for k in indices]
        self.side_intervals = [self.side_intervals[k] for k in indices]
        self.cell_pieces.clear()
        for node, key in enumerate(zip(self.rows, self.cols, strict=True), self.n_full):
            self.cell_pieces.setdefault(key, []).append(node)

    def neighbor_intervals(self, r: int, c: int, s: int) -> list[tuple[float, float, int]]:
        dr, dc = _NEIGHBOR[s]
        rn, cn = r + dr, c + dc
        if not (0 <= rn < self.ny and 0 <= cn < self.nx):
            return []
        if self.full[rn, cn]:
            if s < 2:
                lo, hi = self.y0 + rn * self.dy, self.y0 + (rn + 1) * self.dy
            else:
                lo, hi = self.x0 + cn * self.dx, self.x0 + (cn + 1) * self.dx
            return [(lo, hi, int(self.full_ids[rn, cn]))]
        out = []
        for node in self.cell_pieces.get((rn, cn), ()):
            for a, b in self.side_intervals[node - self.n_full][_OPPOSITE[s]]:
                out.append((a, b, node))
        return out

    def neighbors(self, k: int, len_tol: float) -> set[int]:
        found: set[int] = set()
        r, c = self.rows[k], self.cols[k]
        for s in range(4):
            own = self.side_intervals[k][s]
            if not own:
                continue
            other = self.neighbor_intervals(r, c, s)
            for lo, hi in own:
                found.update(node for _, _, node in _interval_overlaps(lo, hi, other, len_tol))
        return found


def _redundant_slivers(
    lay: _Layout, reg_u: np.ndarray, reg_v: np.ndarray, len_tol: float
) -> list[int]:
    """Tiny pieces whose removal cannot disconnect any copper (corner bits, dead ends).

    Such slivers carry negligible current but make the local matrices stiff. A sliver that
    bridges otherwise separate copper (a thin oblique trace clipping a cell corner) is kept.
    """
    cell_area = lay.dx * lay.dy
    small = np.flatnonzero(lay.areas < SLIVER_DROP_FRACTION * cell_area)
    if not len(small):
        return []
    n = lay.n_full + len(lay.polys)
    is_small = np.zeros(n, dtype=bool)
    is_small[lay.n_full + small] = True
    eu, ev = [reg_u], [reg_v]
    neigh: dict[int, set[int]] = {}
    for k in range(len(lay.polys)):
        nb = lay.neighbors(k, len_tol)
        node = lay.n_full + k
        if is_small[node]:
            neigh[k] = nb
            continue
        big = [x for x in nb if not is_small[x]]
        if big:
            eu.append(np.full(len(big), node, dtype=np.int64))
            ev.append(np.asarray(big, dtype=np.int64))
    u = np.concatenate(eu)
    v = np.concatenate(ev)
    graph = coo_matrix((np.ones(len(u), dtype=np.int8), (u, v)), shape=(n, n))
    _, labels = connected_components(graph, directed=False)
    out = []
    for k in small:
        nb = neigh[int(k)]
        if any(is_small[x] for x in nb):
            continue
        if len({int(labels[x]) for x in nb}) <= 1:
            out.append(int(k))
    return out


def open_face_operator(
    sub_p: np.ndarray,
    sub_q: np.ndarray,
    area: float,
    centroid: np.ndarray,
    kinds: np.ndarray,
) -> np.ndarray:
    """Map open trace-minus-centre voltages to inward flux; condense insulation only."""
    opened = np.flatnonzero(kinds > 0)
    ins = np.flatnonzero(kinds == 0)
    return _open_faces(
        sub_p[None], sub_q[None], np.asarray([area]), centroid[None], opened[None], ins[None]
    )[0]


def _open_faces(
    p: np.ndarray,
    q: np.ndarray,
    areas: np.ndarray,
    centers: np.ndarray,
    opened: np.ndarray,
    ins: np.ndarray,
) -> np.ndarray:
    """Condense equal-size local systems, preserving each ring's edge order."""
    delta = q - p
    normals = np.stack((delta[..., 1], -delta[..., 0]), axis=-1)
    offsets = 0.5 * (p + q) - centers[:, None, :]
    area = areas[:, None, None]
    nt = normals.swapaxes(1, 2)
    proj = np.eye(p.shape[1]) - offsets @ (nt / area)
    penalty = 2.0 * np.sum(normals * normals, axis=2, keepdims=True) / area
    t_mat = normals @ nt / area + proj.swapaxes(1, 2) @ (penalty * proj)
    batch = np.arange(len(p))[:, None, None]
    oo = t_mat[batch, opened[:, :, None], opened[:, None, :]]
    if ins.shape[1]:
        oi = t_mat[batch, opened[:, :, None], ins[:, None, :]]
        ii = t_mat[batch, ins[:, :, None], ins[:, None, :]]
        io = t_mat[batch, ins[:, :, None], opened[:, None, :]]
        oo -= oi @ np.linalg.solve(ii, io)
    return oo


def _piece_operators(lay: _Layout, pieces: list, output: list) -> None:
    """Batch by dimensions only. Neither face permutation nor padding is needed."""
    check_solver_cancelled()
    ks, ps, qs, kinds, refs, weights, neighbors = zip(*pieces, strict=True)
    k = np.asarray(ks)
    kinds = np.asarray(kinds)
    count = len(k)
    opened = np.nonzero(kinds > 0)[1].reshape(count, -1)
    ins = np.nonzero(kinds == 0)[1].reshape(count, -1)
    t_eff = _open_faces(np.asarray(ps), np.asarray(qs), lay.areas[k], lay.centroids[k], opened, ins)
    # Map each opening to its external node, or to a full-cell half-face stub.
    batch = np.arange(count)[:, None]
    nodes = np.column_stack((lay.n_full + k, np.asarray(neighbors)))
    n_e = nodes.shape[1]
    ref = np.asarray(refs)[batch, opened]
    extra = np.asarray(weights)[batch, opened]
    full = kinds[batch, opened] == 1
    n_f = np.count_nonzero(full[0])
    # Columns 1..n_e-1 contain distinct neighbours in ascending node order.
    pos = 1 + (ref[:, :, None] == nodes[:, None, 1:]).argmax(axis=2)
    dest = np.where(full, n_e - 1 + full.cumsum(axis=1), pos)
    w = np.where(full, 1.0, extra)
    pmat = np.zeros((*opened.shape, n_e + n_f))
    pmat[:, :, 0] = -w
    pmat[batch, np.arange(opened.shape[1]), dest] = w
    mat = pmat.swapaxes(1, 2) @ t_eff @ pmat
    if n_f:
        i, j = np.nonzero(full)
        a, b, g = dest[i, j], pos[i, j], extra[i, j]
        mat[i, a, a] += g
        # Several stubs can reach the same full node. Accumulate in face order.
        np.add.at(mat, (i, b, b), g)
        mat[i, a, b] -= g
        mat[i, b, a] -= g
        mat = mat[:, :n_e, :n_e] - mat[:, :n_e, n_e:] @ np.linalg.solve(
            mat[:, n_e:, n_e:], mat[:, n_e:, :n_e]
        )
    mat = 0.5 * (mat + mat.swapaxes(1, 2))
    iu, iv = np.triu_indices(n_e, 1)
    w = -mat[:, iu, iv]
    scale = np.max(np.abs(mat.diagonal(axis1=1, axis2=2)), axis=1)
    keep = np.abs(w) > 1.0e-13 * np.maximum(scale[:, None], 1.0e-300)
    rows, edges = np.nonzero(keep)
    u, v = nodes[rows, iu[edges]], nodes[rows, iv[edges]]
    values, owners = w[rows, edges], nodes[rows, 0]
    first = 0
    for index, last in zip(ks, keep.sum(axis=1).cumsum(), strict=True):
        if first < last:
            output[index] = (u[first:last], v[first:last], values[first:last], owners[first:last])
        first = last


@sweep_threads.limit()
def discretize_layer_cut_cells(
    geom: BaseGeometry,
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
) -> LayerCutDiscretization:
    """Clip one layer's copper against the lattice and build the condensed cut operator."""
    ny, nx = len(y_coords_mm), len(x_coords_mm)
    x0 = float(x_coords_mm[0]) - 0.5 * dx_mm
    y0 = float(y_coords_mm[0]) - 0.5 * dy_mm
    cls = _Classifier(x0, y0, dx_mm, dy_mm, ny, nx)
    if geom is not None and not geom.is_empty:
        clipped = _as_polygonal(geom.intersection(box(x0, y0, x0 + nx * dx_mm, y0 + ny * dy_mm)))
        if not clipped.is_empty:
            cls.walk(clipped, 0, ny, 0, nx)
    full = cls.full
    for key in [k for k in cls.cut if full[k]]:
        del cls.cut[key]

    full_ids = np.full((ny, nx), -1, dtype=np.int64)
    n_full = int(np.count_nonzero(full))
    full_ids[full] = np.arange(n_full, dtype=np.int64)

    # Regular full-to-full faces.
    rx = full[:, :-1] & full[:, 1:]
    ry = full[:-1, :] & full[1:, :]
    reg_u = np.concatenate((full_ids[:, :-1][rx], full_ids[:-1, :][ry]))
    reg_v = np.concatenate((full_ids[:, 1:][rx], full_ids[1:, :][ry]))
    reg_axis = np.concatenate(
        (np.zeros(int(rx.sum()), dtype=np.int8), np.ones(int(ry.sum()), dtype=np.int8))
    )

    tol = 1.0e-9 * max(1.0, abs(x0) + nx * dx_mm, abs(y0) + ny * dy_mm)
    len_tol = 1.0e-9
    lay = _Layout(cls.cut, full, full_ids, x0, y0, dx_mm, dy_mm, tol)
    dropped = _redundant_slivers(lay, reg_u, reg_v, len_tol)
    if dropped:
        lay.drop(dropped)
    n_pieces = len(lay.polys)

    # Scatter batches back to piece order before concatenating the branch arrays.
    branches: list[tuple[np.ndarray, ...] | None] = [None] * n_pieces
    groups: dict[tuple[int, int, int, int], list] = {}
    open_u: list[int] = []
    open_v: list[int] = []
    open_f: list[float] = []
    open_lo: list[float] = []
    open_axis: list[int] = []
    global_neigh_cache: dict[tuple[int, int, int], list[tuple[float, float, int]]] = {}

    for k in range(n_pieces):
        if k % 256 == 0:
            check_solver_cancelled()
        node_k = n_full + k
        r, c = lay.rows[k], lay.cols[k]
        p, q, side = lay.piece_edges[k]
        xk0 = float(lay.centroids[k, 0])
        xk1 = float(lay.centroids[k, 1])
        sub_p: list[tuple[float, float]] = []
        sub_q: list[tuple[float, float]] = []
        kind: list[int] = []  # 0 insulated, 1 full neighbour, 2 cut neighbour
        ref: list[int] = []
        extra: list[float] = []  # stub factor (kind 1) or interpolation weight (kind 2)
        p_list = p.tolist()
        q_list = q.tolist()
        side_list = side.tolist()
        for pe, qe, s in zip(p_list, q_list, side_list, strict=True):
            if s < 0:
                sub_p.append((pe[0], pe[1]))
                sub_q.append((qe[0], qe[1]))
                kind.append(0)
                ref.append(-1)
                extra.append(0.0)
                continue
            nkey = (r, c, s)
            other_ivs = global_neigh_cache.get(nkey)
            if other_ivs is None:
                other_ivs = lay.neighbor_intervals(r, c, s)
                global_neigh_cache[nkey] = other_ivs
            axis = 1 if s < 2 else 0
            a, b = pe[axis], qe[axis]
            lo, hi = (a, b) if a <= b else (b, a)
            overlaps = _interval_overlaps(lo, hi, other_ivs, len_tol)
            if not overlaps:
                sub_p.append((pe[0], pe[1]))
                sub_q.append((qe[0], qe[1]))
                kind.append(0)
                ref.append(-1)
                extra.append(0.0)
                continue
            # Split [lo, hi] into open/insulated pieces, then restore edge direction.
            segments: list[tuple[float, float, int]] = []
            cursor = lo
            for s0, s1, node in overlaps:
                if s0 - cursor > len_tol:
                    segments.append((cursor, s0, -1))
                segments.append((s0 if s0 > cursor else cursor, s1, node))
                cursor = s1
            if hi - cursor > len_tol:
                segments.append((cursor, hi, -1))
            if a > b:
                segments = [(s1, s0, node) for s0, s1, node in reversed(segments)]
            fixed = pe[1 - axis]
            flow_h = dx_mm if s < 2 else dy_mm
            lattice_axis = 0 if s < 2 else 1
            for s0, s1, node in segments:
                if axis == 1:
                    start = (fixed, s0)
                    end = (fixed, s1)
                else:
                    start = (s0, fixed)
                    end = (s1, fixed)
                sub_p.append(start)
                sub_q.append(end)
                length = abs(s1 - s0)
                if node < 0:
                    kind.append(0)
                    ref.append(-1)
                    extra.append(0.0)
                    continue
                if node < n_full:
                    kind.append(1)
                    ref.append(node)
                    extra.append(2.0 * length / flow_h)
                    lo_node, hi_node = (node, node_k) if s in (0, 2) else (node_k, node)
                    open_u.append(lo_node)
                    open_v.append(hi_node)
                    open_f.append(length / flow_h)
                    open_axis.append(lattice_axis)
                    open_lo.append(s0 if s0 <= s1 else s1)
                else:
                    xo = lay.centroids[node - n_full]
                    dx_c = float(xo[0]) - xk0
                    dy_c = float(xo[1]) - xk1
                    dd = dx_c * dx_c + dy_c * dy_c
                    if dd > 1.0e-24:
                        mx = 0.5 * (start[0] + end[0]) - xk0
                        my = 0.5 * (start[1] + end[1]) - xk1
                        t = (mx * dx_c + my * dy_c) / dd
                        if t < 0.0:
                            t = 0.0
                        elif t > 1.0:
                            t = 1.0
                    else:
                        t = 0.5
                    kind.append(2)
                    ref.append(node)
                    # lambda = (1 - t) u_K + t u_K'  =>  lambda - u_K = t (u_K' - u_K)
                    extra.append(t)
                    if s in (1, 3):
                        open_u.append(node_k)
                        open_v.append(node)
                        open_f.append(length / flow_h)
                        open_axis.append(lattice_axis)
                        open_lo.append(s0 if s0 <= s1 else s1)
        n_open = len(kind) - kind.count(0)
        if not n_open:
            continue
        neighbors = sorted(set(ref) - {-1})
        shape = (len(kind), n_open, kind.count(1), len(neighbors))
        group = groups.setdefault(shape, [])
        group.append((k, sub_p, sub_q, kind, ref, extra, neighbors))
        # Bound the quadratic temporary arrays for finely tessellated arcs.
        if len(group) * len(kind) ** 2 >= 65536 or len(group) >= 512:
            _piece_operators(lay, group, branches)
            group.clear()

    for group in groups.values():
        if group:
            _piece_operators(lay, group, branches)
    ordered = [part for part in branches if part is not None]
    cut_u, cut_v, cut_w, cut_owner = zip(*ordered, strict=True) if ordered else ((), (), (), ())

    def cat(parts: tuple[np.ndarray, ...], dtype: type) -> np.ndarray:
        return np.concatenate(parts).astype(dtype) if parts else np.zeros(0, dtype=dtype)

    return LayerCutDiscretization(
        full=full,
        piece_rows=np.asarray(lay.rows, dtype=np.int64),
        piece_cols=np.asarray(lay.cols, dtype=np.int64),
        piece_areas_mm2=lay.areas,
        piece_centroids_mm=lay.centroids,
        piece_polygons=tuple(lay.polys),
        reg_u=reg_u.astype(np.int64),
        reg_v=reg_v.astype(np.int64),
        reg_axis=reg_axis,
        cut_u=cat(cut_u, np.int64),
        cut_v=cat(cut_v, np.int64),
        cut_w=cat(cut_w, np.float64),
        cut_owner=cat(cut_owner, np.int64),
        open_u=np.asarray(open_u, dtype=np.int64),
        open_v=np.asarray(open_v, dtype=np.int64),
        open_factor=np.asarray(open_f, dtype=np.float64),
        open_axis=np.asarray(open_axis, dtype=np.int8),
        open_lo_mm=np.asarray(open_lo, dtype=np.float64),
    )
