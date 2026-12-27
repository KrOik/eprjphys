"""Pin-specific geodesics on the *fabricated* copper, not ratlines or requested zones.

A node belongs to one positive-area island on one layer. Only a plated barrel
introduces a vertical edge. On small islands the visibility graph includes all
reflex vertices; on large ones use a sparse triangulated visibility graph and
pull the recovered path taut. The latter is an upper bound, not a continuum
shortest-path certificate. All distances are in mm, with physical stackup Z.
"""

from __future__ import annotations

import math
import os
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from heapq import heappop, heappush
from itertools import combinations, pairwise

import numpy as np
import shapely as sh
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components
from scipy.sparse.csgraph import dijkstra as cs_dijkstra
from scipy.spatial import cKDTree
from shapely.geometry.polygon import orient

from eprjphys.core.ir import BoardGeometry, Pad, copper_layer_z_mm
from eprjphys.core.net_classification import is_unassigned_net_name

from .copper_inputs import CopperInputs
from .progressive_hooks import check_solver_cancelled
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


_BOARD_CLEAN_POLY_LOCK = threading.RLock()
_BOARD_CLEAN_POLY_CACHE: list[tuple[tuple, BoardGeometry, dict[int, bytes]]] = []


def _board_poly_sig(board: BoardGeometry) -> tuple:
    polys = board.polygons
    return (
        id(board),
        len(polys),
        id(polys[0]) if polys else 0,
        id(polys[-1]) if polys else 0,
    )


def register_clean_board_polygons(board: BoardGeometry, poly_by_id: dict[int, object]) -> None:
    """Cache WKB snapshots of validated `CopperPolygon` geometries for unchanged large boards."""
    if len(board.polygons) < 32 or not poly_by_id:
        return
    sig = _board_poly_sig(board)
    with _BOARD_CLEAN_POLY_LOCK:
        for c_sig, c_board, _ in _BOARD_CLEAN_POLY_CACHE:
            if c_sig == sig and c_board is board:
                return
    wkb_map = {pid: sh.to_wkb(geom) for pid, geom in poly_by_id.items()}
    with _BOARD_CLEAN_POLY_LOCK:
        for c_sig, c_board, _ in _BOARD_CLEAN_POLY_CACHE:
            if c_sig == sig and c_board is board:
                return
        if len(_BOARD_CLEAN_POLY_CACHE) >= 3:
            _BOARD_CLEAN_POLY_CACHE.pop(0)
        _BOARD_CLEAN_POLY_CACHE.append((sig, board, wkb_map))


def get_clean_board_polygons(board: BoardGeometry) -> dict[int, bytes] | None:
    if len(board.polygons) < 32:
        return None
    sig = _board_poly_sig(board)
    with _BOARD_CLEAN_POLY_LOCK:
        for c_sig, c_board, wkb_map in reversed(_BOARD_CLEAN_POLY_CACHE):
            if c_sig == sig and c_board is board:
                return wkb_map
    return None


_get_clean_board_polygons = get_clean_board_polygons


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


def physical_lands(board: BoardGeometry) -> list[Pad]:
    """Include isolated/NC lands and drill obstacles when checking physical space."""
    # Archive adapters may mark multiple unresolved pins at a single component
    # centre. Such synthetic lands must never create a shortcut in a plane.
    nets = defaultdict(set)
    for p in board.pads:
        if not p.is_placeholder and not p.copper_polygons:
            nets[p.refdes, p.layer, xy(p)].add(p.net)
    return [
        p
        for p in board.pads
        if not p.is_placeholder
        and (p.is_conductive or p.drill_mm > 0)
        and (p.copper_polygons or len(nets[p.refdes, p.layer, xy(p)]) == 1)
    ]


def layout_pads(board):
    return [
        p for p in physical_lands(board)
        if p.is_conductive and not is_unassigned_net_name(p.net)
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


class _LazyCopperMap(dict):
    """Dict-compatible lazy geometry container keyed by `(net, layer)`."""

    def __init__(self, raw, builder):
        super().__init__((k, None) for k in raw)
        self._raw = raw
        self._builder = builder

    def __getitem__(self, key):
        if key not in self._raw:
            return []
        val = super().__getitem__(key)
        if val is None:
            val = self._builder(key, self._raw[key])
            super().__setitem__(key, val)
        return val

    def get(self, key, default=()):
        if key not in self._raw:
            return default
        return self[key]


class _ThermalSpansMap(dict):
    """Lazy `spans[net]` ordering each via's layers by smallest covering plane first."""

    def __init__(self, atlas):
        super().__init__()
        self._atlas = atlas

    def __getitem__(self, net):
        if dict.__contains__(self, net):
            return dict.__getitem__(self, net)
        raw = self._atlas._via_spans.get(net)
        if not raw:
            return []
        val = self._atlas._build_thermal_spans(net, raw)
        dict.__setitem__(self, net, val)
        return val

    def get(self, net, default=()):
        if net not in self._atlas._via_spans:
            return default
        return self[net]


_EMPTY_GEOM = sh.GeometryCollection()
_WORLD_RING = [
    (-1.0e6, -1.0e6),
    (1.0e6, -1.0e6),
    (1.0e6, 1.0e6),
    (-1.0e6, 1.0e6),
    (-1.0e6, -1.0e6),
]


def _fast_disjoint_union(geoms):
    """Union geometries by intersecting connected components to avoid O(N log N) global sweep."""
    items = [g for g in geoms if g is not None and not g.is_empty]
    if not items:
        return _EMPTY_GEOM
    if len(items) == 1:
        return items[0]
    n = len(items)
    n_coords = sh.get_num_coordinates(items)
    if n <= 16 and int(n_coords.max()) <= 256:
        return sh.union_all(items)
    tree = sh.STRtree(items)
    # Bounding-box query first so 15k-vertex pour polygons never run unprepared scans
    ia, ib = tree.query(items)
    mask = ia < ib
    u_arr = ia[mask]
    v_arr = ib[mask]
    parent = list(range(n))

    def _find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    if len(u_arr):
        # Always put the larger-vertex geometry first so GEOS uses its prepared index
        swap = n_coords[u_arr] < n_coords[v_arr]
        a_idx = np.where(swap, v_arr, u_arr)
        b_idx = np.where(swap, u_arr, v_arr)
        for big_i in np.unique(a_idx[n_coords[a_idx] > 256]).tolist():
            sh.prepare(items[big_i])
        items_arr = np.asarray(items, dtype=object)
        hits = sh.intersects(items_arr[a_idx], items_arr[b_idx])
        for u, v in zip(a_idx[hits].tolist(), b_idx[hits].tolist(), strict=True):
            ru, rv = _find(u), _find(v)
            if ru != rv:
                parent[rv] = ru

    comps = defaultdict(list)
    for idx in range(n):
        comps[_find(idx)].append(items[idx])

    polys = []
    other = []
    for group in comps.values():
        if len(group) == 1:
            merged = group[0]
        else:
            big_idx = -1
            big_holes = 31
            for gi, gg in enumerate(group):
                if gg.geom_type == "Polygon":
                    nh = len(gg.interiors)
                    if nh > big_holes:
                        big_holes = nh
                        big_idx = gi
            if big_idx >= 0 and sh.get_num_coordinates(group[big_idx]) >= 1500:
                big = group[big_idx]
                rest = [gg for gi, gg in enumerate(group) if gi != big_idx]
                rest_u = rest[0] if len(rest) == 1 else sh.union_all(rest)
                sh.prepare(rest_u)
                h_rings = tuple(big.interiors)
                h_polys = [sh.Polygon(r) for r in h_rings]
                h_tree = sh.STRtree(h_polys)
                _, cand_hi = h_tree.query(sh.get_parts(rest_u))
                cand_set = set(cand_hi.tolist())
                hit_holes = []
                disjoint_holes = []
                for hi_k, hr in enumerate(h_rings):
                    if hi_k in cand_set and rest_u.intersects(h_polys[hi_k]):
                        hit_holes.append(hr)
                    else:
                        disjoint_holes.append(hr)
                if len(disjoint_holes) >= 16:
                    slim_big = sh.Polygon(big.exterior, hit_holes)
                    merged_slim = slim_big.union(rest_u)
                    if merged_slim.geom_type == "Polygon":
                        merged = sh.Polygon(
                            merged_slim.exterior,
                            [*merged_slim.interiors, *disjoint_holes],
                        )
                    else:
                        merged = big.union(rest_u)
                else:
                    merged = big.union(rest_u)
            else:
                merged = sh.union_all(group)
        for part in sh.get_parts(merged):
            if part.is_empty:
                continue
            if part.geom_type == "Polygon":
                polys.append(part)
            else:
                other.append(part)
    if other:
        return sh.union_all([*polys, *other])
    if not polys:
        return _EMPTY_GEOM
    if len(polys) == 1:
        return polys[0]
    polys.sort(key=lambda g: g.area, reverse=True)
    return sh.MultiPolygon(polys)


def _pt_in_ring(x: float, y: float, ring) -> bool:
    inside = False
    n = len(ring)
    if n < 3:
        return False
    x0, y0 = ring[-1]
    for x1, y1 in ring:
        if (y1 > y) != (y0 > y) and x < (x0 - x1) * (y - y1) / (y0 - y1) + x1:
            inside = not inside
        x0, y0 = x1, y1
    return inside


def _ring_bounds(ring):
    pts = np.asarray(ring, dtype=float)
    return (
        float(pts[:, 0].min()),
        float(pts[:, 1].min()),
        float(pts[:, 0].max()),
        float(pts[:, 1].max()),
    )


class CopperAtlas:
    """Shared, lazy physical layer masks for the audit; no global state or file IO."""

    def __init__(self, board: BoardGeometry, pads: list[Pad]):
        self.z = _levels(board)
        self.layers = list(self.z)
        layer_idx = {name: i for i, name in enumerate(self.layers)}
        self.pads = defaultdict(list)
        self._via_spans = defaultdict(list)
        self.spans = _ThermalSpansMap(self)
        self._raw_fills = defaultdict(list)
        self._raw_lines = defaultdict(list)
        self._raw_pads = defaultdict(list)
        self._raw_vias = defaultdict(list)
        self._raw_contacts = defaultdict(list)
        self._pad_shapes = {}
        self._poly_hole_bboxes = {}
        self._solid_clip_cache = {}
        self._los_cache = {}
        self._connectivity = {}
        self._fill_unions = {}
        self._solids = {}
        self._planes = {}
        self._twin_layer_of = {}
        self._prewarmed = False
        self._pool = None
        self._routes = {}
        self._roi_routes = {}
        self._roi_counts = defaultdict(int)
        self.holes = through_holes(board, self.layers)
        self.outline = None
        self._outline_bounds = None
        self._outline_area = 0.0
        self._outline_boundary = None
        self._outline_core_box = None
        self._outline_safe_boxes = ()
        if board.outline and len(board.outline.exterior_mm) >= 3:
            self.outline = _polygon(board.outline.exterior_mm, board.outline.cutouts_mm)
            sh.prepare(self.outline)
            self._outline_bounds = self.outline.bounds
            self._outline_area = float(self.outline.area)
            self._outline_boundary = self.outline.boundary
            sh.prepare(self._outline_boundary)
            ox0, oy0, ox1, oy1 = self._outline_bounds
            if ox1 > ox0 and oy1 > oy0:
                for frac in (0.01, 0.03, 0.06, 0.10):
                    dx = (ox1 - ox0) * frac
                    dy = (oy1 - oy0) * frac
                    cbox = (ox0 + dx, oy0 + dy, ox1 - dx, oy1 - dy)
                    if self.outline.covers(sh.box(*cbox)):
                        self._outline_core_box = cbox
                        break
                xs = np.linspace(ox0, ox1, 9)
                ys = np.linspace(oy0, oy1, 9)
                gx0, gy0 = np.meshgrid(xs[:-1], ys[:-1])
                gx1, gy1 = np.meshgrid(xs[1:], ys[1:])
                cells = sh.box(gx0.ravel(), gy0.ravel(), gx1.ravel(), gy1.ravel())
                cov = sh.covers(self.outline, cells)
                self._outline_safe_boxes = tuple(
                    (
                        float(gx0.ravel()[i]),
                        float(gy0.ravel()[i]),
                        float(gx1.ravel()[i]),
                        float(gy1.ravel()[i]),
                    )
                    for i in np.flatnonzero(cov).tolist()
                )
        drills = [
            _polygon(p.drill_outline_mm)
            if p.drill_outline_mm
            else sh.Point(xy(p)).buffer(p.drill_mm / 2, quad_segs=6)
            for p in board.pads
            if p.drill_mm > 0 and not p.plated
        ]
        self.void = _fast_disjoint_union(drills) if drills else None
        self._void_bounds = None
        self._void_parts = ()
        if self.void is not None and not self.void.is_empty:
            sh.prepare(self.void)
            self._void_bounds = self.void.bounds
            vparts = []
            for vp in sh.get_parts(self.void):
                if not vp.is_empty:
                    sh.prepare(vp)
                    vparts.append((vp.bounds, vp))
            self._void_parts = tuple(vparts)
        for poly in board.polygons:
            if not is_unassigned_net_name(poly.net) and poly.layer in self.z:
                if len(poly.exterior_mm) < 3 or any(len(h) < 3 for h in poly.holes_mm):
                    raise InvalidCopperError("Incomplete copper contour")
                self._raw_fills[poly.net, poly.layer].append(poly)
        for t in board.traces:
            if t.width_mm > 0 and t.layer in self.z and not is_unassigned_net_name(t.net):
                self._raw_lines[t.net, t.layer].append(t)
        for p in pads:
            for sub in p.copper_polygons:
                sub_holes = getattr(sub, "holes_mm", ())
                if len(sub.exterior_mm) < 3 or any(len(h) < 3 for h in sub_holes):
                    raise InvalidCopperError("Incomplete pad contour")
            for layer in self.layers if p.drill_mm else [p.layer]:
                if layer not in self.z:
                    continue
                key = p.net, layer
                self.pads[key].append(p)
                self._raw_pads[key].append(p)
                self._raw_contacts[key].append(p)
        raw_fill_area_ub = {}
        for fkey, raw_f in self._raw_fills.items():
            area_ub = 0.0
            for poly in raw_f:
                ex_pts = poly.exterior_mm
                xs_f = [pt[0] for pt in ex_pts]
                ys_f = [pt[1] for pt in ex_pts]
                area_ub += max(0.0, (max(xs_f) - min(xs_f)) * (max(ys_f) - min(ys_f)))
            raw_fill_area_ub[fkey] = area_ub
        self._raw_fill_area_ub = raw_fill_area_ub

        for v in self.holes:
            if (
                v.start_layer not in self.z
                or v.end_layer not in self.z
                or v.drill_mm <= 0
                or v.pad_mm < v.drill_mm
                or v.plating_m <= 0
            ):
                continue
            a, b = sorted((layer_idx[v.start_layer], layer_idx[v.end_layer]))
            if a == b:
                continue
            levels = self.layers[a : b + 1]
            self._via_spans[v.net].append((v, levels))
            for layer in levels:
                key = v.net, layer
                self._raw_vias[key].append(v)
                self._raw_contacts[key].append(v)

        self._prebuilt_poly_wkb = _get_clean_board_polygons(board)
        self._inputs=CopperInputs.current(board)
        self.fills = _LazyCopperMap(self._raw_fills, self._build_fills)
        self.lines = _LazyCopperMap(self._raw_lines, self._build_lines)
        self.contacts = _LazyCopperMap(self._raw_contacts, self._build_contacts)
        self.nets = {
            n
            for n, _ in (
                self._raw_fills.keys()
                | self._raw_lines.keys()
                | self._raw_contacts.keys()
            )
        }
        self._net_stats = {}
        for net in self.nets:
            n_anchors = sum(
                len(self.pads.get((net, layer), ())) + len(self._raw_vias.get((net, layer), ()))
                for layer in self.layers
            )
            n_rings = sum(
                1 + len(poly.holes_mm)
                for layer in self.layers
                for poly in self._raw_fills.get((net, layer), ())
            )
            n_traces = sum(len(self._raw_lines.get((net, layer), ())) for layer in self.layers)
            self._net_stats[net] = (n_anchors, n_rings, n_traces)

        # Detect identical inner reference planes (e.g. GND02 / GND11)
        # so 2D plane/solid unions and CDT meshes are computed once and shared exactly.
        for net in self.nets:
            candidates = []
            for layer in self.layers:
                key = (net, layer)
                if key not in self._raw_fills:
                    continue
                rf = self._raw_fills[key]
                rl = self._raw_lines.get(key, ())
                rp = self._raw_pads.get(key, ())
                rv = self._raw_vias.get(key, ())
                qsig = (
                    len(rf),
                    len(rf[0].exterior_mm),
                    len(rf[0].holes_mm),
                    rf[0].exterior_mm[0],
                    len(rl),
                    len(rp),
                    len(rv),
                )
                matched_twin = None
                for prev_layer, prev_qsig in candidates:
                    if prev_qsig != qsig:
                        continue
                    pkey = (net, prev_layer)
                    if (
                        rp == self._raw_pads.get(pkey, ())
                        and rv == self._raw_vias.get(pkey, ())
                        and [(t.start_mm, t.end_mm, t.width_mm) for t in rl]
                        == [
                            (t.start_mm, t.end_mm, t.width_mm)
                            for t in self._raw_lines.get(pkey, ())
                        ]
                        and [(p.exterior_mm, p.holes_mm) for p in rf]
                        == [(p.exterior_mm, p.holes_mm) for p in self._raw_fills[pkey]]
                    ):
                        matched_twin = prev_layer
                        break
                if matched_twin is not None:
                    self._twin_layer_of[key] = matched_twin
                else:
                    candidates.append((layer, qsig))

    def get_pool(self):
        if self._pool is None:
            n_w = min(8, os.cpu_count() or 4)
            if n_w >= 2:
                self._pool = ThreadPoolExecutor(max_workers=n_w)
        return self._pool

    def _pad_geom(self, p: Pad):
        pid = id(p)
        geom = self._pad_shapes.get(pid)
        if geom is None:
            try:
                geom = pad_shape(p)
            except ValueError as exc:
                raise InvalidCopperError("Incomplete pad contour") from exc
            if not geom.is_valid:
                geom = geom.buffer(0)
            self._pad_shapes[pid] = geom
        return geom

    def _build_fills(self, _key, polys):
        wkb_map = self._prebuilt_poly_wkb
        if not wkb_map:
            if self._inputs:
                def build(p):
                    return _polygon(p.exterior_mm,p.holes_mm)
                return [self._inputs.polygon(p,build) for p in polys]
            return [_polygon(p.exterior_mm, p.holes_mm) for p in polys]
        out = []
        for p in polys:
            if len(p.exterior_mm) < 3 or any(len(h) < 3 for h in p.holes_mm):
                raise InvalidCopperError("Incomplete copper contour")
            raw_wkb = wkb_map.get(id(p))
            if raw_wkb is not None:
                out.append(sh.from_wkb(raw_wkb))
            else:
                out.append(_polygon(p.exterior_mm, p.holes_mm))
        return out

    def _build_lines(self, _key, traces):
        if not traces:
            return []
        segs = sh.linestrings([(t.start_mm, t.end_mm) for t in traces])
        radii = np.asarray([t.width_mm * 0.5 for t in traces], dtype=float)
        return list(sh.buffer(segs, radii, quad_segs=6))

    def _build_contacts(self, key, _items):
        out = [self._pad_geom(p) for p in self._raw_pads.get(key, ())]
        vias = self._raw_vias.get(key, ())
        if vias:
            pts = sh.points([xy(v) for v in vias])
            radii = np.asarray([v.pad_mm * 0.5 for v in vias], dtype=float)
            out.extend(sh.buffer(pts, radii, quad_segs=8))
        return out

    def _fill_union(self, key):
        if key not in self._fill_unions:
            twin = self._twin_layer_of.get(key)
            if twin is not None:
                self._fill_unions[key] = self._fill_union((key[0], twin))
            else:
                raw = self.fills.get(key, ())
                geom = _EMPTY_GEOM if not raw else _fast_disjoint_union(raw)
                if not geom.is_empty:
                    sh.prepare(geom)
                self._fill_unions[key] = geom
        return self._fill_unions[key]

    def _build_thermal_spans(self, net, raw_list):
        if len(raw_list) <= 4:
            return list(raw_list)
        layer_idx = {name: i for i, name in enumerate(self.layers)}
        n_v = len(raw_list)
        pts = sh.points([(v.x_mm, v.y_mm) for v, _ in raw_list])
        cov_by_lyr = {}
        cost_mat = {}
        for lyr in self.layers:
            key = (net, lyr)
            if key not in self._raw_fills or self._raw_fill_area_ub.get(key, 0.0) <= 1.0:
                continue
            pl = self.plane(net, lyr)
            if pl.is_empty or pl.area <= 1.0:
                continue
            cov_arr = np.asarray(sh.covers(pl, pts), dtype=bool)
            if not cov_arr.any():
                continue
            cov_by_lyr[lyr] = cov_arr
            pl_v = int(sh.get_num_coordinates(pl))
            sol = self.solid(net, lyr)
            sol_parts = [g for g in sh.get_parts(sol) if g.geom_type == "Polygon"]
            if len(sol_parts) <= 1:
                sv = int(sh.get_num_coordinates(sol))
                cost_mat[lyr] = np.full(n_v, sv + pl_v // 2, dtype=np.int32)
            else:
                part_v = sh.get_num_coordinates(sol_parts)
                l_costs = np.full(n_v, int(part_v[0]) + pl_v // 2, dtype=np.int32)
                hit_v = np.flatnonzero(cov_arr)
                stree = sh.STRtree(sol_parts)
                vi_q, pi_q = stree.query(pts[hit_v])
                for v_sub, p_i in zip(vi_q.tolist(), pi_q.tolist(), strict=True):
                    c_val = int(part_v[p_i]) + pl_v // 2
                    vid_real = int(hit_v[v_sub])
                    if c_val < l_costs[vid_real]:
                        l_costs[vid_real] = c_val
                cost_mat[lyr] = l_costs
        if not cov_by_lyr:
            return list(raw_list)
        out = []
        for idx_v, (v, levels) in enumerate(raw_list):
            if v.is_tht_pad:
                out.append((v, levels))
                continue
            ordered = sorted(
                levels,
                key=lambda lyr: (
                    0 if (lyr in cov_by_lyr and bool(cov_by_lyr[lyr][idx_v])) else 1,
                    int(cost_mat[lyr][idx_v]) if lyr in cost_mat else 1_000_000,
                    layer_idx[lyr],
                ),
            )
            out.append((v, ordered))
        return out

    def _outline_covers_poly(self, gp) -> bool:
        ox0, oy0, ox1, oy1 = self._outline_bounds
        gb0, gb1, gb2, gb3 = gp.bounds
        if gb0 < ox0 or gb1 < oy0 or gb2 > ox1 or gb3 > oy1:
            return False
        if self._outline_boundary.intersects(gp):
            return self.outline.covers(gp)
        pt0 = gp.exterior.coords[0]
        return bool(self.outline.covers(sh.Point(pt0[0], pt0[1])))

    def clip(self, geometry):
        if geometry.is_empty:
            return geometry
        bx0, by0, bx1, by1 = geometry.bounds
        if self.outline is not None:
            cb = self._outline_core_box
            in_safe = (
                cb is not None
                and bx0 >= cb[0]
                and by0 >= cb[1]
                and bx1 <= cb[2]
                and by1 <= cb[3]
            ) or any(
                bx0 >= sx0 and by0 >= sy0 and bx1 <= sx1 and by1 <= sy1
                for sx0, sy0, sx1, sy1 in self._outline_safe_boxes
            )
            if not in_safe:
                if geometry.geom_type == "MultiPolygon":
                    g_parts = sh.get_parts(geometry)
                    kept_p = []
                    changed_p = False
                    for gp in g_parts:
                        gb0, gb1, gb2, gb3 = gp.bounds
                        gp_safe = (
                            cb is not None
                            and gb0 >= cb[0]
                            and gb1 >= cb[1]
                            and gb2 <= cb[2]
                            and gb3 <= cb[3]
                        ) or any(
                            gb0 >= sx0 and gb1 >= sy0 and gb2 <= sx1 and gb3 <= sy1
                            for sx0, sy0, sx1, sy1 in self._outline_safe_boxes
                        )
                        if gp_safe or self._outline_covers_poly(gp):
                            kept_p.append(gp)
                        else:
                            changed_p = True
                            clipped_gp = gp.intersection(self.outline)
                            if not clipped_gp.is_empty:
                                for sp in sh.get_parts(clipped_gp):
                                    if sp.geom_type == "Polygon" and not sp.is_empty:
                                        kept_p.append(sp)
                    if changed_p:
                        if not kept_p:
                            return _EMPTY_GEOM
                        kept_p.sort(key=lambda g: g.area, reverse=True)
                        geometry = kept_p[0] if len(kept_p) == 1 else sh.MultiPolygon(kept_p)
                        bx0, by0, bx1, by1 = geometry.bounds
                elif geometry.geom_type == "Polygon":
                    if not self._outline_covers_poly(geometry):
                        geometry = geometry.intersection(self.outline)
                        if geometry.is_empty:
                            return geometry
                        bx0, by0, bx1, by1 = geometry.bounds
                elif not self.outline.covers(geometry):
                    geometry = geometry.intersection(self.outline)
                    if geometry.is_empty:
                        return geometry
                    bx0, by0, bx1, by1 = geometry.bounds
        if self._void_parts:
            hit_vp = [
                vp
                for (vx0, vy0, vx1, vy1), vp in self._void_parts
                if bx1 >= vx0
                and bx0 <= vx1
                and by1 >= vy0
                and by0 <= vy1
                and vp.intersects(geometry)
            ]
            if hit_vp:
                sub_v = hit_vp[0] if len(hit_vp) == 1 else sh.union_all(hit_vp)
                geometry = geometry.difference(sub_v)
        return geometry

    @staticmethod
    def _uncovered_by_fill(fill_u, fill_bnd, centers_xy: np.ndarray, geoms_arr: np.ndarray):
        """Fast exact-conservative `~fill_u.covers(geoms_arr)` avoiding Polygon.covers(Polygon)."""
        in_c = np.asarray(sh.covers(fill_u, sh.points(centers_xy)), dtype=bool)
        uncov = ~in_c
        in_ids = np.flatnonzero(in_c)
        if len(in_ids):
            hit_b = np.asarray(sh.intersects(fill_bnd, geoms_arr[in_ids]), dtype=bool)
            if hit_b.any():
                uncov[in_ids[hit_b]] = True
        return uncov

    def _collect_extra_outside_fill(self, key, fill_u, *, prewarmed_pads=False):
        fill_bnd = fill_u.boundary
        sh.prepare(fill_bnd)
        extra = []
        raw_traces = self._raw_lines.get(key, ())
        if raw_traces:
            ends = np.asarray([(t.start_mm, t.end_mm) for t in raw_traces], dtype=float)
            radii = np.asarray([t.width_mm * 0.5 for t in raw_traces], dtype=float)
            lo = np.minimum(ends[:, 0], ends[:, 1]) - radii[:, None]
            hi = np.maximum(ends[:, 0], ends[:, 1]) + radii[:, None]
            t_centers = (ends[:, 0] + ends[:, 1]) * 0.5
            t_boxes = sh.box(lo[:, 0], lo[:, 1], hi[:, 0], hi[:, 1])
            uncov = self._uncovered_by_fill(fill_u, fill_bnd, t_centers, t_boxes)
            if uncov.any():
                sub_ends = ends[uncov]
                t_bufs = sh.buffer(
                    sh.linestrings(sub_ends), radii[uncov], quad_segs=6
                )
                uncov2 = self._uncovered_by_fill(
                    fill_u, fill_bnd, t_centers[uncov], t_bufs
                )
                if uncov2.any():
                    extra.extend(t_bufs[uncov2])
        raw_pads = self._raw_pads.get(key, ())
        if raw_pads:
            simple_pads = [p for p in raw_pads if not p.copper_polygons]
            custom_pads = [p for p in raw_pads if p.copper_polygons]
            cand_pads = []
            cand_centers = []
            if custom_pads:
                c_b = []
                c_cen = []
                for cp in custom_pads:
                    cxs = [pt[0] for sub in cp.copper_polygons for pt in sub.exterior_mm]
                    cys = [pt[1] for sub in cp.copper_polygons for pt in sub.exterior_mm]
                    if cxs:
                        bx0, by0, bx1, by1 = min(cxs), min(cys), max(cxs), max(cys)
                        c_b.append((bx0, by0, bx1, by1))
                        c_cen.append(((bx0 + bx1) * 0.5, (by0 + by1) * 0.5))
                    else:
                        c_b.append((cp.x_mm, cp.y_mm, cp.x_mm, cp.y_mm))
                        c_cen.append((cp.x_mm, cp.y_mm))
                cb_arr = np.asarray(c_b, dtype=float)
                cc_arr = np.asarray(c_cen, dtype=float)
                c_boxes = sh.box(cb_arr[:, 0], cb_arr[:, 1], cb_arr[:, 2], cb_arr[:, 3])
                uncov_c = self._uncovered_by_fill(fill_u, fill_bnd, cc_arr, c_boxes)
                for idx_c in np.flatnonzero(uncov_c).tolist():
                    cand_pads.append(custom_pads[idx_c])
                    cand_centers.append(c_cen[idx_c])
            if simple_pads:
                px = np.asarray([p.x_mm for p in simple_pads], dtype=float)
                py = np.asarray([p.y_mm for p in simple_pads], dtype=float)
                pr = np.asarray(
                    [math.hypot(p.width_mm, p.height_mm) * 0.5 for p in simple_pads],
                    dtype=float,
                )
                p_cen = np.column_stack((px, py))
                p_boxes = sh.box(px - pr, py - pr, px + pr, py + pr)
                uncov_p = self._uncovered_by_fill(fill_u, fill_bnd, p_cen, p_boxes)
                for idx_p in np.flatnonzero(uncov_p).tolist():
                    cand_pads.append(simple_pads[idx_p])
                    cand_centers.append((float(px[idx_p]), float(py[idx_p])))
            if cand_pads:
                if prewarmed_pads:
                    p_geoms = np.asarray(
                        [self._pad_shapes[id(p)] for p in cand_pads], dtype=object
                    )
                else:
                    p_geoms = np.asarray([self._pad_geom(p) for p in cand_pads], dtype=object)
                uncov_pg = self._uncovered_by_fill(
                    fill_u,
                    fill_bnd,
                    np.asarray(cand_centers, dtype=float),
                    p_geoms,
                )
                if uncov_pg.any():
                    extra.extend(p_geoms[uncov_pg])
        raw_vias = self._raw_vias.get(key, ())
        if raw_vias:
            vxy = np.asarray([xy(v) for v in raw_vias], dtype=float)
            vr = np.asarray([v.pad_mm * 0.5 for v in raw_vias], dtype=float)
            v_boxes = sh.box(vxy[:, 0] - vr, vxy[:, 1] - vr, vxy[:, 0] + vr, vxy[:, 1] + vr)
            uncov_v = self._uncovered_by_fill(fill_u, fill_bnd, vxy, v_boxes)
            if uncov_v.any():
                v_bufs = sh.buffer(sh.points(vxy[uncov_v]), vr[uncov_v], quad_segs=8)
                uncov_vb = self._uncovered_by_fill(fill_u, fill_bnd, vxy[uncov_v], v_bufs)
                if uncov_vb.any():
                    extra.extend(v_bufs[uncov_vb])
        return extra

    def solid(self, net, layer):
        key = net, layer
        if key not in self._solids:
            twin = self._twin_layer_of.get(key)
            if twin is not None:
                self._solids[key] = self.solid(net, twin)
                return self._solids[key]
            if (
                key not in self._raw_fills
                and key not in self._raw_lines
                and key not in self._raw_contacts
            ):
                self._solids[key] = _EMPTY_GEOM
                return _EMPTY_GEOM
            fill_u = self._fill_union(key)
            if fill_u.is_empty:
                parts = [*self.lines.get(key, ()), *self.contacts.get(key, ())]
                if not parts:
                    self._solids[key] = _EMPTY_GEOM
                elif len(parts) <= 32:
                    self._solids[key] = self.clip(sh.union_all(parts))
                else:
                    self._solids[key] = self.clip(_fast_disjoint_union(parts))
            else:
                extra = self._collect_extra_outside_fill(key, fill_u)
                if not extra:
                    self._solids[key] = self.plane(net, layer)
                else:
                    plane_geom = self.plane(net, layer)
                    clipped_extra = [
                        cg for g in extra if not (cg := self.clip(g)).is_empty
                    ]
                    if not clipped_extra:
                        self._solids[key] = plane_geom
                    else:
                        fill_parts = [
                            p
                            for p in sh.get_parts(plane_geom)
                            if not p.is_empty and p.geom_type == "Polygon"
                        ]
                        self._solids[key] = _fast_disjoint_union(
                            [*fill_parts, *clipped_extra]
                        )
        return self._solids[key]

    def plane(self, net, layer):
        key = net, layer
        if key not in self._planes:
            twin = self._twin_layer_of.get(key)
            if twin is not None:
                self._planes[key] = self.plane(net, twin)
            else:
                geom = self.clip(self._fill_union(key))
                sh.prepare(geom)
                self._planes[key] = geom
        return self._planes[key]

    def _poly_clipped_to_roi(self, poly, bounds, roi_box):
        x0, y0, x1, y1 = bounds
        pid = id(poly)
        cached = self._poly_hole_bboxes.get(pid)
        if cached is None:
            ext_b = _ring_bounds(poly.exterior_mm)
            if poly.holes_mm:
                h_boxes = np.asarray([_ring_bounds(h) for h in poly.holes_mm], dtype=float)
            else:
                h_boxes = np.empty((0, 4), dtype=float)
            cached = (poly, ext_b, h_boxes)
            self._poly_hole_bboxes[pid] = cached
        _, ext_b, h_boxes = cached
        if ext_b[2] < x0 or ext_b[0] > x1 or ext_b[3] < y0 or ext_b[1] > y1:
            return None
        if len(h_boxes):
            mask = (
                (h_boxes[:, 2] >= x0)
                & (h_boxes[:, 0] <= x1)
                & (h_boxes[:, 3] >= y0)
                & (h_boxes[:, 1] <= y1)
            )
            local_holes = [poly.holes_mm[i] for i in np.flatnonzero(mask)]
        else:
            local_holes = ()
        g = _polygon(poly.exterior_mm, local_holes).intersection(roi_box)
        return None if g.is_empty else g

    def _clip_materialized_solid(self, solid_geom, bounds, roi_box):
        if solid_geom.is_empty:
            return _EMPTY_GEOM
        x0, y0, x1, y1 = bounds
        sbx0, sby0, sbx1, sby1 = solid_geom.bounds
        if sbx1 < x0 or sbx0 > x1 or sby1 < y0 or sby0 > y1:
            return _EMPTY_GEOM
        if sh.get_num_coordinates(solid_geom) <= 512:
            return solid_geom.intersection(roi_box)
        sid = id(solid_geom)
        entries = self._solid_clip_cache.get(sid)
        if entries is None:
            built_entries = []
            for part in sh.get_parts(solid_geom):
                if part.is_empty:
                    continue
                pb = part.bounds
                if part.geom_type == "Polygon" and len(part.interiors) >= 16:
                    shell_p = sh.Polygon(part.exterior)
                    h_polys = tuple(sh.Polygon(r) for r in part.interiors)
                    h_tree = sh.STRtree(h_polys)
                    built_entries.append((part, pb, shell_p, h_polys, h_tree))
                else:
                    built_entries.append((part, pb, None, None, None))
            entries = (solid_geom, tuple(built_entries))
            self._solid_clip_cache[sid] = entries
        clipped = []
        for part, (pb0, pb1, pb2, pb3), shell_p, h_polys, h_tree in entries[1]:
            if pb2 < x0 or pb0 > x1 or pb3 < y0 or pb1 > y1:
                continue
            if pb0 >= x0 and pb1 >= y0 and pb2 <= x1 and pb3 <= y1:
                clipped.append(part)
                continue
            if shell_p is None:
                cg = part.intersection(roi_box)
                if not cg.is_empty:
                    clipped.append(cg)
            else:
                local_shell = shell_p.intersection(roi_box)
                if local_shell.is_empty:
                    continue
                h_hits = h_tree.query(roi_box)
                if len(h_hits) == 0:
                    clipped.append(local_shell)
                else:
                    local_holes = sh.union_all([h_polys[int(k)] for k in h_hits])
                    cg = local_shell.difference(local_holes)
                    if not cg.is_empty:
                        clipped.append(cg)
        if not clipped:
            return _EMPTY_GEOM
        if len(clipped) == 1:
            return clipped[0]
        return sh.union_all(clipped)

    def solid_roi(self, net, layer, bounds):
        key = net, layer
        x0, y0, x1, y1 = bounds
        roi_box = sh.box(x0, y0, x1, y1)
        twin = self._twin_layer_of.get(key)
        if key in self._solids or (twin is not None and (net, twin) in self._solids):
            return self._clip_materialized_solid(self.solid(net, layer), bounds, roi_box)
        fill_parts = []
        for poly in self._raw_fills.get(key, ()):
            g = self._poly_clipped_to_roi(poly, bounds, roi_box)
            if g is not None:
                fill_parts.append(g)
        fill_roi = sh.union_all(fill_parts) if fill_parts else sh.GeometryCollection()
        has_fill = not fill_roi.is_empty
        if has_fill:
            sh.prepare(fill_roi)
        parts = [fill_roi] if has_fill else []
        local_traces = [
            t
            for t in self._raw_lines.get(key, ())
            if max(t.start_mm[0], t.end_mm[0]) + t.width_mm * 0.5 >= x0
            and min(t.start_mm[0], t.end_mm[0]) - t.width_mm * 0.5 <= x1
            and max(t.start_mm[1], t.end_mm[1]) + t.width_mm * 0.5 >= y0
            and min(t.start_mm[1], t.end_mm[1]) - t.width_mm * 0.5 <= y1
        ]
        if local_traces:
            segs = sh.linestrings([(t.start_mm, t.end_mm) for t in local_traces])
            radii = np.asarray([t.width_mm * 0.5 for t in local_traces], dtype=float)
            if has_fill:
                ends = np.asarray([(t.start_mm, t.end_mm) for t in local_traces], dtype=float)
                lo = np.minimum(ends[:, 0], ends[:, 1]) - radii[:, None]
                hi = np.maximum(ends[:, 0], ends[:, 1]) + radii[:, None]
                uncov = ~sh.covers(fill_roi, sh.box(lo[:, 0], lo[:, 1], hi[:, 0], hi[:, 1]))
                if uncov.any():
                    t_bufs = sh.buffer(segs[uncov], radii[uncov], quad_segs=6)
                    parts.extend(t_bufs[~sh.covers(fill_roi, t_bufs)])
            else:
                parts.extend(sh.buffer(segs, radii, quad_segs=6))
        local_pad_geoms = []
        for p in self._raw_pads.get(key, ()):
            if p.copper_polygons or (
                p.x_mm + p.width_mm * 0.5 >= x0
                and p.x_mm - p.width_mm * 0.5 <= x1
                and p.y_mm + p.height_mm * 0.5 >= y0
                and p.y_mm - p.height_mm * 0.5 <= y1
            ):
                pg = self._pad_geom(p)
                if pg.intersects(roi_box):
                    local_pad_geoms.append(pg)
        if local_pad_geoms:
            if has_fill:
                p_arr = np.asarray(local_pad_geoms, dtype=object)
                parts.extend(p_arr[~sh.covers(fill_roi, p_arr)])
            else:
                parts.extend(local_pad_geoms)
        local_vias = [
            v
            for v in self._raw_vias.get(key, ())
            if v.x_mm + v.pad_mm * 0.5 >= x0
            and v.x_mm - v.pad_mm * 0.5 <= x1
            and v.y_mm + v.pad_mm * 0.5 >= y0
            and v.y_mm - v.pad_mm * 0.5 <= y1
        ]
        if local_vias:
            vxy = np.asarray([xy(v) for v in local_vias], dtype=float)
            radii = np.asarray([v.pad_mm * 0.5 for v in local_vias], dtype=float)
            if has_fill:
                v_boxes = sh.box(
                    vxy[:, 0] - radii, vxy[:, 1] - radii, vxy[:, 0] + radii, vxy[:, 1] + radii
                )
                uncov_v = ~sh.covers(fill_roi, v_boxes)
                if uncov_v.any():
                    v_bufs = sh.buffer(sh.points(vxy[uncov_v]), radii[uncov_v], quad_segs=6)
                    parts.extend(v_bufs[~sh.covers(fill_roi, v_bufs)])
            else:
                parts.extend(sh.buffer(sh.points(vxy), radii, quad_segs=6))
        if not parts:
            return sh.GeometryCollection()
        geom = parts[0] if len(parts) == 1 else _fast_disjoint_union(parts).intersection(roi_box)
        if geom.is_empty:
            return geom
        if self.outline is not None and not self.outline.covers(geom):
            geom = geom.intersection(self.outline)
        if self.void is not None and not geom.is_empty and self.void.intersects(geom):
            local_void = self.void.intersection(roi_box)
            if not local_void.is_empty:
                geom = geom.difference(local_void)
        return geom

    def _roi_network(self, net, bounds, *, exact_layers=False):
        rkey = (net, bounds, exact_layers)
        net_roi = self._roi_routes.get(rkey)
        if net_roi is None:
            if len(self._roi_routes) >= 128:
                self._roi_routes.pop(next(iter(self._roi_routes)))
            net_roi = _Network(self, net, roi_bounds=bounds, exact_layers=exact_layers)
            self._roi_routes[rkey] = net_roi
            self._roi_counts[net] += 1
        return net_roi

    def _direct_los_route(self, start, end):
        sx, sy = xy(start)
        ex, ey = xy(end)
        if (sx, sy) == (ex, ey):
            return None
        net = start.net
        existing_nw = self._routes.get(net)
        if existing_nw is not None:
            s_nodes = existing_nw.ports.get(start)
            e_nodes = existing_nw.ports.get(end)
            if not s_nodes or not e_nodes:
                return None
            p0_los = None
            for sn in s_nodes:
                s_lyr = existing_nw.level[sn]
                if (net, s_lyr) not in self._raw_fills:
                    continue
                s_isl = existing_nw.island[sn]
                if s_isl.is_empty:
                    continue
                for en in e_nodes:
                    if existing_nw.level[en] == s_lyr and existing_nw.island[en] is s_isl:
                        if (
                            len(s_isl.interiors) < 48
                            and int(sh.get_num_coordinates(s_isl)) < 2500
                        ):
                            sh.prepare(s_isl)
                            is_cov = bool(s_isl.covers(sh.LineString([(sx, sy), (ex, ey)])))
                        else:
                            if p0_los is None:
                                p0_los = np.asarray([[sx, sy]], dtype=np.float64)
                                p1_los = np.asarray([[ex, ey]], dtype=np.float64)
                            e_pg = _ensure_poly_edge_index(s_isl, self._los_cache)
                            is_cov = bool(_fast_poly_covers_coords_entry(e_pg, p0_los, p1_los)[0])
                        if is_cov:
                            z_l = self.z[s_lyr]
                            return Route(
                                math.hypot(ex - sx, ey - sy),
                                ((sx, sy, z_l), (ex, ey, z_l)),
                                (s_lyr, s_lyr),
                                True,
                            )
            return None
        s_lyrs = self.layers if start.drill_mm else (start.layer,)
        e_lyrs = set(self.layers) if end.drill_mm else {end.layer}
        seg_arr = None
        for lyr in s_lyrs:
            if lyr not in e_lyrs or lyr not in self.z:
                continue
            key = (net, lyr)
            if key not in self._raw_fills:
                continue
            solid_g = self.solid(net, lyr)
            if solid_g.is_empty:
                continue
            sid = id(solid_g)
            parts = self._los_cache.get(sid)
            if parts is None:
                parts = tuple(
                    g
                    for g in sh.get_parts(solid_g)
                    if g.geom_type == "Polygon" and not g.is_empty
                )
                for pg in parts:
                    sh.prepare(pg)
                self._los_cache[sid] = parts
            if not parts:
                continue
            if seg_arr is None:
                p0_los = np.asarray([[sx, sy]], dtype=np.float64)
                p1_los = np.asarray([[ex, ey]], dtype=np.float64)
                pt_s = sh.Point(sx, sy)
                pt_e = sh.Point(ex, ey)
                seg_arr = True
            for pg in parts:
                if pg.covers(pt_s) and pg.covers(pt_e):
                    if len(pg.interiors) < 48 and int(sh.get_num_coordinates(pg)) < 2500:
                        is_cov = bool(pg.covers(sh.LineString([(sx, sy), (ex, ey)])))
                    else:
                        e_pg = _ensure_poly_edge_index(pg, self._los_cache)
                        is_cov = bool(_fast_poly_covers_coords_entry(e_pg, p0_los, p1_los)[0])
                    if is_cov:
                        z_l = self.z[lyr]
                        return Route(
                            math.hypot(ex - sx, ey - sy),
                            ((sx, sy, z_l), (ex, ey, z_l)),
                            (lyr, lyr),
                            True,
                        )
                    break
        return None

    def _net_pad_components(self, net):
        comp_map = self._connectivity.get(net)
        if comp_map is not None:
            return comp_map
        barrels = defaultdict(list)
        spans = self._via_spans[net]
        for v, span in spans:
            for layer in span:
                barrels[layer].append(v)
        parent = []

        def _new_comp():
            cid = len(parent)
            parent.append(cid)
            return cid

        def _find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def _union(a, b):
            ra, rb = _find(a), _find(b)
            if ra != rb:
                parent[rb] = ra

        drilled = {}
        pad_nodes = defaultdict(list)
        twin_templates = {}
        for layer in self.layers:
            pads_l = self.pads[net, layer]
            bars_l = barrels[layer]
            if not pads_l and not bars_l:
                continue
            anchors = sorted({xy(p) for p in (*pads_l, *bars_l)})
            key = (net, layer)
            twin_src = self._twin_layer_of.get(key)
            if twin_src is not None and twin_src in twin_templates:
                t_anc, t_rel, t_cnt = twin_templates[twin_src]
                if t_anc == anchors:
                    base_c = len(parent)
                    for _ in range(t_cnt):
                        _new_comp()
                    xy_to_c = {pt_xy: base_c + rel for pt_xy, rel in t_rel.items()}
                    for pad in pads_l:
                        c_id = xy_to_c.get(xy(pad))
                        if c_id is not None:
                            pad_nodes[pad].append(c_id)
                    for v in bars_l:
                        c_id = xy_to_c.get(xy(v))
                        if c_id is not None:
                            drilled[v, layer] = c_id
                    continue
            solid_g = self.solid(net, layer)
            pieces = [
                g for g in sh.get_parts(solid_g) if g.geom_type == "Polygon" and g.area >= 1e-12
            ]
            if not pieces:
                continue
            pts = sh.points(anchors)
            base_c = len(parent)
            xy_to_c = {}
            if len(pieces) > 4:
                ptree = sh.STRtree(pieces)
                ah, ph = ptree.query(pts)
                cbp = defaultdict(list)
                for a_i, p_i in zip(ah.tolist(), ph.tolist(), strict=True):
                    cbp[p_i].append(a_i)
                p_iter = ((pieces[p_i], sorted(cbp[p_i])) for p_i in sorted(cbp))
            else:
                all_ids = list(range(len(anchors)))
                p_iter = ((pc, all_ids) for pc in pieces)
            for pc, c_ids in p_iter:
                sh.prepare(pc)
                cov = sh.covers(pc, pts[c_ids])
                hit_k = np.flatnonzero(cov).tolist()
                if not hit_k:
                    continue
                cid = _new_comp()
                for k in hit_k:
                    xy_to_c[anchors[c_ids[k]]] = cid
            if layer not in twin_templates:
                twin_templates[layer] = (
                    anchors,
                    {pt_xy: cid - base_c for pt_xy, cid in xy_to_c.items()},
                    len(parent) - base_c,
                )
            for pad in pads_l:
                c_id = xy_to_c.get(xy(pad))
                if c_id is not None:
                    pad_nodes[pad].append(c_id)
            for v in bars_l:
                c_id = xy_to_c.get(xy(v))
                if c_id is not None:
                    drilled[v, layer] = c_id
        for p_nodes in pad_nodes.values():
            if len(p_nodes) > 1:
                p0 = p_nodes[0]
                for pk in p_nodes[1:]:
                    _union(p0, pk)
        for v, span in spans:
            for la, lb in pairwise(span):
                ca = drilled.get((v, la))
                cb = drilled.get((v, lb))
                if ca is not None and cb is not None:
                    _union(ca, cb)
        comp_map = {pad: _find(cids[0]) for pad, cids in pad_nodes.items() if cids}
        self._connectivity[net] = comp_map
        return comp_map

    def is_pair_connected(self, net, a, b) -> bool:
        if net in self._routes and self._routes[net]._comp_id is not None:
            nw = self._routes[net]
            comp = nw._comp_id
            na = nw.ports.get(a)
            nb = nw.ports.get(b)
            return bool(na and nb and not {comp[s] for s in na}.isdisjoint(comp[e] for e in nb))
        comp_map = self._net_pad_components(net)
        ca = comp_map.get(a)
        return ca is not None and ca == comp_map.get(b)

    def min_connected_3d_lb(self, start, targets):
        """Exact 3D Euclidean lower bound to `targets` verified in `start`'s connected component."""
        if not targets or start.net not in self.nets:
            return None
        net = start.net
        if net in self._routes and self._routes[net]._comp_id is not None:
            nw = self._routes[net]
            s_nodes = nw.ports.get(start)
            if not s_nodes:
                return None
            s_comps = {nw._comp_id[s] for s in s_nodes}
            conn_t = [
                t
                for t in targets
                if t.net == net
                and any(nw._comp_id[gn] in s_comps for gn in nw.ports.get(t, ()))
            ]
        else:
            comp_map = self._net_pad_components(net)
            sc = comp_map.get(start)
            if sc is None:
                return None
            conn_t = [t for t in targets if t.net == net and comp_map.get(t) == sc]
        if not conn_t:
            return None
        sx, sy = xy(start)
        s_tht = bool(start.drill_mm)
        sz = 0.0 if s_tht else self.z.get(start.layer, 0.0)
        best_d = math.inf
        for t in conn_t:
            dz = (
                0.0
                if (s_tht or t.drill_mm or start.layer == t.layer)
                else abs(sz - self.z.get(t.layer, sz))
            )
            d = math.hypot(t.x_mm - sx, t.y_mm - sy, dz)
            if d < best_d:
                best_d = d
        return best_d if math.isfinite(best_d) else None

    def prewarm(self, pour_nets, route_nets, extra_nets=(), sensitive_layers=None):
        """Materialize solids and compact signal networks concurrently across GEOS threads."""
        if self._prewarmed:
            return
        self._prewarmed = True
        pour_set = set(pour_nets) & self.nets
        route_set = set(route_nets) & self.nets
        extra_set = set(extra_nets) & self.nets
        all_nets = pour_set | route_set | extra_set
        if len(all_nets) < 8:
            return
        n_workers = min(12, os.cpu_count() or 4)
        if n_workers < 2:
            return
        sens_lyrs = set(self.layers) if sensitive_layers is None else set(sensitive_layers)
        heavy_ref_nets = {
            n
            for n in route_set
            if self._net_stats.get(n, (0, 0, 0))[0] >= 4000
        }

        # 1. Pre-populate _pad_shapes ONLY for non-poured prewarmed layers & shared THT/custom pads.
        for key, plist in self._raw_pads.items():
            n_k, lyr_k = key
            in_scope = (
                (n_k in pour_set and key in self._raw_fills)
                or n_k in heavy_ref_nets
                or (n_k in extra_set and lyr_k in sens_lyrs)
            )
            if not in_scope:
                continue
            has_fill = key in self._raw_fills
            for p in plist:
                if (not has_fill or p.drill_mm or p.copper_polygons) and id(
                    p
                ) not in self._pad_shapes:
                    self._pad_geom(p)

        # 2. Build non-twin (net, layer) fill_union / plane / solid concurrently,
        # sorted heaviest-first so 15k-vertex reference planes never straggle at the tail.
        def _key_weight(k):
            rf = self._raw_fills.get(k, ())
            fv = sum(len(p.exterior_mm) + sum(len(h) for h in p.holes_mm) for p in rf)
            nl = len(self._raw_lines.get(k, ())) + len(self._raw_contacts.get(k, ()))
            return fv + 12 * nl

        wanted_keys = set()
        for n in pour_set:
            for lyr in self.layers:
                if (n, lyr) in self._raw_fills and (
                    n in heavy_ref_nets or self._raw_fill_area_ub.get((n, lyr), 0.0) >= 2.0
                ):
                    wanted_keys.add((n, lyr))
        for n in heavy_ref_nets:
            for lyr in self.layers:
                if (n, lyr) in self._raw_fills or (n, lyr) in self._raw_lines:
                    wanted_keys.add((n, lyr))
        for n in extra_set:
            for lyr in sens_lyrs:
                if (n, lyr) in self._raw_fills or len(
                    self._raw_lines.get((n, lyr), ())
                ) >= 32:
                    wanted_keys.add((n, lyr))

        layer_keys = sorted(
            (
                k
                for k in wanted_keys
                if k not in self._solids
                and k not in self._twin_layer_of
                and (k in self._raw_fills or _key_weight(k) >= 400)
            ),
            key=lambda k: (-_key_weight(k), k),
        )

        def _build_layer_key(key):
            raw_f = self._raw_fills.get(key)
            if raw_f:
                built_f = self._build_fills(key, raw_f)
                fill_u = _fast_disjoint_union(built_f)
                if not fill_u.is_empty:
                    sh.prepare(fill_u)
                plane_g = self.clip(fill_u)
                sh.prepare(plane_g)
            else:
                built_f = None
                fill_u = _EMPTY_GEOM
                plane_g = _EMPTY_GEOM

            if fill_u.is_empty:
                l_parts = self._build_lines(key, self._raw_lines.get(key, ()))
                c_parts = self._build_contacts(key, ())
                all_p = [*l_parts, *c_parts]
                solid_g = _EMPTY_GEOM if not all_p else self.clip(_fast_disjoint_union(all_p))
                return key, built_f, fill_u, plane_g, solid_g

            if (
                plane_g.area < 2.0
                and key[0] not in heavy_ref_nets
                and key[0] not in extra_set
            ):
                return key, built_f, fill_u, plane_g, None

            extra = self._collect_extra_outside_fill(key, fill_u, prewarmed_pads=False)
            if not extra:
                solid_g = plane_g
            else:
                clipped_extra = [cg for g in extra if not (cg := self.clip(g)).is_empty]
                if not clipped_extra:
                    solid_g = plane_g
                else:
                    fill_parts = [
                        p
                        for p in sh.get_parts(plane_g)
                        if not p.is_empty and p.geom_type == "Polygon"
                    ]
                    solid_g = _fast_disjoint_union([*fill_parts, *clipped_extra])
            return key, built_f, fill_u, plane_g, solid_g

        # Batch-buffer all small sensitive aggressor traces/vias in 2 C calls so
        # `check_sensitive` never buffers 1,000 trace nets one by one.
        small_sens_keys = [
            (n, lyr)
            for n in extra_set
            for lyr in sens_lyrs
            if (n, lyr) not in wanted_keys
            and (n, lyr) not in self._solids
            and (
                (n, lyr) in self._raw_lines
                or (n, lyr) in self._raw_contacts
            )
        ]
        if small_sens_keys:
            all_t_segs = []
            all_t_rad = []
            t_slice = {}
            all_v_xy = []
            all_v_rad = []
            v_slice = {}
            for sk in small_sens_keys:
                trs = self._raw_lines.get(sk, ())
                if trs:
                    s0 = len(all_t_segs)
                    all_t_segs.extend((t.start_mm, t.end_mm) for t in trs)
                    all_t_rad.extend(t.width_mm * 0.5 for t in trs)
                    t_slice[sk] = (s0, len(all_t_segs))
                vs = self._raw_vias.get(sk, ())
                if vs:
                    v0 = len(all_v_xy)
                    all_v_xy.extend(xy(v) for v in vs)
                    all_v_rad.extend(v.pad_mm * 0.5 for v in vs)
                    v_slice[sk] = (v0, len(all_v_xy))
            t_buf_all = (
                sh.buffer(
                    sh.linestrings(all_t_segs),
                    np.asarray(all_t_rad, dtype=float),
                    quad_segs=6,
                )
                if all_t_segs
                else None
            )
            v_buf_all = (
                sh.buffer(
                    sh.points(all_v_xy),
                    np.asarray(all_v_rad, dtype=float),
                    quad_segs=8,
                )
                if all_v_xy
                else None
            )
            sens_groups = []
            for sk in small_sens_keys:
                g_list = []
                if sk in t_slice:
                    a0, a1 = t_slice[sk]
                    tb = t_buf_all[a0:a1].tolist()
                    dict.__setitem__(self.lines, sk, tb)
                    g_list.extend(tb)
                p_list = [self._pad_shapes[id(p)] for p in self._raw_pads.get(sk, ())]
                v_list = (
                    v_buf_all[v_slice[sk][0] : v_slice[sk][1]].tolist()
                    if sk in v_slice
                    else []
                )
                c_list = [*p_list, *v_list]
                if c_list:
                    dict.__setitem__(self.contacts, sk, c_list)
                    g_list.extend(c_list)
                if not g_list:
                    self._solids[sk] = _EMPTY_GEOM
                elif len(g_list) == 1:
                    self._solids[sk] = self.clip(g_list[0])
                else:
                    sens_groups.append((sk, g_list))
        else:
            sens_groups = []

        ex = self.get_pool()
        if ex is not None:
            def _store_layer_results(results):
                for key, built_f, fill_u, plane_g, solid_g in results:
                    check_solver_cancelled()
                    if built_f is not None:
                        dict.__setitem__(self.fills, key, built_f)
                    self._fill_unions[key] = fill_u
                    if key in self._raw_fills:
                        self._planes[key] = plane_g
                    if solid_g is not None:
                        self._solids[key] = solid_g

            def _propagate_twins():
                for tkey, twin_lyr in self._twin_layer_of.items():
                    skey = (tkey[0], twin_lyr)
                    if skey in self._fill_unions:
                        if skey in self.fills and dict.get(self.fills, skey) is not None:
                            dict.__setitem__(self.fills, tkey, dict.__getitem__(self.fills, skey))
                        self._fill_unions[tkey] = self._fill_unions[skey]
                        if skey in self._planes:
                            self._planes[tkey] = self._planes[skey]
                        if skey in self._solids:
                            self._solids[tkey] = self._solids[skey]

            heavy_lkeys = [k for k in layer_keys if k[0] in heavy_ref_nets]
            other_lkeys = [k for k in layer_keys if k[0] not in heavy_ref_nets]
            if heavy_lkeys:
                _store_layer_results(ex.map(_build_layer_key, heavy_lkeys))
                _propagate_twins()

            global_nets = sorted(n for n in heavy_ref_nets if n not in self._routes)
            for n in global_nets:
                check_solver_cancelled()
                for lyr in self.layers:
                    if (n, lyr) in self._raw_fills:
                        _ = self.fills[n, lyr]
                        _ = self.solid(n, lyr)
                    elif (n, lyr) in self._raw_lines:
                        _ = self.solid(n, lyr)

            # Overlap heavy global `_Network(GND)` CDT triangulation (4 heavy layers)
            # with top-6 BGA power-rail networks on <=4 helper threads to avoid GIL contention.
            gnd_executor = (
                ThreadPoolExecutor(max_workers=len(global_nets)) if global_nets else None
            )
            gnd_futs = (
                [(n, gnd_executor.submit(_Network, self, n)) for n in global_nets]
                if gnd_executor is not None
                else []
            )
            try:
                if other_lkeys:
                    _store_layer_results(ex.map(_build_layer_key, other_lkeys))
                    _propagate_twins()
                if sens_groups:
                    chunk_sz = max(16, math.ceil(len(sens_groups) / (n_workers * 2)))
                    sens_chunks = [
                        sens_groups[k : k + chunk_sz]
                        for k in range(0, len(sens_groups), chunk_sz)
                    ]
                    for chunk_res in ex.map(
                        lambda chunk: [
                            (sk_i, self.clip(sh.union_all(gl_i))) for sk_i, gl_i in chunk
                        ],
                        sens_chunks,
                    ):
                        for sk, u_geom in chunk_res:
                            self._solids[sk] = u_geom
                if gnd_futs:
                    heavy_power_cands = sorted(
                        (
                            n_p
                            for n_p in ((pour_set & route_set) - heavy_ref_nets)
                            if n_p not in self._routes
                            and 160 <= self._net_stats.get(n_p, (0, 0, 0))[0] < 4000
                        ),
                        key=lambda n_p: (
                            -(
                                self._net_stats.get(n_p, (0, 0, 0))[1]
                                + 4 * self._net_stats.get(n_p, (0, 0, 0))[0]
                            ),
                            n_p,
                        ),
                    )[:5]
                    if heavy_power_cands:
                        for n_p in heavy_power_cands:
                            for lyr_p in self.layers:
                                kp = (n_p, lyr_p)
                                for pad_p in self._raw_pads.get(kp, ()):
                                    if id(pad_p) not in self._pad_shapes:
                                        self._pad_geom(pad_p)
                                if kp not in self._solids and (
                                    kp in self._raw_fills or kp in self._raw_lines
                                ):
                                    self.solid(n_p, lyr_p)
                        with ThreadPoolExecutor(
                            max_workers=min(2, len(heavy_power_cands))
                        ) as pwr_ex:
                            for n_p, nw_p in pwr_ex.map(
                                lambda n_i: (n_i, _Network(self, n_i)), heavy_power_cands
                            ):
                                self._routes[n_p] = nw_p
                for n_g, fut_g in gnd_futs:
                    self._routes[n_g] = fut_g.result()
            finally:
                if gnd_executor is not None:
                    gnd_executor.shutdown(wait=True)

    def routes_exact(self, pairs):
        """Resolve unique pairs, retaining the exact-layer graph and LOS shortcut."""
        result = {}
        pending = defaultdict(list)
        for a, b in dict.fromkeys(pairs):
            if a.net != b.net or a.net not in self.nets:
                result[a, b] = None
                continue
            route = self._direct_los_route(a, b)
            if route is None:
                pending[a.net].append((a, b))
            else:
                result[a, b] = route
        for net, requests in pending.items():
            if net not in self._routes:
                self._routes[net] = _Network(self, net, exact_layers=True)
            counts = defaultdict(int)
            for a, b in requests:
                counts[a] += 1
                counts[b] += 1
            self.prepare_sources(net, [p for p, count in counts.items() if count > 1])
            for a, b in requests:
                result[a, b] = self._routes[net].route(a, b)
        return result

    def route_exact(self, start, end):
        if start.net != end.net or start.net not in self.nets:
            return None
        net = start.net
        los = self._direct_los_route(start, end)
        if los is not None:
            return los
        if net not in self._routes:
            self._routes[net] = _Network(self, net, exact_layers=True)
        return self._routes[net].route(start, end)

    def route(self, start, end):
        if start.net != end.net or start.net not in self.nets:
            return None
        net = start.net
        los = self._direct_los_route(start, end)
        if los is not None:
            return los
        existing_nw = self._routes.get(net)
        if existing_nw is not None:
            return existing_nw.route(start, end)
        n_anchors, n_rings, _ = self._net_stats.get(net, (0, 0, 0))
        if n_anchors >= 4000 and self._roi_counts[net] < 160:
            sx, sy = xy(start)
            ex, ey = xy(end)
            planar_dist = math.hypot(ex - sx, ey - sy)
            max_roi_d = 56.0 if n_anchors >= 4000 else 26.0
            if planar_dist <= max_roi_d:
                if planar_dist <= 6.0:
                    step, half_w = 6.0, 8.0
                elif planar_dist <= 15.0:
                    step, half_w = 10.0, 14.0
                elif planar_dist <= 26.0:
                    step, half_w = 16.0, 22.0
                else:
                    step = 24.0
                    half_w = math.ceil((planar_dist * 0.5 + 14.0) / 4.0) * 4.0
                cx = round((sx + ex) * 0.5 / step) * step
                cy = round((sy + ey) * 0.5 / step) * step
                bounds = (cx - half_w, cy - half_w, cx + half_w, cy + half_w)
                roi_nw = self._roi_network(net, bounds)
                local_route = roi_nw.route(start, end)
                x0, y0, x1, y1 = bounds
                l_esc = min(
                    math.hypot((sx - x0) + (ex - x0), ey - sy),
                    math.hypot((x1 - sx) + (x1 - ex), ey - sy),
                    math.hypot(ex - sx, (sy - y0) + (ey - y0)),
                    math.hypot(ex - sx, (y1 - sy) + (y1 - ey)),
                )
                if local_route is not None and local_route.length * 1.15 <= l_esc:
                    return local_route
                if local_route is None and roi_nw.is_globally_disconnected(start, end):
                    return None
        if existing_nw is None:
            existing_nw = _Network(self, net)
            self._routes[net] = existing_nw
        return existing_nw.route(start, end)

    def prepare_networks(self, nets):
        """Materialize solids and global `_Network`s concurrently for medium-sized nets."""
        todo = sorted(
            {
                n
                for n in nets
                if n in self.nets
                and n not in self._routes
                and self._net_stats.get(n, (0, 0, 0))[0] < 4000
            },
            key=lambda n: (
                -(
                    self._net_stats.get(n, (0, 0, 0))[1]
                    + 4 * self._net_stats.get(n, (0, 0, 0))[0]
                ),
                n,
            ),
        )
        if not todo:
            return
        for n in todo:
            for lyr in self.layers:
                key = (n, lyr)
                for p in self._raw_pads.get(key, ()):
                    if id(p) not in self._pad_shapes:
                        self._pad_geom(p)
        missing_solid_keys = [
            (n, lyr)
            for n in todo
            for lyr in self.layers
            if (n, lyr) not in self._twin_layer_of
            and (n, lyr) not in self._solids
            and ((n, lyr) in self._raw_fills or (n, lyr) in self._raw_lines)
        ]
        pool = self.get_pool()
        if len(missing_solid_keys) >= 2 and pool is not None:
            for k_s, g_s in pool.map(lambda k_i: (k_i, self.solid(*k_i)), missing_solid_keys):
                self._solids[k_s] = g_s
        else:
            for k_s in missing_solid_keys:
                self.solid(*k_s)
        for n in todo:
            for lyr in self.layers:
                key = (n, lyr)
                if key in self._twin_layer_of and (
                    key in self._raw_fills or key in self._raw_lines
                ):
                    self.solid(n, lyr)

        if len(todo) >= 2 and pool is not None:
            for n, nw in pool.map(lambda n_i: (n_i, _Network(self, n_i)), todo):
                self._routes[n] = nw
        else:
            for n in todo:
                self._routes[n] = _Network(self, n)

    def prepare_sources(self, net, pads, *, limit=np.inf):
        """Batch-precompute C shortest-path trees for `pads` on `net` in one `cs_dijkstra` call."""
        if net not in self.nets or not pads:
            return
        if net not in self._routes:
            self._routes[net] = _Network(self, net)
        self._routes[net].prepare_sources([p for p in pads if p.net == net], limit=limit)

    def min_route_length(self, start, targets):
        """Exact minimum route length from `start` to any pad in `targets` in one search."""
        if not targets or start.net not in self.nets:
            return None
        net = start.net
        valid_targets = [p for p in targets if p.net == net]
        if not valid_targets:
            return None
        if len(valid_targets) == 1:
            r = self.route(start, valid_targets[0])
            return r.length if r is not None else None
        if net not in self._routes:
            sx, sy = xy(start)
            ordered = sorted(
                valid_targets, key=lambda t: math.hypot(t.x_mm - sx, t.y_mm - sy)
            )
            max_min_d = 48.0 if self._net_stats.get(net, (0, 0, 0))[0] >= 4000 else 26.0
            if math.hypot(ordered[0].x_mm - sx, ordered[0].y_mm - sy) <= max_min_d:
                best_l = math.inf
                for t in ordered:
                    if math.hypot(t.x_mm - sx, t.y_mm - sy) >= best_l - 1e-12:
                        break
                    r = self.route(start, t)
                    if r is not None and r.length < best_l:
                        best_l = r.length
                return best_l if math.isfinite(best_l) else None
        if net not in self._routes:
            self._routes[net] = _Network(self, net)
        return self._routes[net].min_route_length(start, valid_targets)


_GLOBAL_POLY_EDGE_LOCK = threading.RLock()
_GLOBAL_POLY_EDGE_CACHE: dict[int, tuple] = {}


def _ensure_poly_edge_index(poly, cache_dict=None):
    pid = id(poly)
    with _GLOBAL_POLY_EDGE_LOCK:
        entry = _GLOBAL_POLY_EDGE_CACHE.get(pid)
    if entry is not None and entry[0] is poly:
        return entry
    if cache_dict is not None:
        entry = cache_dict.get(("edge_idx", pid))
        if entry is not None:
            return entry
    sh.prepare(poly)
    if len(poly.interiors) < 4 and int(sh.get_num_coordinates(poly)) < 384:
        entry = (poly, True, None, None, None, None, None, 0.0)
        with _GLOBAL_POLY_EDGE_LOCK:
            if len(_GLOBAL_POLY_EDGE_CACHE) >= 1024:
                _GLOBAL_POLY_EDGE_CACHE.clear()
            _GLOBAL_POLY_EDGE_CACHE[pid] = entry
        return entry
    rings_all = [poly.exterior, *poly.interiors]
    ring_counts = sh.get_num_coordinates(rings_all)
    all_xy = sh.get_coordinates(poly)
    valid_step = np.ones(len(all_xy) - 1, dtype=bool)
    ends = np.cumsum(ring_counts)
    if len(ends) > 1:
        valid_step[ends[:-1] - 1] = False
    eu = np.ascontiguousarray(all_xy[:-1][valid_step], dtype=np.float64)
    ev = np.ascontiguousarray(all_xy[1:][valid_step], dtype=np.float64)
    non_deg = (eu[:, 0] != ev[:, 0]) | (eu[:, 1] != ev[:, 1])
    eu = eu[non_deg]
    ev = ev[non_deg]
    edge_geoms = sh.linestrings(np.stack((eu, ev), axis=1))
    edge_tree = sh.STRtree(edge_geoms)

    hc_list = []
    hr2_list = []
    max_hr = 0.0
    cand_c = []
    cand_rings = []
    for idx_h, hr in enumerate(poly.interiors):
        s_off = int(ends[idx_h])
        e_off = int(ends[idx_h + 1]) - 1
        if e_off - s_off < 3:
            continue
        rc = all_xy[s_off:e_off]
        cx = float(rc[:, 0].mean())
        cy = float(rc[:, 1].mean())
        cand_c.append((cx, cy))
        cand_rings.append((hr, rc))
    if cand_c:
        # Centroid is strictly inside hole iff NOT covered by poly
        in_hole = ~np.asarray(sh.covers(poly, sh.points(cand_c)), dtype=bool)
        for idx_c in np.flatnonzero(in_hole).tolist():
            cx, cy = cand_c[idx_c]
            _, rc = cand_rings[idx_c]
            ux, uy = rc[:, 0], rc[:, 1]
            vx = np.roll(ux, -1)
            vy = np.roll(uy, -1)
            ex = vx - ux
            ey = vy - uy
            elen2 = np.maximum(ex * ex + ey * ey, 1.0e-24)
            tp = np.clip(((cx - ux) * ex + (cy - uy) * ey) / elen2, 0.0, 1.0)
            dx_e = ux + tp * ex - cx
            dy_e = uy + tp * ey - cy
            r_in = float(np.sqrt((dx_e * dx_e + dy_e * dy_e).min())) - 1.0e-5
            if r_in > 1.0e-4:
                hc_list.append((cx, cy))
                hr2_list.append(r_in * r_in)
                if r_in > max_hr:
                    max_hr = r_in
    if hc_list:
        h_centers = np.asarray(hc_list, dtype=np.float64)
        h_r2 = np.asarray(hr2_list, dtype=np.float64)
    else:
        h_centers = None
        h_r2 = None
    entry = (poly, False, eu, ev, edge_tree, h_centers, h_r2, max_hr)
    with _GLOBAL_POLY_EDGE_LOCK:
        if len(_GLOBAL_POLY_EDGE_CACHE) >= 1024:
            _GLOBAL_POLY_EDGE_CACHE.clear()
        _GLOBAL_POLY_EDGE_CACHE[pid] = entry
    return entry


def _certified_points_in_poly(poly, edge_tree, eu, ev, pts_xy: np.ndarray) -> np.ndarray:
    pts = sh.points(pts_xy)
    ok = np.asarray(sh.covers(poly, pts), dtype=bool)
    if ok.all():
        return ok
    near = np.flatnonzero(~ok)
    nx = pts_xy[near, 0]
    ny = pts_xy[near, 1]
    q_boxes = sh.box(nx - 1.0e-8, ny - 1.0e-8, nx + 1.0e-8, ny + 1.0e-8)
    pi, ei = edge_tree.query(q_boxes)
    if len(pi):
        ux = eu[ei, 0]
        uy = eu[ei, 1]
        ex = ev[ei, 0] - ux
        ey = ev[ei, 1] - uy
        el2 = np.maximum(ex * ex + ey * ey, 1.0e-24)
        tp = np.clip(((nx[pi] - ux) * ex + (ny[pi] - uy) * ey) / el2, 0.0, 1.0)
        dx = nx[pi] - (ux + tp * ex)
        dy = ny[pi] - (uy + tp * ey)
        hit = (dx * dx + dy * dy) <= 1.0e-18
        if hit.any():
            ok[near[pi[hit]]] = True
    return ok


def _fast_poly_covers_coords_entry(entry, p0: np.ndarray, p1: np.ndarray) -> np.ndarray:
    poly, is_small, eu, ev, edge_tree, _, _, _ = entry
    m = len(p0)
    if m == 0:
        return np.empty(0, dtype=bool)
    if is_small:
        segs = sh.linestrings(np.stack((p0, p1), axis=1))
        return np.asarray(sh.covers(poly, segs), dtype=bool)
    mids = (p0 + p1) * 0.5
    ok = _certified_points_in_poly(poly, edge_tree, eu, ev, mids)
    if not ok.any():
        return ok
    pass_ids = np.flatnonzero(ok)
    p0_p = p0[pass_ids]
    p1_p = p1[pass_ids]
    lo_x = np.minimum(p0_p[:, 0], p1_p[:, 0]) - 1.0e-7
    lo_y = np.minimum(p0_p[:, 1], p1_p[:, 1]) - 1.0e-7
    hi_x = np.maximum(p0_p[:, 0], p1_p[:, 0]) + 1.0e-7
    hi_y = np.maximum(p0_p[:, 1], p1_p[:, 1]) + 1.0e-7
    q_boxes = sh.box(lo_x, lo_y, hi_x, hi_y)
    si, ei = edge_tree.query(q_boxes)
    if len(si) == 0:
        return ok

    ax = p0_p[si, 0]
    ay = p0_p[si, 1]
    dx1 = p1_p[si, 0] - ax
    dy1 = p1_p[si, 1] - ay
    cx = eu[ei, 0]
    cy = eu[ei, 1]
    dx2 = ev[ei, 0] - cx
    dy2 = ev[ei, 1] - cy
    acx = cx - ax
    acy = cy - ay

    denom = dx1 * dy2 - dy1 * dx2
    num_t = acx * dy2 - acy * dx2
    num_u = acx * dy1 - acy * dx1
    len1_sq = dx1 * dx1 + dy1 * dy1
    len2_sq = dx2 * dx2 + dy2 * dy2
    par_tol = 1.0e-11 * np.sqrt(len1_sq * len2_sq)
    non_par = np.abs(denom) > par_tol

    dead_local = np.zeros(len(pass_ids), dtype=bool)
    splits_by_s = defaultdict(list)

    if non_par.any():
        np_idx = np.flatnonzero(non_par)
        t_np = num_t[np_idx] / denom[np_idx]
        u_np = num_u[np_idx] / denom[np_idx]
        t_in = (t_np > 1.0e-7) & (t_np < 1.0 - 1.0e-7)
        if t_in.any():
            ti_idx = np_idx[t_in]
            t_v = t_np[t_in]
            u_v = u_np[t_in]
            proper = (u_v > 1.0e-7) & (u_v < 1.0 - 1.0e-7)
            if proper.any():
                dead_local[si[ti_idx[proper]]] = True
            graze = (~proper) & (u_v >= -1.0e-6) & (u_v <= 1.0 + 1.0e-6)
            if graze.any():
                for s_loc, tv in zip(
                    si[ti_idx[graze]].tolist(), t_v[graze].tolist(), strict=True
                ):
                    if not dead_local[s_loc]:
                        splits_by_s[s_loc].append(tv)

    if (~non_par).any():
        par_idx = np.flatnonzero(~non_par)
        l1_sq_p = np.maximum(len1_sq[par_idx], 1.0e-24)
        perp_sq = (num_u[par_idx] * num_u[par_idx]) / l1_sq_p
        col_mask = perp_sq <= 1.0e-12
        if col_mask.any():
            c_idx = par_idx[col_mask]
            inv_l1 = 1.0 / np.maximum(len1_sq[c_idx], 1.0e-24)
            tc = (acx[c_idx] * dx1[c_idx] + acy[c_idx] * dy1[c_idx]) * inv_l1
            te = (
                (ev[ei[c_idx], 0] - ax[c_idx]) * dx1[c_idx]
                + (ev[ei[c_idx], 1] - ay[c_idx]) * dy1[c_idx]
            ) * inv_l1
            for s_loc, t1_v, t2_v in zip(
                si[c_idx].tolist(), tc.tolist(), te.tolist(), strict=True
            ):
                if not dead_local[s_loc]:
                    if 1.0e-7 < t1_v < 1.0 - 1.0e-7:
                        splits_by_s[s_loc].append(t1_v)
                    if 1.0e-7 < t2_v < 1.0 - 1.0e-7:
                        splits_by_s[s_loc].append(t2_v)

    if dead_local.any():
        ok[pass_ids[dead_local]] = False

    if splits_by_s:
        sub_pts = []
        sub_owners = []
        for s_loc, ts in splits_by_s.items():
            if dead_local[s_loc]:
                continue
            ordered_t = sorted((0.0, *ts, 1.0))
            sx0, sy0 = float(p0_p[s_loc, 0]), float(p0_p[s_loc, 1])
            sdx = float(p1_p[s_loc, 0]) - sx0
            sdy = float(p1_p[s_loc, 1]) - sy0
            for ta, tb in pairwise(ordered_t):
                if tb - ta > 2.0e-7:
                    tm = 0.5 * (ta + tb)
                    sub_pts.append((sx0 + tm * sdx, sy0 + tm * sdy))
                    sub_owners.append(s_loc)
        if sub_pts:
            sub_cov = _certified_points_in_poly(
                poly, edge_tree, eu, ev, np.asarray(sub_pts, dtype=np.float64)
            )
            if not sub_cov.all():
                for idx_bad in np.flatnonzero(~sub_cov).tolist():
                    ok[pass_ids[sub_owners[idx_bad]]] = False
    return ok


def _visibility(poly, points, pairs):
    """Test full segments, not a few sample points which could skip a slot."""
    entry = _ensure_poly_edge_index(poly)
    for first in range(0, len(pairs), 1024):
        batch = np.asarray(pairs[first : first + 1024], dtype=int)
        cov = _fast_poly_covers_coords_entry(entry, points[batch[:, 0]], points[batch[:, 1]])
        yield from batch[cov]


def _vertices(poly, reflex_only):
    if not reflex_only:
        all_xy = sh.get_coordinates(poly)
        for x, y in all_xy.tolist():
            yield (x, y)
        return
    for ring in (poly.exterior, *poly.interiors):
        arr = sh.get_coordinates(ring)[:-1]
        if len(arr) == 0:
            continue
        prev_pts = np.roll(arr, 1, axis=0)
        next_pts = np.roll(arr, -1, axis=0)
        cross = (arr[:, 0] - prev_pts[:, 0]) * (next_pts[:, 1] - arr[:, 1]) - (
            arr[:, 1] - prev_pts[:, 1]
        ) * (next_pts[:, 0] - arr[:, 0])
        for x, y in arr[cross < -1e-14].tolist():
            yield (x, y)


def _xy_void_keys(arr_2d: np.ndarray) -> np.ndarray:
    c = np.ascontiguousarray(arr_2d, dtype=np.float64) + 0.0
    return c.view(np.dtype((np.void, 16))).ravel()


def _map_xy_to_indices(
    sorted_keys: np.ndarray, order_p: np.ndarray, query_xy: np.ndarray
) -> np.ndarray:
    if len(query_xy) == 0:
        return np.empty(0, dtype=np.int32)
    qk = _xy_void_keys(query_xy)
    n = len(sorted_keys)
    pos = np.searchsorted(sorted_keys, qk)
    clamped = np.minimum(pos, n - 1)
    matched = (pos < n) & (sorted_keys[clamped] == qk)
    return np.where(matched, order_p[clamped], -1).astype(np.int32, copy=False)


def _mesh_edges_arrays(poly, points: np.ndarray, n_anchors: int):
    """Return deduplicated `(u_arr, v_arr)` int32 arrays of boundary + CDT edges."""
    if len(points) == 0:
        empty = np.empty(0, dtype=np.int32)
        return empty, empty
    p_keys = _xy_void_keys(points)
    order_p = np.argsort(p_keys)
    sorted_keys = p_keys[order_p]

    rings_all = [poly.exterior, *poly.interiors]
    ring_counts = sh.get_num_coordinates(rings_all)
    all_ring_xy = sh.get_coordinates(poly)
    chunks_u = []
    chunks_v = []
    if len(all_ring_xy) >= 2:
        all_r_idx = _map_xy_to_indices(sorted_keys, order_p, all_ring_xy)
        ends = np.cumsum(ring_counts)
        valid_step = np.ones(len(all_r_idx) - 1, dtype=bool)
        if len(ends) > 1:
            valid_step[ends[:-1] - 1] = False
        ru = all_r_idx[:-1][valid_step]
        rv = all_r_idx[1:][valid_step]
        ok_r = (ru >= 0) & (rv >= 0) & (ru != rv)
        if ok_r.any():
            chunks_u.append(ru[ok_r])
            chunks_v.append(rv[ok_r])

    if hasattr(sh, "constrained_delaunay_triangles"):
        triangles = sh.get_parts(sh.constrained_delaunay_triangles(poly))
        if len(triangles):
            raw_xy = sh.get_coordinates(triangles)
            tri_idx = _map_xy_to_indices(sorted_keys, order_p, raw_xy).reshape(-1, 4)
            all_u = np.concatenate((tri_idx[:, 0], tri_idx[:, 1], tri_idx[:, 2]))
            all_v = np.concatenate((tri_idx[:, 1], tri_idx[:, 2], tri_idx[:, 0]))
            valid = (all_u >= 0) & (all_v >= 0) & (all_u != all_v)
            vu_ok = all_u[valid]
            vv_ok = all_v[valid]
            chunks_u.append(vu_ok)
            chunks_v.append(vv_ok)
            if n_anchors > 0:
                present = np.zeros(len(points), dtype=bool)
                present[vu_ok] = True
                present[vv_ok] = True
                missing_a = np.flatnonzero(~present[:n_anchors])
                if len(missing_a):
                    tree = sh.STRtree(triangles)
                    pts_miss = sh.points(points[missing_a])
                    # Anchors must lie in their triangle. Snapping to a nearby
                    # triangle may jump a clearance slot or an antipad.
                    ai, ti = tree.query(pts_miss, predicate="intersects")
                    if len(ai):
                        first = np.full(len(missing_a), len(triangles), dtype=np.intp)
                        np.minimum.at(first, ai, ti)
                        valid = first < len(triangles)
                        au = np.repeat(missing_a[valid], 3)
                        av = tri_idx[first[valid], :3].ravel()
                        ok = (av >= 0) & (au != av)
                        if ok.any():
                            chunks_u.append(au[ok].astype(np.int32))
                            chunks_v.append(av[ok].astype(np.int32))
    else:
        edges = sh.delaunay_triangles(sh.MultiPoint(points), only_edges=True)
        edge_parts = sh.get_parts(edges)
        if len(edge_parts):
            e_xy = sh.get_coordinates(edge_parts)
            e_idx = _map_xy_to_indices(sorted_keys, order_p, e_xy).reshape(-1, 2)
            ok = (e_idx[:, 0] >= 0) & (e_idx[:, 1] >= 0) & (e_idx[:, 0] != e_idx[:, 1])
            du = e_idx[ok, 0]
            dv = e_idx[ok, 1]
            if len(du):
                if chunks_u:
                    r_lo = np.minimum(chunks_u[0], chunks_v[0]).astype(np.int64)
                    r_hi = np.maximum(chunks_u[0], chunks_v[0]).astype(np.int64)
                    r_pack = np.sort((r_lo << 32) | r_hi)
                    d_lo = np.minimum(du, dv).astype(np.int64)
                    d_hi = np.maximum(du, dv).astype(np.int64)
                    d_pack = (d_lo << 32) | d_hi
                    pos_r = np.searchsorted(r_pack, d_pack)
                    in_r = (pos_r < len(r_pack)) & (
                        r_pack[np.minimum(pos_r, len(r_pack) - 1)] == d_pack
                    )
                    du = du[~in_r]
                    dv = dv[~in_r]
                if len(du):
                    entry = _ensure_poly_edge_index(poly)
                    cov = _fast_poly_covers_coords_entry(entry, points[du], points[dv])
                    if cov.any():
                        chunks_u.append(du[cov])
                        chunks_v.append(dv[cov])

    if not chunks_u:
        empty = np.empty(0, dtype=np.int32)
        return empty, empty
    cu = np.concatenate(chunks_u)
    cv = np.concatenate(chunks_v)
    lo = np.minimum(cu, cv)
    hi = np.maximum(cu, cv)
    packed = (lo.astype(np.int64) << 32) | hi.astype(np.int64)
    uniq = np.unique(packed)
    return (uniq >> 32).astype(np.int32), (uniq & 0xFFFFFFFF).astype(np.int32)


def _orient_ccw_prepared(piece):
    """Return a freshly wrapped & prepared CCW-exterior / CW-interior `Polygon`."""
    if sh.is_ccw(piece.exterior) and (
        not piece.interiors or not np.asarray(sh.is_ccw(list(piece.interiors)), dtype=bool).any()
    ):
        poly = sh.Polygon(piece.exterior, piece.interiors)
    else:
        poly = orient(piece, sign=1)
    sh.prepare(poly)
    return poly


def _compute_island_blocks(poly, anchors):
    """Build local 0-indexed coordinates, sparse flag, and edge blocks `(u, v, w)` for `poly`."""
    if len(anchors) <= 28:
        a_pts = np.asarray(anchors, dtype=np.float64)
        a_pairs = np.asarray(list(combinations(range(len(anchors)), 2)), dtype=np.int32)
        if bool(sh.covers(poly, sh.linestrings(a_pts[a_pairs])).all()):
            u_l = a_pairs[:, 0]
            v_l = a_pairs[:, 1]
            w_l = np.hypot(a_pts[u_l, 0] - a_pts[v_l, 0], a_pts[u_l, 1] - a_pts[v_l, 1])
            return a_pts, False, [(u_l, v_l, w_l)]
    if len(anchors) <= 20:
        coords = list(dict.fromkeys([*anchors, *_vertices(poly, True)]))
        exact = len(coords) <= 20
    else:
        exact = False
    mesh_poly = poly
    if not exact:
        anc_arr = np.asarray(anchors, dtype=np.float64)
        if len(poly.interiors) >= 24 and 2 <= len(anchors) <= 260:
            ax0 = float(anc_arr[:, 0].min()) - 4.5
            ay0 = float(anc_arr[:, 1].min()) - 4.5
            ax1 = float(anc_arr[:, 0].max()) + 4.5
            ay1 = float(anc_arr[:, 1].max()) + 4.5
            pb0, pb1, pb2, pb3 = poly.bounds
            p_area_bb = max(1e-6, (pb2 - pb0) * (pb3 - pb1))
            a_area_bb = max(0.0, ax1 - ax0) * max(0.0, ay1 - ay0)
            if a_area_bb < 0.65 * p_area_bb and (
                ax0 > pb0 + 2.0 or ay0 > pb1 + 2.0 or ax1 < pb2 - 2.0 or ay1 < pb3 - 2.0
            ):
                clipped_p = sh.clip_by_rect(poly, ax0, ay0, ax1, ay1)
                if not clipped_p.is_empty:
                    anc_pts = sh.points(anc_arr)
                    if clipped_p.geom_type == "Polygon":
                        sh.prepare(clipped_p)
                        if bool(sh.covers(clipped_p, anc_pts).all()):
                            mesh_poly = clipped_p
                    elif clipped_p.geom_type == "MultiPolygon":
                        for sub_p in sorted(
                            sh.get_parts(clipped_p), key=lambda g: g.area, reverse=True
                        ):
                            if sub_p.geom_type == "Polygon" and not sub_p.is_empty:
                                sh.prepare(sub_p)
                                if bool(sh.covers(sub_p, anc_pts).all()):
                                    mesh_poly = sub_p
                                    break
        # Triangulate actual edges. Topology-preserving simplification can still
        # shrink an antipad or bridge the outside of a curved copper boundary.
        poly_xy = sh.get_coordinates(mesh_poly)
        raw_pts = np.vstack((anc_arr, poly_xy)) if len(poly_xy) else anc_arr
        _, first_idx = np.unique(_xy_void_keys(raw_pts), return_index=True)
        first_idx.sort()
        points = raw_pts[first_idx]
        n_c = len(points)
    else:
        points = np.asarray(coords, dtype=np.float64)
        n_c = len(points)
    blocks = []
    if exact:
        pairs = list(combinations(range(n_c), 2))
        mesh_set = set()
        is_sparse = False
    else:
        is_sparse = True
        mu, mv = _mesh_edges_arrays(mesh_poly, points, len(anchors))
        if len(mu):
            mw = np.hypot(points[mu, 0] - points[mv, 0], points[mu, 1] - points[mv, 1])
            blocks.append((mu, mv, mw))
        if n_c <= 256:
            mesh_set = set(zip(mu.tolist(), mv.tolist(), strict=True))
            nearby = cKDTree(points).query(points, k=min(12, n_c))[1]
            pairs = {
                (min(i, j), max(i, j))
                for i, row in enumerate(nearby)
                for j in row
                if i != j and (min(i, j), max(i, j)) not in mesh_set
            }
        elif len(anchors) <= 16:
            mesh_set = set(zip(mu.tolist(), mv.tolist(), strict=True))
            tree = cKDTree(points)
            anchor_pts = points[: len(anchors)]
            nearby = tree.query(anchor_pts, k=min(6, n_c))[1]
            if nearby.ndim == 1:
                nearby = nearby[:, None]
            pairs = {
                (min(i, int(j)), max(i, int(j)))
                for i, row in enumerate(nearby)
                for j in row
                if i != int(j) and (min(i, int(j)), max(i, int(j))) not in mesh_set
            }
        else:
            mesh_set = set()
            pairs = set()
        if len(anchors) <= 32:
            if not mesh_set and len(mu):
                mesh_set = set(zip(mu.tolist(), mv.tolist(), strict=True))
            if n_c <= 96:
                cand_ap = combinations(range(len(anchors)), 2)
            else:
                cand_ap = sorted(cKDTree(points[: len(anchors)]).query_pairs(4.5))
            pairs.update((i, j) for i, j in cand_ap if (i, j) not in mesh_set)
        pairs = sorted(pairs)
    if pairs:
        vis = list(_visibility(poly, points, pairs))
        if vis:
            vis_arr = np.asarray(vis, dtype=np.int32)
            vu = vis_arr[:, 0]
            vv = vis_arr[:, 1]
            vw = np.hypot(points[vu, 0] - points[vv, 0], points[vu, 1] - points[vv, 1])
            blocks.append((vu, vv, vw))
    return points, is_sparse, blocks


class _Network:
    def __init__(self, atlas, net, *, roi_bounds=None, exact_layers=False):
        self.roi_bounds = roi_bounds
        self.edges = defaultdict(dict)
        self._edge_blocks = []
        self._csr = None
        self._comp_id = None
        self._indptr = None
        self._indices = None
        self._weights = None
        self._xyz_arr = None
        self.ports = defaultdict(list)
        self.xyz = []
        self.level = []
        self.island = []
        self.sparse = set()
        self.cache = {}
        self.roots = {}
        self._target_roots = {}
        self._cones = {}
        self._pull_idx = {}
        barrels = defaultdict(list)
        raw_spans = atlas._via_spans.get(net, ())
        if roi_bounds is not None:
            x0, y0, x1, y1 = roi_bounds
            raw_roi_spans = [
                (v, span)
                for v, span in raw_spans
                if x0 <= v.x_mm <= x1 and y0 <= v.y_mm <= y1
            ]
            active_layers = list(atlas.layers)
            if len(atlas.layers) >= 5 and raw_roi_spans:
                ref_top = atlas.layers[1]
                ref_bot = atlas.layers[-2]
                if (net, ref_top) in atlas._raw_fills and (net, ref_bot) in atlas._raw_fills:
                    r_top_roi = atlas.solid_roi(net, ref_top, roi_bounds)
                    r_bot_roi = (
                        r_top_roi
                        if atlas._twin_layer_of.get((net, ref_bot)) == ref_top
                        else atlas.solid_roi(net, ref_bot, roi_bounds)
                    )
                    if not r_top_roi.is_empty and not r_bot_roi.is_empty:
                        roi_area = max(1e-6, (x1 - x0) * (y1 - y0))
                        n_anc_net = atlas._net_stats.get(net, (0, 0, 0))[0]
                        if (
                            not exact_layers
                            and n_anc_net >= 4000
                            and r_top_roi.area >= 0.45 * roi_area
                        ):
                            r_top_chk = r_top_roi.buffer(0.25, quad_segs=2)
                            r_bot_chk = (
                                r_top_chk
                                if r_bot_roi is r_top_roi
                                else r_bot_roi.buffer(0.25, quad_segs=2)
                            )
                        else:
                            r_top_chk = r_top_roi
                            r_bot_chk = r_bot_roi
                        sh.prepare(r_top_chk)
                        if r_bot_chk is not r_top_chk:
                            sh.prepare(r_bot_chk)
                        via_ep_roi = {
                            ep for v, _ in raw_roi_spans for ep in (v.start_layer, v.end_layer)
                        }
                        pruned_roi = set()
                        for mid_lyr in atlas.layers[2:-2]:
                            if mid_lyr in via_ep_roi:
                                continue
                            if any(
                                not p.drill_mm
                                and x0 <= p.x_mm <= x1
                                and y0 <= p.y_mm <= y1
                                for p in atlas.pads.get((net, mid_lyr), ())
                            ):
                                continue
                            if any(
                                mid_lyr in sp and (ref_top not in sp or ref_bot not in sp)
                                for _, sp in raw_roi_spans
                            ):
                                continue
                            mkey = (net, mid_lyr)
                            if atlas._twin_layer_of.get(mkey) == ref_top:
                                pruned_roi.add(mid_lyr)
                                continue
                            mid_roi = atlas.solid_roi(net, mid_lyr, roi_bounds)
                            if mid_roi.is_empty or (
                                r_top_chk.covers(mid_roi)
                                and (r_bot_chk is r_top_chk or r_bot_chk.covers(mid_roi))
                            ):
                                pruned_roi.add(mid_lyr)
                        if pruned_roi:
                            active_layers = [
                                lyr for lyr in atlas.layers if lyr not in pruned_roi
                            ]
            if len(active_layers) < len(atlas.layers):
                active_set = set(active_layers)
                spans = [
                    (v, [lyr for lyr in sp if lyr in active_set])
                    for v, sp in raw_roi_spans
                ]
            else:
                spans = raw_roi_spans
        else:
            active_layers = list(atlas.layers)
            prunable_mid_layers = set()
            if len(atlas.layers) >= 5 and raw_spans:
                ref_top = atlas.layers[1]
                ref_bot = atlas.layers[-2]
                if (net, ref_top) in atlas._raw_fills and (net, ref_bot) in atlas._raw_fills:
                    ref_top_solid = atlas.solid(net, ref_top)
                    ref_bot_solid = (
                        ref_top_solid
                        if atlas._twin_layer_of.get((net, ref_bot)) == ref_top
                        else atlas.solid(net, ref_bot)
                    )
                    if not ref_top_solid.is_empty and not ref_bot_solid.is_empty:
                        n_anc_global = atlas._net_stats.get(net, (0, 0, 0))[0]
                        if (
                            not exact_layers
                            and n_anc_global >= 4000
                            and ref_top_solid.area >= 800.0
                        ):
                            def _seal_pinholes(g_src):
                                out_p = []
                                for pt_g in sh.get_parts(g_src):
                                    if pt_g.geom_type != "Polygon" or pt_g.is_empty:
                                        continue
                                    ext_buf = sh.Polygon(pt_g.exterior).buffer(0.45, quad_segs=1)
                                    ihs = list(pt_g.interiors)
                                    if not ihs:
                                        out_p.append(ext_buf)
                                        continue
                                    hb = sh.bounds(ihs)
                                    big = ((hb[:, 2] - hb[:, 0]) > 1.8) | (
                                        (hb[:, 3] - hb[:, 1]) > 1.8
                                    )
                                    if not big.any():
                                        out_p.append(ext_buf)
                                    else:
                                        big_holes = sh.union_all(
                                            [
                                                sh.Polygon(ihs[k]).buffer(-0.45, quad_segs=1)
                                                for k in np.flatnonzero(big).tolist()
                                            ]
                                        )
                                        out_p.append(
                                            ext_buf
                                            if big_holes.is_empty
                                            else ext_buf.difference(big_holes)
                                        )
                                if not out_p:
                                    return g_src
                                return out_p[0] if len(out_p) == 1 else sh.union_all(out_p)

                            ref_top_chk = _seal_pinholes(ref_top_solid)
                            ref_bot_chk = (
                                ref_top_chk
                                if ref_bot_solid is ref_top_solid
                                else _seal_pinholes(ref_bot_solid)
                            )
                        else:
                            ref_top_chk = ref_top_solid
                            ref_bot_chk = ref_bot_solid
                        sh.prepare(ref_top_chk)
                        if ref_bot_chk is not ref_top_chk:
                            sh.prepare(ref_bot_chk)
                        via_endpoints = {
                            ep for v, _ in raw_spans for ep in (v.start_layer, v.end_layer)
                        }
                        pruned = set()
                        for mid_lyr in atlas.layers[2:-2]:
                            if mid_lyr in via_endpoints:
                                continue
                            if any(not p.drill_mm for p in atlas.pads.get((net, mid_lyr), ())):
                                continue
                            if any(
                                mid_lyr in sp and (ref_top not in sp or ref_bot not in sp)
                                for _, sp in raw_spans
                            ):
                                continue
                            mkey = (net, mid_lyr)
                            if atlas._twin_layer_of.get(mkey) == ref_top:
                                pruned.add(mid_lyr)
                                continue
                            raw_mf = atlas._raw_fills.get(mkey, ())
                            if raw_mf:
                                mf_xy = np.vstack(
                                    [np.asarray(p.exterior_mm, dtype=float) for p in raw_mf]
                                )
                                mf_pts = sh.points(mf_xy)
                                if not bool(sh.covers(ref_top_chk, mf_pts).all()):
                                    continue
                                if ref_bot_chk is not ref_top_chk and not bool(
                                    sh.covers(ref_bot_chk, mf_pts).all()
                                ):
                                    continue
                            mlines = atlas._raw_lines.get(mkey, ())
                            if mlines:
                                ends = np.asarray(
                                    [(t.start_mm, t.end_mm) for t in mlines], dtype=float
                                ).reshape(-1, 2)
                                l_pts = sh.points(ends)
                                if not bool(sh.covers(ref_top_chk, l_pts).all()):
                                    continue
                                if ref_bot_chk is not ref_top_chk and not bool(
                                    sh.covers(ref_bot_chk, l_pts).all()
                                ):
                                    continue
                            pruned.add(mid_lyr)
                        if pruned:
                            active_layers = [lyr for lyr in atlas.layers if lyr not in pruned]
            if len(active_layers) < len(atlas.layers):
                active_set = set(active_layers)
                spans = [
                    (v, [lyr for lyr in sp if lyr in active_set]) for v, sp in raw_spans
                ]
            else:
                spans = raw_spans
        for v, span in spans:
            for layer in span:
                barrels[layer].append(v)
        drilled = {}
        built_templates = {}
        # Pre-check heavy non-twin layers for concurrent 2D CDT triangulation (e.g. GND).
        parallel_layer_meshes = {}
        if (
            roi_bounds is None
            and len(active_layers) >= 2
            and atlas._net_stats.get(net, (0, 0, 0))[0] >= 1500
        ):
            heavy_jobs = []
            for layer in active_layers:
                key = (net, layer)
                if key in atlas._twin_layer_of:
                    continue
                pads_l = atlas.pads.get((net, layer), ())
                if not pads_l and not barrels[layer]:
                    continue
                if (
                    key not in atlas._raw_fills
                    and key not in atlas._raw_lines
                    and key not in atlas._solids
                ):
                    continue
                sg = atlas.solid(net, layer)
                if sh.get_num_coordinates(sg) >= 1500:
                    anchors_l = sorted({xy(p) for p in (*pads_l, *barrels[layer])})
                    heavy_jobs.append((layer, sg, anchors_l))
            if len(heavy_jobs) >= 2:
                def _build_heavy_layer(job):
                    lyr_h, sg_h, anc_h = job
                    pts_h = sh.points(anc_h)
                    pieces_h = [
                        g
                        for g in sh.get_parts(sg_h)
                        if g.geom_type == "Polygon" and g.area >= 1e-12
                    ]
                    out_islands = []
                    if not pieces_h:
                        return lyr_h, anc_h, out_islands
                    if len(pieces_h) > 4:
                        ptree_h = sh.STRtree(pieces_h)
                        ah, ph = ptree_h.query(pts_h)
                        cbp = defaultdict(list)
                        for a_i, p_i in zip(ah.tolist(), ph.tolist(), strict=True):
                            cbp[p_i].append(a_i)
                        p_iter = (
                            (pieces_h[p_i], sorted(cbp[p_i])) for p_i in sorted(cbp)
                        )
                    else:
                        all_i = list(range(len(anc_h)))
                        p_iter = ((pc, all_i) for pc in pieces_h)
                    for pc, c_ids in p_iter:
                        if len(c_ids) == 1:
                            if pc.covers(pts_h[c_ids[0]]):
                                out_islands.append(("single", pc, [anc_h[c_ids[0]]], None, ()))
                            continue
                        sh.prepare(pc)
                        cov_h = sh.covers(pc, pts_h[c_ids])
                        att_h = [anc_h[c_ids[k]] for k in np.flatnonzero(cov_h).tolist()]
                        if not att_h:
                            continue
                        if len(att_h) == 1:
                            out_islands.append(("single", pc, att_h, None, ()))
                            continue
                        poly_h = _orient_ccw_prepared(pc)
                        coords_h, is_sparse_h, blks_h = _compute_island_blocks(poly_h, att_h)
                        out_islands.append(
                            ("mesh", poly_h, att_h, (coords_h, is_sparse_h), blks_h)
                        )
                    return lyr_h, anc_h, out_islands

                with ThreadPoolExecutor(max_workers=min(len(heavy_jobs), 12)) as lex:
                    for lyr_h, anc_h, out_isl in lex.map(_build_heavy_layer, heavy_jobs):
                        parallel_layer_meshes[lyr_h] = (anc_h, out_isl)

        for layer in active_layers:
            raw_pads = atlas.pads.get((net, layer), ())
            if roi_bounds is not None:
                x0, y0, x1, y1 = roi_bounds
                pads = [p for p in raw_pads if x0 <= p.x_mm <= x1 and y0 <= p.y_mm <= y1]
            else:
                pads = raw_pads
            if not pads and not barrels[layer]:
                continue
            key = (net, layer)
            if layer in parallel_layer_meshes:
                anchors, pre_islands = parallel_layer_meshes[layer]
                layer_node_start = len(self.xyz)
                layer_block_start = len(self._edge_blocks)
                z_layer = atlas.z[layer]
                nodes = {}
                for kind_i, poly_i, att_i, meta_i, blks_i in pre_islands:
                    if kind_i == "single":
                        pt_xy = att_i[0]
                        nid = len(self.xyz)
                        self.xyz.append((pt_xy[0], pt_xy[1], z_layer))
                        self.level.append(layer)
                        self.island.append(poly_i)
                        nodes[pt_xy] = nid
                    else:
                        pts_i, is_sparse_i = meta_i
                        start_i = len(self.xyz)
                        n_ci = len(pts_i)
                        self.xyz.extend(
                            zip(
                                pts_i[:, 0].tolist(),
                                pts_i[:, 1].tolist(),
                                [z_layer] * n_ci,
                                strict=True,
                            )
                        )
                        self.level.extend([layer] * n_ci)
                        self.island.extend([poly_i] * n_ci)
                        if is_sparse_i:
                            self.sparse.update(range(start_i, start_i + n_ci))
                        for bu, bv, bw in blks_i:
                            self._add_edge_block(bu + start_i, bv + start_i, bw)
                        for idx_a, pt_a in enumerate(att_i):
                            nodes[pt_a] = start_i + idx_a
                if layer not in built_templates:
                    node_end = len(self.xyz)
                    n_cnt = node_end - layer_node_start
                    built_templates[layer] = {
                        "anchors": anchors,
                        "start": layer_node_start,
                        "count": n_cnt,
                        "sparse_offsets": [
                            k - layer_node_start
                            for k in range(layer_node_start, node_end)
                            if k in self.sparse
                        ],
                        "blocks": list(self._edge_blocks[layer_block_start:]),
                        "nodes": dict(nodes),
                    }
                for pad in pads:
                    if xy(pad) in nodes:
                        self.ports[pad].append(nodes[xy(pad)])
                for v in barrels[layer]:
                    if xy(v) in nodes:
                        drilled[v, layer] = nodes[xy(v)]
                continue
            if (
                key not in atlas._raw_fills
                and key not in atlas._raw_lines
                and key not in atlas._solids
            ):
                # Pass-through layer with no fills or traces (only discrete pads/vias):
                # verify outline/void containment and non-overlap without polygon union.
                items_pv = [*pads, *barrels[layer]]
                pt_sig = tuple(
                    (xy(it), getattr(it, "pad_mm", 0.0), id(it) if hasattr(it, "width_mm") else 0)
                    for it in items_pv
                )
                cached_pt = built_templates.get(("pt", pt_sig))
                if cached_pt is not None:
                    ok_coords, pt_edges = cached_pt
                    z_val = atlas.z[layer]
                    dummy_poly = sh.Polygon()
                    nodes = {}
                    for pt_xy in ok_coords:
                        nid = len(self.xyz)
                        self.xyz.append((pt_xy[0], pt_xy[1], z_val))
                        self.level.append(layer)
                        self.island.append(dummy_poly)
                        nodes[pt_xy] = nid
                    if pt_edges:
                        eu_l = np.asarray([nodes[pa] for pa, _, _ in pt_edges], dtype=np.int32)
                        ev_l = np.asarray([nodes[pb] for _, pb, _ in pt_edges], dtype=np.int32)
                        ew_l = np.asarray([w_e for _, _, w_e in pt_edges], dtype=np.float64)
                        self._add_edge_block(eu_l, ev_l, ew_l)
                    for pad in pads:
                        if xy(pad) in nodes:
                            self.ports[pad].append(nodes[xy(pad)])
                    for v_obj in barrels[layer]:
                        if xy(v_obj) in nodes:
                            drilled[v_obj, layer] = nodes[xy(v_obj)]
                    continue
                pv_xy = np.asarray([xy(it) for it in items_pv], dtype=float)
                pv_r_list = []
                has_custom_pad = False
                for it in items_pv:
                    if hasattr(it, "width_mm"):
                        if getattr(it, "copper_polygons", ()):
                            has_custom_pad = True
                            gb0, gb1, gb2, gb3 = atlas._pad_geom(it).bounds
                            ix, iy = it.x_mm, it.y_mm
                            pv_r_list.append(
                                max(
                                    abs(gb0 - ix),
                                    abs(gb2 - ix),
                                )
                                + max(abs(gb1 - iy), abs(gb3 - iy))
                            )
                        else:
                            pv_r_list.append(math.hypot(it.width_mm, it.height_mm) * 0.5)
                    else:
                        pv_r_list.append(it.pad_mm * 0.5)
                pv_r = np.asarray(pv_r_list, dtype=float)
                overlaps = False
                cand_pairs = []
                if len(items_pv) > 1:
                    max_r = float(pv_r.max())
                    raw_pairs = (
                        list(combinations(range(len(items_pv)), 2))
                        if len(items_pv) <= 8
                        else sorted(cKDTree(pv_xy).query_pairs(2.0 * max_r + 1e-6))
                    )
                    for ia_p, ib_p in raw_pairs:
                        pt_a = (float(pv_xy[ia_p, 0]), float(pv_xy[ia_p, 1]))
                        pt_b = (float(pv_xy[ib_p, 0]), float(pv_xy[ib_p, 1]))
                        if pt_a == pt_b:
                            continue
                        d_ab = math.hypot(pt_a[0] - pt_b[0], pt_a[1] - pt_b[1])
                        if d_ab <= float(pv_r[ia_p] + pv_r[ib_p]) + 1e-6:
                            if has_custom_pad:
                                overlaps = True
                                break
                            cand_pairs.append((ia_p, ib_p, d_ab))
                if not overlaps:
                    ok = np.ones(len(items_pv), dtype=bool)
                    cb = atlas._outline_core_box
                    if atlas.outline is not None and not (
                        cb is not None
                        and float(pv_xy[:, 0].min()) >= cb[0]
                        and float(pv_xy[:, 1].min()) >= cb[1]
                        and float(pv_xy[:, 0].max()) <= cb[2]
                        and float(pv_xy[:, 1].max()) <= cb[3]
                    ):
                        ok &= sh.covers(atlas.outline, sh.points(pv_xy))
                    vb = atlas._void_bounds
                    if atlas.void is not None and vb is not None and ok.any():
                        max_r_v = float(pv_r.max())
                        if not (
                            float(pv_xy[:, 0].max()) + max_r_v < vb[0]
                            or float(pv_xy[:, 0].min()) - max_r_v > vb[2]
                            or float(pv_xy[:, 1].max()) + max_r_v < vb[1]
                            or float(pv_xy[:, 1].min()) - max_r_v > vb[3]
                        ):
                            pv_boxes = sh.box(
                                pv_xy[:, 0] - pv_r,
                                pv_xy[:, 1] - pv_r,
                                pv_xy[:, 0] + pv_r,
                                pv_xy[:, 1] + pv_r,
                            )
                            if sh.intersects(atlas.void, pv_boxes).any():
                                overlaps = True
                    pt_edges_list = []
                    if not overlaps and cand_pairs:
                        item_shapes = {}

                        def _it_geom(idx_k, shapes=item_shapes, items=items_pv):
                            g_k = shapes.get(idx_k)
                            if g_k is None:
                                obj_k = items[idx_k]
                                g_k = (
                                    atlas._pad_geom(obj_k)
                                    if hasattr(obj_k, "width_mm")
                                    else sh.Point(xy(obj_k)).buffer(
                                        obj_k.pad_mm * 0.5, quad_segs=8
                                    )
                                )
                                shapes[idx_k] = g_k
                            return g_k

                        ok_b = ok.tolist()
                        for ia_p, ib_p, d_ab in cand_pairs:
                            if not (ok_b[ia_p] and ok_b[ib_p]):
                                continue
                            it_a, it_b = items_pv[ia_p], items_pv[ib_p]
                            if not hasattr(it_a, "width_mm") and not hasattr(it_b, "width_mm"):
                                r_sum = float(pv_r[ia_p] + pv_r[ib_p])
                                if d_ab <= r_sum * 0.980785:
                                    pt_edges_list.append((xy(it_a), xy(it_b), d_ab))
                                    continue
                                if d_ab > r_sum:
                                    continue
                            ga = _it_geom(ia_p)
                            gb = _it_geom(ib_p)
                            if ga.intersects(gb):
                                pt_edges_list.append((xy(it_a), xy(it_b), d_ab))
                    if not overlaps:
                        z_val = atlas.z[layer]
                        dummy_poly = sh.Polygon()
                        nodes = {}
                        ok_coords = []
                        ok_list = ok.tolist()
                        for idx_it, it_obj in enumerate(items_pv):
                            if not ok_list[idx_it]:
                                continue
                            pt_xy = xy(it_obj)
                            if pt_xy not in nodes:
                                nid = len(self.xyz)
                                self.xyz.append((pt_xy[0], pt_xy[1], z_val))
                                self.level.append(layer)
                                self.island.append(dummy_poly)
                                nodes[pt_xy] = nid
                                ok_coords.append(pt_xy)
                        valid_edges = tuple(
                            (pa, pb, w_e)
                            for pa, pb, w_e in pt_edges_list
                            if pa in nodes and pb in nodes and nodes[pa] != nodes[pb]
                        )
                        if valid_edges:
                            eu_l = np.asarray(
                                [nodes[pa] for pa, _, _ in valid_edges], dtype=np.int32
                            )
                            ev_l = np.asarray(
                                [nodes[pb] for _, pb, _ in valid_edges], dtype=np.int32
                            )
                            ew_l = np.asarray([w_e for _, _, w_e in valid_edges], dtype=np.float64)
                            self._add_edge_block(eu_l, ev_l, ew_l)
                        built_templates["pt", pt_sig] = (tuple(ok_coords), valid_edges)
                        for pad in pads:
                            if xy(pad) in nodes:
                                self.ports[pad].append(nodes[xy(pad)])
                        for v_obj in barrels[layer]:
                            if xy(v_obj) in nodes:
                                drilled[v_obj, layer] = nodes[xy(v_obj)]
                        continue
            anchors = sorted({xy(p) for p in (*pads, *barrels[layer])})
            twin_src = atlas._twin_layer_of.get(key)
            if twin_src is not None and twin_src in built_templates:
                tmpl = built_templates[twin_src]
                if tmpl["anchors"] == anchors:
                    offset = len(self.xyz) - tmpl["start"]
                    z_new = atlas.z[layer]
                    n_tmpl = tmpl["count"]
                    src_start = tmpl["start"]
                    self.xyz.extend(
                        (x, y, z_new) for x, y, _ in self.xyz[src_start : src_start + n_tmpl]
                    )
                    self.level.extend([layer] * n_tmpl)
                    self.island.extend(self.island[src_start : src_start + n_tmpl])
                    for sp_n in tmpl["sparse_offsets"]:
                        self.sparse.add(src_start + offset + sp_n)
                    for bu, bv, bw in tmpl["blocks"]:
                        self._add_edge_block(bu + offset, bv + offset, bw)
                    nodes = {pt_xy: nid + offset for pt_xy, nid in tmpl["nodes"].items()}
                    for pad in pads:
                        if xy(pad) in nodes:
                            self.ports[pad].append(nodes[xy(pad)])
                    for v in barrels[layer]:
                        if xy(v) in nodes:
                            drilled[v, layer] = nodes[xy(v)]
                    continue
            pts = sh.points(anchors)
            solid_geom = (
                atlas.solid_roi(net, layer, roi_bounds)
                if roi_bounds is not None
                else atlas.solid(net, layer)
            )
            layer_node_start = len(self.xyz)
            layer_block_start = len(self._edge_blocks)
            pieces = [
                g
                for g in sh.get_parts(solid_geom)
                if g.geom_type == "Polygon" and g.area >= 1e-12
            ]
            nodes = {}
            if pieces:
                if len(pieces) > 4:
                    ptree = sh.STRtree(pieces)
                    # Bounding-box query only: avoids unprepared O(V) polygon scans
                    a_hits, p_hits = ptree.query(pts)
                    cand_by_piece = defaultdict(list)
                    for a_i, p_i in zip(a_hits.tolist(), p_hits.tolist(), strict=True):
                        cand_by_piece[p_i].append(a_i)
                    piece_iter = (
                        (pieces[p_i], sorted(cand_by_piece[p_i]))
                        for p_i in sorted(cand_by_piece)
                    )
                else:
                    all_ids = list(range(len(anchors)))
                    piece_iter = ((piece, all_ids) for piece in pieces)
                z_layer = atlas.z[layer]
                for piece, cand_ids in piece_iter:
                    if len(cand_ids) == 1:
                        c_id = cand_ids[0]
                        if piece.covers(pts[c_id]):
                            pt_xy = anchors[c_id]
                            nid = len(self.xyz)
                            self.xyz.append((pt_xy[0], pt_xy[1], z_layer))
                            self.level.append(layer)
                            self.island.append(piece)
                            nodes[pt_xy] = nid
                        continue
                    sh.prepare(piece)
                    sub_pts = pts[cand_ids]
                    covered = sh.covers(piece, sub_pts)
                    attach = [anchors[cand_ids[k]] for k in np.flatnonzero(covered).tolist()]
                    if not attach:
                        continue
                    if len(attach) == 1:
                        pt_xy = attach[0]
                        nid = len(self.xyz)
                        self.xyz.append((pt_xy[0], pt_xy[1], z_layer))
                        self.level.append(layer)
                        self.island.append(piece)
                        nodes[pt_xy] = nid
                        continue
                    if len(attach) == 2 and piece.covers(sh.LineString(attach)):
                        a0, a1 = attach
                        n0 = len(self.xyz)
                        self.xyz.append((a0[0], a0[1], z_layer))
                        self.xyz.append((a1[0], a1[1], z_layer))
                        self.level.extend((layer, layer))
                        self.island.extend((piece, piece))
                        self._add_edge_block(
                            np.asarray([n0], dtype=np.int32),
                            np.asarray([n0 + 1], dtype=np.int32),
                            np.asarray(
                                [math.hypot(a1[0] - a0[0], a1[1] - a0[1])],
                                dtype=np.float64,
                            ),
                        )
                        nodes[a0] = n0
                        nodes[a1] = n0 + 1
                        continue
                    poly = _orient_ccw_prepared(piece)
                    idx = self._island(poly, layer, z_layer, attach)
                    nodes.update(idx)
            if layer not in built_templates:
                node_end = len(self.xyz)
                n_cnt = node_end - layer_node_start
                built_templates[layer] = {
                    "anchors": anchors,
                    "start": layer_node_start,
                    "count": n_cnt,
                    "sparse_offsets": [
                        k - layer_node_start
                        for k in range(layer_node_start, node_end)
                        if k in self.sparse
                    ],
                    "blocks": list(self._edge_blocks[layer_block_start:]),
                    "nodes": dict(nodes),
                }
            for pad in pads:
                if xy(pad) in nodes:
                    self.ports[pad].append(nodes[xy(pad)])
            for v in barrels[layer]:
                if xy(v) in nodes:
                    drilled[v, layer] = nodes[xy(v)]
        v_u = []
        v_v = []
        v_w = []
        use_eff_mid = roi_bounds is None and bool(prunable_mid_layers)
        for v, levels in spans:
            eff_levels = (
                [
                    lyr
                    for lyr in levels
                    if (v, lyr) in drilled or lyr not in prunable_mid_layers
                ]
                if use_eff_mid
                else levels
            )
            for a, b in pairwise(eff_levels):
                if (v, a) in drilled and (v, b) in drilled:
                    na, nb = drilled[v, a], drilled[v, b]
                    if na != nb:
                        v_u.append(na)
                        v_v.append(nb)
                        v_w.append(math.dist(self.xyz[na], self.xyz[nb]))
        if v_u:
            self._add_edge_block(
                np.asarray(v_u, dtype=np.int32),
                np.asarray(v_v, dtype=np.int32),
                np.asarray(v_w, dtype=np.float64),
            )
        self._finalize_graph()

    def _add_edge_block(self, u_arr, v_arr, w_arr):
        if len(u_arr):
            self._edge_blocks.append((u_arr, v_arr, w_arr))

    def _finalize_graph(self):
        n = len(self.xyz)
        if n == 0 or not self._edge_blocks:
            self._edge_blocks.clear()
            return
        if n <= 256:
            for u_arr, v_arr, w_arr in self._edge_blocks:
                for a, b, w in zip(u_arr.tolist(), v_arr.tolist(), w_arr.tolist(), strict=True):
                    if a != b:
                        self.edges[a][b] = self.edges[b][a] = w
            self._edge_blocks.clear()
            return
        us = np.concatenate([b[0] for b in self._edge_blocks])
        vs = np.concatenate([b[1] for b in self._edge_blocks])
        ws = np.concatenate([b[2] for b in self._edge_blocks])
        self._edge_blocks.clear()
        lo = np.minimum(us, vs)
        hi = np.maximum(us, vs)
        valid = lo != hi
        lo, hi, ws = lo[valid], hi[valid], ws[valid]
        if len(lo) == 0:
            return
        order = np.argsort(ws, kind="mergesort")
        lo, hi, ws = lo[order], hi[order], ws[order]
        packed = (lo.astype(np.int64) << 32) | hi.astype(np.int64)
        _, keep = np.unique(packed, return_index=True)
        lo, hi, ws = lo[keep], hi[keep], ws[keep]
        rows = np.concatenate((lo, hi))
        cols = np.concatenate((hi, lo))
        data = np.concatenate((ws, ws))
        # Build CSR structure cleanly without dropping zero-weight vertical edges:
        # store data + 1.0 in CSR, then subtract 1.0 from the consolidated data array.
        mat = csr_matrix((data + 1.0, (rows, cols)), shape=(n, n))
        mat.sum_duplicates()
        mat.data -= 1.0
        self._csr = mat
        _, comp_labels = connected_components(mat, directed=False)
        self._comp_id = comp_labels.tolist()

    def _ensure_py_csr(self):
        if self._indptr is None and self._csr is not None:
            self._indptr = self._csr.indptr.tolist()
            self._indices = self._csr.indices.tolist()
            self._weights = self._csr.data.tolist()

    def is_globally_disconnected(self, start, end) -> bool:
        if self.roi_bounds is None:
            return True
        if not self.ports.get(start) or not self.ports.get(end):
            return True
        x0, y0, x1, y1 = self.roi_bounds
        tol = 1.0e-4
        for pad in (start, end):
            reached = self._component_touches_border(pad, x0, y0, x1, y1, tol)
            if not reached:
                return True
        return False

    def _component_touches_border(self, pad, x0, y0, x1, y1, tol) -> bool:
        seeds = list(self.ports.get(pad, ()))
        if not seeds:
            return False
        seen_nodes = set(seeds)
        seen_islands = set()
        stack = seeds
        self._ensure_py_csr()
        indptr = self._indptr
        indices = self._indices
        while stack:
            node = stack.pop()
            poly = self.island[node]
            pid = id(poly)
            if pid not in seen_islands:
                seen_islands.add(pid)
                if not poly.is_empty:
                    bx0, by0, bx1, by1 = poly.bounds
                    if (
                        bx0 <= x0 + tol
                        or by0 <= y0 + tol
                        or bx1 >= x1 - tol
                        or by1 >= y1 - tol
                    ):
                        return True
            if indptr is not None:
                for idx in range(indptr[node], indptr[node + 1]):
                    nb = indices[idx]
                    if nb not in seen_nodes:
                        seen_nodes.add(nb)
                        stack.append(nb)
            else:
                for nb in self.edges[node]:
                    if nb not in seen_nodes:
                        seen_nodes.add(nb)
                        stack.append(nb)
        return False

    def _island(self, poly, layer, z, anchors):
        # Individual islands avoid a graph edge across coincident corners.
        start = len(self.xyz)
        if len(anchors) == 1:
            x, y = anchors[0]
            self.xyz.append((x, y, z))
            self.level.append(layer)
            self.island.append(poly)
            return {anchors[0]: start}
        pts_c, is_sparse, blocks = _compute_island_blocks(poly, anchors)
        n_c = len(pts_c)
        self.xyz.extend(
            zip(pts_c[:, 0].tolist(), pts_c[:, 1].tolist(), [z] * n_c, strict=True)
        )
        self.level.extend([layer] * n_c)
        self.island.extend([poly] * n_c)
        if is_sparse:
            self.sparse.update(range(start, start + n_c))
        for bu, bv, bw in blocks:
            self._add_edge_block(bu + start, bv + start, bw)
        return {point: start + i for i, point in enumerate(anchors)}

    def _astar_csr(self, s_nodes, e_nodes):
        """Exact 3D Euclidean-guided forward A* on pre-built CSR arrays."""
        goal_set = set(e_nodes)
        overlap = goal_set.intersection(s_nodes)
        if overlap:
            return [min(overlap)]

        self._ensure_py_csr()
        indptr = self._indptr
        indices = self._indices
        weights = self._weights
        goals_xyz = [self.xyz[g] for g in e_nodes]
        g0x, g0y, g0z = goals_xyz[0]
        multi_goal = len(goals_xyz) > 1

        g_score = {}
        prev = {}
        queue = []
        for s in sorted(s_nodes):
            g_score[s] = 0.0
            sx, sy, sz = self.xyz[s]
            if multi_goal:
                h = min(math.hypot(sx - gx, sy - gy, sz - gz) for gx, gy, gz in goals_xyz)
            else:
                h = math.hypot(sx - g0x, sy - g0y, sz - g0z)
            heappush(queue, (h, 0.0, s))

        xyz_list = self.xyz
        while queue:
            _, length, a = heappop(queue)
            if length > g_score.get(a, math.inf):
                continue
            if a in goal_set:
                path = [a]
                cur = a
                while cur in prev:
                    cur = prev[cur]
                    path.append(cur)
                path.reverse()
                return path
            for idx in range(indptr[a], indptr[a + 1]):
                b = indices[idx]
                val = length + weights[idx]
                if val < g_score.get(b, math.inf) - 1e-12:
                    g_score[b] = val
                    prev[b] = a
                    bx, by, bz = xyz_list[b]
                    if multi_goal:
                        h = min(math.hypot(bx - gx, by - gy, bz - gz) for gx, gy, gz in goals_xyz)
                    else:
                        h = math.hypot(bx - g0x, by - g0y, bz - g0z)
                    heappush(queue, (val + h, val, b))
        return None

    def prepare_sources(self, pads, *, limit=np.inf):
        if self._csr is None or not pads:
            return
        is_unbounded = not math.isfinite(limit)
        todo_pads = []
        seen_p = set()
        for p in pads:
            if p in seen_p or not self.ports.get(p):
                continue
            seen_p.add(p)
            existing = self.roots.get(p)
            if existing is not None and (
                existing[2] or (not is_unbounded and existing[3] >= limit)
            ):
                continue
            todo_pads.append(p)
        if not todo_pads:
            return

        n_real = self._csr.shape[0]
        single_nodes = set()
        multi_tuples = {}
        pad_source_id = {}
        for p in todo_pads:
            p_nodes = self.ports[p]
            if len(p_nodes) == 1:
                nid = p_nodes[0]
                single_nodes.add(nid)
                pad_source_id[p] = nid
            else:
                tup = tuple(sorted(set(p_nodes)))
                if len(tup) == 1:
                    single_nodes.add(tup[0])
                    pad_source_id[p] = tup[0]
                else:
                    vid = multi_tuples.get(tup)
                    if vid is None:
                        vid = n_real + len(multi_tuples)
                        multi_tuples[tup] = vid
                    pad_source_id[p] = vid

        if not multi_tuples:
            source_indices = sorted(single_nodes)
            graph = self._csr
            directed = False
        else:
            # Append outgoing-only virtual super-sources (weight 1e-12) so each
            # multi-layer pad runs 1 Dijkstra row with zero post-copy array merging.
            m = len(multi_tuples)
            ordered_tups = [None] * m
            for tup, vid in multi_tuples.items():
                ordered_tups[vid - n_real] = tup
            extra_counts = [len(t) for t in ordered_tups]
            base_nnz = int(self._csr.indptr[-1])
            extra_indptr = np.cumsum(extra_counts, dtype=self._csr.indptr.dtype) + base_nnz
            aug_indptr = np.concatenate((self._csr.indptr, extra_indptr))
            extra_indices = np.asarray(
                [nid for t in ordered_tups for nid in t], dtype=self._csr.indices.dtype
            )
            aug_indices = np.concatenate((self._csr.indices, extra_indices))
            extra_data = np.full(len(extra_indices), 1.0e-12, dtype=self._csr.data.dtype)
            aug_data = np.concatenate((self._csr.data, extra_data))
            graph = csr_matrix(
                (aug_data, aug_indices, aug_indptr),
                shape=(n_real + m, n_real + m),
                copy=False,
            )
            source_indices = sorted(single_nodes) + list(range(n_real, n_real + m))
            directed = True

        src_to_row = {sid: idx for idx, sid in enumerate(source_indices)}
        n_src = len(source_indices)
        n_workers = min(8, os.cpu_count() or 4)
        if n_src >= 4 and n_real >= 4000 and n_workers >= 2:
            chunk_sz = math.ceil(n_src / n_workers)
            chunks = [
                source_indices[k : k + chunk_sz] for k in range(0, n_src, chunk_sz)
            ]

            def _run_dijkstra_chunk(sub_idx):
                return cs_dijkstra(
                    graph,
                    directed=directed,
                    indices=sub_idx,
                    return_predecessors=True,
                    limit=limit,
                )

            with ThreadPoolExecutor(max_workers=len(chunks)) as dex:
                res_chunks = list(dex.map(_run_dijkstra_chunk, chunks))
            row_map = []
            for dm, pm in res_chunks:
                for r_sub in range(dm.shape[0]):
                    row_map.append((dm[r_sub, :n_real], pm[r_sub, :n_real]))
            for p in todo_pads:
                d_r, p_r = row_map[src_to_row[pad_source_id[p]]]
                self.roots[p] = (d_r, p_r, is_unbounded, float(limit))
        else:
            dist_mat, pred_mat = cs_dijkstra(
                graph,
                directed=directed,
                indices=source_indices,
                return_predecessors=True,
                limit=limit,
            )
            for p in todo_pads:
                r = src_to_row[pad_source_id[p]]
                self.roots[p] = (
                    dist_mat[r, :n_real],
                    pred_mat[r, :n_real],
                    is_unbounded,
                    float(limit),
                )

    def _path_from_root(self, pred_row, end_node: int) -> list[int]:
        n_real = len(self.xyz)
        path = [end_node]
        cur = end_node
        while True:
            prv = int(pred_row[cur])
            if prv < 0 or prv >= n_real:
                break
            cur = prv
            path.append(cur)
        path.reverse()
        return path

    def _min_route_astar_csr(self, s_nodes, goal_nodes):
        """3D bounding-box-guided multi-goal A* without full-board Dijkstra expansion."""
        comp = self._comp_id
        if comp is not None:
            s_comps = {comp[s] for s in s_nodes}
            goal_nodes = [gn for gn in goal_nodes if comp[gn] in s_comps]
            if not goal_nodes:
                return None
        goal_set = set(goal_nodes)
        xyz_list = self.xyz
        g_xyz = [xyz_list[gn] for gn in goal_nodes]
        gx0 = min(p[0] for p in g_xyz)
        gx1 = max(p[0] for p in g_xyz)
        gy0 = min(p[1] for p in g_xyz)
        gy1 = max(p[1] for p in g_xyz)
        gz0 = min(p[2] for p in g_xyz)
        gz1 = max(p[2] for p in g_xyz)
        s_xyz = [xyz_list[s] for s in s_nodes]

        self._ensure_py_csr()
        indptr = self._indptr
        indices = self._indices
        weights = self._weights

        g_score = {}
        prev = {}
        queue = []
        for s in sorted(s_nodes):
            g_score[s] = 0.0
            sx, sy, sz = xyz_list[s]
            dx = gx0 - sx if sx < gx0 else (sx - gx1 if sx > gx1 else 0.0)
            dy = gy0 - sy if sy < gy0 else (sy - gy1 if sy > gy1 else 0.0)
            dz = gz0 - sz if sz < gz0 else (sz - gz1 if sz > gz1 else 0.0)
            heappush(queue, (math.hypot(dx, dy, dz), 0.0, s))

        min_graph_d = math.inf
        cutoff = math.inf
        reached_goals = []
        seen_goals = set()

        while queue:
            f_val, length, a = heappop(queue)
            if f_val > cutoff:
                break
            if length > g_score.get(a, math.inf):
                continue
            if a in goal_set and a not in seen_goals:
                seen_goals.add(a)
                reached_goals.append((length, a))
                if length < min_graph_d:
                    min_graph_d = length
                    cutoff = min_graph_d * 1.18 + 0.35
                if len(reached_goals) >= 16 and length > min_graph_d + 2.5:
                    break
            for idx in range(indptr[a], indptr[a + 1]):
                b = indices[idx]
                val = length + weights[idx]
                if val < g_score.get(b, math.inf) - 1e-12:
                    bx, by, bz = xyz_list[b]
                    dx = gx0 - bx if bx < gx0 else (bx - gx1 if bx > gx1 else 0.0)
                    dy = gy0 - by if by < gy0 else (by - gy1 if by > gy1 else 0.0)
                    dz = gz0 - bz if bz < gz0 else (bz - gz1 if bz > gz1 else 0.0)
                    fb = val + math.hypot(dx, dy, dz)
                    if fb <= cutoff:
                        g_score[b] = val
                        prev[b] = a
                        heappush(queue, (fb, val, b))

        if not reached_goals:
            return None
        reached_goals.sort()
        best_pulled = math.inf
        for g_dist, gn in reached_goals[:10]:
            if g_dist > best_pulled * 1.18 + 0.35:
                break
            gx, gy, gz = xyz_list[gn]
            d3 = min(math.hypot(gx - sx, gy - sy, gz - sz) for sx, sy, sz in s_xyz)
            if d3 >= best_pulled - 1e-12:
                continue
            path = [gn]
            cur = gn
            while cur in prev:
                cur = prev[cur]
                path.append(cur)
            path.reverse()
            if not self.sparse.isdisjoint(path):
                path = list(self._pull(path))
            pts = [xyz_list[k] for k in path]
            plen = sum(math.dist(u, v) for u, v in pairwise(pts))
            if plen < best_pulled:
                best_pulled = plen
        return best_pulled if math.isfinite(best_pulled) else None

    def _prepare_target_group(self, g_key: tuple[int, ...]):
        cached = self._target_roots.get(g_key)
        if cached is not None:
            return cached
        n_real = self._csr.shape[0]
        if len(g_key) == 1:
            d_mat, p_mat = cs_dijkstra(
                self._csr,
                directed=False,
                indices=[g_key[0]],
                return_predecessors=True,
            )
            res = (d_mat[0], p_mat[0])
        else:
            base_nnz = int(self._csr.indptr[-1])
            aug_indptr = np.concatenate(
                (
                    self._csr.indptr,
                    np.asarray([base_nnz + len(g_key)], dtype=self._csr.indptr.dtype),
                )
            )
            aug_indices = np.concatenate(
                (self._csr.indices, np.asarray(g_key, dtype=self._csr.indices.dtype))
            )
            aug_data = np.concatenate(
                (
                    self._csr.data,
                    np.full(len(g_key), 1.0e-12, dtype=self._csr.data.dtype),
                )
            )
            graph = csr_matrix(
                (aug_data, aug_indices, aug_indptr),
                shape=(n_real + 1, n_real + 1),
                copy=False,
            )
            d_mat, p_mat = cs_dijkstra(
                graph,
                directed=True,
                indices=[n_real],
                return_predecessors=True,
            )
            res = (d_mat[0, :n_real], p_mat[0, :n_real])
        if len(self._target_roots) >= 32:
            self._target_roots.pop(next(iter(self._target_roots)))
        self._target_roots[g_key] = res
        return res

    def min_route_length(self, start, targets):
        """Find `min(route(start, p).length for p in targets)` using cached root or bbox A*."""
        s_nodes = self.ports.get(start)
        if not s_nodes:
            return None
        if self._csr is None:
            ds = [r.length for p in targets if (r := self.route(start, p)) is not None]
            return min(ds, default=None)

        goal_nodes = sorted({gn for p in targets for gn in self.ports.get(p, ())})
        if not goal_nodes:
            return None
        s_set = set(s_nodes)
        if any(gn in s_set for gn in goal_nodes):
            return 0.0
        comp = self._comp_id
        if comp is not None and {comp[s] for s in s_nodes}.isdisjoint(
            comp[gn] for gn in goal_nodes
        ):
            return None

        root_entry = self.roots.get(start)
        if root_entry is None and len(goal_nodes) >= 8 and len(self.xyz) >= 4000:
            self.prepare_sources([start], limit=20.0)
            root_entry = self.roots.get(start)
        if root_entry is None and len(goal_nodes) >= 8:
            g_key = tuple(goal_nodes)
            d_row, p_row = self._prepare_target_group(g_key)
            cands = [(float(d_row[s]), s) for s in s_nodes if math.isfinite(float(d_row[s]))]
            if not cands:
                return None
            cands.sort()
            best_pulled = math.inf
            xyz_list = self.xyz
            for s_dist, s_n in cands:
                if s_dist > best_pulled * 1.18 + 0.35:
                    break
                # p_row traces from goal -> ... -> s_n; _path_from_root reverses to [goal, ..., s_n]
                path = self._path_from_root(p_row, s_n)
                if not self.sparse.isdisjoint(path):
                    path = list(self._pull(path))
                pts = [xyz_list[k] for k in path]
                plen = sum(math.dist(u, v) for u, v in pairwise(pts))
                if plen < best_pulled:
                    best_pulled = plen
            return best_pulled if math.isfinite(best_pulled) else None

        if root_entry is None:
            return self._min_route_astar_csr(s_nodes, goal_nodes)
        d_row, p_row, is_unbounded, r_lim = root_entry

        g_arr = np.asarray(goal_nodes, dtype=np.intp)
        g_dists = d_row[g_arr]
        finite_mask = np.isfinite(g_dists)
        if not finite_mask.any():
            if not is_unbounded and r_lim < 29.0:
                self.prepare_sources([start], limit=30.0)
                d_row, p_row, is_unbounded, r_lim = self.roots[start]
                g_dists = d_row[g_arr]
                finite_mask = np.isfinite(g_dists)
            if (
                not is_unbounded
                and (
                    not finite_mask.any()
                    or float(g_dists[finite_mask].min()) * 1.35 + 0.25 > r_lim
                )
            ):
                self.prepare_sources([start])
                d_row, p_row, is_unbounded, r_lim = self.roots[start]
                g_dists = d_row[g_arr]
                finite_mask = np.isfinite(g_dists)
            if not finite_mask.any():
                return None
        elif not is_unbounded and float(g_dists[finite_mask].min()) * 1.35 + 0.25 > r_lim:
            if r_lim < 29.0:
                self.prepare_sources([start], limit=30.0)
                d_row, p_row, is_unbounded, r_lim = self.roots[start]
                g_dists = d_row[g_arr]
                finite_mask = np.isfinite(g_dists)
            if not is_unbounded and float(g_dists[finite_mask].min()) * 1.35 + 0.25 > r_lim:
                self.prepare_sources([start])
                d_row, p_row, is_unbounded, r_lim = self.roots[start]
                g_dists = d_row[g_arr]
                finite_mask = np.isfinite(g_dists)
        reach_nodes = g_arr[finite_mask]
        reach_dists = g_dists[finite_mask]
        min_graph_d = float(reach_dists.min())
        cand_mask = reach_dists <= min_graph_d * 1.35 + 0.25
        cand_nodes = reach_nodes[cand_mask]
        cand_dists = reach_dists[cand_mask]
        order = np.argsort(cand_dists)

        xyz_list = self.xyz
        s_xyz = [xyz_list[s] for s in s_nodes]
        best_pulled = math.inf
        for idx in order.tolist():
            gn = int(cand_nodes[idx])
            gx, gy, gz = xyz_list[gn]
            d3 = min(math.hypot(gx - sx, gy - sy, gz - sz) for sx, sy, sz in s_xyz)
            if d3 >= best_pulled - 1e-12:
                continue
            if float(cand_dists[idx]) > best_pulled * 1.35 + 0.25:
                break
            path = self._path_from_root(p_row, gn)
            if not self.sparse.isdisjoint(path):
                path = list(self._pull(path))
            pts = [xyz_list[k] for k in path]
            plen = sum(math.dist(u, v) for u, v in pairwise(pts))
            if plen < best_pulled:
                best_pulled = plen
        return best_pulled if math.isfinite(best_pulled) else None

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
        if len(self.roots) >= 512:
            self.roots.pop(next(iter(self.roots)))
        self.roots[start] = (dist, prev)
        return dist, prev

    def _vertex_cones(self, poly):
        pid = id(poly)
        cones = self._cones.get(pid)
        if cones is not None:
            return cones
        cones = {}
        dup = set()
        for ring in (poly.exterior, *poly.interiors):
            arr = sh.get_coordinates(ring)[:-1]
            m = len(arr)
            if m < 3:
                continue
            prev_arr = np.roll(arr, 1, axis=0)
            next_arr = np.roll(arr, -1, axis=0)
            ax_arr = prev_arr[:, 0] - arr[:, 0]
            ay_arr = prev_arr[:, 1] - arr[:, 1]
            bx_arr = next_arr[:, 0] - arr[:, 0]
            by_arr = next_arr[:, 1] - arr[:, 1]
            na_arr = np.hypot(ax_arr, ay_arr)
            nb_arr = np.hypot(bx_arr, by_arr)
            cross_ba = bx_arr * ay_arr - by_arr * ax_arr
            for k in range(m):
                pt = (float(arr[k, 0]), float(arr[k, 1]))
                if pt in dup:
                    continue
                if pt in cones:
                    del cones[pt]
                    dup.add(pt)
                    continue
                na = float(na_arr[k])
                nb = float(nb_arr[k])
                if na > 1e-9 and nb > 1e-9:
                    cones[pt] = (
                        float(ax_arr[k]),
                        float(ay_arr[k]),
                        float(bx_arr[k]),
                        float(by_arr[k]),
                        na,
                        nb,
                        float(cross_ba[k]),
                    )
        self._cones[pid] = cones
        return cones

    def _pull(self, path):
        i = 0
        yield path[0]
        n = len(path)
        xyz_list = self.xyz
        while i < n - 1:
            end_run = i
            poly = self.island[path[i]]
            level = self.level[path[i]]
            # Coincident plane templates reuse the same Polygon on different
            # layers. A visibility shortcut must never consume a barrel edge.
            while (
                end_run + 1 < n
                and self.level[path[end_run + 1]] == level
                and self.island[path[end_run + 1]] is poly
            ):
                end_run += 1
            if end_run <= i + 1 or poly.is_empty:
                i += 1
                yield path[i]
                continue

            entry = _ensure_poly_edge_index(poly, self._pull_idx)
            run_nodes = path[i : end_run + 1]
            r_len = len(run_nodes)
            run_key = tuple(run_nodes) if r_len <= 64 else None
            if run_key is not None:
                pulled_memo = self._pull_idx.get(("run", run_key))
                if pulled_memo is not None:
                    yield from pulled_memo
                    i = end_run
                    continue
            out_run = []
            run_xy = np.asarray(
                [(xyz_list[nid][0], xyz_list[nid][1]) for nid in run_nodes],
                dtype=np.float64,
            )
            _, _, _, _, _, h_centers, h_r2, max_hr = entry
            loc_hc = None
            loc_hr2 = None
            if h_centers is not None and r_len >= 4:
                rx0 = float(run_xy[:, 0].min()) - max_hr
                ry0 = float(run_xy[:, 1].min()) - max_hr
                rx1 = float(run_xy[:, 0].max()) + max_hr
                ry1 = float(run_xy[:, 1].max()) + max_hr
                hmask = (
                    (h_centers[:, 0] >= rx0)
                    & (h_centers[:, 0] <= rx1)
                    & (h_centers[:, 1] >= ry0)
                    & (h_centers[:, 1] <= ry1)
                )
                if hmask.any():
                    loc_hc = h_centers[hmask]
                    loc_hr2 = h_r2[hmask]

            cur = 0
            while cur < r_len - 1:
                if cur + 1 == r_len - 1:
                    out_run.append(run_nodes[r_len - 1])
                    break
                p0_xy = run_xy[cur]
                cand_off = np.arange(r_len - 1, cur + 1, -1, dtype=np.int32)
                if loc_hc is not None and len(cand_off) >= 2:
                    vx = run_xy[cand_off, 0] - p0_xy[0]
                    vy = run_xy[cand_off, 1] - p0_xy[1]
                    v_sq = np.maximum(vx * vx + vy * vy, 1.0e-24)
                    wx = loc_hc[:, 0] - p0_xy[0]
                    wy = loc_hc[:, 1] - p0_xy[1]
                    tp = np.clip(
                        (vx[:, None] * wx[None, :] + vy[:, None] * wy[None, :])
                        / v_sq[:, None],
                        0.0,
                        1.0,
                    )
                    ddx = tp * vx[:, None] - wx[None, :]
                    ddy = tp * vy[:, None] - wy[None, :]
                    alive = ((ddx * ddx + ddy * ddy) > loc_hr2[None, :]).all(axis=1)
                    cand_off = cand_off[alive]

                found_off = cur + 1
                for first in range(0, len(cand_off), 64):
                    boff = cand_off[first : first + 64]
                    p0_rep = np.broadcast_to(p0_xy, (len(boff), 2))
                    hits = np.flatnonzero(
                        _fast_poly_covers_coords_entry(entry, p0_rep, run_xy[boff])
                    )
                    if len(hits):
                        found_off = int(boff[int(hits[0])])
                        break
                cur = found_off
                out_run.append(run_nodes[cur])
            if run_key is not None and len(self._pull_idx) < 8192:
                self._pull_idx["run", run_key] = tuple(out_run)
            yield from out_run
            i = end_run

    def _shorten_sparse_path(self, path):
        """An undirected copper path must not depend on which pad was queried first.

        Greedy visibility shortcuts can leave different bends from opposite ends.
        Compare complete paths, retaining the layer changes in each. Start from a
        canonical orientation so equal lengths also select the same polyline.
        """
        reverse = path[0] > path[-1]
        nodes = path[::-1] if reverse else path
        chosen = tuple(self._pull(nodes))
        if len(nodes) > 3 and len(chosen) > 2:
            other = tuple(self._pull(nodes[::-1]))[::-1]
            if other != chosen:

                def key(candidate):
                    length = math.fsum(
                        math.dist(self.xyz[i], self.xyz[j]) for i, j in pairwise(candidate)
                    )
                    return length, len(candidate), candidate

                chosen = min(chosen, other, key=key)
        return chosen[::-1] if reverse else chosen

    def route(self, start, end):
        if (start, end) in self.cache:
            return self.cache[start, end]
        s_nodes = self.ports.get(start)
        e_nodes = self.ports.get(end)
        if not s_nodes or not e_nodes:
            return None
        # Equal-cost paths across parallel planes need a consistent search root
        # before visibility shortcuts are compared. Keep the caller's orientation.
        if s_nodes > e_nodes:
            rev = self._ordered_route(end, start, e_nodes, s_nodes)
            return rev.reversed() if rev is not None else None
        return self._ordered_route(start, end, s_nodes, e_nodes)

    def _ordered_route(self, start, end, s_nodes, e_nodes):
        if self._csr is not None:
            comp = self._comp_id
            if comp is not None and {comp[s] for s in s_nodes}.isdisjoint(
                comp[e] for e in e_nodes
            ):
                self.cache[start, end] = None
                self.cache[end, start] = None
                return None
            path = None
            root_entry = self.roots.get(start)
            if root_entry is not None:
                d_row, p_row, is_unb, r_lim = root_entry
                cands = [(float(d_row[k]), k) for k in e_nodes if math.isfinite(float(d_row[k]))]
                if cands:
                    best_d, best_n = min(cands)
                    if is_unb or best_d * 1.15 + 0.25 <= r_lim:
                        path = self._path_from_root(p_row, best_n)
                elif is_unb:
                    self.cache[start, end] = None
                    self.cache[end, start] = None
                    return None
            elif end in self.roots:
                d_row, p_row, is_unb, r_lim = self.roots[end]
                cands = [(float(d_row[k]), k) for k in s_nodes if math.isfinite(float(d_row[k]))]
                if cands:
                    best_d, best_n = min(cands)
                    if is_unb or best_d * 1.15 + 0.25 <= r_lim:
                        path = list(reversed(self._path_from_root(p_row, best_n)))
                elif is_unb:
                    self.cache[start, end] = None
                    self.cache[end, start] = None
                    return None
            if path is None and len(self.xyz) >= 4000:
                planar_d = math.hypot(end.x_mm - start.x_mm, end.y_mm - start.y_mm)
                prev_lim = root_entry[3] if root_entry is not None else 0.0
                need_lim = max(24.0, planar_d * 1.45 + 3.5)
                if need_lim < 60.0 and prev_lim < need_lim - 1.0:
                    self.prepare_sources([start], limit=need_lim)
                    d_row, p_row, is_unb2, r_lim2 = self.roots[start]
                    cands = [
                        (float(d_row[k]), k)
                        for k in e_nodes
                        if math.isfinite(float(d_row[k]))
                    ]
                    if cands:
                        best_d, best_n = min(cands)
                        if is_unb2 or best_d * 1.15 + 0.25 <= r_lim2:
                            path = self._path_from_root(p_row, best_n)
                if path is None:
                    self.prepare_sources([start])
                    d_row, p_row, _, _ = self.roots[start]
                    cands = [
                        (float(d_row[k]), k)
                        for k in e_nodes
                        if math.isfinite(float(d_row[k]))
                    ]
                    if not cands:
                        self.cache[start, end] = None
                        self.cache[end, start] = None
                        return None
                    _, best_n = min(cands)
                    path = self._path_from_root(p_row, best_n)
            if path is None:
                path = self._astar_csr(s_nodes, e_nodes)
                if path is None:
                    self.cache[start, end] = None
                    self.cache[end, start] = None
                    return None
        else:
            if start not in self.roots and end in self.roots:
                rev = self._ordered_route(end, start, e_nodes, s_nodes)
                return rev.reversed() if rev is not None else None
            dist, prev = self._search(start)
            candidates = [(dist[k], k) for k in e_nodes if k in dist]
            if not candidates:
                self.cache[start, end] = None
                self.cache[end, start] = None
                return None
            _, node = min(candidates)
            path = [node]
            while node in prev:
                node = prev[node]
                path.append(node)
            path.reverse()
        sparse = not self.sparse.isdisjoint(path)
        if sparse:
            path = self._shorten_sparse_path(path)
        points = tuple(self.xyz[k] for k in path)
        length = math.fsum(math.dist(a, b) for a, b in pairwise(points))
        route = Route(length, points, tuple(self.level[k] for k in path), sparse)
        self.cache[start, end] = route
        self.cache[end, start] = route.reversed()
        return route
