"""Cartesian cut-cell discretization of one copper layer with a hybrid mimetic face operator.

Each cell box is clipped against the layer's copper. Every positive-area connected piece of
copper inside a cell becomes its own node, so copper separated by a sub-cell moat is never
short-circuited. Full cells keep the classic two-point lattice stencil.

On every cut piece ``K`` the local hybrid mimetic matrix of ``docs/design/mesh-calibration.md``
section 1 is assembled on all boundary segments (unit sheet conductance)::

    T_K = N N^T / A_K + P^T W P,      S_K = [-1, I]^T T_K [-1, I]

Insulated segments carry zero flux and are condensed inside the piece. Face potentials on
openings towards a full cell are condensed exactly against the full cell's half-cell
conductance. Face potentials shared by two cut pieces are reconstructed from the two piece
potentials by projecting the opening midpoint on the centroid line, which keeps every node
physical, preserves linear fields to machine precision, and keeps the stencil local. The
symmetric, zero-row-sum local matrix is split into pairwise branches ``w_ab = -S_ab`` that may
be negative. The sum of one piece's branch powers is its non-negative local quadratic form,
so it is credited to that piece's cell.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import shapely
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from shapely.geometry import MultiPolygon, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.geometry.polygon import orient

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


def _clean_parts(geom: BaseGeometry, min_area: float) -> list[Polygon]:
    out = []
    for p in _polygon_parts(geom):
        if p.area < min_area:
            continue
        q = shapely.remove_repeated_points(p, 1.0e-10)
        if isinstance(q, Polygon) and not q.is_empty and q.area >= min_area:
            out.append(orient(q, sign=1.0))
    return out


class _Classifier:
    """Recursive bisection: empty and fully covered blocks never reach per-cell clipping."""

    def __init__(self, x0: float, y0: float, dx: float, dy: float, ny: int, nx: int) -> None:
        self.x0, self.y0, self.dx, self.dy = x0, y0, dx, dy
        self.full = np.zeros((ny, nx), dtype=bool)
        self.cut: dict[tuple[int, int], list[Polygon]] = {}
        self.min_area = PIECE_AREA_TOL * dx * dy

    def _box(self, r0: int, r1: int, c0: int, c1: int) -> Polygon:
        return box(
            self.x0 + c0 * self.dx,
            self.y0 + r0 * self.dy,
            self.x0 + c1 * self.dx,
            self.y0 + r1 * self.dy,
        )

    def walk(self, geom: BaseGeometry, r0: int, r1: int, c0: int, c1: int) -> None:
        stack = [(geom, r0, r1, c0, c1)]
        while stack:
            g, a0, a1, b0, b1 = stack.pop()
            if g.is_empty:
                continue
            n_cells = (a1 - a0) * (b1 - b0)
            if g.area >= n_cells * self.dx * self.dy * (1.0 - _FULL_TOL):
                self.full[a0:a1, b0:b1] = True
                continue
            if n_cells <= _LEAF_CELLS:
                self._leaf(g, a0, a1, b0, b1)
                continue
            if (b1 - b0) >= (a1 - a0):
                bm = (b0 + b1) // 2
                halves = ((a0, a1, b0, bm), (a0, a1, bm, b1))
            else:
                am = (a0 + a1) // 2
                halves = ((a0, am, b0, b1), (am, a1, b0, b1))
            for h in halves:
                sub = _as_polygonal(g.intersection(self._box(*h)))
                if not sub.is_empty:
                    stack.append((sub, *h))

    def _leaf(self, g: BaseGeometry, r0: int, r1: int, c0: int, c1: int) -> None:
        rr, cc = np.meshgrid(np.arange(r0, r1), np.arange(c0, c1), indexing="ij")
        rr, cc = rr.ravel(), cc.ravel()
        boxes = shapely.box(
            self.x0 + cc * self.dx,
            self.y0 + rr * self.dy,
            self.x0 + (cc + 1) * self.dx,
            self.y0 + (rr + 1) * self.dy,
        )
        shapely.prepare(g)
        covered = shapely.covers(g, boxes)
        self.full[rr[covered], cc[covered]] = True
        touch = (~covered) & shapely.intersects(g, boxes)
        if not np.any(touch):
            return
        clipped = shapely.intersection(g, boxes[touch])
        cell_area = self.dx * self.dy
        for r, c, piece in zip(rr[touch], cc[touch], clipped, strict=True):
            parts = _clean_parts(piece, self.min_area)
            if not parts:
                continue
            if len(parts) == 1 and parts[0].area >= cell_area * (1.0 - _FULL_TOL):
                self.full[r, c] = True
                continue
            self.cut[(int(r), int(c))] = parts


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
            for p in sorted(cut[key], key=lambda q: -q.area):
                ids.append(n_full + len(self.polys))
                self.rows.append(key[0])
                self.cols.append(key[1])
                self.polys.append(p)
            self.cell_pieces[key] = ids
        self.areas = np.array([p.area for p in self.polys], dtype=np.float64)
        self.centroids = (
            np.array([p.centroid.coords[0] for p in self.polys], dtype=np.float64)
            if self.polys
            else np.zeros((0, 2))
        )
        self.piece_edges: list[tuple[np.ndarray, np.ndarray, np.ndarray]] = []
        self.side_intervals: list[list[list[tuple[float, float]]]] = []
        for k, poly in enumerate(self.polys):
            r, c = self.rows[k], self.cols[k]
            xl, xh = x0 + c * dx, x0 + (c + 1) * dx
            yl, yh = y0 + r * dy, y0 + (r + 1) * dy
            p, q = _ring_edges(poly)
            side = np.full(len(p), -1, dtype=np.int8)
            side[(np.abs(p[:, 0] - xl) < tol) & (np.abs(q[:, 0] - xl) < tol)] = 0
            side[(np.abs(p[:, 0] - xh) < tol) & (np.abs(q[:, 0] - xh) < tol)] = 1
            side[(np.abs(p[:, 1] - yl) < tol) & (np.abs(q[:, 1] - yl) < tol)] = 2
            side[(np.abs(p[:, 1] - yh) < tol) & (np.abs(q[:, 1] - yh) < tol)] = 3
            self.piece_edges.append((p, q, side))
            ivs: list[list[tuple[float, float]]] = [[], [], [], []]
            for s in range(4):
                axis = 1 if s < 2 else 0
                for a, b in zip(p[side == s, axis], q[side == s, axis], strict=True):
                    ivs[s].append((min(a, b), max(a, b)))
            self.side_intervals.append(ivs)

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
    delta = sub_q - sub_p
    normals = np.column_stack((delta[:, 1], -delta[:, 0]))  # outward, includes length
    offsets = 0.5 * (sub_p + sub_q) - centroid
    grad = normals.T / area
    m = len(sub_p)
    proj = np.eye(m) - offsets @ grad
    penalty = 2.0 * np.sum(normals * normals, axis=1) / area
    t_mat = normals @ normals.T / area + proj.T @ (penalty[:, None] * proj)
    opened = np.flatnonzero(kinds > 0)
    ins = np.flatnonzero(kinds == 0)
    t_eff = t_mat[np.ix_(opened, opened)]
    if len(ins):
        t_eff = t_eff - t_mat[np.ix_(opened, ins)] @ np.linalg.solve(
            t_mat[np.ix_(ins, ins)], t_mat[np.ix_(ins, opened)]
        )
    return t_eff


def _piece_operator(
    sub_p: np.ndarray,
    sub_q: np.ndarray,
    area: float,
    centroid: np.ndarray,
    kinds: np.ndarray,
    refs: list[int],
    extra: list[float],
    node_k: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Condensed symmetric zero-row-sum matrix of one piece on its external nodes."""
    opened = np.flatnonzero(kinds > 0)
    t_eff = open_face_operator(sub_p, sub_q, area, centroid, kinds)
    ext_nodes = [node_k] + sorted({refs[j] for j in opened})
    ext_pos = {nd: i for i, nd in enumerate(ext_nodes)}
    n_e = len(ext_nodes)
    full_faces = [i for i, j in enumerate(opened) if kinds[j] == 1]
    n_f = len(full_faces)
    pmat = np.zeros((len(opened), n_e + n_f))
    face_pos = {i: n_e + f for f, i in enumerate(full_faces)}
    for i, j in enumerate(opened):
        if kinds[j] == 2:
            w = extra[j]
            pmat[i, ext_pos[refs[j]]] += w
            pmat[i, 0] -= w
        else:
            pmat[i, face_pos[i]] = 1.0
            pmat[i, 0] -= 1.0
    mat = pmat.T @ t_eff @ pmat
    for i in full_faces:
        j = opened[i]
        g = extra[j]
        a_i, b_i = face_pos[i], ext_pos[refs[j]]
        mat[a_i, a_i] += g
        mat[b_i, b_i] += g
        mat[a_i, b_i] -= g
        mat[b_i, a_i] -= g
    if n_f:
        mat = mat[:n_e, :n_e] - mat[:n_e, n_e:] @ np.linalg.solve(mat[n_e:, n_e:], mat[n_e:, :n_e])
    mat = 0.5 * (mat + mat.T)
    return np.asarray(ext_nodes, dtype=np.int64), mat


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
        for k in sorted(dropped, reverse=True):
            key = (lay.rows[k], lay.cols[k])
            remaining = [p for p in cls.cut[key] if p is not lay.polys[k]]
            if remaining:
                cls.cut[key] = remaining
            else:
                del cls.cut[key]
        lay = _Layout(cls.cut, full, full_ids, x0, y0, dx_mm, dy_mm, tol)
    n_pieces = len(lay.polys)

    cut_u: list[np.ndarray] = []
    cut_v: list[np.ndarray] = []
    cut_w: list[np.ndarray] = []
    cut_owner: list[np.ndarray] = []
    open_u: list[int] = []
    open_v: list[int] = []
    open_f: list[float] = []
    open_lo: list[float] = []
    open_axis: list[int] = []

    for k in range(n_pieces):
        node_k = n_full + k
        r, c = lay.rows[k], lay.cols[k]
        p, q, side = lay.piece_edges[k]
        xk = lay.centroids[k]
        sub_p: list[np.ndarray] = []
        sub_q: list[np.ndarray] = []
        kind: list[int] = []  # 0 insulated, 1 full neighbour, 2 cut neighbour
        ref: list[int] = []
        extra: list[float] = []  # stub factor (kind 1) or interpolation weight (kind 2)
        neigh_cache: dict[int, list[tuple[float, float, int]]] = {}
        for e in range(len(p)):
            s = int(side[e])
            if s < 0:
                sub_p.append(p[e])
                sub_q.append(q[e])
                kind.append(0)
                ref.append(-1)
                extra.append(0.0)
                continue
            if s not in neigh_cache:
                neigh_cache[s] = lay.neighbor_intervals(r, c, s)
            axis = 1 if s < 2 else 0
            a, b = float(p[e, axis]), float(q[e, axis])
            lo, hi = min(a, b), max(a, b)
            overlaps = _interval_overlaps(lo, hi, neigh_cache[s], len_tol)
            # Split [lo, hi] into open/insulated pieces, then restore edge direction.
            segments: list[tuple[float, float, int]] = []
            cursor = lo
            for s0, s1, node in overlaps:
                if s0 - cursor > len_tol:
                    segments.append((cursor, s0, -1))
                segments.append((max(s0, cursor), s1, node))
                cursor = s1
            if hi - cursor > len_tol:
                segments.append((cursor, hi, -1))
            if a > b:
                segments = [(s1, s0, node) for s0, s1, node in reversed(segments)]
            fixed = float(p[e, 1 - axis])
            for s0, s1, node in segments:
                start = np.empty(2)
                end = np.empty(2)
                start[axis], start[1 - axis] = s0, fixed
                end[axis], end[1 - axis] = s1, fixed
                sub_p.append(start)
                sub_q.append(end)
                length = abs(s1 - s0)
                if node < 0:
                    kind.append(0)
                    ref.append(-1)
                    extra.append(0.0)
                    continue
                flow_h = dx_mm if s < 2 else dy_mm
                lattice_axis = 0 if s < 2 else 1
                if node < n_full:
                    kind.append(1)
                    ref.append(node)
                    extra.append(2.0 * length / flow_h)
                    lo_node, hi_node = (node, node_k) if s in (0, 2) else (node_k, node)
                    open_u.append(lo_node)
                    open_v.append(hi_node)
                    open_f.append(length / flow_h)
                    open_axis.append(lattice_axis)
                    open_lo.append(min(s0, s1))
                else:
                    xo = lay.centroids[node - n_full]
                    mid = 0.5 * (start + end)
                    d = xo - xk
                    dd = float(d @ d)
                    t = float((mid - xk) @ d / dd) if dd > 1.0e-24 else 0.5
                    t = min(max(t, 0.0), 1.0)
                    kind.append(2)
                    ref.append(node)
                    # lambda = (1 - t) u_K + t u_K'  =>  lambda - u_K = t (u_K' - u_K)
                    extra.append(t)
                    if s in (1, 3):
                        open_u.append(node_k)
                        open_v.append(node)
                        open_f.append(length / flow_h)
                        open_axis.append(lattice_axis)
                        open_lo.append(min(s0, s1))
        kinds = np.asarray(kind, dtype=np.int8)
        if not np.any(kinds > 0):
            continue
        nodes, mat = _piece_operator(
            np.asarray(sub_p),
            np.asarray(sub_q),
            float(lay.areas[k]),
            xk,
            kinds,
            ref,
            extra,
            node_k,
        )
        n_e = len(nodes)
        iu, iv = np.triu_indices(n_e, 1)
        w = -mat[iu, iv]
        scale = float(np.max(np.abs(np.diag(mat)))) if n_e else 0.0
        keep = np.abs(w) > 1.0e-13 * max(scale, 1.0e-300)
        if not np.any(keep):
            continue
        cut_u.append(nodes[iu[keep]])
        cut_v.append(nodes[iv[keep]])
        cut_w.append(w[keep])
        cut_owner.append(np.full(int(keep.sum()), node_k, dtype=np.int64))

    def cat(parts: list[np.ndarray], dtype: type) -> np.ndarray:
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
