"""Lightweight 2D vector PCB scene builder for the offline interactive PCB renderer.

Converts ``BoardGeometry`` IR into compact JSON primitives (board outline, copper
pours with holes, traces, pads, vias, component courtyards) so the browser canvas
engine can render realistic PCB layers and highlight modified points, components,
copper traces/pours, and vias without shipping raw EDA binaries to the iframe.
"""

from __future__ import annotations

import collections
import math
from typing import Any

import numpy as np
import shapely as sh
from shapely.strtree import STRtree

from eprjphys.core.ir import BoardGeometry
from eprjphys.core.net_classification import is_unassigned_net_name

_MAX_POINTS_PER_RING = 8000
_CONNECTIVITY_TOL_MM = 0.015
_MAX_POURS_PER_NET = 256
_MAX_POUR_REFINE_VERTS = 25000
_RING_VECTORIZE_THRESHOLD = 48


def _r3(val: float) -> float:
    return round(float(val), 3) if math.isfinite(val) else 0.0


def _rdp_simplify(
    pts: list[tuple[float, float]],
    eps: float,
) -> list[tuple[float, float]]:
    """Corner-preserving simplification using GEOS C implementation (with Python fallback)."""
    n = len(pts)
    if n <= 3 or eps <= 0.0:
        return pts
    try:
        line = sh.LineString(pts)
        simp = sh.simplify(line, eps, preserve_topology=False)
        coords = list(simp.coords)
        if len(coords) >= 2:
            return [(float(x), float(y)) for x, y in coords]
    except Exception:
        pass
    keep = [False] * n
    keep[0] = True
    keep[-1] = True
    stack: list[tuple[int, int]] = [(0, n - 1)]
    eps_sq = eps * eps
    while stack:
        s, e = stack.pop()
        if e <= s + 1:
            continue
        x1, y1 = pts[s]
        x2, y2 = pts[e]
        dx = x2 - x1
        dy = y2 - y1
        seg_len_sq = dx * dx + dy * dy
        max_d_sq = -1.0
        max_idx = -1
        for i in range(s + 1, e):
            px, py = pts[i]
            if seg_len_sq <= 1e-12:
                d_sq = (px - x1) ** 2 + (py - y1) ** 2
            else:
                t = ((px - x1) * dx + (py - y1) * dy) / seg_len_sq
                t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
                proj_x = x1 + t * dx
                proj_y = y1 + t * dy
                d_sq = (px - proj_x) ** 2 + (py - proj_y) ** 2
            if d_sq > max_d_sq:
                max_d_sq = d_sq
                max_idx = i
        if max_d_sq > eps_sq and max_idx > s:
            keep[max_idx] = True
            stack.append((s, max_idx))
            stack.append((max_idx, e))
    return [pts[i] for i in range(n) if keep[i]]


def _copper_ring(
    pts: tuple[tuple[float, float], ...] | list[tuple[float, float]],
) -> list[list[float]]:
    """Serialize 2D ring points to 3-decimal rounded `[x, y]` pairs (fast path for large rings)."""
    n = len(pts)
    if n == 0:
        return []
    if n >= _RING_VECTORIZE_THRESHOLD:
        arr = np.asarray(pts, dtype=np.float64)
        if arr.ndim == 2 and arr.shape[1] == 2:
            if not np.all(np.isfinite(arr)):
                arr = np.where(np.isfinite(arr), arr, 0.0)
            return np.round(arr, 3).tolist()
    _isfinite = math.isfinite
    _round = round
    return [
        [
            _round(float(x), 3) if _isfinite(x) else 0.0,
            _round(float(y), 3) if _isfinite(y) else 0.0,
        ]
        for x, y in pts
    ]


def _simplify_ring(
    pts: tuple[tuple[float, float], ...],
    max_pts: int = _MAX_POINTS_PER_RING,
) -> list[list[float]]:
    if not pts:
        return []
    if len(pts) <= max_pts:
        return _copper_ring(pts)
    raw = [(float(x), float(y)) for x, y in pts]
    simplified = raw
    for eps in (0.008, 0.015, 0.025, 0.04):
        simplified = _rdp_simplify(raw, eps)
        if len(simplified) <= max_pts:
            break
    return _copper_ring(simplified)


def _seg_seg_dist_sq(
    ax1: float,
    ay1: float,
    ax2: float,
    ay2: float,
    bx1: float,
    by1: float,
    bx2: float,
    by2: float,
) -> float:
    """Exact squared Euclidean distance between two closed 2D line segments."""
    ux, uy = ax2 - ax1, ay2 - ay1
    vx, vy = bx2 - bx1, by2 - by1
    wx, wy = ax1 - bx1, ay1 - by1
    a = ux * ux + uy * uy
    b = ux * vx + uy * vy
    c = vx * vx + vy * vy
    d = ux * wx + uy * wy
    e = vx * wx + vy * wy

    if a <= 1e-12 and c <= 1e-12:
        return wx * wx + wy * wy
    if a <= 1e-12:
        t = 0.0 if c <= 1e-12 else max(0.0, min(1.0, e / c))
        dx, dy = wx - t * vx, wy - t * vy
        return dx * dx + dy * dy
    if c <= 1e-12:
        s = max(0.0, min(1.0, -d / a))
        dx, dy = wx + s * ux, wy + s * uy
        return dx * dx + dy * dy

    c1 = ux * (by1 - ay1) - uy * (bx1 - ax1)
    c2 = ux * (by2 - ay1) - uy * (bx2 - ax1)
    if (c1 <= 0.0 <= c2) or (c2 <= 0.0 <= c1):
        c3 = vx * (ay1 - by1) - vy * (ax1 - bx1)
        c4 = vx * (ay2 - by1) - vy * (ax2 - bx1)
        if (c3 <= 0.0 <= c4) or (c4 <= 0.0 <= c3):
            return 0.0

    denom = a * c - b * b
    s_d = denom
    t_d = denom
    if denom < 1e-12:
        s_n, s_d = 0.0, 1.0
        t_n, t_d = e, c
    else:
        s_n = b * e - c * d
        t_n = a * e - b * d
        if s_n < 0.0:
            s_n = 0.0
            t_n, t_d = e, c
        elif s_n > s_d:
            s_n = s_d
            t_n, t_d = e + b, c

    if t_n < 0.0:
        t_n = 0.0
        if -d < 0.0:
            s_n = 0.0
        elif -d > a:
            s_n = s_d
        else:
            s_n, s_d = -d, a
    elif t_n > t_d:
        t_n = t_d
        if (-d + b) < 0.0:
            s_n = 0.0
        elif (-d + b) > a:
            s_n = s_d
        else:
            s_n, s_d = -d + b, a

    sc = 0.0 if abs(s_n) < 1e-12 else s_n / s_d
    tc = 0.0 if abs(t_n) < 1e-12 else t_n / t_d
    dx = wx + sc * ux - tc * vx
    dy = wy + sc * uy - tc * vy
    return dx * dx + dy * dy


def _seg_box_intersects(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    bx0: float,
    by0: float,
    bx1: float,
    by1: float,
) -> bool:
    """Liang-Barsky segment vs axis-aligned rectangle intersection check."""
    if bx0 <= x1 <= bx1 and by0 <= y1 <= by1:
        return True
    if bx0 <= x2 <= bx1 and by0 <= y2 <= by1:
        return True
    dx = x2 - x1
    dy = y2 - y1
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x1 - bx0), (dx, bx1 - x1), (-dy, y1 - by0), (dy, by1 - y1)):
        if abs(p) <= 1e-12:
            if q < 0.0:
                return False
        else:
            r = q / p
            if p < 0.0:
                if r > t1:
                    return False
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return False
                if r < t1:
                    t1 = r
    return t0 <= t1


def _build_pad_polygon(pad: Any, tol: float) -> sh.Geometry | None:
    if not pad.copper_polygons:
        return None
    parts: list[sh.Geometry] = []
    for cp in pad.copper_polygons:
        if len(cp.exterior_mm) < 3:
            continue
        holes = [h for h in cp.holes_mm if len(h) >= 3]
        poly = sh.Polygon(cp.exterior_mm, holes)
        parts.append(poly if poly.is_valid else poly.buffer(0))
    if not parts:
        return None
    geom = parts[0] if len(parts) == 1 else sh.MultiPolygon(parts)
    if not geom.is_valid:
        geom = geom.buffer(0)
    return geom.buffer(tol, quad_segs=1) if tol > 0.0 else geom


def _get_pad_geom(
    pid: int,
    pad_obj: Any,
    cache: dict[int, sh.Geometry | None],
    tol: float,
) -> sh.Geometry | None:
    if pad_obj is None:
        return None
    if pid not in cache:
        cache[pid] = _build_pad_polygon(pad_obj, tol)
    return cache[pid]


def _is_axis_aligned_rect(
    pts: tuple[tuple[float, float], ...],
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    eps: float = 1e-4,
) -> bool:
    """Return True if a closed or open ring is an exact axis-aligned rectangle."""
    n = len(pts)
    if n not in (4, 5):
        return False
    if n == 5 and (abs(pts[0][0] - pts[4][0]) > eps or abs(pts[0][1] - pts[4][1]) > eps):
        return False
    corners = set()
    for px, py in pts[:4]:
        bx = 0 if abs(px - x0) <= eps else (1 if abs(px - x1) <= eps else -1)
        by = 0 if abs(py - y0) <= eps else (1 if abs(py - y1) <= eps else -1)
        if bx == -1 or by == -1:
            return False
        corners.add((bx, by))
    return len(corners) == 4


def _prims_touch(
    ia: int,
    pa: tuple[Any, ...],
    ib: int,
    pb: tuple[Any, ...],
    pad_cache: dict[int, sh.Geometry | None],
    tol: float,
) -> bool:
    ka, kb = pa[0], pb[0]
    if ka > kb:
        ia, ib = ib, ia
        pa, pb = pb, pa
        ka, kb = kb, ka
    if ka == 0 and kb == 0:
        ga = _get_pad_geom(ia, pa[8], pad_cache, tol)
        gb = _get_pad_geom(ib, pb[8], pad_cache, tol)
        if ga is None and gb is None:
            return True
        sa = ga if ga is not None else sh.box(pa[2], pa[3], pa[4], pa[5])
        sb = gb if gb is not None else sh.box(pb[2], pb[3], pb[4], pb[5])
        return bool(sa.intersects(sb))
    if ka == 0 and kb == 1:
        pad_ref = pa[8]
        hw = pb[10]
        if pad_ref is None:
            return _seg_box_intersects(
                pb[6], pb[7], pb[8], pb[9], pa[2] - hw, pa[3] - hw, pa[4] + hw, pa[5] + hw
            )
        # Fast reject when segment doesn't even intersect the pad's buffered bbox.
        if not _seg_box_intersects(
            pb[6], pb[7], pb[8], pb[9], pa[2] - hw, pa[3] - hw, pa[4] + hw, pa[5] + hw
        ):
            return False
        # Fast accept for simple single-polygon hole-free pads when segment crosses near center.
        cx, cy = pa[6], pa[7]
        if (
            len(pad_ref.copper_polygons) == 1
            and not pad_ref.copper_polygons[0].holes_mm
            and _seg_seg_dist_sq(pb[6], pb[7], pb[8], pb[9], cx, cy, cx, cy) <= hw * hw
        ):
            return True
        ga = _get_pad_geom(ia, pad_ref, pad_cache, tol)
        if ga is None:
            return True
        seg = sh.LineString([(pb[6], pb[7]), (pb[8], pb[9])]).buffer(hw, quad_segs=1)
        return bool(ga.intersects(seg))
    if ka == 0 and kb == 2:
        pad_ref = pa[8]
        vx, vy, vr = pb[6], pb[7], pb[8]
        if pad_ref is None:
            cx = pa[2] if vx < pa[2] else (pa[4] if vx > pa[4] else vx)
            cy = pa[3] if vy < pa[3] else (pa[5] if vy > pa[5] else vy)
            dx, dy = vx - cx, vy - cy
            return (dx * dx + dy * dy) <= vr * vr
        if (
            len(pad_ref.copper_polygons) == 1
            and not pad_ref.copper_polygons[0].holes_mm
            and (vx - pa[6]) ** 2 + (vy - pa[7]) ** 2 <= vr * vr
        ):
            return True
        ga = _get_pad_geom(ia, pad_ref, pad_cache, tol)
        if ga is None:
            return True
        return bool(ga.intersects(sh.Point(vx, vy).buffer(vr, quad_segs=2)))
    if ka == 1 and kb == 1:
        r_sum = pa[10] + pb[10]
        dist_sq = _seg_seg_dist_sq(pa[6], pa[7], pa[8], pa[9], pb[6], pb[7], pb[8], pb[9])
        return dist_sq <= r_sum * r_sum
    if ka == 1 and kb == 2:
        r_sum = pa[10] + pb[8]
        vx, vy = pb[6], pb[7]
        return _seg_seg_dist_sq(pa[6], pa[7], pa[8], pa[9], vx, vy, vx, vy) <= r_sum * r_sum
    dx, dy = pa[6] - pb[6], pa[7] - pb[7]
    r_sum = pa[8] + pb[8]
    return (dx * dx + dy * dy) <= r_sum * r_sum


def _uf_find(parent: list[int], x: int) -> int:
    while parent[x] != x:
        parent[x] = parent[parent[x]]
        x = parent[x]
    return x


def _uf_union(parent: list[int], a: int, b: int) -> None:
    ra = _uf_find(parent, a)
    rb = _uf_find(parent, b)
    if ra != rb:
        parent[ra] = rb


def _all_pads_connected(parent: list[int], k: int) -> bool:
    r0 = _uf_find(parent, 0)
    return all(_uf_find(parent, i) == r0 for i in range(1, k))


def _compute_ratline_counts(board: BoardGeometry) -> tuple[int, int]:
    """Compute ``(ratlines_total, ratlines_unconnected)`` across all multi-pad nets.

    - ``ratlines_total``: total Euclidean MST edges ``sum(len(net_pads) - 1)`` over
      conductive multi-pad nets (ignoring empty / unassigned / NC nets).
    - ``ratlines_unconnected``: remaining disconnected copper cluster bridges
      ``sum(clusters_n - 1)`` after unifying same-layer pads, traces, copper pours,
      and multi-layer transitions (vias and plated through-hole pads).
    """
    tol = _CONNECTIVITY_TOL_MM
    copper_layers = [layer.name for layer in board.copper_layers()]
    layer_to_idx: dict[str, int] = {name: idx for idx, name in enumerate(copper_layers)}
    _layer_bit_cache: dict[str, int] = {}

    def get_layer_bit(lname: str) -> int:
        cached = _layer_bit_cache.get(lname)
        if cached is not None:
            return cached
        s = (lname or "").strip()
        low = s.lower()
        if not s or low in {"multi-layer", "multilayer", "multi", "all", "*.cu"}:
            _layer_bit_cache[lname] = -1
            return -1
        idx = layer_to_idx.get(s)
        if idx is None:
            idx = len(layer_to_idx)
            layer_to_idx[s] = idx
        bit = 1 << idx
        _layer_bit_cache[lname] = bit
        return bit

    def via_layer_mask(start_l: str, end_l: str) -> int:
        b0 = get_layer_bit(start_l)
        b1 = get_layer_bit(end_l)
        if b0 == -1 or b1 == -1:
            return -1
        i0 = b0.bit_length() - 1
        i1 = b1.bit_length() - 1
        lo, hi = (i0, i1) if i0 <= i1 else (i1, i0)
        return ((1 << (hi - lo + 1)) - 1) << lo

    pads_by_net: dict[str, list[Any]] = collections.defaultdict(list)
    for pad in board.pads:
        if not pad.is_conductive:
            continue
        net = (pad.net or "").strip()
        if not net or is_unassigned_net_name(net):
            continue
        pads_by_net[net].append(pad)

    multi_nets = {net for net, plist in pads_by_net.items() if len(plist) >= 2}
    if not multi_nets:
        return 0, 0

    traces_by_net: dict[str, list[Any]] = collections.defaultdict(list)
    for tr in board.traces:
        tnet = (tr.net or "").strip()
        if tnet in multi_nets:
            traces_by_net[tnet].append(tr)

    vias_by_net: dict[str, list[Any]] = collections.defaultdict(list)
    for via in board.vias:
        vnet = (via.net or "").strip()
        if vnet in multi_nets and not via.is_tht_pad:
            vias_by_net[vnet].append(via)

    polys_by_net: dict[str, list[Any]] = collections.defaultdict(list)
    for poly in board.polygons:
        pnet = (poly.net or "").strip()
        if pnet in multi_nets and len(poly.exterior_mm) >= 3:
            polys_by_net[pnet].append(poly)

    ratlines_total = 0
    ratlines_unconnected = 0
    _floor = math.floor

    for net in multi_nets:
        npads = pads_by_net[net]
        k = len(npads)
        ratlines_total += k - 1

        ntraces = traces_by_net.get(net, ())
        nvias = vias_by_net.get(net, ())
        npolys = polys_by_net.get(net, ())

        n_ptv = k + len(ntraces) + len(nvias)
        parent = list(range(n_ptv))
        pad_poly_cache: dict[int, sh.Geometry | None] = {}

        prims: list[tuple[Any, ...]] = []
        snap_buckets: dict[tuple[int, int], list[int]] = {}

        for pid, p in enumerate(npads):
            lbit = get_layer_bit(p.layer)
            pmask = -1 if ((p.drill_mm > 0 and p.plated) or lbit == -1) else lbit
            pad_ref: Any = None
            can_snap_center = False
            if p.copper_polygons:
                xs = [pt[0] for cp in p.copper_polygons for pt in cp.exterior_mm]
                ys = [pt[1] for cp in p.copper_polygons for pt in cp.exterior_mm]
                if xs:
                    rx0, ry0, rx1, ry1 = min(xs), min(ys), max(xs), max(ys)
                    x0, y0, x1, y1 = rx0 - tol, ry0 - tol, rx1 + tol, ry1 + tol
                    if (
                        len(p.copper_polygons) == 1
                        and not p.copper_polygons[0].holes_mm
                        and _is_axis_aligned_rect(
                            p.copper_polygons[0].exterior_mm, rx0, ry0, rx1, ry1
                        )
                    ):
                        # Exact axis-aligned rectangle pad: no Shapely polygon needed!
                        pad_ref = None
                        can_snap_center = (
                            (rx1 - rx0) >= 0.04
                            and (ry1 - ry0) >= 0.04
                            and rx0 + 0.02 <= p.x_mm <= rx1 - 0.02
                            and ry0 + 0.02 <= p.y_mm <= ry1 - 0.02
                        )
                    else:
                        pad_ref = p  # Build Shapely polygon lazily only if needed.
                        can_snap_center = (
                            len(p.copper_polygons) == 1
                            and not p.copper_polygons[0].holes_mm
                            and (rx1 - rx0) >= 0.08
                            and (ry1 - ry0) >= 0.08
                            and rx0 + 0.04 <= p.x_mm <= rx1 - 0.04
                            and ry0 + 0.04 <= p.y_mm <= ry1 - 0.04
                        )
                else:
                    hw = max(p.width_mm * 0.5, 0.01) + tol
                    hh = max(p.height_mm * 0.5, 0.01) + tol
                    x0, y0, x1, y1 = p.x_mm - hw, p.y_mm - hh, p.x_mm + hw, p.y_mm + hh
                    can_snap_center = p.width_mm >= 0.04 and p.height_mm >= 0.04
            else:
                hw = max(p.width_mm * 0.5, 0.01) + tol
                hh = max(p.height_mm * 0.5, 0.01) + tol
                x0, y0, x1, y1 = p.x_mm - hw, p.y_mm - hh, p.x_mm + hw, p.y_mm + hh
                can_snap_center = p.width_mm >= 0.04 and p.height_mm >= 0.04

            prims.append((0, pmask, x0, y0, x1, y1, p.x_mm, p.y_mm, pad_ref))
            if can_snap_center:
                pkey = (round(p.x_mm * 50.0), round(p.y_mm * 50.0))
                prev = snap_buckets.get(pkey)
                if prev is None:
                    snap_buckets[pkey] = [pid]
                else:
                    for other_id in prev:
                        if prims[other_id][1] & pmask:
                            _uf_union(parent, pid, other_id)
                    prev.append(pid)

        for idx_t, tr in enumerate(ntraces):
            nid = k + idx_t
            tmask = get_layer_bit(tr.layer)
            x1, y1 = tr.start_mm
            x2, y2 = tr.end_mm
            hw = max(tr.width_mm * 0.5, 0.01) + tol
            bx0 = (x1 if x1 < x2 else x2) - hw
            bx1 = (x2 if x1 < x2 else x1) + hw
            by0 = (y1 if y1 < y2 else y2) - hw
            by1 = (y2 if y1 < y2 else y1) + hw
            prims.append((1, tmask, bx0, by0, bx1, by1, x1, y1, x2, y2, hw))
            for ex, ey in ((x1, y1), (x2, y2)):
                key = (round(ex * 50.0), round(ey * 50.0))
                prev = snap_buckets.get(key)
                if prev is None:
                    snap_buckets[key] = [nid]
                else:
                    for other_id in prev:
                        if prims[other_id][1] & tmask:
                            _uf_union(parent, nid, other_id)
                    prev.append(nid)

        for idx_v, via in enumerate(nvias):
            nid = k + len(ntraces) + idx_v
            vmask = via_layer_mask(via.start_layer, via.end_layer)
            vr = max(via.pad_mm * 0.5, via.drill_mm * 0.5, 0.05) + tol
            prims.append(
                (
                    2,
                    vmask,
                    via.x_mm - vr,
                    via.y_mm - vr,
                    via.x_mm + vr,
                    via.y_mm + vr,
                    via.x_mm,
                    via.y_mm,
                    vr,
                )
            )
            key = (round(via.x_mm * 50.0), round(via.y_mm * 50.0))
            prev = snap_buckets.get(key)
            if prev is None:
                snap_buckets[key] = [nid]
            else:
                for other_id in prev:
                    if prims[other_id][1] & vmask:
                        _uf_union(parent, nid, other_id)
                prev.append(nid)

        # Fast path: most routed 2/3-pad signal nets unify completely during snap hashing.
        if _all_pads_connected(parent, k):
            continue

        if n_ptv > 1:
            inv_cell = 0.4  # 2.5 mm spatial hash grid
            grid: dict[tuple[int, int], list[int]] = {}
            grid_get = grid.get
            long_ids: list[int] = []
            for nid, pr in enumerate(prims):
                mask_a = pr[1]
                bx0, by0, bx1, by1 = pr[2], pr[3], pr[4], pr[5]
                gx0, gy0 = _floor(bx0 * inv_cell), _floor(by0 * inv_cell)
                gx1, gy1 = _floor(bx1 * inv_cell), _floor(by1 * inv_cell)
                if (gx1 - gx0 + 1) * (gy1 - gy0 + 1) <= 64:
                    for gx in range(gx0, gx1 + 1):
                        for gy in range(gy0, gy1 + 1):
                            cell = grid_get((gx, gy))
                            if cell is None:
                                grid[(gx, gy)] = [nid]
                            else:
                                for oid in cell:
                                    if _uf_find(parent, nid) == _uf_find(parent, oid):
                                        continue
                                    po = prims[oid]
                                    if (mask_a & po[1]) == 0:
                                        continue
                                    if bx1 < po[2] or po[4] < bx0 or by1 < po[3] or po[5] < by0:
                                        continue
                                    if _prims_touch(nid, pr, oid, po, pad_poly_cache, tol):
                                        _uf_union(parent, nid, oid)
                                cell.append(nid)
                else:
                    long_ids.append(nid)
            for nid in long_ids:
                pr = prims[nid]
                mask_a = pr[1]
                bx0, by0, bx1, by1 = pr[2], pr[3], pr[4], pr[5]
                for oid in range(n_ptv):
                    if oid == nid or _uf_find(parent, nid) == _uf_find(parent, oid):
                        continue
                    po = prims[oid]
                    if (mask_a & po[1]) == 0:
                        continue
                    if bx1 < po[2] or po[4] < bx0 or by1 < po[3] or po[5] < by0:
                        continue
                    if _prims_touch(nid, pr, oid, po, pad_poly_cache, tol):
                        _uf_union(parent, nid, oid)

        pad_clusters = {_uf_find(parent, i) for i in range(k)}
        if len(pad_clusters) <= 1 or not npolys:
            ratlines_unconnected += len(pad_clusters) - 1
            continue

        # Phase 2A: Vectorized point-in-polygon over pours (largest bbox area first)
        pt_xs: list[float] = []
        pt_ys: list[float] = []
        pt_nids: list[int] = []
        pt_masks: list[int] = []
        for pid, pr in enumerate(prims):
            kind, pmask = pr[0], pr[1]
            if kind == 0:
                x0, y0, x1, y1, cx, cy, pad_ref = pr[2], pr[3], pr[4], pr[5], pr[6], pr[7], pr[8]
                if pad_ref is not None:
                    # Probe center plus up to 4 exterior vertices of the custom copper polygon
                    # so pours touching the pad periphery unify immediately in Phase 2A.
                    pt_xs.append(cx)
                    pt_ys.append(cy)
                    pt_nids.append(pid)
                    pt_masks.append(pmask)
                    for cp in pad_ref.copper_polygons:
                        ext = cp.exterior_mm
                        n_ext = len(ext)
                        if n_ext >= 3:
                            step = max(1, n_ext // 4)
                            for v_idx in range(0, n_ext, step):
                                vx, vy = ext[v_idx]
                                pt_xs.append(vx)
                                pt_ys.append(vy)
                                pt_nids.append(pid)
                                pt_masks.append(pmask)
                else:
                    for px, py in ((cx, cy), (x0, y0), (x1, y0), (x1, y1), (x0, y1)):
                        pt_xs.append(px)
                        pt_ys.append(py)
                        pt_nids.append(pid)
                        pt_masks.append(pmask)
            elif kind == 1:
                x1, y1, x2, y2 = pr[6], pr[7], pr[8], pr[9]
                for px, py in ((x1, y1), (x2, y2), ((x1 + x2) * 0.5, (y1 + y2) * 0.5)):
                    pt_xs.append(px)
                    pt_ys.append(py)
                    pt_nids.append(pid)
                    pt_masks.append(pmask)
            else:
                vx, vy, vr = pr[6], pr[7], pr[8]
                for px, py in (
                    (vx, vy),
                    (vx - vr, vy),
                    (vx + vr, vy),
                    (vx, vy - vr),
                    (vx, vy + vr),
                ):
                    pt_xs.append(px)
                    pt_ys.append(py)
                    pt_nids.append(pid)
                    pt_masks.append(pmask)

        arr_x = np.asarray(pt_xs, dtype=np.float64)
        arr_y = np.asarray(pt_ys, dtype=np.float64)
        arr_nid = np.asarray(pt_nids, dtype=np.int32)
        arr_mask = np.asarray(pt_masks, dtype=np.int64)

        poly_infos = []
        for poly in npolys:
            ext = poly.exterior_mm
            xs_all = [pt[0] for pt in ext]
            ys_all = [pt[1] for pt in ext]
            px0, px1 = min(xs_all), max(xs_all)
            py0, py1 = min(ys_all), max(ys_all)
            area_est = (px1 - px0) * (py1 - py0)
            poly_infos.append(
                (
                    area_est,
                    px0 - tol,
                    py0 - tol,
                    px1 + tol,
                    py1 + tol,
                    get_layer_bit(poly.layer),
                    poly,
                )
            )
        poly_infos.sort(key=lambda item: item[0], reverse=True)
        if len(poly_infos) > _MAX_POURS_PER_NET:
            poly_infos = poly_infos[:_MAX_POURS_PER_NET]

        poly_offset = n_ptv
        parent.extend(range(n_ptv, n_ptv + len(poly_infos)))
        # Cache layer-filtered point subsets to avoid rescanning arr_mask per pour.
        layer_pt_cache: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
        built_poly_geoms: list[tuple[int, int, sh.Geometry | None, Any]] = []
        total_poly_verts = 0

        for idx_p, (_, px0, py0, px1, py1, lbit, poly) in enumerate(poly_infos):
            p_node = poly_offset + idx_p
            holes = [h for h in poly.holes_mm if len(h) >= 3]
            total_poly_verts += len(poly.exterior_mm) + sum(len(h) for h in holes)

            layer_slice = layer_pt_cache.get(lbit)
            if layer_slice is None:
                l_idx = np.nonzero((arr_mask & lbit) != 0)[0]
                layer_slice = (arr_x[l_idx], arr_y[l_idx], arr_nid[l_idx])
                layer_pt_cache[lbit] = layer_slice
            lx, ly, lnid = layer_slice
            if len(lx) == 0:
                built_poly_geoms.append((p_node, lbit, None, (poly.exterior_mm, holes)))
                continue

            cand_mask = (lx >= px0) & (lx <= px1) & (ly >= py0) & (ly <= py1)
            if not np.any(cand_mask):
                built_poly_geoms.append((p_node, lbit, None, (poly.exterior_mm, holes)))
                continue

            g = sh.Polygon(poly.exterior_mm, holes)
            built_poly_geoms.append((p_node, lbit, g, None))
            cand_indices = np.nonzero(cand_mask)[0]
            hits = sh.contains_xy(g, lx[cand_indices], ly[cand_indices])
            hit_nids = lnid[cand_indices[hits]]
            if len(hit_nids) > 0:
                first_nid = int(hit_nids[0])
                _uf_union(parent, p_node, first_nid)
                for h_nid in hit_nids[1:]:
                    _uf_union(parent, first_nid, int(h_nid))
                should_check = idx_p < 8 or (idx_p & 7) == 7
                if should_check and _all_pads_connected(parent, k):
                    break

        pad_clusters = {_uf_find(parent, i) for i in range(k)}
        if (
            len(pad_clusters) > 1
            and built_poly_geoms
            and total_poly_verts <= _MAX_POUR_REFINE_VERTS
        ):
            clean_polys: list[sh.Geometry] = []
            clean_nodes: list[int] = []
            clean_masks: list[int] = []
            union_x0 = math.inf
            union_y0 = math.inf
            union_x1 = -math.inf
            union_y1 = -math.inf
            combined_pour_mask = 0
            for p_node, lbit, g, raw_spec in built_poly_geoms:
                if g is None and raw_spec is not None:
                    g = sh.Polygon(raw_spec[0], raw_spec[1])
                if g is None:
                    continue
                cg = g if g.is_valid else g.buffer(0)
                bx0, by0, bx1, by1 = cg.bounds
                if bx0 < union_x0:
                    union_x0 = bx0
                if by0 < union_y0:
                    union_y0 = by0
                if bx1 > union_x1:
                    union_x1 = bx1
                if by1 > union_y1:
                    union_y1 = by1
                combined_pour_mask |= lbit
                clean_polys.append(cg)
                clean_nodes.append(p_node)
                clean_masks.append(lbit)

            # Bbox-first STRtree query: reject different-layer, self, and already-unified
            # pairs in Python BEFORE building buffered traces or running GEOS intersects.
            q_boxes: list[sh.Geometry] = []
            q_specs: list[tuple[int, int, int, Any]] = []  # (node, mask, kind, payload)
            for pid, pr in enumerate(prims):
                if (pr[1] & combined_pour_mask) == 0:
                    continue
                if pr[4] < union_x0 or pr[2] > union_x1 or pr[5] < union_y0 or pr[3] > union_y1:
                    continue
                q_boxes.append(sh.box(pr[2], pr[3], pr[4], pr[5]))
                q_specs.append((pid, pr[1], pr[0], pr))
            if len(clean_polys) <= 64:
                for cg, cn, cm in zip(clean_polys, clean_nodes, clean_masks, strict=True):
                    bx0, by0, bx1, by1 = cg.bounds
                    q_boxes.append(sh.box(bx0, by0, bx1, by1))
                    q_specs.append((cn, cm, 3, cg))

            if clean_polys and q_boxes:
                tree = STRtree(clean_polys)
                pairs = tree.query(q_boxes)
                q_geom_cache: dict[int, sh.Geometry] = {}
                for qi, pi in zip(pairs[0].tolist(), pairs[1].tolist(), strict=True):
                    q_node, q_mask, q_kind, q_payload = q_specs[qi]
                    c_node = clean_nodes[pi]
                    if q_node == c_node:
                        continue
                    if (q_mask & clean_masks[pi]) == 0:
                        continue
                    if _uf_find(parent, q_node) == _uf_find(parent, c_node):
                        continue
                    qg = q_geom_cache.get(qi)
                    if qg is None:
                        if q_kind == 3:
                            qg = q_payload
                        elif q_kind == 0 and q_payload[8] is not None:
                            g_pad = _get_pad_geom(q_node, q_payload[8], pad_poly_cache, tol)
                            qg = g_pad if g_pad is not None else q_boxes[qi]
                        elif q_kind == 1:
                            qg = sh.LineString(
                                [(q_payload[6], q_payload[7]), (q_payload[8], q_payload[9])]
                            ).buffer(q_payload[10], quad_segs=1)
                        else:
                            qg = q_boxes[qi]
                        q_geom_cache[qi] = qg
                    if qg.intersects(clean_polys[pi]):
                        _uf_union(parent, q_node, c_node)

            pad_clusters = {_uf_find(parent, i) for i in range(k)}

        ratlines_unconnected += len(pad_clusters) - 1

    return ratlines_total, max(0, min(ratlines_total, ratlines_unconnected))


def build_pcb_scene(board: BoardGeometry) -> dict[str, Any]:
    """Build a deterministic, compact 2D vector PCB scene dictionary from ``BoardGeometry``."""
    _isfinite = math.isfinite
    _round = round

    def _fast_r3(val: float) -> float:
        return _round(float(val), 3) if _isfinite(val) else 0.0

    bbox = board.bounding_box_mm() or (0.0, 0.0, 100.0, 80.0)
    copper_layers = [
        {
            "name": layer.name,
            "index": layer.index,
            "layer_id": layer.layer_id,
            "thickness_um": _round(layer.thickness_m * 1e6, 1),
            "color": layer.color,
        }
        for layer in board.copper_layers()
    ]

    outline_obj: dict[str, Any] | None = None
    if board.outline is not None and board.outline.exterior_mm:
        outline_obj = {
            "exterior": _copper_ring(board.outline.exterior_mm),
            "cutouts": [
                _copper_ring(ring)
                for ring in board.outline.cutouts_mm
                if len(ring) >= 3
            ],
        }

    pours = [
        {
            "net": poly.net,
            "layer": poly.layer,
            "ext": _copper_ring(poly.exterior_mm),
            "holes": [_copper_ring(h) for h in poly.holes_mm if len(h) >= 3],
        }
        for poly in sorted(board.polygons, key=lambda poly: poly.layer)
        if len(poly.exterior_mm) >= 3
    ]
    from eprjphys.core.payload import round_array
    from eprjphys.core.board_memo import memoized_board_value

    coords = np.asarray([(*t.start_mm, *t.end_mm) for t in board.traces], dtype=float)
    coords = round_array(np.where(np.isfinite(coords), coords, 0.0), 3).tolist()
    traces = [
        {
            "id": f"T{idx}",
            "net": tr.net,
            "layer": tr.layer,
            "x1": coords[idx][0],
            "y1": coords[idx][1],
            "x2": coords[idx][2],
            "y2": coords[idx][3],
            "w": _round(tr.width_mm, 5),
        }
        for idx, tr in sorted(enumerate(board.traces), key=lambda item: item[1].layer)
    ]

    # Pads (and track per-component pad extents for crisp courtyard boxes)
    pads: list[dict[str, Any]] = []
    comp_pad_bounds: dict[str, list[float]] = {}
    for pad in board.pads:
        w = pad.width_mm
        h = pad.height_mm
        pad_dict: dict[str, Any] = {
            "ref": pad.refdes,
            "pin": pad.pin,
            "net": pad.net,
            "layer": pad.layer,
            "x": _fast_r3(pad.x_mm),
            "y": _fast_r3(pad.y_mm),
            "w": _fast_r3(w),
            "h": _fast_r3(h),
            "drill": _fast_r3(pad.drill_mm),
        }
        if pad.copper_polygons:
            pad_dict["copper"] = [
                {
                    "ext": _copper_ring(poly.exterior_mm),
                    "holes": [_copper_ring(hole) for hole in poly.holes_mm],
                }
                for poly in pad.copper_polygons
            ]
        if pad.drill_outline_mm:
            pad_dict["drill_outline"] = _copper_ring(pad.drill_outline_mm)
        pads.append(pad_dict)
        if pad.refdes:
            b = comp_pad_bounds.get(pad.refdes)
            pad_bbox_ok = (
                pad.copper_polygons is not None and len(pad.copper_polygons) > 0
            )
            if pad_bbox_ok:
                points = [point for poly in pad.copper_polygons for point in poly.exterior_mm]
                xs, ys = zip(*points, strict=True)
                x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
            else:
                x0, x1 = pad.x_mm - w * 0.5, pad.x_mm + w * 0.5
                y0, y1 = pad.y_mm - h * 0.5, pad.y_mm + h * 0.5
            if b is None:
                comp_pad_bounds[pad.refdes] = [x0, y0, x1, y1]
            else:
                if x0 < b[0]:
                    b[0] = x0
                if y0 < b[1]:
                    b[1] = y0
                if x1 > b[2]:
                    b[2] = x1
                if y1 > b[3]:
                    b[3] = y1

    # Vias
    vias: list[dict[str, Any]] = [
        {
            "id": f"V{idx}",
            "net": via.net,
            "x": _fast_r3(via.x_mm),
            "y": _fast_r3(via.y_mm),
            "pad": _fast_r3(via.pad_mm),
            "drill": _fast_r3(via.drill_mm),
            "start_layer": via.start_layer,
            "end_layer": via.end_layer,
        }
        for idx, via in enumerate(board.vias)
        if not via.is_tht_pad
    ]

    # Components (derive realistic body bounding box from pads when available)
    components: list[dict[str, Any]] = []
    for comp in board.components:
        bounds = list(comp_pad_bounds.get(comp.refdes, ()))
        for graphic in comp.footprint_graphics:
            if graphic.layer != comp.layer:
                continue
            stroke = graphic.width_mm * 0.5
            for path in graphic.paths_mm:
                xs, ys = zip(*path, strict=True)
                gx0, gy0, gx1, gy1 = (
                    min(xs) - stroke,
                    min(ys) - stroke,
                    max(xs) + stroke,
                    max(ys) + stroke,
                )
                if bounds:
                    if gx0 < bounds[0]:
                        bounds[0] = gx0
                    if gy0 < bounds[1]:
                        bounds[1] = gy0
                    if gx1 > bounds[2]:
                        bounds[2] = gx1
                    if gy1 > bounds[3]:
                        bounds[3] = gy1
                else:
                    bounds = [gx0, gy0, gx1, gy1]
        if bounds:
            pad_margin = 0.25
            cx = (bounds[0] + bounds[2]) * 0.5
            cy = (bounds[1] + bounds[3]) * 0.5
            cw = max(bounds[2] - bounds[0] + pad_margin * 2, 1.0)
            ch = max(bounds[3] - bounds[1] + pad_margin * 2, 1.0)
            # Pad bounds are already axis-aligned in world space after component rotation;
            # passing angle_deg again would double-rotate the courtyard box.
            comp_angle = 0.0
        else:
            cx, cy, cw, ch = comp.x_mm, comp.y_mm, 2.0, 1.4
            comp_angle = comp.angle_deg
        components.append(
            {
                "ref": comp.refdes,
                "layer": comp.layer,
                "x": _fast_r3(cx),
                "y": _fast_r3(cy),
                "w": _fast_r3(cw),
                "h": _fast_r3(ch),
                "angle": _fast_r3(comp_angle),
                "footprint": comp.footprint,
                "footprint_name": comp.footprint_name,
                "graphics": [
                    {
                        "layer": graphic.layer,
                        "paths": [_simplify_ring(p) for p in graphic.paths_mm],
                        "w": _fast_r3(graphic.width_mm),
                        "fill": graphic.filled,
                    }
                    for graphic in comp.footprint_graphics
                ],
                "value": comp.value,
            }
        )

    ratlines_total, ratlines_unconnected = memoized_board_value(board, _compute_ratline_counts)

    return {
        "board_name": board.name,
        "bbox_mm": [
            _fast_r3(bbox[0]),
            _fast_r3(bbox[1]),
            _fast_r3(bbox[2]),
            _fast_r3(bbox[3]),
        ],
        "layers": copper_layers,
        "outline": outline_obj,
        "pours": pours,
        "traces": traces,
        "pads": pads,
        "vias": vias,
        "components": components,
        "counts": {
            "pours": len(pours),
            "traces": len(traces),
            "pads": len(pads),
            "vias": len(vias),
            "components": len(components),
            "ratlines_total": ratlines_total,
            "ratlines_unconnected": ratlines_unconnected,
        },
    }


__all__ = ["build_pcb_scene"]
