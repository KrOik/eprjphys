"""Bounded pair and source-return route exploration, without changing the board."""

from __future__ import annotations

import math
from collections import Counter
from itertools import pairwise
from statistics import median

import shapely as sh
from shapely.ops import nearest_points

from .route_grid import LocalGrid
from .route_quality import _coupling, name
from .stitch_coverage import pad_shape


def _xy(p):
    return p.x_mm, p.y_mm


def _levels(ctx, p):
    return set(ctx.copper.layers) if p.drill_mm and p.plated else {p.layer}


def _outline(board):
    if board.outline and board.outline.exterior_mm:
        body = sh.Polygon(board.outline.exterior_mm, board.outline.cutouts_mm)
        if body.is_valid and not body.is_empty:
            return body
    return None


def _obstacles(ctx, layer, omit):
    """Retain pads and keepouts. Repourable planes are evaluated only after refill."""
    stack = ctx.copper.layers
    items = [
        (t.net, sh.LineString([t.start_mm, t.end_mm]).buffer(t.width_mm / 2))
        for t in ctx.board.traces
        if t.layer == layer and t.net not in omit and t.width_mm > 0
    ]
    items.extend(
        (p.net, pad_shape(p)) for p in ctx.board.pads if layer in _levels(ctx, p) or p.drill_mm
    )
    for v in ctx.board.vias:
        if v.is_tht_pad or v.start_layer not in stack or v.end_layer not in stack:
            continue
        lo, hi = sorted((stack.index(v.start_layer), stack.index(v.end_layer)))
        if lo <= stack.index(layer) <= hi:
            items.append((v.net, sh.Point(v.x_mm, v.y_mm).buffer(v.pad_mm / 2)))
    items.extend(
        (None, sh.Polygon(k.exterior_mm))
        for k in ctx.board.keepouts
        if k.layer in (layer, "*.Cu") and (not k.prohibit_types or "TRACKS" in k.prohibit_types)
    )
    return sh.STRtree([g for _, g in items]), [n for n, _ in items]


def _blocked(centres, net, radius, obs, boundary):
    tree, names = obs
    hits = {
        names[i] or "<keepout or netless>"
        for i in tree.query(centres, predicate="dwithin", distance=max(0.0, radius - 1e-7))
        if names[i] != net
    }
    if boundary is not None and not boundary.covers(centres.buffer(radius)):
        hits.add("<edge>")
    return sorted(hits)


def _tidy(points):
    result = []
    for x, y in points:
        q = round(x, 6), round(y, 6)
        if not result or result[-1] != q:
            result.append(q)
    return result


def _bend(a, b, first):
    # Octilinear fanout. Starting from the other end reverses the bend order.
    if not first:
        return _bend(b, a, True)[::-1]
    x, y = b[0] - a[0], b[1] - a[1]
    diag = min(abs(x), abs(y))
    return _tidy([a, (a[0] + math.copysign(diag, x), a[1] + math.copysign(diag, y)), b])


def _tracks(ends, axis, mid, offset, pitch, trim, bend):
    paths = []
    for i, (a, b) in enumerate(ends):
        y = mid + offset * (i - 0.5) * pitch
        left = (a[axis] + (b[axis] - a[axis]) * trim, y)
        right = (b[axis] + (a[axis] - b[axis]) * trim, y)
        if axis:
            left, right = left[::-1], right[::-1]
        paths.append(_tidy(_bend(a, left, bend) + _bend(right, b, not bend)))
    return paths


def _grid_bends(grid, path):
    if not path:
        return []
    return _tidy(_bend(grid.ends[0], path[0], True) + path + _bend(path[-1], grid.ends[1], False))


def _pair_trials(layer, ends, data, lookup, widths, nets, obs, clearance, pitch, boundary):
    for axis in (0, 1):
        midpoints = [sum(e[i][1 - axis] for e in ends) / 2 for i in (0, 1)]
        centre = sum(midpoints) / 2
        if min(abs(a[axis] - b[axis]) for a, b in ends) < pitch:
            continue
        for mid in sorted({centre + i * pitch for i in range(-3, 4)} | set(midpoints)):
            for sign in (-1, 1):
                for trim in (0.15, 0.3):
                    for bend in (True, False):
                        yield _tracks(ends, axis, mid, sign, pitch, trim, bend)
    grids = [LocalGrid(e, w, clearance) for e, w in zip(ends, widths, strict=True)]
    masks = [
        grid.free(obs, n, w / 2 + clearance, boundary)
        for grid, n, w in zip(grids, nets, widths, strict=True)
    ]
    for i in (0, 1):
        other = 1 - i
        goals = [None]
        branches = sorted(data[i]["branches"], key=lambda t: -(t.get("stub_mm") or 0))
        for t in branches:
            p = lookup[t["pad"]]
            if (layer == p.layer or p.drill_mm and p.plated) and t.get("stub_mm"):
                goals.append(_xy(p))
                break
        for target in goals:
            first = _grid_bends(grids[i], grids[i].solve(masks[i], through=target))
            if len(first) < 2:
                continue
            mate = _grid_bends(
                grids[other],
                grids[other].solve(masks[other], follow=sh.LineString(first), pitch=pitch),
            )
            if len(mate) > 1:
                yield [first, mate] if i == 0 else [mate, first]


def _joint(ctx, pair, trunks, routing, boundary):
    nets = pair["nets"]
    data = [trunks[n] for n in nets]
    out = dict(nets=nets, candidates=[], tested=0, conflicts={})
    lookup = {name(p): p for p in ctx.pads if p.net in nets}
    if any(len(t["endpoints"]) != 2 or "width_range_mm" not in t for t in data):
        return dict(out, reason="unresolved main path")
    terminals = [[lookup[k] for k in t["endpoints"]] for t in data]
    if terminals[1][0].refdes == terminals[0][-1].refdes:
        terminals[1].reverse()
    levels = set.intersection(*(_levels(ctx, p) for side in terminals for p in side))
    if not levels:
        return dict(out, reason="no common surface for a zero-via trunk")
    ends = [[_xy(p) for p in side] for side in terminals]
    widths = [r["width_range_mm"][0] for r in data]
    floor = getattr(ctx.board.design_rules, "min_clearance_mm", None)
    rule = routing.get("gap") or next(
        (v["edge_gap_mm"] for v in pair["legs"] if v.get("edge_gap_mm")), None
    )
    gap = rule or max(widths)
    clearance = max(floor or 0.0, routing.get("search_clearance") or min(gap, min(widths)))
    pitch = sum(widths) / 2 + gap
    out.update(widths_mm=widths, nominal_gap_mm=gap, obstacle_clearance_mm=clearance)
    if clearance > gap + 1e-6:
        return dict(out, reason="pair spacing below manufacturing floor")
    candidates = []
    blockers = Counter()
    visited = set()
    for layer in sorted(levels):
        obs = _obstacles(ctx, layer, nets)
        for paths in _pair_trials(
            layer, ends, data, lookup, widths, nets, obs, clearance, pitch, boundary
        ):
            k = layer, tuple(map(tuple, paths))
            if k in visited or any(len(r) < 2 for r in paths):
                continue
            visited.add(k)
            out["tested"] += 1
            lines = [sh.LineString(p) for p in paths]
            if not all(g.is_simple for g in lines) or lines[0].distance(lines[1]) < pitch - 2e-6:
                blockers["<pair spacing>"] += 1
                continue
            errors = set()
            for line, net, w in zip(lines, nets, widths, strict=True):
                errors.update(_blocked(line, net, clearance + w / 2, obs, boundary))
            if errors:
                blockers.update(sorted(errors))
                continue
            stubs = []
            for leg, t in enumerate(data):
                for entry in t["branches"]:
                    p = lookup[entry["pad"]]
                    land = pad_shape(p)
                    if layer in _levels(ctx, p) and lines[leg].intersects(land):
                        continue
                    pt = sh.Point(_xy(p))
                    target = nearest_points(pt, lines[leg])[1]
                    # This is a lower bound; the branch itself must still be routed.
                    z = (
                        0
                        if layer in _levels(ctx, p)
                        else abs(ctx.copper.z[p.layer] - ctx.copper.z[layer])
                    )
                    stubs.append(
                        dict(
                            pad=entry["pad"],
                            split_mm=list(target.coords[0]),
                            minimum_mm=round(pt.distance(target) + z, 6),
                            needs_via=bool(z),
                        )
                    )
            pieces = [
                [((layer, *a), (layer, *b), w) for a, b in pairwise(path)]
                for path, w in zip(paths, widths, strict=True)
            ]
            breaks = max(
                _coupling(pieces[i], pieces[1 - i], gap)["longest_uncoupled_mm"] for i in (0, 1)
            )
            skew = round(abs(lines[0].length - lines[1].length), 6)
            worst = max((s["minimum_mm"] for s in stubs), default=0.0)
            if (
                (routing.get("stub") and worst > routing["stub"] + 1e-6)
                or (routing.get("unpaired") and breaks > routing["unpaired"] + 1e-6)
                or (routing.get("max_skew") and skew > routing["max_skew"] + 1e-6)
            ):
                blockers["<explicit budget>"] += 1
                continue
            candidates.append(
                dict(
                    layer=layer,
                    paths_mm=paths,
                    via_counts=[0, 0],
                    skew_mm=skew,
                    max_stub_lower_bound_mm=worst,
                    worst_uncoupled_mm=breaks,
                    branches=stubs,
                )
            )
    candidates.sort(
        key=lambda r: (
            max(r["max_stub_lower_bound_mm"], r["worst_uncoupled_mm"]),
            r["skew_mm"],
            sum(b["needs_via"] for b in r["branches"]),
        )
    )
    out.update(
        candidates=candidates[:3],
        conflicts=dict(blockers.most_common(6)),
        feasible_trunks=len(candidates),
    )
    if not candidates:
        out["reason"] = (
            "no clear paired trunk sampled, move obstructing components or reserve a common layer"
        )
    return out


def _return_search(ctx, row, boundary, routing):
    net = row["reference"]
    info = dict(reference=net, switch=row["switch"], driver=row["driver"], tested=0, candidates=[])
    a = ctx.pads_for(row["switch"], net)
    b = ctx.pads_for(row["driver"], net)
    width = median(
        [t.width_mm for t in ctx.board.traces if t.net in row["signals"] and t.width_mm > 0]
        or [min(p.width_mm for p in a + b)]
    )
    clearance = max(
        getattr(ctx.board.design_rules, "min_clearance_mm", None) or 0,
        routing.get("search_clearance")
        or min((t.width_mm for t in ctx.board.traces if t.width_mm > 0), default=width),
    )
    width = max(width, getattr(ctx.board.design_rules, "min_trace_width_mm", None) or 0.0)
    info.update(width_mm=width, obstacle_clearance_mm=clearance)
    signal = sh.union_all(
        [ctx.copper.solid(n, layer) for n in row["signals"] for layer in ctx.copper.layers]
    )
    witness = row["witness_mm"]
    opts = []
    blockers = Counter()
    cache = {}
    for start in a:
        for end in b:
            for layer in sorted(_levels(ctx, start) & _levels(ctx, end)):
                if layer not in cache:
                    cache[layer] = _obstacles(ctx, layer, [net])
                x, y = _xy(start), _xy(end)
                points = [x, tuple((u + v) / 2 for u, v in zip(x, y, strict=True))]
                points.extend(
                    (witness[0] + i * width, witness[1] + j * width)
                    for i, j in [
                        (0, 0),
                        (2, 0),
                        (-2, 0),
                        (0, 2),
                        (0, -2),
                        (4, 0),
                        (-4, 0),
                        (0, 4),
                        (0, -4),
                    ]
                )
                routes = [
                    _tidy(_bend(x, mid, bend) + _bend(mid, y, not bend))
                    for mid in points
                    for bend in (True, False)
                ]
                grid = LocalGrid([x, y], width, clearance)
                mask = grid.free(cache[layer], net, width / 2 + clearance, boundary)
                for goal in [None, witness, points[1]]:
                    routes.append(_grid_bends(grid, grid.solve(mask, through=goal)))
                for route in routes:
                    if len(route) < 2:
                        continue
                    line = sh.LineString(route)
                    info["tested"] += 1
                    if not line.is_simple:
                        continue
                    hits = _blocked(line, net, width / 2 + clearance, cache[layer], boundary)
                    if hits:
                        blockers.update(hits)
                        continue
                    # Evaluate this continuous replacement alone; don't take credit
                    # for copper that might disappear with the old route.
                    g = sh.union_all([line.buffer(width / 2), pad_shape(start), pad_shape(end)])
                    lo, hi = 0.0, row["max_gap_mm"]
                    if not g.buffer(hi, quad_segs=32).covers(signal):
                        continue
                    for _ in range(13):
                        d = (lo + hi) / 2
                        if g.buffer(d, quad_segs=32).covers(signal):
                            hi = d
                        else:
                            lo = d
                    if hi >= row["max_gap_mm"] - 1e-5:
                        continue
                    candidate = dict(
                        layer=layer,
                        start=name(start),
                        end=name(end),
                        path_mm=route,
                        predicted_gap_mm=round(hi, 6),
                        length_mm=round(line.length, 6),
                        within_target=hi <= row["limit_mm"]
                        if row["limit_mm"] is not None
                        else None,
                    )
                    if candidate not in opts:
                        opts.append(candidate)
    opts.sort(key=lambda o: (o["predicted_gap_mm"], o["length_mm"]))
    info.update(candidates=opts[:3], conflicts=dict(blockers.most_common(6)))
    if not opts:
        info["reason"] = (
            "no continuous improvement sampled, inspect blockers and endpoint positions"
        )
    return info


def search(ctx, quality, routing):
    boundary = _outline(ctx.board)
    trunks = {t["net"]: t for t in quality["trunks"]}
    pairs = [
        _joint(ctx, p, trunks, routing, boundary)
        for p in quality["pairs"]
        if p["status"] == "review" or any(trunks[n]["status"] == "review" for n in p["nets"])
    ]
    returns = [
        _return_search(ctx, r, boundary, routing)
        for r in quality["returns"]
        if r.get("switch") and r.get("driver") and r.get("witness_mm") and r["status"] == "review"
    ]
    return dict(
        pair_search=pairs,
        return_search=returns,
        has_board_outline=boundary is not None,
        routing_scope="Read-only octilinear trials, Y-up mm. Fixed pads, tracks and vias. "
        "Branch estimates are lower bounds. Refill and check loops, impedance, current and DRC.",
    )
