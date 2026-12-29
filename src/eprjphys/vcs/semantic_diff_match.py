"""Spatially accelerated geometry matching and stackup/outline diffing."""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Mapping, Sequence
from typing import Any

from eprjphys.vcs.semantic_diff_geometry import (
    _bbox_center,
    _bbox_distance,
    _bbox_iou,
    _normalize_stackup,
    _polygon_area,
    _q,
    _union_bbox,
)


def _canonical_ring_key(points: Sequence[Sequence[float]]) -> tuple[tuple[float, float], ...]:
    """Canonicalize a closed ring up to starting vertex, duplicate vertices, and winding reversal.

    Suppresses false-positive pour/keepout diffs when an EDA re-export rotates
    ring vertices, reverses polygon winding, or repeats consecutive seam vertices
    without changing copper geometry.
    """
    pts: list[tuple[float, float]] = []
    for pt in points:
        x = float(pt[0])
        y = float(pt[1])
        x = 0.0 if (not math.isfinite(x) or x == 0.0) else x
        y = 0.0 if (not math.isfinite(y) or y == 0.0) else y
        pair = (x, y)
        if not pts or pts[-1] != pair:
            pts.append(pair)
    while len(pts) >= 2 and pts[0] == pts[-1]:
        pts.pop()
    n = len(pts)
    if n <= 1:
        return tuple(pts)

    def _min_rotation(seq: list[tuple[float, float]]) -> tuple[tuple[float, float], ...]:
        min_pt = min(seq)
        best: tuple[tuple[float, float], ...] | None = None
        for idx, pt in enumerate(seq):
            if pt == min_pt:
                rot = tuple(seq[idx:] + seq[:idx])
                if best is None or rot < best:
                    best = rot
        return best if best is not None else tuple(seq)

    fwd = _min_rotation(pts)
    rev = _min_rotation(list(reversed(pts)))
    return fwd if fwd <= rev else rev


def _trace_geom_key(t: dict[str, Any]) -> tuple[tuple[float, float], ...]:
    pts = tuple((p[0], p[1]) for p in t["points"])
    rev = tuple(reversed(pts))
    return pts if pts <= rev else rev


def _trace_exact_key(t: dict[str, Any]) -> tuple[Any, ...]:
    return (t["net"], t["width_mm"], _trace_geom_key(t))


def _via_exact_key(v: dict[str, Any]) -> tuple[Any, ...]:
    return (v["net"], v["x_mm"], v["y_mm"], v["drill_mm"], v["outer_mm"], tuple(v["layers"]))


def _pad_copper_polygons_key(
    p: Mapping[str, Any],
) -> tuple[
    tuple[tuple[tuple[float, float], ...], tuple[tuple[tuple[float, float], ...], ...]],
    ...,
]:
    raw_polys = p.get("copper_polygons") or ()
    if not raw_polys:
        return ()
    poly_keys: list[
        tuple[tuple[tuple[float, float], ...], tuple[tuple[tuple[float, float], ...], ...]]
    ] = []
    for poly in raw_polys:
        if not isinstance(poly, Mapping):
            continue
        ext_key = _canonical_ring_key(poly.get("points") or ())
        if not ext_key:
            continue
        hole_keys = tuple(
            sorted(
                hk
                for hk in (_canonical_ring_key(h) for h in (poly.get("holes") or ()))
                if hk
            )
        )
        poly_keys.append((ext_key, hole_keys))
    poly_keys.sort()
    return tuple(poly_keys)


def _pad_exact_key(p: dict[str, Any]) -> tuple[Any, ...]:
    plated_raw = p.get("plated", True)
    plated = True if plated_raw is None else bool(plated_raw)
    return (
        p["refdes"],
        p["pin"],
        p["net"],
        p["x_mm"],
        p["y_mm"],
        p["w_mm"],
        p["h_mm"],
        _q(p.get("drill_mm", 0.0)),
        plated,
        _pad_copper_polygons_key(p),
    )


def _pour_exact_key(p: dict[str, Any]) -> tuple[Any, ...]:
    return (p["net"], _canonical_ring_key(p["points"]))


def _keepout_exact_key(k: dict[str, Any]) -> tuple[Any, ...]:
    return (_canonical_ring_key(k["points"]),)


def _pair_similarity(
    kind: str,
    b: dict[str, Any],
    h: dict[str, Any],
    *,
    b_geom_key: tuple[tuple[float, float], ...] | None = None,
    h_geom_key: tuple[tuple[float, float], ...] | None = None,
) -> tuple[float | None, list[str]]:
    if kind == "traces":
        b_pts = b["points"]
        h_pts = h["points"]
        if not b_pts or not h_pts:
            return None, []
        bc = _bbox_center(b["bbox_mm"])
        hc = _bbox_center(h["bbox_mm"])
        center_dist = math.hypot(hc[0] - bc[0], hc[1] - bc[1])
        same_pts = (
            b_geom_key == h_geom_key
            if b_geom_key is not None and h_geom_key is not None
            else _trace_geom_key(b) == _trace_geom_key(h)
        )
        same_net = b["net"] == h["net"]
        if same_pts:
            changes = []
            if b["width_mm"] != h["width_mm"]:
                changes.append(f"width:{b['width_mm']}->{h['width_mm']}mm")
            if not same_net:
                changes.append(f"net:{b['net']}->{h['net']}")
            return (0.0 if same_net else 0.1), changes
        if same_net and (center_dist <= 2.0 or _bbox_distance(b["bbox_mm"], h["bbox_mm"]) <= 0.25):
            changes = ["rerouted"]
            if b["width_mm"] != h["width_mm"]:
                changes.append(f"width:{b['width_mm']}->{h['width_mm']}mm")
            return (1.0 + center_dist), changes
        return None, []

    if kind == "vias":
        dist = math.hypot(h["x_mm"] - b["x_mm"], h["y_mm"] - b["y_mm"])
        same_net = b["net"] == h["net"]
        if (same_net and dist <= 0.5) or (not same_net and dist <= 0.1):
            changes = []
            if dist > 0.001:
                changes.append(f"moved:{_q(dist)}mm")
            if b["drill_mm"] != h["drill_mm"]:
                changes.append(f"drill:{b['drill_mm']}->{h['drill_mm']}mm")
            if b["outer_mm"] != h["outer_mm"]:
                changes.append(f"outer:{b['outer_mm']}->{h['outer_mm']}mm")
            if b["net"] != h["net"]:
                changes.append(f"net:{b['net']}->{h['net']}")
            if b["layers"] != h["layers"]:
                changes.append("layers_changed")
            return (dist if same_net else 0.25 + dist), changes
        return None, []

    if kind == "pads":
        same_ref_pin = bool(
            b["refdes"] and b["pin"] and b["refdes"] == h["refdes"] and b["pin"] == h["pin"]
        )
        dist = math.hypot(h["x_mm"] - b["x_mm"], h["y_mm"] - b["y_mm"])
        if same_ref_pin or dist <= 0.25:
            changes = []
            if dist > 0.001:
                changes.append(f"moved:{_q(dist)}mm")
            if b["net"] != h["net"]:
                changes.append(f"net:{b['net']}->{h['net']}")
            if b["w_mm"] != h["w_mm"] or b["h_mm"] != h["h_mm"]:
                changes.append(f"size:{b['w_mm']}x{b['h_mm']}->{h['w_mm']}x{h['h_mm']}mm")
            b_drill = _q(b.get("drill_mm", 0.0))
            h_drill = _q(h.get("drill_mm", 0.0))
            if b_drill != h_drill:
                changes.append(f"drill:{b_drill}->{h_drill}mm")
            b_plated_raw = b.get("plated", True)
            h_plated_raw = h.get("plated", True)
            b_plated = True if b_plated_raw is None else bool(b_plated_raw)
            h_plated = True if h_plated_raw is None else bool(h_plated_raw)
            if b_plated != h_plated:
                changes.append(f"plated:{b_plated}->{h_plated}")
            if _pad_copper_polygons_key(b) != _pad_copper_polygons_key(h):
                changes.append("shape_modified")
            # Keep same-(refdes, pin) strictly below 1.0 so it always outranks positional matches
            # while breaking ties among multi-pad pins (e.g. split EP/shield pads) by distance.
            return ((dist / (1.0 + dist)) if same_ref_pin else 1.0 + dist), changes
        return None, []

    if kind == "pours":
        if b["net"] != h["net"]:
            return None, []
        iou = _bbox_iou(b["bbox_mm"], h["bbox_mm"])
        same_id = bool(b["id"] and b["id"] == h["id"])
        if iou >= 0.2 or (same_id and _bbox_distance(b["bbox_mm"], h["bbox_mm"]) <= 5.0):
            return (1.0 - iou), ["shape_modified"]
        return None, []

    if kind == "keepouts":
        iou = _bbox_iou(b["bbox_mm"], h["bbox_mm"])
        same_id = bool(b["id"] and b["id"] == h["id"])
        if iou >= 0.2 or (same_id and _bbox_distance(b["bbox_mm"], h["bbox_mm"]) <= 5.0):
            return (1.0 - iou), ["shape_modified"]
        return None, []

    return None, []


def _bbox_cells(
    bbox: Sequence[float], cell_size: float, pad: float = 0.0
) -> tuple[int, int, int, int]:
    return (
        math.floor((float(bbox[0]) - pad) / cell_size),
        math.floor((float(bbox[1]) - pad) / cell_size),
        math.floor((float(bbox[2]) + pad) / cell_size),
        math.floor((float(bbox[3]) + pad) / cell_size),
    )


def _candidate_pairs_spatial(
    kind: str,
    unmatched_base: list[dict[str, Any]],
    unmatched_head: list[dict[str, Any]],
) -> list[tuple[float, int, int, list[str]]]:
    """Generate exact candidate similarity pairs in near-O(N) using spatial grids & indexes."""
    if not unmatched_base or not unmatched_head:
        return []

    candidate_pairs: list[tuple[float, int, int, list[str]]] = []

    if kind == "traces":
        head_gkeys = [_trace_geom_key(h) for h in unmatched_head]
        head_by_gkey: dict[tuple[tuple[float, float], ...], list[int]] = {}
        # Two indexes per net: center grid (2.0 mm radius + epsilon) + bbox grid (0.25 mm margin).
        center_cell = 2.0 + 1.0e-6
        bbox_cell = 4.0
        bbox_pad = 0.25 + 1.0e-6
        head_center_by_net: dict[str, dict[tuple[int, int], list[int]]] = {}
        head_bbox_by_net: dict[str, dict[tuple[int, int], list[int]]] = {}
        head_wide_by_net: dict[str, list[int]] = {}

        for hi, h in enumerate(unmatched_head):
            head_by_gkey.setdefault(head_gkeys[hi], []).append(hi)
            net = h["net"]
            bb = h["bbox_mm"]
            cx, cy = _bbox_center(bb)
            cg = head_center_by_net.setdefault(net, {})
            cg.setdefault((math.floor(cx / center_cell), math.floor(cy / center_cell)), []).append(
                hi
            )
            gx0, gy0, gx1, gy1 = _bbox_cells(bb, bbox_cell, pad=bbox_pad)
            if (gx1 - gx0 + 1) * (gy1 - gy0 + 1) > 64:
                head_wide_by_net.setdefault(net, []).append(hi)
            else:
                bg = head_bbox_by_net.setdefault(net, {})
                for gx in range(gx0, gx1 + 1):
                    for gy in range(gy0, gy1 + 1):
                        bg.setdefault((gx, gy), []).append(hi)

        for bi, b in enumerate(unmatched_base):
            bgkey = _trace_geom_key(b)
            cand_his: set[int] = set(head_by_gkey.get(bgkey, ()))
            net = b["net"]
            bb = b["bbox_mm"]
            cg = head_center_by_net.get(net)
            if cg:
                cx, cy = _bbox_center(bb)
                ccx, ccy = math.floor(cx / center_cell), math.floor(cy / center_cell)
                for dx in (-1, 0, 1):
                    for dy in (-1, 0, 1):
                        hits = cg.get((ccx + dx, ccy + dy))
                        if hits:
                            cand_his.update(hits)
            bg = head_bbox_by_net.get(net)
            if bg:
                gx0, gy0, gx1, gy1 = _bbox_cells(bb, bbox_cell, pad=bbox_pad)
                if (gx1 - gx0 + 1) * (gy1 - gy0 + 1) > 64:
                    for hits in bg.values():
                        cand_his.update(hits)
                else:
                    for gx in range(gx0, gx1 + 1):
                        for gy in range(gy0, gy1 + 1):
                            hits = bg.get((gx, gy))
                            if hits:
                                cand_his.update(hits)
            wide = head_wide_by_net.get(net)
            if wide:
                cand_his.update(wide)

            for hi in cand_his:
                score, changes = _pair_similarity(
                    kind, b, unmatched_head[hi], b_geom_key=bgkey, h_geom_key=head_gkeys[hi]
                )
                if score is not None:
                    candidate_pairs.append((score, bi, hi, changes))
        return candidate_pairs

    if kind == "vias":
        cell = 0.5 + 1.0e-6
        grid: dict[tuple[int, int], list[int]] = {}
        for hi, h in enumerate(unmatched_head):
            key = (math.floor(h["x_mm"] / cell), math.floor(h["y_mm"] / cell))
            grid.setdefault(key, []).append(hi)
        for bi, b in enumerate(unmatched_base):
            bx, by = math.floor(b["x_mm"] / cell), math.floor(b["y_mm"] / cell)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    hits = grid.get((bx + dx, by + dy))
                    if not hits:
                        continue
                    for hi in hits:
                        score, changes = _pair_similarity(kind, b, unmatched_head[hi])
                        if score is not None:
                            candidate_pairs.append((score, bi, hi, changes))
        return candidate_pairs

    if kind == "pads":
        cell = 0.25 + 1.0e-6
        by_refpin: dict[tuple[str, str], list[int]] = {}
        grid_p: dict[tuple[int, int], list[int]] = {}
        for hi, h in enumerate(unmatched_head):
            if h["refdes"] and h["pin"]:
                by_refpin.setdefault((h["refdes"], h["pin"]), []).append(hi)
            key = (math.floor(h["x_mm"] / cell), math.floor(h["y_mm"] / cell))
            grid_p.setdefault(key, []).append(hi)
        for bi, b in enumerate(unmatched_base):
            cand_his_p: set[int] = set()
            if b["refdes"] and b["pin"]:
                cand_his_p.update(by_refpin.get((b["refdes"], b["pin"]), ()))
            bx, by = math.floor(b["x_mm"] / cell), math.floor(b["y_mm"] / cell)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    hits = grid_p.get((bx + dx, by + dy))
                    if hits:
                        cand_his_p.update(hits)
            for hi in cand_his_p:
                score, changes = _pair_similarity(kind, b, unmatched_head[hi])
                if score is not None:
                    candidate_pairs.append((score, bi, hi, changes))
        return candidate_pairs

    # Pours and keepouts: 2D bbox spatial grid + wide fallback + ID index
    # (partitioned by net for pours).
    bbox_cell = 4.0
    tol_bb = 1.0e-6
    max_cells = 64
    if kind == "pours":
        head_bbox_by_net: dict[str, dict[tuple[int, int], list[int]]] = {}
        head_grid_items_by_net: dict[str, list[int]] = {}
        head_wide_by_net: dict[str, list[int]] = {}
        head_by_id: dict[tuple[str, str], list[int]] = {}

        for hi, h in enumerate(unmatched_head):
            net = h["net"]
            hid = h["id"]
            if hid:
                head_by_id.setdefault((net, hid), []).append(hi)
            gx0, gy0, gx1, gy1 = _bbox_cells(h["bbox_mm"], bbox_cell, pad=tol_bb)
            gx_span = gx1 - gx0 + 1
            gy_span = gy1 - gy0 + 1
            if gx_span > max_cells or gy_span > max_cells or gx_span * gy_span > max_cells:
                head_wide_by_net.setdefault(net, []).append(hi)
            else:
                head_grid_items_by_net.setdefault(net, []).append(hi)
                bg = head_bbox_by_net.setdefault(net, {})
                for gx in range(gx0, gx1 + 1):
                    for gy in range(gy0, gy1 + 1):
                        bg.setdefault((gx, gy), []).append(hi)

        for bi, b in enumerate(unmatched_base):
            net = b["net"]
            b_id = b["id"]
            cand_his_pour: set[int] = set(head_by_id.get((net, b_id), ())) if b_id else set()
            bg = head_bbox_by_net.get(net)
            if bg:
                gx0, gy0, gx1, gy1 = _bbox_cells(b["bbox_mm"], bbox_cell, pad=tol_bb)
                gx_span = gx1 - gx0 + 1
                gy_span = gy1 - gy0 + 1
                if gx_span > max_cells or gy_span > max_cells or gx_span * gy_span > max_cells:
                    cand_his_pour.update(head_grid_items_by_net.get(net, ()))
                else:
                    for gx in range(gx0, gx1 + 1):
                        for gy in range(gy0, gy1 + 1):
                            hits = bg.get((gx, gy))
                            if hits:
                                cand_his_pour.update(hits)
            wide = head_wide_by_net.get(net)
            if wide:
                cand_his_pour.update(wide)

            for hi in cand_his_pour:
                score, changes = _pair_similarity(kind, b, unmatched_head[hi])
                if score is not None:
                    candidate_pairs.append((score, bi, hi, changes))
        return candidate_pairs

    head_bbox_ko: dict[tuple[int, int], list[int]] = {}
    head_grid_items_ko: list[int] = []
    head_wide_ko: list[int] = []
    head_by_id_ko: dict[str, list[int]] = {}

    for hi, h in enumerate(unmatched_head):
        hid = h["id"]
        if hid:
            head_by_id_ko.setdefault(hid, []).append(hi)
        gx0, gy0, gx1, gy1 = _bbox_cells(h["bbox_mm"], bbox_cell, pad=tol_bb)
        gx_span = gx1 - gx0 + 1
        gy_span = gy1 - gy0 + 1
        if gx_span > max_cells or gy_span > max_cells or gx_span * gy_span > max_cells:
            head_wide_ko.append(hi)
        else:
            head_grid_items_ko.append(hi)
            for gx in range(gx0, gx1 + 1):
                for gy in range(gy0, gy1 + 1):
                    head_bbox_ko.setdefault((gx, gy), []).append(hi)

    for bi, b in enumerate(unmatched_base):
        b_id = b["id"]
        cand_his_ko: set[int] = set(head_by_id_ko.get(b_id, ())) if b_id else set()
        if head_bbox_ko:
            gx0, gy0, gx1, gy1 = _bbox_cells(b["bbox_mm"], bbox_cell, pad=tol_bb)
            gx_span = gx1 - gx0 + 1
            gy_span = gy1 - gy0 + 1
            if gx_span > max_cells or gy_span > max_cells or gx_span * gy_span > max_cells:
                cand_his_ko.update(head_grid_items_ko)
            else:
                for gx in range(gx0, gx1 + 1):
                    for gy in range(gy0, gy1 + 1):
                        hits = head_bbox_ko.get((gx, gy))
                        if hits:
                            cand_his_ko.update(hits)
        if head_wide_ko:
            cand_his_ko.update(head_wide_ko)

        for hi in cand_his_ko:
            score, changes = _pair_similarity(kind, b, unmatched_head[hi])
            if score is not None:
                candidate_pairs.append((score, bi, hi, changes))
    return candidate_pairs


def _match_geometry_category(
    base_items: list[dict[str, Any]],
    head_items: list[dict[str, Any]],
    *,
    kind: str,
) -> dict[str, Any]:
    key_fn = {
        "traces": _trace_exact_key,
        "vias": _via_exact_key,
        "pads": _pad_exact_key,
        "pours": _pour_exact_key,
        "keepouts": _keepout_exact_key,
    }[kind]

    # Step 1: exact canonical multiset matching (O(N) via deque)
    head_buckets: dict[tuple[Any, ...], deque[int]] = {}
    for idx, item in enumerate(head_items):
        head_buckets.setdefault(key_fn(item), deque()).append(idx)

    matched_head: set[int] = set()
    unmatched_base: list[dict[str, Any]] = []
    unchanged_count = 0
    for b_item in base_items:
        key = key_fn(b_item)
        bucket = head_buckets.get(key)
        if bucket:
            h_idx = bucket.popleft()
            matched_head.add(h_idx)
            unchanged_count += 1
        else:
            unmatched_base.append(b_item)

    unmatched_head = [item for idx, item in enumerate(head_items) if idx not in matched_head]

    # Step 2: deterministic near-match for modifications (spatially indexed)
    modified: list[dict[str, Any]] = []
    used_b: set[int] = set()
    used_h: set[int] = set()

    candidate_pairs = _candidate_pairs_spatial(kind, unmatched_base, unmatched_head)
    candidate_pairs.sort(key=lambda item: (item[0], item[1], item[2]))
    for _score, bi, hi, changes in candidate_pairs:
        if bi in used_b or hi in used_h:
            continue
        used_b.add(bi)
        used_h.add(hi)
        if not changes:
            # Suppress sub-tolerance no-op near-matches instead of emitting empty-change ECNs.
            unchanged_count += 1
            continue
        b = unmatched_base[bi]
        h = unmatched_head[hi]
        mod_entry: dict[str, Any] = {
            "base": b,
            "head": h,
            "changes": changes,
            "layer": h["layer"],
            "bbox_mm": _union_bbox([b["bbox_mm"], h["bbox_mm"]]) or h["bbox_mm"],
        }
        if "net" in h:
            mod_entry["net"] = h["net"] or b.get("net", "")
        modified.append(mod_entry)

    removed = [b for bi, b in enumerate(unmatched_base) if bi not in used_b]
    added = [h for hi, h in enumerate(unmatched_head) if hi not in used_h]

    return {
        "added": added,
        "removed": removed,
        "modified": modified,
        "unchanged_count": unchanged_count,
    }


def _index_stackup(
    stack: list[dict[str, Any]],
) -> list[tuple[tuple[str, int], int, dict[str, Any]]]:
    counts: dict[str, int] = {}
    entries: list[tuple[tuple[str, int], int, dict[str, Any]]] = []
    for item in stack:
        name = item.get("name") or ""
        if not name:
            continue
        occ = counts.get(name, 0)
        counts[name] = occ + 1
        entries.append(((name, occ), len(entries), item))
    return entries


def _diff_stackup_and_outline(
    base_snapshot: Mapping[str, Any],
    head_snapshot: Mapping[str, Any],
    base_outline: list[list[list[float]]],
    head_outline: list[list[list[float]]],
) -> dict[str, Any]:
    b_entries = _index_stackup(_normalize_stackup(base_snapshot))
    h_entries = _index_stackup(_normalize_stackup(head_snapshot))
    b_map = {key: (idx, item) for key, idx, item in b_entries}
    h_map = {key: (idx, item) for key, idx, item in h_entries}

    added_layers = [
        {**item, "index": idx} for key, idx, item in h_entries if key not in b_map
    ]
    removed_layers = [
        {**item, "index": idx} for key, idx, item in b_entries if key not in h_map
    ]

    common_base = [key for key, _, _ in b_entries if key in h_map]
    common_head = [key for key, _, _ in h_entries if key in b_map]
    rel_b = {key: pos for pos, key in enumerate(common_base)}
    rel_h = {key: pos for pos, key in enumerate(common_head)}

    modified_layers: list[dict[str, Any]] = []
    for key in common_head:
        name, _occ = key
        b_idx, bl = b_map[key]
        h_idx, hl = h_map[key]
        fields: dict[str, dict[str, Any]] = {}
        for fld in ("kind", "thickness_mm", "copper_oz", "er"):
            if bl.get(fld) != hl.get(fld):
                fields[fld] = {"base": bl.get(fld), "head": hl.get(fld)}
        if rel_b[key] != rel_h[key] and b_idx != h_idx:
            fields["index"] = {"base": b_idx, "head": h_idx}
        if fields:
            modified_layers.append({"name": name, "index": h_idx, "fields": fields})

    def _outline_key(
        rings: list[list[list[float]]],
    ) -> tuple[tuple[tuple[float, float], ...], tuple[tuple[tuple[float, float], ...], ...]] | None:
        if not rings:
            return None
        return (
            _canonical_ring_key(rings[0]),
            tuple(sorted(_canonical_ring_key(r) for r in rings[1:])),
        )

    outline_changed = _outline_key(base_outline) != _outline_key(head_outline)
    base_area = _polygon_area(base_outline)
    head_area = _polygon_area(head_outline)
    if base_area > 1e-9:
        area_delta_pct = _q((head_area - base_area) / base_area * 100.0, 3)
    elif head_area > 1e-9:
        area_delta_pct = 100.0
    else:
        area_delta_pct = 0.0

    changed = bool(added_layers or removed_layers or modified_layers or outline_changed)
    return {
        "changed": changed,
        "added_layers": added_layers,
        "removed_layers": removed_layers,
        "modified_layers": modified_layers,
        "outline_changed": outline_changed,
        "area_delta_pct": area_delta_pct,
    }


__all__ = [
    "_canonical_ring_key",
    "_diff_stackup_and_outline",
    "_keepout_exact_key",
    "_match_geometry_category",
    "_pad_exact_key",
    "_pair_similarity",
    "_pour_exact_key",
    "_trace_exact_key",
    "_trace_geom_key",
    "_via_exact_key",
]
