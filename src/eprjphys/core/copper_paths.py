"""Local 3-D copper centreline graph used by the deterministic intent draft.

Only drilled contacts can change layer. Fills contribute visibility edges inside
their *filled* rings, not the outline of a pour request. The graph is independent
of the coarser DC mesh, and a failure to find a path never implies a short.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections import defaultdict
from heapq import heappop, heappush
from itertools import combinations

import numpy as np

from .ir import copper_layer_z_mm
from .power_components import supply_contacts


def _node(x, y, layer):
    return (round(x, 7), round(y, 7), layer)


def _crossing(p, q, a, b):
    """Parameter on p-q where two segments meet. Ignore collinear overlap."""
    return _crossing_xy(p[0], p[1], q[0], q[1], a[0], a[1], b[0], b[1])


def _at(p, q, t):
    return _node(p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t, p[2])


def _crossing_xy(px, py, qx, qy, ax, ay, bx, by):
    """Parameter on p-q where two 2D segments meet. Ignore collinear overlap."""
    x, y = qx - px, qy - py
    u, v = bx - ax, by - ay
    det = x * v - y * u
    if abs(det) < 1e-12:
        return None
    dx, dy = ax - px, ay - py
    t = (dx * v - dy * u) / det
    if -1e-8 <= t <= 1 + 1e-8:
        s = (dx * y - dy * x) / det
        if -1e-8 <= s <= 1 + 1e-8:
            return 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    return None


_BOARD_INDEX_CACHE: tuple | None = None


def _poly_ext_bbox(poly) -> tuple[float, float, float, float] | None:
    ext = poly.exterior_mm
    if len(ext) < 3:
        return None
    xs = [pt[0] for pt in ext]
    ys = [pt[1] for pt in ext]
    return (min(xs), min(ys), max(xs), max(ys))


def _compile_poly(poly, ext_bbox: tuple[float, float, float, float]):
    """Flatten all valid rings of a CopperPolygon into contiguous NumPy edge arrays once."""
    ext = poly.exterior_mm
    p_parts: list[np.ndarray] = []
    q_parts: list[np.ndarray] = []
    hole_flags: list[np.ndarray] = []
    rx0_parts: list[np.ndarray] = []
    ry0_parts: list[np.ndarray] = []
    rx1_parts: list[np.ndarray] = []
    ry1_parts: list[np.ndarray] = []

    for is_hole, ring in enumerate((ext, *poly.holes_mm)):
        if len(ring) < 3:
            continue
        arr = np.round(np.asarray(ring, dtype=np.float64), 7)
        if not is_hole:
            rx0, ry0, rx1, ry1 = ext_bbox
        else:
            rx0, ry0 = float(arr[:, 0].min()), float(arr[:, 1].min())
            rx1, ry1 = float(arr[:, 0].max()), float(arr[:, 1].max())
        diff_prev = np.ones(len(arr), dtype=bool)
        diff_prev[1:] = (arr[1:, 0] != arr[:-1, 0]) | (arr[1:, 1] != arr[:-1, 1])
        dedup = arr[diff_prev]
        if len(dedup) > 1 and dedup[0, 0] == dedup[-1, 0] and dedup[0, 1] == dedup[-1, 1]:
            dedup = dedup[:-1]
        m = len(dedup)
        if m < 2:
            continue
        p_seg = np.roll(dedup, 1, axis=0)
        p_parts.append(p_seg)
        q_parts.append(dedup)
        hole_flags.append(np.full(m, is_hole > 0, dtype=bool))
        rx0_parts.append(np.full(m, rx0, dtype=np.float64))
        ry0_parts.append(np.full(m, ry0, dtype=np.float64))
        rx1_parts.append(np.full(m, rx1, dtype=np.float64))
        ry1_parts.append(np.full(m, ry1, dtype=np.float64))

    if not p_parts:
        return None
    p_all = np.ascontiguousarray(np.concatenate(p_parts, axis=0))
    q_all = np.ascontiguousarray(np.concatenate(q_parts, axis=0))
    return (
        ext_bbox,
        p_all,
        q_all,
        np.concatenate(hole_flags),
        np.concatenate(rx0_parts),
        np.concatenate(ry0_parts),
        np.concatenate(rx1_parts),
        np.concatenate(ry1_parts),
        np.minimum(p_all[:, 0], q_all[:, 0]),
        np.maximum(p_all[:, 0], q_all[:, 0]),
        np.minimum(p_all[:, 1], q_all[:, 1]),
        np.maximum(p_all[:, 1], q_all[:, 1]),
    )


def _build_2d_csr_bins(
    ix0: np.ndarray, ix1: np.ndarray, iy0: np.ndarray, iy1: np.ndarray, nx_bins: int, ny_bins: int
) -> tuple[np.ndarray | None, np.ndarray | None]:
    nx_span = ix1 - ix0 + 1
    ny_span = iy1 - iy0 + 1
    counts = nx_span * ny_span
    ends = np.cumsum(counts)
    total = int(ends[-1])
    if total == 0 or total > 500_000:
        return None, None
    flat = np.arange(total, dtype=np.intp)
    which = np.searchsorted(ends, flat, side="right")
    local = flat - ends[which] + counts[which]
    w_nx = nx_span[which]
    dy_i, dx_i = np.divmod(local, w_nx)
    cells = (iy0[which] + dy_i) * nx_bins + (ix0[which] + dx_i)
    n_cells = nx_bins * ny_bins
    order = np.argsort(cells, kind="stable")
    edges_sorted = which[order]
    cell_counts = np.bincount(cells[order], minlength=n_cells)
    ptr = np.empty(n_cells + 1, dtype=np.intp)
    ptr[0] = 0
    np.cumsum(cell_counts, out=ptr[1:])
    return ptr, edges_sorted


def _board_net_index(board):
    """Single-entry board index reused across consecutive CopperPaths queries on the same PCB."""
    global _BOARD_INDEX_CACHE
    stamp = (
        id(board),
        id(board.pads),
        len(board.pads),
        id(board.pads[0]) if board.pads else 0,
        id(board.pads[-1]) if board.pads else 0,
        id(board.vias),
        len(board.vias),
        id(board.vias[0]) if board.vias else 0,
        id(board.vias[-1]) if board.vias else 0,
        id(board.traces),
        len(board.traces),
        id(board.polygons),
        len(board.polygons),
        id(board.polygons[0]) if board.polygons else 0,
    )
    if _BOARD_INDEX_CACHE is not None and _BOARD_INDEX_CACHE[0] == stamp:
        return _BOARD_INDEX_CACHE[1]

    contacts = supply_contacts(board)
    z = copper_layer_z_mm(board)
    pads_by_net = defaultdict(list)
    for p in board.pads:
        if p.net:
            pads_by_net[p.net].append(p)
    vias_by_net = defaultdict(list)
    for v in board.vias:
        if v.net:
            vias_by_net[v.net].append(v)
    traces_by_net = defaultdict(list)
    for t in board.traces:
        if t.net and t.width_mm > 0:
            traces_by_net[t.net].append(t)
    polys_by_net_layer = defaultdict(list)
    for poly in board.polygons:
        if poly.net:
            eb = _poly_ext_bbox(poly)
            if eb is not None:
                polys_by_net_layer[poly.net, poly.layer].append((poly, eb))
    compiled_polys: dict[int, tuple | None] = {}
    region_graphs: dict[str, list] = defaultdict(list)

    payload = (
        contacts,
        z,
        pads_by_net,
        vias_by_net,
        traces_by_net,
        polys_by_net_layer,
        compiled_polys,
        region_graphs,
    )
    _BOARD_INDEX_CACHE = (stamp, payload)
    return payload


class _Fill:
    """2D-binned vectorized even-odd scanline and segment-visibility test."""

    def __init__(
        self,
        poly,
        clip_box: tuple[float, float, float, float] | None = None,
        *,
        _ext_bbox: tuple[float, float, float, float] | None = None,
        _compiled_cache: dict[int, tuple | None] | None = None,
    ):
        self.corners: set[tuple[float, float, str]] = set()
        self.layer = poly.layer
        self.bbox = (0.0, 0.0, -1.0, -1.0)
        self.has_edges = False
        self._vis_cache: dict[tuple, bool] = {}

        eb = _ext_bbox if _ext_bbox is not None else _poly_ext_bbox(poly)
        if eb is None:
            return
        ext_x0, ext_y0, ext_x1, ext_y1 = eb
        self._ext_bbox = eb
        if clip_box is not None:
            bx0, by0, bx1, by1 = clip_box
            cx0, cy0, cx1, cy1 = bx0 - 2.0, by0 - 2.0, bx1 + 2.0, by1 + 2.0
            if ext_x1 < cx0 or ext_x0 > cx1 or ext_y1 < cy0 or ext_y0 > cy1:
                return
            self.bbox = (max(ext_x0, cx0), max(ext_y0, cy0), min(ext_x1, cx1), min(ext_y1, cy1))
        else:
            bx0 = by0 = cx0 = cy0 = -math.inf
            bx1 = by1 = cx1 = cy1 = math.inf
            self.bbox = (ext_x0, ext_y0, ext_x1, ext_y1)

        if _compiled_cache is not None:
            pid = id(poly)
            if pid in _compiled_cache:
                compiled = _compiled_cache[pid]
            else:
                compiled = _compiled_cache[pid] = _compile_poly(poly, eb)
        else:
            compiled = _compile_poly(poly, eb)
        if compiled is None:
            return
        (
            _,
            p_raw,
            q_raw,
            is_hole,
            rx0,
            ry0,
            rx1,
            ry1,
            x_lo_raw,
            x_hi_raw,
            y_lo_raw,
            y_hi_raw,
        ) = compiled

        if clip_box is not None:
            in_box = (
                (p_raw[:, 0] >= bx0)
                & (p_raw[:, 0] <= bx1)
                & (p_raw[:, 1] >= by0)
                & (p_raw[:, 1] <= by1)
            )
            if np.any(in_box):
                layer = self.layer
                self.corners = {(float(vx), float(vy), layer) for vx, vy in p_raw[in_box].tolist()}
            keep = (
                (y_hi_raw >= cy0)
                & (y_lo_raw <= cy1)
                & (x_hi_raw >= cx0)
                & (~is_hole | ((rx0 <= cx1) & (rx1 >= cx0) & (ry1 >= cy0) & (ry0 <= cy1)))
            )
            if not np.any(keep):
                return
            p_all = p_raw[keep]
            q_all = q_raw[keep]
            is_hole_kept = is_hole[keep]
            rx0_kept = rx0[keep]
            self._x_lo = x_lo_raw[keep]
            self._x_hi = x_hi_raw[keep]
            self._y_lo = y_lo_raw[keep]
            self._y_hi = y_hi_raw[keep]
        else:
            layer = self.layer
            self.corners = {(float(vx), float(vy), layer) for vx, vy in p_raw.tolist()}
            p_all = p_raw
            q_all = q_raw
            is_hole_kept = is_hole
            rx0_kept = rx0
            self._x_lo = x_lo_raw
            self._x_hi = x_hi_raw
            self._y_lo = y_lo_raw
            self._y_hi = y_hi_raw

        self._x1 = np.ascontiguousarray(p_all[:, 0])
        self._y1 = np.ascontiguousarray(p_all[:, 1])
        self._x2 = np.ascontiguousarray(q_all[:, 0])
        self._y2 = np.ascontiguousarray(q_all[:, 1])
        self._dx = self._x2 - self._x1
        self._dy = self._y2 - self._y1
        m = len(self._x1)
        self.has_edges = m > 0
        self._ext_y_ptr: np.ndarray | None = None
        self._hole_grid_ptr: np.ndarray | None = None
        self._cut_grid_ptr: np.ndarray | None = None
        if m < 24:
            return

        bx0_b, by0_b, bx1_b, by1_b = (
            float(self.bbox[0]),
            float(self.bbox[1]),
            float(self.bbox[2]),
            float(self.bbox[3]),
        )
        span_x = max(0.5, bx1_b - bx0_b)
        span_y = max(0.5, by1_b - by0_b)

        # 1a. Fine 1D Y-bins for exterior ring edges (avoids replicating exterior across X-bins).
        ext_ids = np.flatnonzero(~is_hole_kept)
        n_ey = min(256, max(4, int(math.ceil(span_y / 0.25))))
        self._n_ey = n_ey
        self._bin_x0 = bx0_b
        self._bin_y0 = by0_b
        self._ext_inv_hy = n_ey / span_y
        if len(ext_ids):
            ey0 = np.clip(
                np.floor((self._y_lo[ext_ids] - 1e-8 - by0_b) * self._ext_inv_hy).astype(np.intp),
                0,
                n_ey - 1,
            )
            ey1 = np.clip(
                np.floor((self._y_hi[ext_ids] + 1e-8 - by0_b) * self._ext_inv_hy).astype(np.intp),
                0,
                n_ey - 1,
            )
            ecounts = ey1 - ey0 + 1
            eends = np.cumsum(ecounts)
            etot = int(eends[-1])
            eflat = np.arange(etot, dtype=np.intp)
            ewhich = np.searchsorted(eends, eflat, side="right")
            ebins = ey0[ewhich] + (eflat - eends[ewhich] + ecounts[ewhich])
            eorder = np.argsort(ebins, kind="stable")
            self._ext_y_edges = ext_ids[ewhich[eorder]]
            ebcnt = np.bincount(ebins[eorder], minlength=n_ey)
            self._ext_y_ptr = np.empty(n_ey + 1, dtype=np.intp)
            self._ext_y_ptr[0] = 0
            np.cumsum(ebcnt, out=self._ext_y_ptr[1:])
        else:
            self._ext_y_edges = np.empty(0, dtype=np.intp)
            self._ext_y_ptr = np.zeros(n_ey + 1, dtype=np.intp)

        # 1b. 2D CSR grid for hole edges using [rx0, x_hi] x [y_lo, y_hi] (closed-ring parity).
        nx_bins = min(64, max(2, int(math.ceil(span_x / 1.25))))
        ny_bins = min(64, max(2, int(math.ceil(span_y / 1.25))))
        self._nx_bins = nx_bins
        self._ny_bins = ny_bins
        self._bin_inv_hx = nx_bins / span_x
        self._bin_inv_hy = ny_bins / span_y

        hole_ids = np.flatnonzero(is_hole_kept)
        if len(hole_ids):
            hy0 = np.clip(
                np.floor((self._y_lo[hole_ids] - 1e-8 - by0_b) * self._bin_inv_hy).astype(np.intp),
                0,
                ny_bins - 1,
            )
            hy1 = np.clip(
                np.floor((self._y_hi[hole_ids] + 1e-8 - by0_b) * self._bin_inv_hy).astype(np.intp),
                0,
                ny_bins - 1,
            )
            hx1 = np.clip(
                np.floor((self._x_hi[hole_ids] + 1e-8 - bx0_b) * self._bin_inv_hx).astype(np.intp),
                0,
                nx_bins - 1,
            )
            hx0 = np.clip(
                np.floor((rx0_kept[hole_ids] - 1e-8 - bx0_b) * self._bin_inv_hx).astype(np.intp),
                0,
                nx_bins - 1,
            )
            hx0 = np.minimum(hx0, hx1)
            h_ptr, h_loc = _build_2d_csr_bins(hx0, hx1, hy0, hy1, nx_bins, ny_bins)
            if h_ptr is not None and h_loc is not None:
                self._hole_grid_ptr = h_ptr
                self._hole_grid_edges = hole_ids[h_loc]

        # 2. 2D CSR grid for segment intersections using [x_lo, x_hi] x [y_lo, y_hi].
        iy0 = np.clip(
            np.floor((self._y_lo - 1e-8 - by0_b) * self._bin_inv_hy).astype(np.intp),
            0,
            ny_bins - 1,
        )
        iy1 = np.clip(
            np.floor((self._y_hi + 1e-8 - by0_b) * self._bin_inv_hy).astype(np.intp),
            0,
            ny_bins - 1,
        )
        ix1 = np.clip(
            np.floor((self._x_hi + 1e-8 - bx0_b) * self._bin_inv_hx).astype(np.intp),
            0,
            nx_bins - 1,
        )
        cut_ix0 = np.clip(
            np.floor((self._x_lo - 1e-8 - bx0_b) * self._bin_inv_hx).astype(np.intp),
            0,
            nx_bins - 1,
        )
        cut_ix0 = np.minimum(cut_ix0, ix1)
        self._cut_grid_ptr, self._cut_grid_edges = _build_2d_csr_bins(
            cut_ix0, ix1, iy0, iy1, nx_bins, ny_bins
        )

    def _accum_point_edges(
        self,
        px_all: np.ndarray,
        py_all: np.ndarray,
        act_q: np.ndarray,
        starts: np.ndarray,
        counts: np.ndarray,
        edge_table: np.ndarray,
        out: np.ndarray,
        parity: np.ndarray,
    ) -> None:
        nz = np.flatnonzero(counts > 0)
        if not len(nz):
            return
        x1, y1, y2 = self._x1, self._y1, self._y2
        dx, dy = self._dx, self._dy
        x_lo, x_hi, y_lo, y_hi = self._x_lo, self._x_hi, self._y_lo, self._y_hi
        n = len(out)
        q_nz = act_q[nz]
        s_nz = starts[nz]
        c_nz = counts[nz]
        ends = np.cumsum(c_nz)
        total = int(ends[-1])
        step = 262_144
        for st in range(0, total, step):
            flat = np.arange(st, min(total, st + step), dtype=np.intp)
            which = np.searchsorted(ends, flat, side="right")
            qi = q_nz[which]
            ei = edge_table[s_nz[which] + (flat - ends[which] + c_nz[which])]
            px = px_all[qi]
            py = py_all[qi]
            in_2d = (
                (y_lo[ei] - 1e-9 <= py)
                & (py <= y_hi[ei] + 1e-9)
                & (x_lo[ei] - 1e-9 <= px)
                & (px <= x_hi[ei] + 1e-9)
            )
            if np.any(in_2d):
                bi = np.flatnonzero(in_2d)
                b_qi = qi[bi]
                b_ei = ei[bi]
                col = (
                    np.abs(
                        (px_all[b_qi] - x1[b_ei]) * dy[b_ei]
                        - (py_all[b_qi] - y1[b_ei]) * dx[b_ei]
                    )
                    < 1e-9
                )
                if np.any(col):
                    out[b_qi[col]] = True
            strad = (y1[ei] > py) != (y2[ei] > py)
            if np.any(strad):
                si = np.flatnonzero(strad)
                s_qi = qi[si]
                s_ei = ei[si]
                cross = (
                    px_all[s_qi]
                    < x1[s_ei] + (py_all[s_qi] - y1[s_ei]) * dx[s_ei] / dy[s_ei]
                )
                if np.any(cross):
                    parity += np.bincount(s_qi[cross], minlength=n)

    def contains_batch(self, xy: np.ndarray) -> np.ndarray:
        n = len(xy)
        if n == 0 or not self.has_edges:
            return np.zeros(n, dtype=bool)
        px_all = xy[:, 0]
        py_all = xy[:, 1]
        ext_x0, ext_y0, ext_x1, ext_y1 = self._ext_bbox
        in_ext = (
            (px_all >= ext_x0 - 1e-9)
            & (px_all <= ext_x1 + 1e-9)
            & (py_all >= ext_y0 - 1e-9)
            & (py_all <= ext_y1 + 1e-9)
        )
        if not np.any(in_ext):
            return np.zeros(n, dtype=bool)

        if self._ext_y_ptr is None:
            x1, y1, y2 = self._x1, self._y1, self._y2
            dx, dy = self._dx, self._dy
            x_lo, x_hi, y_lo, y_hi = self._x_lo, self._x_hi, self._y_lo, self._y_hi
            px = px_all[:, None]
            py = py_all[:, None]
            in_2d = (
                (y_lo - 1e-9 <= py)
                & (py <= y_hi + 1e-9)
                & (x_lo - 1e-9 <= px)
                & (px <= x_hi + 1e-9)
            )
            out = np.zeros(n, dtype=bool)
            ri, ei = np.nonzero(in_2d)
            if len(ri):
                col = (
                    np.abs((px_all[ri] - x1[ei]) * dy[ei] - (py_all[ri] - y1[ei]) * dx[ei])
                    < 1e-9
                )
                if np.any(col):
                    out[ri[col]] = True
            sr, se = np.nonzero((y1 > py) != (y2 > py))
            if len(sr):
                cross = px_all[sr] < x1[se] + (py_all[sr] - y1[se]) * dx[se] / dy[se]
                if np.any(cross):
                    out |= (np.bincount(sr[cross], minlength=n) & 1) == 1
            return out

        act_q = np.flatnonzero(in_ext)
        out = np.zeros(n, dtype=bool)
        parity = np.zeros(n, dtype=np.intp)

        ey = np.clip(
            np.floor((py_all[act_q] - self._bin_y0) * self._ext_inv_hy).astype(np.intp),
            0,
            self._n_ey - 1,
        )
        e_starts = self._ext_y_ptr[ey]
        e_counts = self._ext_y_ptr[ey + 1] - e_starts
        self._accum_point_edges(
            px_all, py_all, act_q, e_starts, e_counts, self._ext_y_edges, out, parity
        )

        if self._hole_grid_ptr is not None:
            bx = np.clip(
                np.floor((px_all[act_q] - self._bin_x0) * self._bin_inv_hx).astype(np.intp),
                0,
                self._nx_bins - 1,
            )
            by = np.clip(
                np.floor((py_all[act_q] - self._bin_y0) * self._bin_inv_hy).astype(np.intp),
                0,
                self._ny_bins - 1,
            )
            cells = by * self._nx_bins + bx
            h_starts = self._hole_grid_ptr[cells]
            h_counts = self._hole_grid_ptr[cells + 1] - h_starts
            self._accum_point_edges(
                px_all, py_all, act_q, h_starts, h_counts, self._hole_grid_edges, out, parity
            )

        out |= (parity & 1) == 1
        return out

    def contains_xy(self, x: float, y: float) -> bool:
        return bool(self.contains_batch(np.array([[x, y]], dtype=np.float64))[0])

    def contains(self, p):
        return self.contains_xy(p[0], p[1])

    def _cuts_sparse(self, p_xy: np.ndarray, q_xy: np.ndarray) -> dict[int, set[float]]:
        """Return only segments that actually intersect at least one polygon edge."""
        n = len(p_xy)
        hits: dict[int, set[float]] = {}
        if n == 0 or not self.has_edges:
            return hits
        sx0 = np.minimum(p_xy[:, 0], q_xy[:, 0])
        sx1 = np.maximum(p_xy[:, 0], q_xy[:, 0])
        sy0 = np.minimum(p_xy[:, 1], q_xy[:, 1])
        sy1 = np.maximum(p_xy[:, 1], q_xy[:, 1])

        ex1 = self._x1
        ey1 = self._y1
        eu = self._dx
        ev = self._dy
        ex_lo = self._x_lo
        ex_hi = self._x_hi
        ey_lo = self._y_lo
        ey_hi = self._y_hi

        if self._cut_grid_ptr is None:
            ov = (
                (ex_hi >= sx0[:, None])
                & (ex_lo <= sx1[:, None])
                & (ey_hi >= sy0[:, None])
                & (ey_lo <= sy1[:, None])
            )
            si, ei = np.nonzero(ov)
            if not len(si):
                return hits
            dx_s = q_xy[si, 0] - p_xy[si, 0]
            dy_s = q_xy[si, 1] - p_xy[si, 1]
            u = eu[ei]
            v = ev[ei]
            det = dx_s * v - dy_s * u
            nz_d = np.abs(det) >= 1e-12
            if not np.any(nz_d):
                return hits
            si = si[nz_d]
            ei = ei[nz_d]
            dx_s = dx_s[nz_d]
            dy_s = dy_s[nz_d]
            u = u[nz_d]
            v = v[nz_d]
            det = det[nz_d]
            ddx = ex1[ei] - p_xy[si, 0]
            ddy = ey1[ei] - p_xy[si, 1]
            t = (ddx * v - ddy * u) / det
            s = (ddx * dy_s - ddy * dx_s) / det
            ok = (t >= -1e-8) & (t <= 1.0 + 1e-8) & (s >= -1e-8) & (s <= 1.0 + 1e-8)
            if np.any(ok):
                t_clipped = np.clip(t[ok], 0.0, 1.0)
                for idx_seg, t_val in zip(si[ok].tolist(), t_clipped.tolist(), strict=False):
                    s_set = hits.get(idx_seg)
                    if s_set is None:
                        hits[idx_seg] = {0.0, 1.0, t_val}
                    else:
                        s_set.add(t_val)
            return hits

        ix0 = np.clip(
            np.floor((sx0 - 1e-8 - self._bin_x0) * self._bin_inv_hx).astype(np.intp),
            0,
            self._nx_bins - 1,
        )
        ix1 = np.clip(
            np.floor((sx1 + 1e-8 - self._bin_x0) * self._bin_inv_hx).astype(np.intp),
            0,
            self._nx_bins - 1,
        )
        iy0 = np.clip(
            np.floor((sy0 - 1e-8 - self._bin_y0) * self._bin_inv_hy).astype(np.intp),
            0,
            self._ny_bins - 1,
        )
        iy1 = np.clip(
            np.floor((sy1 + 1e-8 - self._bin_y0) * self._bin_inv_hy).astype(np.intp),
            0,
            self._ny_bins - 1,
        )
        nx_sp = ix1 - ix0 + 1
        ny_sp = iy1 - iy0 + 1
        b_counts = nx_sp * ny_sp
        b_ends = np.cumsum(b_counts)
        total_sb = int(b_ends[-1])
        if total_sb == 0:
            return hits
        sb_flat = np.arange(total_sb, dtype=np.intp)
        sb_which = np.searchsorted(b_ends, sb_flat, side="right")
        sb_local = sb_flat - b_ends[sb_which] + b_counts[sb_which]
        sb_dy, sb_dx = np.divmod(sb_local, nx_sp[sb_which])
        sb_cells = (iy0[sb_which] + sb_dy) * self._nx_bins + (ix0[sb_which] + sb_dx)

        e_starts = self._cut_grid_ptr[sb_cells]
        e_counts = self._cut_grid_ptr[sb_cells + 1] - e_starts
        nz_sb = np.flatnonzero(e_counts > 0)
        if not len(nz_sb):
            return hits

        c_nz = e_counts[nz_sb]
        ends = np.cumsum(c_nz)
        total = int(ends[-1])
        step = 262_144

        for st in range(0, total, step):
            flat = np.arange(st, min(total, st + step), dtype=np.intp)
            which = np.searchsorted(ends, flat, side="right")
            sbi = nz_sb[which]
            si = sb_which[sbi]
            ei = self._cut_grid_edges[e_starts[sbi] + (flat - ends[which] + c_nz[which])]

            ov = (
                (ex_hi[ei] >= sx0[si])
                & (ex_lo[ei] <= sx1[si])
                & (ey_hi[ei] >= sy0[si])
                & (ey_lo[ei] <= sy1[si])
            )
            if not np.any(ov):
                continue
            oi = np.flatnonzero(ov)
            si = si[oi]
            ei = ei[oi]

            dx_s = q_xy[si, 0] - p_xy[si, 0]
            dy_s = q_xy[si, 1] - p_xy[si, 1]
            u = eu[ei]
            v = ev[ei]
            det = dx_s * v - dy_s * u
            nz_d = np.abs(det) >= 1e-12
            if not np.any(nz_d):
                continue
            si = si[nz_d]
            ei = ei[nz_d]
            dx_s = dx_s[nz_d]
            dy_s = dy_s[nz_d]
            u = u[nz_d]
            v = v[nz_d]
            det = det[nz_d]
            ddx = ex1[ei] - p_xy[si, 0]
            ddy = ey1[ei] - p_xy[si, 1]
            t = (ddx * v - ddy * u) / det
            s = (ddx * dy_s - ddy * dx_s) / det
            ok = (t >= -1e-8) & (t <= 1.0 + 1e-8) & (s >= -1e-8) & (s <= 1.0 + 1e-8)
            if not np.any(ok):
                continue
            t_clipped = np.clip(t[ok], 0.0, 1.0)
            for idx_seg, t_val in zip(si[ok].tolist(), t_clipped.tolist(), strict=False):
                s_set = hits.get(idx_seg)
                if s_set is None:
                    hits[idx_seg] = {0.0, 1.0, t_val}
                else:
                    s_set.add(t_val)
        return hits

    def cuts_batch(self, p_xy: np.ndarray, q_xy: np.ndarray) -> list[list[float]]:
        n = len(p_xy)
        hits = self._cuts_sparse(p_xy, q_xy)
        return [sorted(hits[i]) if i in hits else [0.0, 1.0] for i in range(n)]

    def cuts(self, p, q):
        return self.cuts_batch(
            np.array([[p[0], p[1]]], dtype=np.float64),
            np.array([[q[0], q[1]]], dtype=np.float64),
        )[0]

    def visible_batch(self, p_xy: np.ndarray, q_xy: np.ndarray) -> np.ndarray:
        n = len(p_xy)
        if n == 0 or not self.has_edges:
            return np.zeros(n, dtype=bool)
        hits = self._cuts_sparse(p_xy, q_xy)
        # Every segment's primary midpoint is evaluated in one vectorized array;
        # only segments split at interior 0 < t < 1 points replace/augment it.
        base_mids = 0.5 * (p_xy + q_xy)
        if not hits:
            return self.contains_batch(base_mids)

        extra_x: list[float] = []
        extra_y: list[float] = []
        extra_owner: list[int] = []
        keep_base = np.ones(n, dtype=bool)
        for idx, cut_set in hits.items():
            if len(cut_set) <= 2:
                continue
            keep_base[idx] = False
            cuts = sorted(cut_set)
            px, py = float(p_xy[idx, 0]), float(p_xy[idx, 1])
            dx = float(q_xy[idx, 0]) - px
            dy = float(q_xy[idx, 1]) - py
            for a, b in zip(cuts, cuts[1:], strict=False):
                if b - a > 1e-8:
                    mid = 0.5 * (a + b)
                    extra_x.append(px + dx * mid)
                    extra_y.append(py + dy * mid)
                    extra_owner.append(idx)

        if not extra_owner:
            return self.contains_batch(base_mids)

        base_ids = np.flatnonzero(keep_base)
        extra_xy = np.column_stack(
            (np.asarray(extra_x, dtype=np.float64), np.asarray(extra_y, dtype=np.float64))
        )
        all_mids = np.vstack((base_mids[base_ids], extra_xy)) if len(base_ids) else extra_xy
        all_owners = np.concatenate((base_ids, np.asarray(extra_owner, dtype=np.intp)))
        mid_inside = self.contains_batch(all_mids)
        vis = np.ones(n, dtype=bool)
        vis[all_owners[~mid_inside]] = False
        return vis

    def visible(self, p, q):
        return bool(
            self.visible_batch(
                np.array([[p[0], p[1]]], dtype=np.float64),
                np.array([[q[0], q[1]]], dtype=np.float64),
            )[0]
        )


class CopperPaths:
    """Shortest paths between any contact of each requested reference on one net."""

    def __init__(self, board, net, refs):
        self.net = net
        (
            contacts,
            cached_z,
            pads_by_net,
            vias_by_net,
            traces_by_net,
            polys_by_net_layer,
            compiled_polys,
            region_graphs,
        ) = _board_net_index(board)
        net_pads = pads_by_net.get(net, ())
        self.z = cached_z
        if not self.z:
            layers = {p.layer for p in net_pads}
            self.z = {s: 1.6 * i / max(1, len(layers) - 1) for i, s in enumerate(sorted(layers))}
        self.edges = defaultdict(dict)
        self._base_edges: dict = {}
        self.ports = defaultdict(dict)
        self.radius = defaultdict(float)
        self._base_radius: dict = {}
        self._trees: dict[str, tuple[dict, dict]] = {}
        pads = [
            p
            for p in net_pads
            if p.refdes in refs
            and ((p.refdes, net) not in contacts or p.pin in contacts[p.refdes, net])
        ]
        if not pads:
            return
        levels = list(self.z)
        pad_radii: dict[tuple[float, float, str], float] = {}
        for p in pads:
            if p.drill_mm and not p.plated:
                continue
            layers = levels if p.drill_mm else [p.layer]
            r_pad = min(p.width_mm, p.height_mm) / 2
            for layer in layers:
                if layer in self.z:
                    key = _node(p.x_mm, p.y_mm, layer)
                    self.ports[p.refdes][key] = p.pin
                    pad_radii[key] = max(pad_radii.get(key, 0.0), r_pad)
        if not pad_radii:
            return
        x, y, _ = zip(*pad_radii, strict=True)
        req_pad = 3.0 if len(levels) > 4 else 8.0
        req_box = (min(x) - req_pad, min(y) - req_pad, max(x) + req_pad, max(y) + req_pad)
        port_layers = {k[2] for k in pad_radii}

        # Check if a cached refs-independent base region covers req_box + port_layers.
        hit_region = None
        for entry in region_graphs[net]:
            rb, cached_port_layers = entry[0], entry[1]
            if (
                rb[0] <= req_box[0]
                and rb[1] <= req_box[1]
                and rb[2] >= req_box[2]
                and rb[3] >= req_box[3]
                and port_layers.issubset(cached_port_layers)
            ):
                hit_region = entry
                break

        if hit_region is None:
            exp = 3.5
            box = (req_box[0] - exp, req_box[1] - exp, req_box[2] + exp, req_box[3] + exp)

            def local(pt, box=box):
                return box[0] <= pt[0] <= box[2] and box[1] <= pt[1] <= box[3]

            level_idx = {name: idx for idx, name in enumerate(levels)}
            via_end_layers: set[str] = set()
            for via in vias_by_net.get(net, ()):
                if not local((via.x_mm, via.y_mm)):
                    continue
                if via.start_layer not in level_idx or via.end_layer not in level_idx:
                    continue
                i, j = sorted((level_idx[via.start_layer], level_idx[via.end_layer]))
                if i > 0:
                    via_end_layers.add(levels[i])
                if j < len(levels) - 1:
                    via_end_layers.add(levels[j])
                previous = None
                w_via = math.pi * via.drill_mm * via.plating_m / 35e-6
                for layer in levels[i : j + 1]:
                    p = _node(via.x_mm, via.y_mm, layer)
                    self.radius[p] = max(self.radius[p], via.pad_mm / 2)
                    if previous:
                        self._link(previous, p, w_via)
                    previous = p

            traces_by_layer = defaultdict(list)
            bx0, by0, bx1, by1 = box
            for t in traces_by_net.get(net, ()):
                if t.layer not in level_idx:
                    continue
                sx, sy = t.start_mm
                ex, ey = t.end_mm
                if (
                    (sx if sx >= ex else ex) >= bx0
                    and (sx if sx <= ex else ex) <= bx1
                    and (sy if sy >= ey else ey) >= by0
                    and (sy if sy <= ey else ey) <= by1
                ):
                    traces_by_layer[t.layer].append(
                        (_node(sx, sy, t.layer), _node(ex, ey, t.layer), t.width_mm)
                    )

            seed_port_layers = set(port_layers)
            active_layers = set(seed_port_layers) | set(traces_by_layer) | via_end_layers
            is_deep_stack = len(levels) > 4
            if not is_deep_stack:
                active_layers.update(levels)
                fill_layers = set(active_layers)
            else:
                fill_layers = set(seed_port_layers) | via_end_layers
                cand_planes = [
                    layer
                    for layer in levels
                    if layer not in seed_port_layers
                    and any(
                        (eb[2] - eb[0]) * (eb[3] - eb[1]) >= 25.0
                        for _, eb in polys_by_net_layer.get((net, layer), ())
                    )
                ]
                if not cand_planes:
                    cand_planes = [
                        layer
                        for layer in levels
                        if layer not in seed_port_layers and polys_by_net_layer.get((net, layer))
                    ]
                for pl in seed_port_layers:
                    pz = self.z[pl]
                    nearest = sorted(cand_planes, key=lambda cand, pz=pz: abs(self.z[cand] - pz))[
                        :1
                    ]
                    fill_layers.update(nearest)
                active_layers.update(fill_layers)

            cx0_box, cy0_box, cx1_box, cy1_box = bx0 - 2.0, by0 - 2.0, bx1 + 2.0, by1 + 2.0
            net_pad_xy_by_layer: dict[str, np.ndarray] = {}
            if is_deep_stack:
                pad_pts_by_l: dict[str, list[tuple[float, float]]] = defaultdict(list)
                for npad in net_pads:
                    if cx0_box <= npad.x_mm <= cx1_box and cy0_box <= npad.y_mm <= cy1_box:
                        if npad.drill_mm:
                            for lv in fill_layers:
                                pad_pts_by_l[lv].append((npad.x_mm, npad.y_mm))
                        elif npad.layer in fill_layers:
                            pad_pts_by_l[npad.layer].append((npad.x_mm, npad.y_mm))
                for lv, pts_l in pad_pts_by_l.items():
                    net_pad_xy_by_layer[lv] = np.asarray(pts_l, dtype=np.float64)

            def _keep_poly_eb(layer_name: str, eb: tuple[float, float, float, float]) -> bool:
                if eb[2] < cx0_box or eb[0] > cx1_box or eb[3] < cy0_box or eb[1] > cy1_box:
                    return False
                if not is_deep_stack:
                    return True
                w_eb = eb[2] - eb[0]
                h_eb = eb[3] - eb[1]
                if w_eb < 0.25 and h_eb < 0.25:
                    return False
                if w_eb * h_eb >= 25.0:
                    return True
                l_xy = net_pad_xy_by_layer.get(layer_name)
                if l_xy is None or not len(l_xy):
                    return False
                return bool(
                    np.any(
                        (l_xy[:, 0] >= eb[0] - 1.5)
                        & (l_xy[:, 0] <= eb[2] + 1.5)
                        & (l_xy[:, 1] >= eb[1] - 1.5)
                        & (l_xy[:, 1] <= eb[3] + 1.5)
                    )
                )

            fills_by_layer: dict[str, list[_Fill]] = {}
            base_inside_by_layer: dict[str, tuple] = {}
            for layer in levels:
                if layer not in active_layers:
                    continue
                traces = traces_by_layer.get(layer, ())
                fills = (
                    [
                        f
                        for p, eb in polys_by_net_layer.get((net, layer), ())
                        if _keep_poly_eb(layer, eb)
                        and (
                            f := _Fill(
                                p, clip_box=box, _ext_bbox=eb, _compiled_cache=compiled_polys
                            )
                        ).has_edges
                    ]
                    if layer in fill_layers
                    else []
                )
                fills_by_layer[layer] = fills
                if traces or fills or any(p[2] == layer for p in self.radius):
                    trace_only_inner = (
                        is_deep_stack
                        and not fills
                        and layer not in seed_port_layers
                        and layer not in via_end_layers
                    )
                    if trace_only_inner and not traces:
                        continue
                    base_inside_by_layer[layer] = self._build_base_layer(
                        layer, traces, fills, local, trace_only=trace_only_inner
                    )

            base_edges_snap = dict(self.edges)
            base_rad_snap = dict(self.radius)
            self.edges = defaultdict(dict)
            self._base_edges = base_edges_snap
            self.radius = defaultdict(float)
            self._base_radius = base_rad_snap
            hit_region = (
                box,
                frozenset(seed_port_layers),
                active_layers,
                base_edges_snap,
                base_rad_snap,
                dict(traces_by_layer),
                base_inside_by_layer,
            )
            if len(region_graphs[net]) < 8:
                region_graphs[net].append(hit_region)
        else:
            (
                box,
                _,
                active_layers,
                base_edges_snap,
                base_rad_snap,
                traces_by_layer,
                base_inside_by_layer,
            ) = hit_region
            self._base_edges = base_edges_snap
            self._base_radius = base_rad_snap

        def local_box(pt, box=box):
            return box[0] <= pt[0] <= box[2] and box[1] <= pt[1] <= box[3]

        self._attach_ports_and_visibility(
            levels, active_layers, pad_radii, traces_by_layer, base_inside_by_layer, local_box
        )

    def _edge_width(self, a, b) -> float:
        ov = self.edges.get(a)
        if ov is not None and b in ov:
            return ov[b][1]
        bv = self._base_edges.get(a)
        if bv is not None and b in bv:
            return bv[b][1]
        return 0.0

    def _node_radius(self, k) -> float:
        r_ov = self.radius.get(k, 0.0)
        r_bs = self._base_radius.get(k, 0.0)
        return r_ov if r_ov >= r_bs else r_bs

    def _link(self, p, q, width):
        if p == q or width <= 0:
            return
        adj_p = self.edges[p]
        old = adj_p.get(q)
        if old is not None and old[1] >= width:
            return
        if self._base_edges:
            bv = self._base_edges.get(p)
            if bv is not None:
                b_old = bv.get(q)
                if b_old is not None and b_old[1] >= width:
                    return
        dx = p[0] - q[0]
        dy = p[1] - q[1]
        dz = 0.0 if p[2] == q[2] else (self.z[p[2]] - self.z[q[2]])
        length = math.hypot(dx, dy) if dz == 0.0 else math.hypot(dx, dy, dz)
        if length <= 0:
            return
        val = (length, width)
        adj_p[q] = val
        self.edges[q][p] = val

    def _build_base_layer(self, layer, traces, fills, local, *, trace_only: bool = False):
        """Build refs-independent via/trace topology and base fill membership once per region."""
        if trace_only and traces:
            tx0 = min(min(p[0], q[0]) for p, q, _ in traces) - 2.0
            tx1 = max(max(p[0], q[0]) for p, q, _ in traces) + 2.0
            ty0 = min(min(p[1], q[1]) for p, q, _ in traces) - 2.0
            ty1 = max(max(p[1], q[1]) for p, q, _ in traces) + 2.0
            nodes = {
                p
                for p in self.radius
                if p[2] == layer and tx0 <= p[0] <= tx1 and ty0 <= p[1] <= ty1
            }
        else:
            nodes = {p for p in self.radius if p[2] == layer}
        sorted_nodes = sorted(nodes)
        max_r = max((self.radius[p] for p in sorted_nodes), default=0.0)
        for idx, a in enumerate(sorted_nodes):
            ax, ay = a[0], a[1]
            ra = self.radius[a]
            x_limit = ax + ra + max_r
            for j in range(idx + 1, len(sorted_nodes)):
                b = sorted_nodes[j]
                if b[0] >= x_limit:
                    break
                thresh = ra + self.radius[b]
                if abs(ay - b[1]) < thresh and math.hypot(ax - b[0], ay - b[1]) < thresh:
                    self._link(a, b, 2 * min(ra, self.radius[b]))
        cuts = []
        for p, q, w in traces:
            nodes.update((p, q))
            self.radius[p] = max(self.radius[p], w / 2)
            self.radius[q] = max(self.radius[q], w / 2)
            cuts.append({p, q})
        tr_boxes = sorted(
            (
                p[0] if p[0] <= q[0] else q[0],
                q[0] if p[0] <= q[0] else p[0],
                p[1] if p[1] <= q[1] else q[1],
                q[1] if p[1] <= q[1] else p[1],
                i,
                p,
                q,
            )
            for i, (p, q, _) in enumerate(traces)
        )
        for idx_a, (_ax0, ax1, ay0, ay1, i, p, q) in enumerate(tr_boxes):
            x_hi_tol = ax1 + 1e-8
            y_lo_tol = ay0 - 1e-8
            y_hi_tol = ay1 + 1e-8
            for idx_b in range(idx_a + 1, len(tr_boxes)):
                bx0, _bx1, by0, by1, j, a, b = tr_boxes[idx_b]
                if bx0 > x_hi_tol:
                    break
                if by1 < y_lo_tol or by0 > y_hi_tol:
                    continue
                if i < j:
                    t = _crossing_xy(p[0], p[1], q[0], q[1], a[0], a[1], b[0], b[1])
                    if t is not None:
                        key = _at(p, q, t)
                        cuts[i].add(key)
                        cuts[j].add(key)
                else:
                    t = _crossing_xy(a[0], a[1], b[0], b[1], p[0], p[1], q[0], q[1])
                    if t is not None:
                        key = _at(a, b, t)
                        cuts[j].add(key)
                        cuts[i].add(key)

        sorted_all = sorted(nodes)
        all_xs = [k[0] for k in sorted_all]
        max_node_r = max((self.radius[k] for k in sorted_all), default=0.0)
        valid_tr_indices: list[int] = []
        tr_p_xy: list[tuple[float, float]] = []
        tr_q_xy: list[tuple[float, float]] = []
        for idx_tr, ((p, q, w), points) in enumerate(zip(traces, cuts, strict=True)):
            px, py = p[0], p[1]
            qx, qy = q[0], q[1]
            u, v = qx - px, qy - py
            uu_vv = u * u + v * v
            if uu_vv == 0.0:
                continue
            valid_tr_indices.append(idx_tr)
            tr_p_xy.append((px, py))
            tr_q_xy.append((qx, qy))
            half_w = 0.5 * w
            reach = max_node_r + half_w + 1e-7
            tx0, tx1 = (px, qx) if px <= qx else (qx, px)
            ty0, ty1 = (py, qy) if py <= qy else (qy, py)
            lo_idx = bisect_left(all_xs, tx0 - reach)
            hi_idx = bisect_right(all_xs, tx1 + reach)
            inv_len2 = 1.0 / uu_vv
            for idx_k in range(lo_idx, hi_idx):
                k = sorted_all[idx_k]
                kx, ky = k[0], k[1]
                rk = self.radius[k]
                lim = rk + half_w
                if ky < ty0 - lim - 1e-7 or ky > ty1 + lim + 1e-7:
                    continue
                t = ((kx - px) * u + (ky - py) * v) * inv_len2
                cl_t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
                fx = px + u * cl_t
                fy = py + v * cl_t
                dx_f = fx - kx
                dy_f = fy - ky
                lim_pad = lim + 1e-6
                if dx_f * dx_f + dy_f * dy_f <= lim_pad * lim_pad:
                    foot = _at(p, q, cl_t)
                    if math.hypot(foot[0] - kx, foot[1] - ky) <= lim:
                        points.add(foot)
                        self._link(k, foot, w)

        if valid_tr_indices and fills:
            p_arr = np.asarray(tr_p_xy, dtype=np.float64)
            q_arr = np.asarray(tr_q_xy, dtype=np.float64)
            tr_x0 = np.minimum(p_arr[:, 0], q_arr[:, 0])
            tr_x1 = np.maximum(p_arr[:, 0], q_arr[:, 0])
            tr_y0 = np.minimum(p_arr[:, 1], q_arr[:, 1])
            tr_y1 = np.maximum(p_arr[:, 1], q_arr[:, 1])
            for fill in fills:
                fbx0, fby0, fbx1, fby1 = fill.bbox
                hit_tr = np.flatnonzero(
                    (tr_x1 >= fbx0) & (tr_x0 <= fbx1) & (tr_y1 >= fby0) & (tr_y0 <= fby1)
                )
                if not len(hit_tr):
                    continue
                sparse_cuts = fill._cuts_sparse(p_arr[hit_tr], q_arr[hit_tr])
                hit_list = hit_tr.tolist()
                for sub_idx, cut_set in sparse_cuts.items():
                    if len(cut_set) > 2:
                        orig_i = valid_tr_indices[hit_list[sub_idx]]
                        tp, tq, _ = traces[orig_i]
                        pts_set = cuts[orig_i]
                        for t_val in cut_set:
                            if 0.0 < t_val < 1.0:
                                pts_set.add(_at(tp, tq, t_val))

        ordered_cuts: list[list] = []
        for idx_tr, (p, q, w) in enumerate(traces):
            ordered = sorted(cuts[idx_tr])
            ordered_cuts.append(ordered)
            if p != q:
                for a, b in zip(ordered, ordered[1:], strict=False):
                    self._link(a, b, w)
        for points in cuts:
            nodes.update(points)

        fill_records: list[tuple] = []
        if fills:
            local_nodes = sorted(p for p in nodes if local(p))
            local_xs = [p[0] for p in local_nodes]
            for fill in fills:
                fbx0, fby0, fbx1, fby1 = fill.bbox
                lo_i = bisect_left(local_xs, fbx0 - 1e-8)
                hi_i = bisect_right(local_xs, fbx1 + 1e-8)
                cand_nodes = [
                    p
                    for idx_p in range(lo_i, hi_i)
                    if fby0 - 1e-8 <= (p := local_nodes[idx_p])[1] <= fby1 + 1e-8
                ]
                if cand_nodes:
                    cand_xy = np.asarray([(p[0], p[1]) for p in cand_nodes], dtype=np.float64)
                    in_mask = fill.contains_batch(cand_xy)
                    base_inside_ord = [
                        p for p, ok in zip(cand_nodes, in_mask.tolist(), strict=False) if ok
                    ]
                    base_inside_xy = cand_xy[in_mask]
                    base_inside = set(base_inside_ord)
                else:
                    base_inside_ord = []
                    base_inside_xy = np.empty((0, 2), dtype=np.float64)
                    base_inside = set()
                local_corners = sorted(p for p in fill.corners if local(p))
                corners_xy = (
                    np.asarray([(p[0], p[1]) for p in local_corners], dtype=np.float64)
                    if local_corners
                    else np.empty((0, 2), dtype=np.float64)
                )
                fill_records.append(
                    (fill, base_inside, base_inside_ord, base_inside_xy, local_corners, corners_xy)
                )
        return (ordered_cuts, fill_records)

    def _attach_ports_and_visibility(
        self, levels, active_layers, pad_radii, traces_by_layer, base_inside_by_layer, local
    ):
        """Attach query-specific port pads onto the base graph and add fill visibility edges."""
        pads_by_layer: dict[str, list] = defaultdict(list)
        for k, r_pad in pad_radii.items():
            if k[2] in active_layers:
                self.radius[k] = max(self.radius[k], r_pad)
                pads_by_layer[k[2]].append((k, r_pad))

        # Link port pads to overlapping lands/vias and split nearby traces at projected feet.
        for layer, layer_pads in pads_by_layer.items():
            layer_nodes = list(
                {p for p in self._base_radius if p[2] == layer}
                | {p for p in self.radius if p[2] == layer}
            )
            for pk, pr in layer_pads:
                px, py = pk[0], pk[1]
                for other in layer_nodes:
                    if other == pk:
                        continue
                    ro = self._node_radius(other)
                    thresh = pr + ro
                    if (
                        abs(px - other[0]) < thresh
                        and abs(py - other[1]) < thresh
                        and math.hypot(px - other[0], py - other[1]) < thresh
                    ):
                        self._link(pk, other, 2 * min(pr, ro))

            traces = traces_by_layer.get(layer, ())
            base_info = base_inside_by_layer.get(layer)
            ordered_cuts = base_info[0] if base_info is not None else None
            if traces and ordered_cuts is not None:
                for (p, q, w), base_ord in zip(traces, ordered_cuts, strict=True):
                    tx0, ty0 = p[0], p[1]
                    tx1, ty1 = q[0], q[1]
                    u, v = tx1 - tx0, ty1 - ty0
                    uu_vv = u * u + v * v
                    if uu_vv == 0.0:
                        continue
                    half_w = 0.5 * w
                    bx_lo, bx_hi = (tx0, tx1) if tx0 <= tx1 else (tx1, tx0)
                    by_lo, by_hi = (ty0, ty1) if ty0 <= ty1 else (ty1, ty0)
                    inv_len2 = 1.0 / uu_vv
                    extra_feet = None
                    for pk, pr in layer_pads:
                        kx, ky = pk[0], pk[1]
                        lim = pr + half_w
                        if (
                            kx < bx_lo - lim - 1e-7
                            or kx > bx_hi + lim + 1e-7
                            or ky < by_lo - lim - 1e-7
                            or ky > by_hi + lim + 1e-7
                        ):
                            continue
                        t = ((kx - tx0) * u + (ky - ty0) * v) * inv_len2
                        cl_t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
                        foot = _at(p, q, cl_t)
                        if math.hypot(foot[0] - kx, foot[1] - ky) <= lim:
                            self._link(pk, foot, w)
                            if foot not in base_ord:
                                if extra_feet is None:
                                    extra_feet = set(base_ord)
                                extra_feet.add(foot)
                    if extra_feet is not None:
                        merged_ord = sorted(extra_feet)
                        for a, b in zip(merged_ord, merged_ord[1:], strict=False):
                            self._link(a, b, w)

        pins = {k for ports in self.ports.values() for k in ports}
        if not pins:
            return
        pin_xy_arr = np.asarray([(k[0], k[1]) for k in sorted(pins)], dtype=np.float64)

        def _top_ranked_pre(ordered_seq: list, s_xy: np.ndarray, limit: int) -> list:
            if len(ordered_seq) <= limit:
                return ordered_seq
            dx_p = s_xy[:, 0:1] - pin_xy_arr[None, :, 0]
            dy_p = s_xy[:, 1:2] - pin_xy_arr[None, :, 1]
            min_d2 = (dx_p * dx_p + dy_p * dy_p).min(axis=1)
            order = np.argsort(min_d2, kind="stable")[:limit]
            return [ordered_seq[i] for i in order.tolist()]

        for layer in levels:
            if layer not in active_layers:
                continue
            base_info = base_inside_by_layer.get(layer)
            if base_info is None:
                continue
            _, fill_records = base_info
            layer_pad_keys = [pk for pk, _ in pads_by_layer.get(layer, ())]
            for (
                fill,
                base_inside,
                base_inside_ord,
                base_inside_xy,
                local_corners,
                corners_xy,
            ) in fill_records:
                extra_in = []
                if layer_pad_keys:
                    fbx0, fby0, fbx1, fby1 = fill.bbox
                    cand_pads = [
                        pk
                        for pk in layer_pad_keys
                        if fbx0 - 1e-8 <= pk[0] <= fbx1 + 1e-8
                        and fby0 - 1e-8 <= pk[1] <= fby1 + 1e-8
                        and pk not in base_inside
                    ]
                    if cand_pads:
                        p_xy = np.asarray([(pk[0], pk[1]) for pk in cand_pads], dtype=np.float64)
                        p_in = fill.contains_batch(p_xy)
                        extra_in = [
                            pk for pk, ok in zip(cand_pads, p_in.tolist(), strict=False) if ok
                        ]
                if extra_in:
                    inside = base_inside | set(extra_in)
                    inside_ord = sorted(inside)
                    inside_xy = np.asarray([(p[0], p[1]) for p in inside_ord], dtype=np.float64)
                else:
                    inside = base_inside
                    inside_ord = base_inside_ord
                    inside_xy = base_inside_xy

                if len(inside_ord) < 2:
                    continue

                layer_ports_in = [
                    pk for pk in layer_pad_keys if (pk in base_inside or pk in extra_in)
                ]
                has_layer_ports = bool(layer_ports_in)
                if not has_layer_ports and len(levels) > 4:
                    fbx0, fby0, fbx1, fby1 = fill.bbox
                    if (fbx1 - fbx0) * (fby1 - fby0) < 25.0:
                        near_pin = bool(
                            np.any(
                                (pin_xy_arr[:, 0] >= fbx0 - 2.0)
                                & (pin_xy_arr[:, 0] <= fbx1 + 2.0)
                                & (pin_xy_arr[:, 1] >= fby0 - 2.0)
                                & (pin_xy_arr[:, 1] <= fby1 + 2.0)
                            )
                        )
                        if not near_pin:
                            continue
                max_contact = 64 if has_layer_ports else 24
                max_corners = 32 if has_layer_ports else 16
                k_nn = 16 if has_layer_ports else 8
                contact = _top_ranked_pre(inside_ord, inside_xy, max_contact)
                corners = _top_ranked_pre(local_corners, corners_xy, max_corners)
                pts = sorted(set(contact + corners))
                n_pts = len(pts)
                if n_pts <= k_nn + 1:
                    candidates = list(combinations(pts, 2))
                else:
                    pts_xy = np.asarray([(p[0], p[1]) for p in pts], dtype=np.float64)
                    dx_m = pts_xy[:, 0:1] - pts_xy[None, :, 0]
                    dy_m = pts_xy[:, 1:2] - pts_xy[None, :, 1]
                    dist2 = dx_m * dx_m + dy_m * dy_m
                    np.fill_diagonal(dist2, np.inf)
                    tie = np.broadcast_to(np.arange(n_pts, dtype=np.intp)[None, :], (n_pts, n_pts))
                    knn = np.lexsort((tie, dist2), axis=1)[:, :k_nn]
                    ia_rep = np.repeat(np.arange(n_pts, dtype=np.intp), knn.shape[1])
                    ib_flat = knn.ravel()
                    u_parts = [np.minimum(ia_rep, ib_flat)]
                    v_parts = [np.maximum(ia_rep, ib_flat)]

                    pt_to_idx = {p: idx for idx, p in enumerate(pts)}
                    if len(layer_ports_in) > 24:
                        lp_ord = sorted(set(layer_ports_in))
                        lp_xy = np.asarray([(p[0], p[1]) for p in lp_ord], dtype=np.float64)
                        port_pts = _top_ranked_pre(lp_ord, lp_xy, 24)
                    else:
                        port_pts = sorted(set(layer_ports_in))
                    port_idxs = [pt_to_idx[p] for p in port_pts if p in pt_to_idx]
                    if len(port_idxs) >= 2:
                        pa, pb = zip(*combinations(port_idxs, 2), strict=False)
                        pa_arr = np.asarray(pa, dtype=np.intp)
                        pb_arr = np.asarray(pb, dtype=np.intp)
                        u_parts.append(np.minimum(pa_arr, pb_arr))
                        v_parts.append(np.maximum(pa_arr, pb_arr))
                    if corners and port_idxs:
                        corner_idxs = [pt_to_idx[c] for c in corners if c in pt_to_idx]
                        if corner_idxs:
                            c_arr = np.asarray(corner_idxs, dtype=np.intp)
                            extra_u: list[int] = []
                            extra_v: list[int] = []
                            for ia in port_idxs:
                                order_c = np.argsort(dist2[ia, c_arr], kind="stable")[:4]
                                for ic_pos in order_c.tolist():
                                    ib = int(c_arr[ic_pos])
                                    if ia != ib:
                                        extra_u.append(ia if ia < ib else ib)
                                        extra_v.append(ib if ia < ib else ia)
                            if extra_u:
                                u_parts.append(np.asarray(extra_u, dtype=np.intp))
                                v_parts.append(np.asarray(extra_v, dtype=np.intp))

                    all_u = np.concatenate(u_parts)
                    all_v = np.concatenate(v_parts)
                    keys = np.unique(all_u * n_pts + all_v)
                    uniq_u, uniq_v = np.divmod(keys, n_pts)
                    candidates = [
                        (pts[ia], pts[ib])
                        for ia, ib in zip(uniq_u.tolist(), uniq_v.tolist(), strict=False)
                    ]

                vis_cache = fill._vis_cache
                unknown: list[tuple] = []
                for pair in candidates:
                    a, b = pair
                    if self._edge_width(a, b) >= 0.5:
                        continue
                    cached_ok = vis_cache.get(pair)
                    if cached_ok is None:
                        unknown.append(pair)
                    elif cached_ok:
                        self._link(a, b, 0.5)
                if unknown:
                    vis_p = np.asarray([(a[0], a[1]) for a, _ in unknown], dtype=np.float64)
                    vis_q = np.asarray([(b[0], b[1]) for _, b in unknown], dtype=np.float64)
                    vis_ok = fill.visible_batch(vis_p, vis_q)
                    for pair, ok in zip(unknown, vis_ok.tolist(), strict=False):
                        if len(vis_cache) < 32_768:
                            vis_cache[pair] = ok
                        if ok:
                            # One 0.5 mm strip is the initial HF spreading-width estimate.
                            self._link(pair[0], pair[1], 0.5)

    def _tree_from(self, start):
        hit = self._trees.get(start)
        if hit is not None:
            return hit
        start_ports = self.ports.get(start)
        if not start_ports:
            empty = ({}, {})
            self._trees[start] = empty
            return empty
        remaining_targets = {
            k for ref, ports in self.ports.items() if ref != start for k in ports
        }
        queue = []
        prev = {}
        best = {}
        for p in start_ports:
            heappush(queue, (0.0, p))
            best[p] = 0.0
        ov_edges = self.edges
        bs_edges = self._base_edges
        while queue and remaining_targets:
            dist, p = heappop(queue)
            if dist > best[p]:
                continue
            if dist > 0.0:
                remaining_targets.discard(p)
                if not remaining_targets:
                    break
            b_adj = bs_edges.get(p)
            if b_adj:
                for q, (length, _) in b_adj.items():
                    new = dist + length
                    if new < best.get(q, math.inf):
                        prev[q] = p
                        best[q] = new
                        heappush(queue, (new, q))
            o_adj = ov_edges.get(p)
            if o_adj:
                for q, (length, _) in o_adj.items():
                    new = dist + length
                    if new < best.get(q, math.inf):
                        prev[q] = p
                        best[q] = new
                        heappush(queue, (new, q))
        res = (best, prev)
        self._trees[start] = res
        return res

    def route(self, start, end):
        """Dijkstra from all start pads, with deterministic ties and explicit pin IDs."""
        end_ports = self.ports.get(end)
        if not end_ports or not self.ports.get(start):
            return None
        best, prev = self._tree_from(start)
        candidates = [(best[p], p) for p in end_ports if p in best and best[p] > 0.0]
        if not candidates:
            return None
        dist, p = min(candidates)
        path = [p]
        while path[-1] in prev:
            path.append(prev[path[-1]])
        path.reverse()
        widths = [self._edge_width(a, b) for a, b in zip(path, path[1:], strict=False)]
        return dict(
            net=self.net,
            start=start,
            end=end,
            start_pin=self.ports[start][path[0]],
            end_pin=end_ports[p],
            length_mm=round(dist, 7),
            path_mm=[list(x) for x in path],
            widths_mm=widths,
            via_count=sum(a[2] != b[2] for a, b in zip(path, path[1:], strict=False)),
        )
