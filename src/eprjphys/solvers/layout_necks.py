"""Local cuts of actual copper islands and the summed width of relief spokes."""

from __future__ import annotations

import math
import os
from concurrent.futures import ThreadPoolExecutor
from itertools import pairwise

import numpy as np
import shapely as sh

from eprjphys.core.layout_limits import LAYOUT_LIMITS

from .layout_copper import xy
from .layout_model import pad_key
from .stitch_coverage import pad_shape

# Ignore ornament, single thin traces and isolated thermal lands. A reported
# cut must separate substantial copper on both sides after all parallel copper
# on the same layer (including pads and traces) has been restored.
_MIN_BANK_MM2 = 1.0
_MIN_ISO_PERIM = math.sqrt(4.0 * math.pi * _MIN_BANK_MM2) - 1.0e-4


def _is_bank(
    g,
    fill,
    fill_parts=None,
    fill_areas=None,
    fill_tree=None,
    non_fill_slack=math.inf,
):
    if g.is_empty or g.area < _MIN_BANK_MM2:
        return False
    if g.area - non_fill_slack >= _MIN_BANK_MM2 + 1e-3:
        return True
    if not fill_parts:
        return fill.covers(g) or g.intersection(fill).area >= _MIN_BANK_MM2
    if len(fill_parts) == 1:
        fp0 = fill_parts[0]
        gb0, gb1, gb2, gb3 = g.bounds
        sub = sh.clip_by_rect(fp0, gb0, gb1, gb2, gb3)
        if sub.is_empty or sub.area < _MIN_BANK_MM2:
            return False
        box_a = (gb2 - gb0) * (gb3 - gb1)
        if box_a > 0.0 and abs(sub.area - box_a) <= 1e-7:
            return True
        return g.intersection(sub).area >= _MIN_BANK_MM2
    hits = sorted(int(k) for k in fill_tree.query(g))
    if not hits:
        return False
    rem = sum(fill_areas[k] for k in hits)
    if rem < _MIN_BANK_MM2 - 1e-6:
        return False
    gb0, gb1, gb2, gb3 = g.bounds
    box_a = (gb2 - gb0) * (gb3 - gb1)
    g_small = sh.get_num_coordinates(g) <= 256
    if not g_small:
        sh.prepare(g)
    acc = 0.0
    for k in hits:
        fp = fill_parts[k]
        fa = fill_areas[k]
        if not g_small and g.covers(fp):
            acc += fa
        elif g_small or g.intersects(fp):
            sub = sh.clip_by_rect(fp, gb0, gb1, gb2, gb3)
            if not sub.is_empty:
                if box_a > 0.0 and abs(sub.area - box_a) <= 1e-7:
                    return True
                acc += float(g.intersection(sub).area)
        if acc >= _MIN_BANK_MM2:
            return True
        rem -= fa
        if acc + rem < _MIN_BANK_MM2 - 1e-6:
            return False
    return acc >= _MIN_BANK_MM2


def _fill_overlap_area(g, fill, fill_parts=None, fill_areas=None, fill_tree=None):
    if g.is_empty:
        return 0.0
    if not fill_parts:
        return float(g.area) if fill.covers(g) else float(g.intersection(fill).area)
    gb0, gb1, gb2, gb3 = g.bounds
    box_a = (gb2 - gb0) * (gb3 - gb1)
    if len(fill_parts) == 1:
        fp0 = fill_parts[0]
        sub = sh.clip_by_rect(fp0, gb0, gb1, gb2, gb3)
        if sub.is_empty:
            return 0.0
        if box_a > 0.0 and abs(sub.area - box_a) <= 1e-7:
            return float(g.area)
        return float(g.intersection(sub).area)
    hits = sorted(int(k) for k in fill_tree.query(g))
    if not hits:
        return 0.0
    g_small = sh.get_num_coordinates(g) <= 256
    if not g_small:
        sh.prepare(g)
    acc = 0.0
    for k in hits:
        fp = fill_parts[k]
        if not g_small and g.covers(fp):
            acc += fill_areas[k]
        elif g_small or g.intersects(fp):
            sub = sh.clip_by_rect(fp, gb0, gb1, gb2, gb3)
            if not sub.is_empty:
                if box_a > 0.0 and abs(sub.area - box_a) <= 1e-7:
                    return float(g.area)
                acc += float(g.intersection(sub).area)
    return acc


def _banks(
    geometry,
    fill,
    fill_parts=None,
    fill_areas=None,
    fill_tree=None,
    non_fill_slack=math.inf,
):
    return [
        g
        for g in sh.get_parts(geometry)
        if g.geom_type == "Polygon"
        and _is_bank(g, fill, fill_parts, fill_areas, fill_tree, non_fill_slack)
    ]


def _across(a, b):
    """Opposing parallel banks have an interval of equally short cuts.

    Use its centre so the marker lands *inside* the neck, not on a corner.
    For a taper the extremum is a vertex/segment or vertex/vertex distance.
    """
    if a.intersects(b):
        return None
    p, q = a.coords
    x, y = q[0] - p[0], q[1] - p[1]
    length = math.hypot(x, y)
    if length < 1e-8 or b.length < 1e-8:
        return None
    x, y = x / length, y / length
    s, t = b.coords
    if abs(x * (t[1] - s[1]) - y * (t[0] - s[0])) < 1e-8 * b.length:
        low, high = sorted((u - p[0]) * x + (v - p[1]) * y for u, v in b.coords)
        low, high = max(0, low), min(length, high)
        if low <= high:
            return sh.shortest_line(a.interpolate((low + high) / 2), b)
    return sh.shortest_line(a, b)


def _cuts(
    island,
    fill,
    limit,
    *,
    non_fill_slack=math.inf,
    fill_parts=None,
    fill_areas=None,
    fill_tree=None,
    island_fill_area=None,
):
    # GEOS approximates each quarter circle with 8 chords. Compensate
    # for their sagitta in the *candidate* stage only; the measured width
    # and the acceptance threshold below use the original polygon exactly.
    if fill_parts is None:
        fill_parts = sorted(
            (g for g in sh.get_parts(fill) if g.geom_type == "Polygon" and not g.is_empty),
            key=lambda g: g.area,
            reverse=True,
        )
        for fp in fill_parts:
            sh.prepare(fp)
        fill_areas = [float(fp.area) for fp in fill_parts]
        fill_tree = sh.STRtree(fill_parts) if len(fill_parts) > 1 else None
    large_isl = int(sh.get_num_coordinates(island)) >= 2000
    q_segs = 2 if large_isl else 4
    radius = limit / (2 * math.cos(math.pi / (4 * q_segs)))
    min_two_cores_area = (
        math.sqrt(2.0 * _MIN_BANK_MM2) + math.sqrt(math.pi) * radius
    ) ** 2 - 1.0e-3
    if island.area < min_two_cores_area:
        return
    ibx0, iby0, ibx1, iby1 = island.bounds
    if (ibx1 - ibx0) <= 2 * radius or (iby1 - iby0) <= 2 * radius:
        return
    if len(island.interiors) >= 128:
        ih_e = list(island.interiors)
        hb_e = sh.bounds(ih_e)
        pad_e = radius + 1.0e-3
        h_boxes_e = sh.box(
            hb_e[:, 0] - pad_e,
            hb_e[:, 1] - pad_e,
            hb_e[:, 2] + pad_e,
            hb_e[:, 3] + pad_e,
        )
        qa_e, qb_e = sh.STRtree(h_boxes_e).query(h_boxes_e)
        has_nb = np.zeros(len(ih_e), dtype=bool)
        diff_e = qa_e != qb_e
        if diff_e.any():
            has_nb[qa_e[diff_e]] = True
        ext_xy_e = sh.get_coordinates(island.exterior)
        if len(ext_xy_e) >= 2:
            ext_segs_e = sh.linestrings(np.stack((ext_xy_e[:-1], ext_xy_e[1:]), axis=1))
            qi_ext, _ = sh.STRtree(ext_segs_e).query(
                sh.box(
                    hb_e[:, 0] - 2.0 * pad_e,
                    hb_e[:, 1] - 2.0 * pad_e,
                    hb_e[:, 2] + 2.0 * pad_e,
                    hb_e[:, 3] + 2.0 * pad_e,
                )
            )
            if len(qi_ext):
                has_nb[qi_ext] = True
        if not has_nb.all():
            fast_isl = sh.Polygon(
                island.exterior, [ih_e[k] for k in np.flatnonzero(has_nb).tolist()]
            )
            eroded_fast = fast_isl.buffer(-radius, quad_segs=q_segs)
            if (
                eroded_fast.is_empty
                or sum(1 for gp in sh.get_parts(eroded_fast) if gp.area >= _MIN_BANK_MM2) < 2
            ):
                return
    eroded = island.buffer(-radius, quad_segs=q_segs)
    if eroded.is_empty or eroded.geom_type == "Polygon":
        return
    cores = _banks(
        eroded,
        fill,
        fill_parts,
        fill_areas,
        fill_tree,
        non_fill_slack,
    )
    if len(cores) < 2:
        return
    # Any interior antipad hole of `cores[m]` disjoint from all other cores `cores[n]`
    # (expanded by `radius + 2e-3`) is completely sealed inside `grown[m]` and can
    # never touch a second grown bank (`touches < 2`). Strip such dead holes before
    # positive buffering and polygon difference so 600-hole BGA planes emit only
    # real inter-bank neck slivers instead of 1,400 antipad sagitta rings.
    core_b = sh.bounds(cores)
    pad_c = radius + 2.0e-3
    stripped_cores = []
    n_cores = len(cores)
    all_c_idx = np.arange(n_cores)
    for idx_c, core in enumerate(cores):
        n_int = len(core.interiors)
        if n_int == 0:
            stripped_cores.append(core)
            continue
        other_b = core_b[all_c_idx != idx_c]
        oc_x0 = float(other_b[:, 0].min()) - pad_c
        oc_y0 = float(other_b[:, 1].min()) - pad_c
        oc_x1 = float(other_b[:, 2].max()) + pad_c
        oc_y1 = float(other_b[:, 3].max()) + pad_c
        kept_holes = []
        for hr in core.interiors:
            hx0, hy0, hx1, hy1 = hr.bounds
            if hx1 < oc_x0 or hx0 > oc_x1 or hy1 < oc_y0 or hy0 > oc_y1:
                continue
            if (
                (other_b[:, 2] >= hx0 - pad_c)
                & (other_b[:, 0] <= hx1 + pad_c)
                & (other_b[:, 3] >= hy0 - pad_c)
                & (other_b[:, 1] <= hy1 + pad_c)
            ).any():
                kept_holes.append(hr)
        if len(kept_holes) == n_int:
            stripped_cores.append(core)
        else:
            stripped_cores.append(sh.Polygon(core.exterior, kept_holes))
    # Only locations joining two eroded banks are candidates. Validate a
    # physical cross-cut on the original geometry; erosion alone overreports
    # parallel paths, cutouts, pad notches and fine decorative fillets.
    grown = list(sh.buffer(stripped_cores, radius + 1e-5, quad_segs=q_segs))
    grown_union = sh.union_all(grown)
    if len(island.interiors) >= 32 and not grown_union.is_empty:
        sh.prepare(grown_union)
        gu_bnd = grown_union.boundary
        sh.prepare(gu_bnd)
        i_holes = list(island.interiors)
        h_arr = np.asarray(i_holes, dtype=object)
        h_pts0 = sh.points([r.coords[0] for r in i_holes])
        sealed = np.asarray(sh.covers(grown_union, h_pts0), dtype=bool) & ~np.asarray(
            sh.intersects(gu_bnd, h_arr), dtype=bool
        )
        if sealed.any():
            kept_ih = [i_holes[k] for k in np.flatnonzero(~sealed).tolist()]
            slim_island = sh.Polygon(island.exterior, kept_ih)
        else:
            slim_island = island
    else:
        slim_island = island
    residue = slim_island.difference(grown_union)
    for g in grown:
        sh.prepare(g)
    grown_b = sh.bounds(grown)
    grown_boxes = sh.box(
        grown_b[:, 0] - 3e-5,
        grown_b[:, 1] - 3e-5,
        grown_b[:, 2] + 3e-5,
        grown_b[:, 3] + 3e-5,
    ).tolist()
    tree = sh.STRtree(grown_boxes)
    # A short, tapered waist can be covered completely when the banks grow
    # back. Its midpoint belongs to *both* grown banks, not to the residue.
    ga, gb = tree.query(grown)
    overlaps = [
        grown[int(i)].intersection(grown[int(j)])
        for i, j in zip(ga.tolist(), gb.tolist(), strict=True)
        if int(j) > int(i) and grown[int(i)].intersects(grown[int(j)])
    ]
    if overlaps:
        residue = residue.union(island.intersection(sh.union_all(overlaps)))
    raw_regs = [
        r for r in sh.get_parts(residue) if r.geom_type == "Polygon" and r.area >= 1e-7
    ]
    if not raw_regs:
        return
    rq_all, cq_all = tree.query(raw_regs)
    if len(rq_all) < 2:
        return
    r_hit_cnt = np.bincount(rq_all, minlength=len(raw_regs))
    multi_r_ids = np.flatnonzero(r_hit_cnt >= 2)
    if len(multi_r_ids) == 0:
        return
    cores_by_r = [[] for _ in range(len(raw_regs))]
    for r_i_q, c_i_q in zip(rq_all.tolist(), cq_all.tolist(), strict=True):
        if r_hit_cnt[r_i_q] >= 2:
            cores_by_r[r_i_q].append(c_i_q)
    cand_regs = [raw_regs[k] for k in multi_r_ids.tolist()]
    reg_touches = sh.buffer(cand_regs, 2e-5, quad_segs=2)
    active_regs = []
    for pos_r, orig_r_idx in enumerate(multi_r_ids.tolist()):
        rt_g = reg_touches[pos_r]
        touches = 0
        for c_idx in cores_by_r[orig_r_idx]:
            if grown[c_idx].intersects(rt_g):
                touches += 1
                if touches >= 2:
                    active_regs.append(cand_regs[pos_r])
                    break
    if not active_regs:
        return
    active_interiors = sh.buffer(active_regs, 1e-6, quad_segs=2)
    rings = (island.exterior, *island.interiors)
    ring_comp = list(range(len(rings)))
    if len(rings) > 2:
        rtree = sh.STRtree(rings)
        # Bbox query first so 15k-vertex exterior LinearRing never runs unprepared scans
        ra, rb = rtree.query(rings)
        rmask = ra < rb
        ru_list = ra[rmask].tolist()
        rv_list = rb[rmask].tolist()
        if ru_list:
            ext_ring_prep = False

            def _find(x):
                while ring_comp[x] != x:
                    ring_comp[x] = ring_comp[ring_comp[x]]
                    x = ring_comp[x]
                return x

            for iu, iv in zip(ru_list, rv_list, strict=True):
                ru, rv = _find(iu), _find(iv)
                if ru == rv:
                    continue
                if iu == 0 and not ext_ring_prep:
                    sh.prepare(rings[0])
                    ext_ring_prep = True
                if rings[iu].intersects(rings[iv]):
                    ring_comp[rv] = ru
            ring_comp = [_find(k) for k in range(len(rings))]

    comp_counts = {}
    for cid in ring_comp:
        comp_counts[cid] = comp_counts.get(cid, 0) + 1

    # Cumulative shoelace prefix sum on exterior ring (ring 0) for O(1)
    # upper-bound bank area pruning before expensive full-polygon difference.
    ext_coords = np.asarray(island.exterior.coords, dtype=float)
    ext_shoelace = None
    ext_total_area = 0.0
    if len(ext_coords) >= 4:
        cross_terms = (
            ext_coords[:-1, 0] * ext_coords[1:, 1] - ext_coords[1:, 0] * ext_coords[:-1, 1]
        )
        ext_shoelace = np.concatenate(([0.0], np.cumsum(cross_terms)))
        ext_total_area = 0.5 * abs(float(ext_shoelace[-1]))

    ring_bounds = sh.bounds(rings)
    ext_cid = ring_comp[0]
    ext_pinch_pts = set()
    pinch_hole_ext_idx = {}
    pinch_hole_pair_idx = {}
    small_single_holes = set()
    for r_i in range(1, len(rings)):
        bx0, by0, bx1, by1 = ring_bounds[r_i]
        if (bx1 - bx0) * (by1 - by0) < _MIN_BANK_MM2 - 1e-6:
            small_single_holes.add(r_i)
    if comp_counts.get(ext_cid, 0) > 1:
        ext_vmap = {}
        for idx_e, xy_e in enumerate(map(tuple, ext_coords[:-1].tolist())):
            ext_vmap.setdefault(xy_e, idx_e)
        for r_i in range(1, len(rings)):
            if ring_comp[r_i] == ext_cid:
                hit_e = []
                for pt_c in rings[r_i].coords[:-1]:
                    if pt_c in ext_vmap:
                        ext_pinch_pts.add(pt_c)
                        hit_e.append(ext_vmap[pt_c])
                if len(set(hit_e)) == 1:
                    pinch_hole_ext_idx[r_i] = hit_e[0]
    for r_big in range(1, len(rings)):
        if r_big in small_single_holes or comp_counts.get(ring_comp[r_big], 0) <= 1:
            continue
        big_vmap = {}
        for idx_b, xy_b in enumerate(rings[r_big].coords[:-1]):
            big_vmap.setdefault(xy_b, idx_b)
        for r_sm in small_single_holes:
            if ring_comp[r_sm] != ring_comp[r_big]:
                continue
            hit_b = [big_vmap[pt_s] for pt_s in rings[r_sm].coords[:-1] if pt_s in big_vmap]
            if len(set(hit_b)) == 1:
                pinch_hole_pair_idx[r_big, r_sm] = hit_b[0]
    pruned_cids = set()
    if len(rings) > 1:
        comp_rings = {}
        for r_idx in range(1, len(rings)):
            cid = ring_comp[r_idx]
            if cid != ext_cid:
                comp_rings.setdefault(cid, []).append(r_idx)
        for cid, r_list in comp_rings.items():
            if len(r_list) == 1:
                r0 = r_list[0]
                bx0, by0, bx1, by1 = ring_bounds[r0]
                if (bx1 - bx0) * (by1 - by0) < _MIN_BANK_MM2 - 1e-6:
                    pruned_cids.add(cid)
                    continue
                hp = sh.Polygon(rings[r0])
                if hp.convex_hull.area - hp.area < _MIN_BANK_MM2 - 1e-6:
                    pruned_cids.add(cid)
            else:
                sub_b = ring_bounds[r_list]
                cbx0 = float(sub_b[:, 0].min())
                cby0 = float(sub_b[:, 1].min())
                cbx1 = float(sub_b[:, 2].max())
                cby1 = float(sub_b[:, 3].max())
                if (cbx1 - cbx0) * (cby1 - cby0) < _MIN_BANK_MM2 - 1e-6:
                    pruned_cids.add(cid)
                    continue
                hps = [sh.Polygon(rings[r_i]) for r_i in r_list]
                tot_ha = sum(hp.area for hp in hps)
                hull_a = sh.MultiPolygon(hps).convex_hull.area
                if hull_a - tot_ha < _MIN_BANK_MM2 - 1e-6:
                    pruned_cids.add(cid)

    ring_shoelace = {}
    ring_arclen = {}
    pq_chunks = []
    rings_chunks = []
    orig_chunks = []
    k_chunks = []
    for r_idx, ring in enumerate(rings):
        cid = ring_comp[r_idx]
        if r_idx > 0 and cid in pruned_cids:
            continue
        rc_arr = ext_coords if r_idx == 0 else sh.get_coordinates(ring)
        if len(rc_arr) < 2:
            continue
        if len(rc_arr) >= 4:
            seg_d = np.hypot(np.diff(rc_arr[:, 0]), np.diff(rc_arr[:, 1]))
            r_alen = np.concatenate(([0.0], np.cumsum(seg_d)))
            ring_arclen[r_idx] = (r_alen, float(r_alen[-1]))
            if r_idx == 0:
                if ext_shoelace is not None:
                    ring_shoelace[0] = (ext_coords, ext_shoelace, float(ext_shoelace[-1]))
            else:
                r_cross = rc_arr[:-1, 0] * rc_arr[1:, 1] - rc_arr[1:, 0] * rc_arr[:-1, 1]
                r_cum = np.concatenate(([0.0], np.cumsum(r_cross)))
                ring_shoelace[r_idx] = (rc_arr, r_cum, float(r_cum[-1]))
        has_sl = r_idx in ring_shoelace
        p_sub = rc_arr[:-1]
        q_sub = rc_arr[1:]
        nd = (p_sub[:, 0] != q_sub[:, 0]) | (p_sub[:, 1] != q_sub[:, 1])
        if not nd.any():
            continue
        m_nd = int(nd.sum())
        pq_chunks.append(np.stack((p_sub[nd], q_sub[nd]), axis=1))
        rings_chunks.append(np.full(m_nd, cid, dtype=np.int32))
        orig_chunks.append(np.full(m_nd, r_idx, dtype=np.int32))
        if has_sl:
            k_chunks.append(np.flatnonzero(nd).astype(np.int32))
        else:
            k_chunks.append(np.full(m_nd, -1, dtype=np.int32))
    if not pq_chunks:
        return
    seg_pq = np.concatenate(pq_chunks, axis=0)
    segments_arr = sh.linestrings(seg_pq)
    segments = segments_arr.tolist()
    n_segs = len(segments)
    seg_p_arr = seg_pq[:, 0]
    seg_q_arr = seg_pq[:, 1]
    seg_dx = seg_q_arr[:, 0] - seg_p_arr[:, 0]
    seg_dy = seg_q_arr[:, 1] - seg_p_arr[:, 1]
    seg_len = np.hypot(seg_dx, seg_dy)
    seg_rings_arr = np.concatenate(rings_chunks)
    seg_orig_arr = np.concatenate(orig_chunks)
    seg_k_arr = np.concatenate(k_chunks)
    seg_orig_rings = seg_orig_arr.tolist()
    seg_ring_k = seg_k_arr.tolist()
    small_hole_mask = np.zeros(len(rings), dtype=bool)
    for r_sm in small_single_holes:
        small_hole_mask[r_sm] = True
    ring_has_alen = np.zeros(len(rings), dtype=bool)
    ring_alen_off = np.zeros(len(rings), dtype=np.int32)
    ring_perim_arr = np.zeros(len(rings), dtype=np.float64)
    alen_chunks = []
    cur_off = 0
    for r_idx_a, (r_al, r_pr) in ring_arclen.items():
        ring_has_alen[r_idx_a] = True
        ring_alen_off[r_idx_a] = cur_off
        ring_perim_arr[r_idx_a] = r_pr
        alen_chunks.append(r_al)
        cur_off += len(r_al)
    flat_alen = np.concatenate(alen_chunks) if alen_chunks else np.empty(0, dtype=np.float64)
    in_sel = np.zeros(n_segs, dtype=bool)

    edges = sh.STRtree(segments_arr)
    sh.prepare(island)
    island_total_area = float(island.area)
    hole_polys = None
    hole_rep_pts = None
    hole_areas = None
    if ext_shoelace is not None and len(island.interiors) > 0:
        hp_arr = sh.polygons(list(island.interiors))
        hole_polys = hp_arr.tolist()
        hole_rep_pts = sh.point_on_surface(hp_arr)
        hole_areas = sh.area(hp_arr)

    island_tol = None

    for reg_pos, region in enumerate(active_regs):
        ids_arr = np.sort(
            edges.query(region, predicate="dwithin", distance=radius + 1e-5)
        ).astype(np.int32, copy=False)
        if len(ids_arr) < 2:
            continue
        qa, qb = edges.query(segments_arr[ids_arr], predicate="dwithin", distance=limit)
        if len(qa) == 0:
            continue
        ia = ids_arr[qa]
        ja = qb.astype(np.int32, copy=False)
        in_sel[ids_arr] = True
        keep = (ja > ia) & (seg_rings_arr[ja] == seg_rings_arr[ia]) & in_sel[ja]
        in_sel[ids_arr] = False
        if not keep.any():
            continue
        ia = ia[keep]
        ja = ja[keep]
        ori_v = seg_orig_arr[ia]
        orj_v = seg_orig_arr[ja]
        same_v = ori_v == orj_v
        keep2 = ~(same_v & small_hole_mask[ori_v])
        if not keep2.any():
            continue
        if not keep2.all():
            ia = ia[keep2]
            ja = ja[keep2]
            ori_v = ori_v[keep2]
            orj_v = orj_v[keep2]
            same_v = same_v[keep2]
        ki_v = seg_k_arr[ia]
        kj_v = seg_k_arr[ja]
        iso_chk = same_v & (ki_v >= 0) & (kj_v >= 0) & ring_has_alen[ori_v]
        if iso_chk.any():
            sub_r = ori_v[iso_chk]
            lo_a = np.minimum(ki_v[iso_chk], kj_v[iso_chk])
            hi_a = np.maximum(ki_v[iso_chk], kj_v[iso_chk])
            off_r = ring_alen_off[sub_r]
            arc1_m = flat_alen[off_r + hi_a + 1] - flat_alen[off_r + lo_a]
            arc2_m = (ring_perim_arr[sub_r] - flat_alen[off_r + hi_a]) + flat_alen[
                off_r + lo_a + 1
            ]
            bad_iso = np.minimum(arc1_m, arc2_m) + limit < _MIN_ISO_PERIM
            if bad_iso.any():
                keep3 = np.ones(len(ia), dtype=bool)
                keep3[np.flatnonzero(iso_chk)[bad_iso]] = False
                if not keep3.any():
                    continue
                ia = ia[keep3]
                ja = ja[keep3]

        interior = active_interiors[reg_pos]
        sh.prepare(interior)
        cand_i_list = []
        cand_j_list = []
        has_pinch_pruning = bool(pinch_hole_ext_idx or pinch_hole_pair_idx)
        if not has_pinch_pruning:
            cand_i = ia
            cand_j = ja
        else:
            for i, j_int in zip(ia.tolist(), ja.tolist(), strict=True):
                ori = seg_orig_rings[i]
                orj = seg_orig_rings[j_int]
                rpair = (ori, orj) if ori <= orj else (orj, ori)
                ki = seg_ring_k[i]
                kj = seg_ring_k[j_int]
                ei = ki if ori == 0 else -1
                ej = kj if orj == 0 else -1
                if (
                    ext_shoelace is not None
                    and rpair[0] == 0
                    and rpair[1] in pinch_hole_ext_idx
                    and rpair[1] in small_single_holes
                ):
                    e_seg = ei if ori == 0 else ej
                    if e_seg >= 0:
                        p_eidx = pinch_hole_ext_idx[rpair[1]]
                        lo_p, hi_p = (e_seg, p_eidx) if e_seg <= p_eidx else (p_eidx, e_seg)
                        vx1_p, vy1_p = ext_coords[lo_p]
                        vx2_p, vy2_p = ext_coords[hi_p]
                        arc_2a = float(ext_shoelace[hi_p] - ext_shoelace[lo_p]) + (
                            vx2_p * vy1_p - vx1_p * vy2_p
                        )
                        arc_a = 0.5 * abs(arc_2a)
                        hbx0, hby0, hbx1, hby1 = ring_bounds[rpair[1]]
                        hb_area = (hbx1 - hbx0) * (hby1 - hby0)
                        if (
                            min(arc_a, abs(ext_total_area - arc_a)) + hb_area
                            < _MIN_BANK_MM2 - 1e-3
                        ):
                            continue
                if ori != orj and ori > 0 and orj > 0 and pinch_hole_pair_idx:
                    big_r, sm_r, big_k = (
                        (ori, orj, ki) if orj in small_single_holes else (orj, ori, kj)
                    )
                    p_bidx = pinch_hole_pair_idx.get((big_r, sm_r))
                    if p_bidx is not None and big_k >= 0 and big_r in ring_shoelace:
                        bc_r, bcum_r, btot_2a = ring_shoelace[big_r]
                        lo_b, hi_b = (big_k, p_bidx) if big_k <= p_bidx else (p_bidx, big_k)
                        bx1_p, by1_p = bc_r[lo_b]
                        bx2_p, by2_p = bc_r[hi_b]
                        barc_2a = float(bcum_r[hi_b] - bcum_r[lo_b]) + (
                            bx2_p * by1_p - bx1_p * by2_p
                        )
                        barc_a = 0.5 * min(abs(barc_2a), abs(btot_2a - barc_2a))
                        sbx0, sby0, sbx1, sby1 = ring_bounds[sm_r]
                        sb_area = (sbx1 - sbx0) * (sby1 - sby0)
                        if barc_a + sb_area < _MIN_BANK_MM2 - 1e-3:
                            continue
                cand_i_list.append(i)
                cand_j_list.append(j_int)
            if not cand_i_list:
                continue
            cand_i = np.asarray(cand_i_list, dtype=np.int32)
            cand_j = np.asarray(cand_j_list, dtype=np.int32)

        la_v = seg_len[cand_i]
        lb_v = seg_len[cand_j]
        ok_ab = (la_v >= 1e-8) & (lb_v >= 1e-8)
        if not ok_ab.any():
            continue
        if not ok_ab.all():
            cand_i = cand_i[ok_ab]
            cand_j = cand_j[ok_ab]
            la_v = la_v[ok_ab]
            lb_v = lb_v[ok_ab]

        geom_a = segments_arr[cand_i].copy()
        geom_b = segments_arr[cand_j]
        ux = seg_dx[cand_i] / la_v
        uy = seg_dy[cand_i] / la_v
        cross_ab = np.abs(ux * seg_dy[cand_j] - uy * seg_dx[cand_j])
        par_mask = cross_ab < 1e-8 * lb_v
        if par_mask.any():
            p_idx_par = np.flatnonzero(par_mask)
            touch_par = sh.intersects(geom_a[p_idx_par], geom_b[p_idx_par])
            if touch_par.any():
                keep_nt = np.ones(len(cand_i), dtype=bool)
                keep_nt[p_idx_par[touch_par]] = False
                if not keep_nt.any():
                    continue
                cand_i = cand_i[keep_nt]
                cand_j = cand_j[keep_nt]
                la_v = la_v[keep_nt]
                geom_a = geom_a[keep_nt]
                geom_b = geom_b[keep_nt]
                ux = ux[keep_nt]
                uy = uy[keep_nt]
                par_mask = par_mask[keep_nt]
                p_idx_par = np.flatnonzero(par_mask)
            if len(p_idx_par):
                pa_xy = seg_p_arr[cand_i[p_idx_par]]
                sb_xy = seg_p_arr[cand_j[p_idx_par]]
                tb_xy = seg_q_arr[cand_j[p_idx_par]]
                ux_p = ux[p_idx_par]
                uy_p = uy[p_idx_par]
                prj1 = (sb_xy[:, 0] - pa_xy[:, 0]) * ux_p + (sb_xy[:, 1] - pa_xy[:, 1]) * uy_p
                prj2 = (tb_xy[:, 0] - pa_xy[:, 0]) * ux_p + (tb_xy[:, 1] - pa_xy[:, 1]) * uy_p
                lo_pr = np.maximum(0.0, np.minimum(prj1, prj2))
                hi_pr = np.minimum(la_v[p_idx_par], np.maximum(prj1, prj2))
                ov_ok = lo_pr <= hi_pr
                if ov_ok.any():
                    ov_sub = p_idx_par[ov_ok]
                    mid_d = 0.5 * (lo_pr[ov_ok] + hi_pr[ov_ok])
                    geom_a[ov_sub] = sh.points(
                        pa_xy[ov_ok, 0] + mid_d * ux_p[ov_ok],
                        pa_xy[ov_ok, 1] + mid_d * uy_p[ov_ok],
                    )

        sections_arr = sh.shortest_line(geom_a, geom_b)
        sec_lens = sh.length(sections_arr)
        ok_len = (sec_lens >= 1e-6) & (sec_lens < limit - 1e-7)
        if not ok_len.any():
            continue
        cand_i = cand_i[ok_len]
        cand_j = cand_j[ok_len]
        sections_arr = sections_arr[ok_len]
        sec_lens = sec_lens[ok_len]

        mid_pts_arr = sh.line_interpolate_point(sections_arr, 0.5, normalized=True)
        ok_mid = sh.covers(interior, mid_pts_arr) & sh.contains(island, mid_pts_arr)
        if not ok_mid.any():
            continue
        cand_i = cand_i[ok_mid]
        cand_j = cand_j[ok_mid]
        sections_arr = sections_arr[ok_mid]
        sec_lens = sec_lens[ok_mid]
        mid_pts_arr = mid_pts_arr[ok_mid]

        # Fast exact NumPy chord-vs-boundary-STRtree check before slow GEOS
        # Polygon.covers(LineString); midpoints are already certified in interior(island).
        n_sec = len(sections_arr)
        sec_coords = sh.get_coordinates(sections_arr).reshape(n_sec, 2, 2)
        sp0 = sec_coords[:, 0]
        sp1 = sec_coords[:, 1]
        si_e, ei_e = edges.query(sections_arr)
        ok_cov = np.ones(n_sec, dtype=bool)
        ambig_mask = np.zeros(n_sec, dtype=bool)
        if len(si_e):
            sdx = sp1[si_e, 0] - sp0[si_e, 0]
            sdy = sp1[si_e, 1] - sp0[si_e, 1]
            edx = seg_dx[ei_e]
            edy = seg_dy[ei_e]
            acx = seg_p_arr[ei_e, 0] - sp0[si_e, 0]
            acy = seg_p_arr[ei_e, 1] - sp0[si_e, 1]
            den = sdx * edy - sdy * edx
            nt = acx * edy - acy * edx
            nu = acx * sdy - acy * sdx
            ls2 = sdx * sdx + sdy * sdy
            le2 = edx * edx + edy * edy
            npar = np.abs(den) > 1.0e-11 * np.sqrt(ls2 * le2)
            if npar.any():
                npi = np.flatnonzero(npar)
                t_val = nt[npi] / den[npi]
                u_val = nu[npi] / den[npi]
                t_mid = (t_val > 1.0e-5) & (t_val < 1.0 - 1.0e-5)
                if t_mid.any():
                    tmi = npi[t_mid]
                    uv = u_val[t_mid]
                    cross_p = (uv > 1.0e-5) & (uv < 1.0 - 1.0e-5)
                    if cross_p.any():
                        ok_cov[si_e[tmi[cross_p]]] = False
                    graze_p = (~cross_p) & (uv >= -1.0e-4) & (uv <= 1.0 + 1.0e-4)
                    if graze_p.any():
                        ambig_mask[si_e[tmi[graze_p]]] = True
            if (~npar).any():
                pi_p = np.flatnonzero(~npar)
                perp2 = (nu[pi_p] * nu[pi_p]) / np.maximum(ls2[pi_p], 1.0e-24)
                col_p = perp2 <= 1.0e-10
                if col_p.any():
                    ambig_mask[si_e[pi_p[col_p]]] = True
            ambig_ids = np.flatnonzero(ambig_mask & ok_cov)
            if len(ambig_ids):
                sub_ok = sh.covers(island, sections_arr[ambig_ids])
                if not sub_ok.all():
                    if island_tol is None:
                        island_tol = island.buffer(1e-8)
                        sh.prepare(island_tol)
                    miss_sub = ambig_ids[~sub_ok]
                    sub_ok2 = sh.covers(island_tol, sections_arr[miss_sub])
                    ok_cov[miss_sub[~sub_ok2]] = False
        if not ok_cov.all():
            if not ok_cov.any():
                continue
            cand_i = cand_i[ok_cov]
            cand_j = cand_j[ok_cov]
            sections_arr = sections_arr[ok_cov]
            sec_lens = sec_lens[ok_cov]
            mid_pts_arr = mid_pts_arr[ok_cov]

        mid_xy_arr = sh.get_coordinates(mid_pts_arr)
        candidates = []
        for idx_s in range(len(cand_i)):
            i = int(cand_i[idx_s])
            j_int = int(cand_j[idx_s])
            section = sections_arr[idx_s]
            s_len = float(sec_lens[idx_s])
            mx = float(mid_xy_arr[idx_s, 0])
            my = float(mid_xy_arr[idx_s, 1])
            a = segments[i]
            ori = seg_orig_rings[i]
            orj = seg_orig_rings[j_int]
            rpair = (ori, orj) if ori <= orj else (orj, ori)
            ki = seg_ring_k[i]
            kj = seg_ring_k[j_int]
            ei = ki if ori == 0 else -1
            ej = kj if orj == 0 else -1
            ext_split_meta = None
            if ori == orj and ori > 0 and ki >= 0 and kj >= 0:
                h_coords_r, h_cum_r, h_tot_2a = ring_shoelace[ori]
                (px_h, py_h), (qx_h, qy_h) = section.coords
                if a.distance(sh.Point(px_h, py_h)) > a.distance(sh.Point(qx_h, qy_h)):
                    px_h, py_h, qx_h, qy_h = qx_h, qy_h, px_h, py_h
                lo_h, hi_h = (ki, kj) if ki <= kj else (kj, ki)
                if ki > kj:
                    px_h, py_h, qx_h, qy_h = qx_h, qy_h, px_h, py_h
                hx1_v, hy1_v = h_coords_r[lo_h + 1]
                hx2_v, hy2_v = h_coords_r[hi_h]
                h_loop1_2a = (
                    (px_h * hy1_v - hx1_v * py_h)
                    + float(h_cum_r[hi_h] - h_cum_r[lo_h + 1])
                    + (hx2_v * qy_h - qx_h * hy2_v)
                    + (qx_h * py_h - px_h * qy_h)
                )
                abs1_h = 0.5 * abs(h_loop1_2a)
                abs2_h = 0.5 * abs(h_tot_2a - h_loop1_2a)
                pocket_a = min(abs1_h, abs2_h)
                if (
                    pocket_a < _MIN_BANK_MM2 - 1e-4
                    or (island_total_area - pocket_a) < _MIN_BANK_MM2 - 1e-4
                ):
                    continue
                if comp_counts.get(ring_comp[ori], 0) == 1 and abs(abs1_h - abs2_h) > 1e-4:
                    ext_split_meta = (
                        ori,
                        lo_h,
                        hi_h,
                        (px_h, py_h),
                        (qx_h, qy_h),
                        abs1_h <= abs2_h,
                    )
            if ei >= 0 and ej >= 0:
                (px_s, py_s), (qx_s, qy_s) = section.coords
                if a.distance(sh.Point(px_s, py_s)) > a.distance(sh.Point(qx_s, qy_s)):
                    px_s, py_s, qx_s, qy_s = qx_s, qy_s, px_s, py_s
                lo_e, hi_e = (ei, ej) if ei <= ej else (ej, ei)
                if ei > ej:
                    px_s, py_s, qx_s, qy_s = qx_s, qy_s, px_s, py_s
                vx1, vy1 = ext_coords[lo_e + 1]
                vx2, vy2 = ext_coords[hi_e]
                loop_2a = (
                    (px_s * vy1 - vx1 * py_s)
                    + float(ext_shoelace[hi_e] - ext_shoelace[lo_e + 1])
                    + (vx2 * qy_s - qx_s * vy2)
                    + (qx_s * py_s - px_s * qy_s)
                )
                shell_a = 0.5 * abs(loop_2a)
                if (
                    shell_a < _MIN_BANK_MM2 - 1e-4
                    or (ext_total_area - shell_a) < _MIN_BANK_MM2 - 1e-4
                ):
                    continue
                ext_split_meta = (
                    0,
                    lo_e,
                    hi_e,
                    (px_s, py_s),
                    (qx_s, qy_s),
                    shell_a <= (ext_total_area - shell_a),
                )
            candidates.append((s_len, mx, my, section, ext_split_meta, rpair))
        reg_area = float(region.area)
        failed_ring_pairs = set()
        failed_same_ring = {}
        for width, x, y, section, ext_meta, rpair in sorted(
            candidates, key=lambda item: item[:3]
        ):
            if rpair[0] != rpair[1]:
                if rpair in failed_ring_pairs:
                    continue
            else:
                prev_fails = failed_same_ring.get(rpair[0])
                if prev_fails and any(
                    (x - fx) * (x - fx) + (y - fy) * (y - fy) <= fr2
                    for fx, fy, fr2 in prev_fails
                ):
                    continue
            if ext_meta is not None:
                meta_ring, lo_e, hi_e, p_pt, q_pt, use_first = ext_meta
                r_coords_m = ring_shoelace[meta_ring][0]
                if use_first:
                    mid_pts = r_coords_m[lo_e + 1 : hi_e + 1].tolist()
                    small_ring = [p_pt, *mid_pts, q_pt, p_pt]
                else:
                    mid_pts = (
                        r_coords_m[hi_e + 1 :].tolist() + r_coords_m[1 : lo_e + 1].tolist()
                    )
                    small_ring = [q_pt, *mid_pts, p_pt, q_pt]
                small_shell = sh.Polygon(small_ring)
                if not small_shell.is_valid:
                    small_shell = small_shell.buffer(0)
                if not small_shell.is_empty and small_shell.geom_type in (
                    "Polygon",
                    "MultiPolygon",
                ):
                    if hole_rep_pts is not None and hole_areas is not None:
                        sh.prepare(small_shell)
                        in_small = np.asarray(sh.covers(small_shell, hole_rep_pts), dtype=bool)
                        if meta_ring > 0:
                            in_small[meta_ring - 1] = False
                        small_hole_idxs = np.flatnonzero(in_small).tolist()
                        small_area = float(small_shell.area) - float(
                            hole_areas[in_small].sum()
                        )
                    else:
                        small_hole_idxs = []
                        small_area = float(small_shell.area)
                    large_area = island_total_area - small_area
                    second_area = min(small_area, large_area)
                    if second_area < _MIN_BANK_MM2 - 1e-4:
                        if second_area + reg_area < _MIN_BANK_MM2 - 1e-3:
                            break
                        continue
                    pinch_ok = (
                        meta_ring > 0
                        or not ext_pinch_pts
                        or (p_pt not in ext_pinch_pts and q_pt not in ext_pinch_pts)
                    )
                    if second_area >= _MIN_BANK_MM2 and pinch_ok:
                        if small_area - non_fill_slack >= _MIN_BANK_MM2 + 1e-3 and (
                            large_area - non_fill_slack >= _MIN_BANK_MM2 + 1e-3
                        ):
                            yield (
                                (x, y),
                                width,
                                sorted([round(small_area, 5), round(large_area, 5)]),
                            )
                            break
                        if small_shell.geom_type == "Polygon":
                            small_holes = [island.interiors[k] for k in small_hole_idxs]
                            small_lobe = sh.Polygon(small_shell.exterior, small_holes)
                            if not small_lobe.is_valid:
                                small_lobe = small_lobe.buffer(0)
                        elif small_hole_idxs:
                            h_u = sh.union_all([hole_polys[k] for k in small_hole_idxs])
                            small_lobe = small_shell.difference(h_u)
                        else:
                            small_lobe = small_shell
                        small_fill = _fill_overlap_area(
                            small_lobe, fill, fill_parts, fill_areas, fill_tree
                        )
                        if island_fill_area is None:
                            island_fill_area = _fill_overlap_area(
                                island, fill, fill_parts, fill_areas, fill_tree
                            )
                        large_fill = island_fill_area - small_fill
                        if small_fill >= _MIN_BANK_MM2 and large_fill >= _MIN_BANK_MM2:
                            yield (
                                (x, y),
                                width,
                                sorted([round(small_area, 5), round(large_area, 5)]),
                            )
                            break
                        min_fill = min(small_fill, large_fill)
                        if min_fill + reg_area < _MIN_BANK_MM2 - 1e-3:
                            break
                        if min_fill < _MIN_BANK_MM2:
                            step = min(
                                0.30,
                                max(
                                    0.04,
                                    (_MIN_BANK_MM2 - min_fill) / max(limit * 2.5, 0.2),
                                ),
                            )
                            failed_same_ring.setdefault(rpair[0], []).append(
                                (x, y, step * step)
                            )
                        continue
            split = island.difference(section.buffer(1e-6, cap_style="square"))
            lobes = _banks(
                split, fill, fill_parts, fill_areas, fill_tree, non_fill_slack
            )
            # A narrow bridge around only one side of a void is not a cut.
            if len(lobes) >= 2:
                yield (x, y), width, sorted(round(g.area, 5) for g in lobes)
                break
            split_areas = sorted(
                (g.area for g in sh.get_parts(split) if g.geom_type == "Polygon"),
                reverse=True,
            )
            second_area = split_areas[1] if len(split_areas) >= 2 else 0.0
            if second_area + reg_area < _MIN_BANK_MM2 - 1e-3:
                break
            if rpair[0] != rpair[1]:
                failed_ring_pairs.add(rpair)
            elif second_area < _MIN_BANK_MM2:
                step = min(
                    0.30,
                    max(0.04, (_MIN_BANK_MM2 - second_area) / max(limit * 2.5, 0.2)),
                )
                failed_same_ring.setdefault(rpair[0], []).append((x, y, step * step))


def _run_neck_island_job(job):
    gkey, isl, fl, lim_v, slk, iparts, iareas, itot, prep_needed = job
    if prep_needed:
        sh.prepare(isl)
    itree = sh.STRtree(iparts) if len(iparts) > 1 else None
    return gkey, list(
        _cuts(
            isl,
            fl,
            lim_v,
            non_fill_slack=slk,
            fill_parts=iparts,
            fill_areas=iareas,
            fill_tree=itree,
            island_fill_area=itot,
        )
    )


def check_necks(ctx):
    limit = LAYOUT_LIMITS["LAY_POUR_NECK"]
    twin_cuts_cache = {}
    ordered_layers = []
    island_jobs = []
    raw_area_ub = getattr(ctx.copper, "_raw_fill_area_ub", {})
    for n, layer in sorted(ctx.copper.fills):
        if n not in ctx.grounds | ctx.rails:
            continue
        if raw_area_ub.get((n, layer), math.inf) < 2 * _MIN_BANK_MM2:
            continue
        fill = ctx.copper.plane(n, layer)
        if fill.area < 2 * _MIN_BANK_MM2:
            continue
        ctx.audit.checked["pour_layers"] += 1
        copper_solid = ctx.copper.solid(n, layer)
        geom_pair_key = (id(copper_solid), id(fill))
        ordered_layers.append((n, layer, geom_pair_key))
        if geom_pair_key in twin_cuts_cache:
            continue
        layer_cuts = []
        twin_cuts_cache[geom_pair_key] = layer_cuts
        layer_fill_parts = sorted(
            (g for g in sh.get_parts(fill) if g.geom_type == "Polygon" and not g.is_empty),
            key=lambda g: g.area,
            reverse=True,
        )
        layer_fill_areas = np.asarray([fp.area for fp in layer_fill_parts], dtype=float)
        layer_fill_reps = (
            sh.point_on_surface(np.asarray(layer_fill_parts, dtype=object))
            if layer_fill_parts
            else None
        )
        all_parts = sh.get_parts(copper_solid)
        islands = [
            isl
            for isl in all_parts
            if isl.geom_type == "Polygon" and isl.area >= 2 * _MIN_BANK_MM2
        ]
        single_island = len(islands) == 1 and len(all_parts) == 1
        for island in islands:
            if single_island:
                isl_parts = layer_fill_parts
                isl_areas = layer_fill_areas.tolist()
                isl_fill_total = float(layer_fill_areas.sum())
            elif layer_fill_reps is not None:
                sh.prepare(island)
                in_isl = sh.covers(island, layer_fill_reps)
                hit_ids = np.flatnonzero(in_isl).tolist()
                if not hit_ids:
                    continue
                isl_fill_total = float(layer_fill_areas[hit_ids].sum())
                if isl_fill_total < 2 * _MIN_BANK_MM2 - 1e-4:
                    continue
                isl_parts = [layer_fill_parts[k] for k in hit_ids]
                isl_areas = [float(layer_fill_areas[k]) for k in hit_ids]
            else:
                continue
            isl_slack = max(0.0, float(island.area) - isl_fill_total)
            island_jobs.append(
                (
                    geom_pair_key,
                    island,
                    fill,
                    limit.value,
                    isl_slack,
                    isl_parts,
                    isl_areas,
                    isl_fill_total,
                    single_island,
                )
            )

    island_jobs.sort(key=lambda item: -int(sh.get_num_coordinates(item[1])))
    shared_pool = getattr(ctx.copper, "get_pool", lambda: None)()
    if len(island_jobs) >= 4 and shared_pool is not None:
        for gkey, res_cuts in shared_pool.map(_run_neck_island_job, island_jobs):
            twin_cuts_cache[gkey].extend(res_cuts)
    elif len(island_jobs) >= 4 and (os.cpu_count() or 1) >= 2:
        with ThreadPoolExecutor(max_workers=min(6, os.cpu_count() or 4)) as ex:
            for gkey, res_cuts in ex.map(_run_neck_island_job, island_jobs):
                twin_cuts_cache[gkey].extend(res_cuts)
    else:
        for job in island_jobs:
            gkey, res_cuts = _run_neck_island_job(job)
            twin_cuts_cache[gkey].extend(res_cuts)

    for n, layer, geom_pair_key in ordered_layers:
        for loc, width, lobes in twin_cuts_cache[geom_pair_key]:
            nearby = [
                (math.dist(xy(p), loc), pad_key(p))
                for p in ctx.copper.pads[n, layer]
                if p.refdes
            ]
            marker = {}
            if nearby:
                distance, (ref, pin, *_) = min(nearby)
                if distance <= 2:
                    marker.update(near_ref=ref, near_pin=pin, near_mm=round(distance, 6))
            ctx.audit.record(
                "LAY_POUR_NECK",
                width,
                net=n,
                layer=layer,
                loc=loc,
                bank_areas_mm2=lobes,
                **marker,
            )


def _power_pad(ctx, p):
    part = ctx.parts.get(p.refdes)
    if not part or p.net not in ctx.rails | ctx.grounds:
        return False
    if part.kind in {"inductor_bead", "connector", "fuse", "power_converter", "power_switch"}:
        return True
    rail = ctx.intent.get_rail(p.net)
    if rail and rail.max_current_a and rail.max_current_a >= 1:
        return p.refdes in rail.source_refs or p.refdes in rail.load_refs
    return False


_SPOKE_DISTANCES = (0.04, 0.08, 0.12, 0.18, 0.24, 0.32, 0.45)


def _measure_relief_collars(
    pad,
    centre,
    shape,
    island,
    meta,
    *,
    skip_outer_check=False,
    pre_collars=None,
    pre_collar46=None,
    is_sym=None,
):
    if not skip_outer_check:
        outer_collar = shape.buffer(0.45 + 1e-6, quad_segs=8)
        if island.covers(outer_collar):
            return None
    d_min_void = 0.0
    local_island = None
    if meta is not None:
        shell_p, shell_bnd, h_polys, h_bounds, h_tree = meta
        sbx0, sby0, sbx1, sby1 = shape.bounds
        cb_box = sh.box(sbx0 - 0.4601, sby0 - 0.4601, sbx1 + 0.4601, sby1 + 0.4601)
        if shell_p.covers(centre) and not shell_bnd.intersects(cb_box):
            if not h_polys or h_tree is None:
                return None
            h_hit = h_tree.query(cb_box)
            if len(h_hit) == 0:
                return None
            px, py = pad.x_mm, pad.y_mm
            sym_ok = (
                is_sym
                if is_sym is not None
                else (
                    not pad.copper_polygons
                    and abs((sbx0 + sbx1) * 0.5 - px) < 2e-3
                    and abs((sby0 + sby1) * 0.5 - py) < 2e-3
                )
            )
            if sym_ok:
                sub_hb = h_bounds[h_hit]
                if (
                    float(sub_hb[:, 0].min()) > px + 1e-4
                    or float(sub_hb[:, 2].max()) < px - 1e-4
                    or float(sub_hb[:, 1].min()) > py + 1e-4
                    or float(sub_hb[:, 3].max()) < py - 1e-4
                ):
                    return None
            hit_raw = np.asarray([h_polys[int(k)] for k in h_hit], dtype=object)
            hit_arr = sh.clip_by_rect(
                hit_raw, sbx0 - 0.461, sby0 - 0.461, sbx1 + 0.461, sby1 + 0.461
            )
            ne_mask = ~sh.is_empty(hit_arr)
            if not ne_mask.any():
                return None
            if not ne_mask.all():
                hit_arr = hit_arr[ne_mask]
                h_hit = h_hit[ne_mask]
            h_dists = sh.distance(shape, hit_arr)
            d_min_void = float(h_dists.min())
            if d_min_void > 0.45 + 1e-5:
                return None
            if sym_ok and len(hit_arr) > 1:
                close_m = h_dists <= 0.45 + 1e-4
                sub_hb_c = sh.bounds(hit_arr[close_m])
                if (
                    float(sub_hb_c[:, 0].min()) > px + 1e-4
                    or float(sub_hb_c[:, 2].max()) < px - 1e-4
                    or float(sub_hb_c[:, 1].min()) > py + 1e-4
                    or float(sub_hb_c[:, 3].max()) < py - 1e-4
                ):
                    return None
            h_union = hit_arr[0] if len(hit_arr) == 1 else sh.union_all(hit_arr)
            collar46 = pre_collar46 if pre_collar46 is not None else shape.buffer(0.46)
            local_island = collar46.difference(h_union)
        else:
            clipped_shell = sh.clip_by_rect(
                shell_p, sbx0 - 0.461, sby0 - 0.461, sbx1 + 0.461, sby1 + 0.461
            )
            if clipped_shell.is_empty:
                return None
            collar46 = pre_collar46 if pre_collar46 is not None else shape.buffer(0.46)
            local_shell = clipped_shell.intersection(collar46)
            if local_shell.is_empty:
                return None
            if not h_polys or h_tree is None:
                local_island = local_shell
            else:
                h_hit = h_tree.query(local_shell)
                if len(h_hit) == 0:
                    local_island = local_shell
                else:
                    hit_raw = np.asarray([h_polys[int(k)] for k in h_hit], dtype=object)
                    hit_clipped = sh.clip_by_rect(
                        hit_raw, sbx0 - 0.461, sby0 - 0.461, sbx1 + 0.461, sby1 + 0.461
                    )
                    hit_clipped = hit_clipped[~sh.is_empty(hit_clipped)]
                    if len(hit_clipped) == 0:
                        local_island = local_shell
                    else:
                        h_union = (
                            hit_clipped[0] if len(hit_clipped) == 1 else sh.union_all(hit_clipped)
                        )
                        local_island = local_shell.difference(h_union)
    else:
        collar46 = pre_collar46 if pre_collar46 is not None else shape.buffer(0.46)
    if local_island is None:
        local_island = island.intersection(collar46)
    if local_island.is_empty:
        return None
    sh.prepare(local_island)
    best = None
    for d_idx, distance in enumerate(_SPOKE_DISTANCES):
        if distance < d_min_void - 1e-4:
            continue
        collar = pre_collars[d_idx] if pre_collars is not None else shape.buffer(distance)
        if local_island.covers(collar):
            continue
        local = next(
            (g for g in sh.get_parts(local_island.intersection(collar)) if g.covers(centre)), None
        )
        if not local:
            continue
        gate = sh.line_merge(collar.boundary.intersection(local))
        exits = [s for s in sh.get_parts(gate) if s.length > 1e-5]
        if not 2 <= len(exits) <= 8 or gate.length > collar.length * 0.55:
            continue
        if max(e.length for e in exits) > min(e.length for e in exits) * 3:
            continue
        # Adjacent parallel escapes are not a thermal cross. Require that the
        # origin be bracketed by exits in opposing directions.
        angles = sorted(math.atan2(e.centroid.y - pad.y_mm, e.centroid.x - pad.x_mm) for e in exits)
        if max(b - a for a, b in pairwise([*angles, angles[0] + 2 * math.pi])) > math.pi + 0.2:
            continue
        row = gate.length, len(exits), distance, sorted(round(x.length, 5) for x in exits)
        best = min(row, best) if best else row
    return best


def _relief(pad, copper, plane, *, layer_cache=None):
    """Follow the pad contour at successively larger stand-offs.

    A thermal relief has several narrow, separated and opposed exits. Reject
    one-sided traces, a complete ring and unrelated islands near a pad.
    """
    centre = sh.Point(xy(pad))
    shape = pad_shape(pad)
    meta = None
    if layer_cache is not None:
        parts, tree, bank_ok, plane_big_pts, prep_done, shell_meta = layer_cache
        island = None
        island_idx = -1
        for idx in tree.query(centre):
            i_int = int(idx)
            cand = parts[i_int]
            if i_int not in prep_done and sh.get_num_coordinates(cand) > 128:
                sh.prepare(cand)
                prep_done.add(i_int)
            if cand.covers(centre):
                island = cand
                island_idx = i_int
                break
        if island is None:
            return None
        ok = bank_ok.get(island_idx)
        if ok is None:
            if any(island.covers(pt) for pt in plane_big_pts):
                ok = True
            else:
                ok = island.intersection(plane).area >= _MIN_BANK_MM2
            bank_ok[island_idx] = ok
        if not ok:
            return None
        if sh.get_num_coordinates(island) > 256:
            meta = shell_meta.get(island_idx)
            if meta is None:
                shell_p = sh.Polygon(island.exterior)
                sh.prepare(shell_p)
                shell_bnd = shell_p.boundary
                sh.prepare(shell_bnd)
                h_polys = tuple(sh.Polygon(r) for r in island.interiors)
                h_bounds = sh.bounds(h_polys) if h_polys else None
                h_tree = sh.STRtree(h_polys) if h_polys else None
                meta = (shell_p, shell_bnd, h_polys, h_bounds, h_tree)
                shell_meta[island_idx] = meta
    else:
        island = next((g for g in sh.get_parts(copper) if g.covers(centre)), None)
        if not island or island.intersection(plane).area < _MIN_BANK_MM2:
            return None
    return _measure_relief_collars(pad, centre, shape, island, meta)


def check_spokes(ctx):
    power_pads = [p for p in ctx.pads if _power_pad(ctx, p)]
    if not power_pads:
        return
    pads_by_key = {}
    for p_idx, p in enumerate(power_pads):
        for layer in ctx.copper.layers if p.drill_mm else (p.layer,):
            key = (p.net, layer)
            if key in ctx.copper.fills:
                pads_by_key.setdefault(key, []).append(p_idx)
    if not pads_by_key:
        return

    active_layers = []
    for key in sorted(pads_by_key):
        plane = ctx.copper.plane(*key)
        if plane.area >= 2:
            sh.prepare(plane)
            active_layers.append((key, plane))
    if not active_layers:
        return

    pad_geom_fn = getattr(ctx.copper, "_pad_geom", pad_shape)
    all_pshapes = np.asarray([pad_geom_fn(p) for p in power_pads], dtype=object)
    all_px = np.asarray([p.x_mm for p in power_pads], dtype=float)
    all_py = np.asarray([p.y_mm for p in power_pads], dtype=float)
    all_centres = sh.points(np.column_stack((all_px, all_py)))
    all_outer_collars = sh.buffer(all_pshapes, 0.45 + 1e-6, quad_segs=8)
    all_pbounds = sh.bounds(all_pshapes)
    is_simple_rect = np.asarray([not p.copper_polygons for p in power_pads], dtype=bool)
    is_sym_convex = is_simple_rect.copy()
    custom_ids = np.flatnonzero(~is_simple_rect)
    if len(custom_ids):
        c_shapes = all_pshapes[custom_ids]
        c_pb = all_pbounds[custom_ids]
        c_px = all_px[custom_ids]
        c_py = all_py[custom_ids]
        p_areas = sh.area(c_shapes)
        p_hull_areas = sh.area(sh.convex_hull(c_shapes))
        cand_sym_c = (
            (sh.get_type_id(c_shapes) == 3)
            & (sh.get_num_interior_rings(c_shapes) == 0)
            & (np.abs(p_hull_areas - p_areas) <= 1e-4 * np.maximum(1.0, p_areas))
            & (np.abs((c_pb[:, 0] + c_pb[:, 2]) * 0.5 - c_px) <= 2e-3)
            & (np.abs((c_pb[:, 1] + c_pb[:, 3]) * 0.5 - c_py) <= 2e-3)
        )
        sym_cand_ids = custom_ids[cand_sym_c]
        if len(sym_cand_ids):
            flipped_list = []
            for idx_s in sym_cand_ids.tolist():
                rc = sh.get_coordinates(all_pshapes[idx_s])
                flipped_list.append(
                    sh.polygons(
                        sh.linearrings(
                            np.column_stack(
                                (2.0 * all_px[idx_s] - rc[:, 0], 2.0 * all_py[idx_s] - rc[:, 1])
                            )
                        )
                    )
                )
            flipped_arr = np.asarray(flipped_list, dtype=object)
            hd = sh.hausdorff_distance(all_pshapes[sym_cand_ids], flipped_arr)
            is_sym_convex[sym_cand_ids[hd <= 2e-3]] = True
    halos_cache: dict[int, object] = {}
    half_boxes_cache: dict[int, tuple[object, object, object, object]] = {}

    def _get_halos(idxs_h: np.ndarray) -> np.ndarray:
        missing_h = [int(i) for i in idxs_h.tolist() if int(i) not in halos_cache]
        if missing_h:
            m_arr = np.asarray(missing_h, dtype=np.intp)
            built_h = sh.buffer(all_pshapes[m_arr], 0.5 + 1e-8, quad_segs=8)
            for k_m, g_h in zip(missing_h, built_h.tolist(), strict=True):
                halos_cache[k_m] = g_h
        return np.asarray([halos_cache[int(i)] for i in idxs_h.tolist()], dtype=object)

    def _get_half_collars(
        idxs_s: np.ndarray,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        for idx_i in idxs_s.tolist():
            ii = int(idx_i)
            if ii not in half_boxes_cache:
                oc = all_outer_collars[ii]
                bx0, by0, bx1, by1 = all_pbounds[ii]
                px_i = float(all_px[ii])
                py_i = float(all_py[ii])
                half_boxes_cache[ii] = (
                    sh.clip_by_rect(oc, bx0 - 0.451, by0 - 0.451, px_i, by1 + 0.451),
                    sh.clip_by_rect(oc, px_i, by0 - 0.451, bx1 + 0.451, by1 + 0.451),
                    sh.clip_by_rect(oc, bx0 - 0.451, by0 - 0.451, bx1 + 0.451, py_i),
                    sh.clip_by_rect(oc, bx0 - 0.451, py_i, bx1 + 0.451, by1 + 0.451),
                )
        rows_hc = [half_boxes_cache[int(i)] for i in idxs_s.tolist()]
        return (
            np.asarray([r[0] for r in rows_hc], dtype=object),
            np.asarray([r[1] for r in rows_hc], dtype=object),
            np.asarray([r[2] for r in rows_hc], dtype=object),
            np.asarray([r[3] for r in rows_hc], dtype=object),
        )

    def _lazy_bank_ok(idx_p, sh_entry, pl_geom):
        pts_l, _, _, pl_big, b_ok, _, pr_set = sh_entry
        res_ok = b_ok.get(idx_p)
        if res_ok is None:
            cand = pts_l[idx_p]
            if cand.area < _MIN_BANK_MM2:
                res_ok = False
            else:
                if idx_p not in pr_set and sh.get_num_coordinates(cand) > 128:
                    sh.prepare(cand)
                    pr_set.add(idx_p)
                if any(cand.covers(pt) for pt in pl_big):
                    res_ok = True
                else:
                    res_ok = cand.intersection(pl_geom).area >= _MIN_BANK_MM2
            b_ok[idx_p] = res_ok
        return res_ok

    def _lazy_shell_meta(idx_p, sh_entry):
        pts_l, _, _, _, _, s_meta, _ = sh_entry
        if idx_p in s_meta:
            return s_meta[idx_p]
        cand = pts_l[idx_p]
        if sh.get_num_coordinates(cand) > 256 and cand.geom_type == "Polygon":
            shell_p = sh.Polygon(cand.exterior)
            sh.prepare(shell_p)
            shell_bnd = shell_p.boundary
            sh.prepare(shell_bnd)
            if len(cand.interiors):
                hp_arr = sh.polygons(list(cand.interiors))
                h_polys = tuple(hp_arr.tolist())
                h_bounds = sh.bounds(hp_arr)
                h_tree = sh.STRtree(hp_arr)
            else:
                h_polys = ()
                h_bounds = None
                h_tree = None
            m_val = (shell_p, shell_bnd, h_polys, h_bounds, h_tree)
        else:
            m_val = None
        s_meta[idx_p] = m_val
        return m_val

    twin_solid_cache = {}
    collar_jobs = []
    for key, plane in active_layers:
        p_idxs = np.asarray(pads_by_key[key], dtype=np.intp)
        hit_plane = np.asarray(sh.covers(plane, all_centres[p_idxs]), dtype=bool)
        if not hit_plane.all():
            miss_sub = np.flatnonzero(~hit_plane)
            hit_plane[miss_sub] = np.asarray(
                sh.intersects(plane, _get_halos(p_idxs[miss_sub])), dtype=bool
            )
        n_hit = int(hit_plane.sum())
        if n_hit == 0:
            continue
        ctx.audit.checked["power_pads"] += n_hit
        surv_idxs = p_idxs[hit_plane]
        copper = ctx.copper.solid(*key)
        ckey = (id(copper), id(plane))
        shared = twin_solid_cache.get(ckey)
        if shared is None:
            parts = sorted(
                (g for g in sh.get_parts(copper) if not g.is_empty),
                key=lambda g: g.area,
                reverse=True,
            )
            p0_bnd = None
            if parts:
                sh.prepare(parts[0])
                p0_bnd = parts[0].boundary
                sh.prepare(p0_bnd)
            tree = sh.STRtree(parts) if len(parts) > 1 else None
            plane_big_pts = [
                g.representative_point()
                for g in sh.get_parts(plane)
                if g.geom_type == "Polygon" and g.area >= _MIN_BANK_MM2 + 1e-3
            ]
            shared = (parts, p0_bnd, tree, plane_big_pts, {}, {}, {0} if parts else set())
            twin_solid_cache[ckey] = shared
        parts, p0_bnd, tree, _, _, _, prep_parts = shared
        if not parts:
            continue

        # Fast vectorized C cull against parts[0] using PreparedLineString::intersects
        # instead of O(V) Polygon.covers(Polygon)!
        in_p0 = sh.covers(parts[0], all_centres[surv_idxs])
        if in_p0.any():
            if _lazy_bank_ok(0, shared, plane):
                p0_idxs = surv_idxs[in_p0]
                not_flooded = np.asarray(
                    sh.intersects(p0_bnd, all_outer_collars[p0_idxs]), dtype=bool
                )
                nf_idxs = p0_idxs[not_flooded]
                if len(nf_idxs):
                    sym_mask = is_sym_convex[nf_idxs]
                    if sym_mask.any():
                        s_ids = nf_idxs[sym_mask]
                        hl_s, hr_s, hb_s, ht_s = _get_half_collars(s_ids)
                        half_flooded = (
                            ~np.asarray(sh.intersects(p0_bnd, hl_s), dtype=bool)
                            | ~np.asarray(sh.intersects(p0_bnd, hr_s), dtype=bool)
                            | ~np.asarray(sh.intersects(p0_bnd, hb_s), dtype=bool)
                            | ~np.asarray(sh.intersects(p0_bnd, ht_s), dtype=bool)
                        )
                        keep_nf = np.ones(len(nf_idxs), dtype=bool)
                        keep_nf[np.flatnonzero(sym_mask)[half_flooded]] = False
                        nf_idxs = nf_idxs[keep_nf]
                if len(nf_idxs):
                    m0 = _lazy_shell_meta(0, shared)
                    for pid_s in nf_idxs.tolist():
                        collar_jobs.append(
                            (
                                pid_s,
                                key[1],
                                power_pads[pid_s],
                                all_centres[pid_s],
                                all_pshapes[pid_s],
                                parts[0],
                                m0,
                            )
                        )
            rem_idxs = surv_idxs[~in_p0]
        else:
            rem_idxs = surv_idxs

        if len(rem_idxs) and len(parts) > 1 and tree is not None:
            for pid_r in rem_idxs.tolist():
                c_pt = all_centres[pid_r]
                for idx_c in tree.query(c_pt):
                    i_int = int(idx_c)
                    if i_int == 0:
                        continue
                    if i_int not in prep_parts and sh.get_num_coordinates(parts[i_int]) > 128:
                        sh.prepare(parts[i_int])
                        prep_parts.add(i_int)
                    if parts[i_int].covers(c_pt):
                        if _lazy_bank_ok(i_int, shared, plane) and not parts[i_int].covers(
                            all_outer_collars[pid_r]
                        ):
                            collar_jobs.append(
                                (
                                    pid_r,
                                    key[1],
                                    power_pads[pid_r],
                                    c_pt,
                                    all_pshapes[pid_r],
                                    parts[i_int],
                                    _lazy_shell_meta(i_int, shared),
                                )
                            )
                        break

    if not collar_jobs:
        return
    collar_jobs.sort(key=lambda item: item[0])

    def _may_have_spoke_voids(job):
        pid_j, _, p_obj, c_pt, shp_g, _, m_info = job
        if m_info is None:
            return True
        shell_p, shell_bnd, h_polys, _, h_tree = m_info
        sbx0, sby0, sbx1, sby1 = all_pbounds[pid_j]
        cb_box = sh.box(sbx0 - 0.4601, sby0 - 0.4601, sbx1 + 0.4601, sby1 + 0.4601)
        if not (shell_p.covers(c_pt) and not shell_bnd.intersects(cb_box)):
            return True
        if not h_polys or h_tree is None:
            return False
        h_hit = h_tree.query(cb_box)
        if len(h_hit) == 0:
            return False
        hit_raw = np.asarray([h_polys[int(k)] for k in h_hit], dtype=object)
        hit_arr = sh.clip_by_rect(
            hit_raw, sbx0 - 0.461, sby0 - 0.461, sbx1 + 0.461, sby1 + 0.461
        )
        ne_mask = ~sh.is_empty(hit_arr)
        if not ne_mask.any():
            return False
        hit_arr = hit_arr[ne_mask]
        if bool(is_sym_convex[pid_j]):
            px, py = p_obj.x_mm, p_obj.y_mm
            hb_c = sh.bounds(hit_arr)
            if (
                float(hb_c[:, 0].min()) > px + 1e-4
                or float(hb_c[:, 2].max()) < px - 1e-4
                or float(hb_c[:, 1].min()) > py + 1e-4
                or float(hb_c[:, 3].max()) < py - 1e-4
            ):
                return False
        return float(sh.distance(shp_g, hit_arr).min()) <= 0.45 + 1e-5

    # Stage 1: deduplicate `(pad_idx, id(island))` and drop interior pads with no voids within
    # 0.45 mm (or one-sided voids on symmetric pads) BEFORE paying `quad_segs=16` buffering.
    shared_pool = getattr(ctx.copper, "get_pool", lambda: None)()
    seen_ekeys = set()
    dedup_jobs = []
    for job in collar_jobs:
        ekey = (job[0], id(job[5]))
        if ekey not in seen_ekeys:
            seen_ekeys.add(ekey)
            dedup_jobs.append(job)
    if len(dedup_jobs) >= 32 and shared_pool is not None:
        keep_flags = list(shared_pool.map(_may_have_spoke_voids, dedup_jobs))
    else:
        keep_flags = [_may_have_spoke_voids(j) for j in dedup_jobs]
    surviving_ekeys = {
        (job[0], id(job[5])) for job, ok_f in zip(dedup_jobs, keep_flags, strict=True) if ok_f
    }
    uniq_eval_map = {ek: None for ek in seen_ekeys}
    collar_jobs = [job for job in collar_jobs if (job[0], id(job[5])) in surviving_ekeys]
    if not collar_jobs:
        return

    # Stage 2: precompute 7 distance collars + 0.46 collar ONLY for the few surviving pads.
    uniq_pids = sorted({job[0] for job in collar_jobs})
    pid_to_pos = {pid: pos for pos, pid in enumerate(uniq_pids)}
    uniq_shapes = all_pshapes[uniq_pids]
    all_d_vals = (*_SPOKE_DISTANCES, 0.46)
    if len(uniq_pids) >= 32 and shared_pool is not None:
        buf_batches = list(
            shared_pool.map(lambda dv: sh.buffer(uniq_shapes, dv, quad_segs=16), all_d_vals)
        )
    else:
        buf_batches = [sh.buffer(uniq_shapes, dv, quad_segs=16) for dv in all_d_vals]
    cdist_arrs = buf_batches[:-1]
    c46_arr = buf_batches[-1]

    uniq_eval_jobs = []
    queued_ekeys = set()
    for job in collar_jobs:
        pid_j, _, p_obj, c_pt, shp_g, isl_g, m_info = job
        ekey = (pid_j, id(isl_g))
        if ekey not in queued_ekeys:
            queued_ekeys.add(ekey)
            pos_u = pid_to_pos[pid_j]
            p_cols = tuple(cdist_arrs[k][pos_u] for k in range(len(_SPOKE_DISTANCES)))
            uniq_eval_jobs.append(
                (
                    ekey,
                    p_obj,
                    c_pt,
                    shp_g,
                    isl_g,
                    m_info,
                    p_cols,
                    c46_arr[pos_u],
                    bool(is_sym_convex[pid_j]),
                )
            )

    def _run_uniq_collar(ujob):
        ekey, p_obj, c_pt, shp_g, isl_g, m_info, p_cols, c46_g, sym_flag = ujob
        return (
            ekey,
            _measure_relief_collars(
                p_obj,
                c_pt,
                shp_g,
                isl_g,
                m_info,
                skip_outer_check=True,
                pre_collars=p_cols,
                pre_collar46=c46_g,
                is_sym=sym_flag,
            ),
        )
    if len(uniq_eval_jobs) >= 16 and shared_pool is not None:
        for ekey, res_v in shared_pool.map(_run_uniq_collar, uniq_eval_jobs):
            uniq_eval_map[ekey] = res_v
    else:
        for ekey, res_v in map(_run_uniq_collar, uniq_eval_jobs):
            uniq_eval_map[ekey] = res_v

    for pid_j, lyr_name, p, _, _, isl_g, _ in collar_jobs:
        res = uniq_eval_map[pid_j, id(isl_g)]
        if res:
            total, count, offset, widths = res
            ctx.audit.record(
                "LAY_PAD_SPOKES",
                total,
                pad=p,
                layer=lyr_name,
                spoke_count=count,
                spoke_widths_mm=widths,
                offset_mm=offset,
            )
