"""Trace-tree, differential coupling and return-path checks in board coordinates."""

from __future__ import annotations

import heapq
import math
import re
from collections import defaultdict
from itertools import pairwise
from statistics import median

import shapely as sh
from shapely.ops import nearest_points

from eprjphys.core.net_classification import is_non_high_speed_net, is_polar_power_bus_net
from eprjphys.solvers.stitch_coverage import pad_shape

SHUNT_CATEGORIES = {"resistor", "capacitor", "diode_esd", "test_point", "inductor_bead"}
_SHUNT = SHUNT_CATEGORIES
_SWITCH = {"active_discrete", "power_switch"}
_POWER_PIN_TYPES = frozenset({"power_in", "power_out"})
_POWER_FILL_AREA_MM2 = 4.0
_EPS = 1e-6
_ARC_COS_MIN = 0.96
_ARC_RADIAL_SIN_MAX = 0.28  # sqrt(1 - 0.96**2)
_ARC_SUB_STEP_MM = 0.1


def name(p):
    return f"{p.refdes}.{p.pin}"


def route_point(layer, xy):
    """Canonical rounded `(layer, x_mm, y_mm)` node key for route graphs."""
    return (layer, round(xy[0], 6), round(xy[1], 6))


_point = route_point


def _tree_with_arcs(ctx, net):
    """Node centreline intersections including tees, contacts and plated transitions."""
    graph = defaultdict(dict)
    arc_edges = set()
    tracks = [
        (t, sh.LineString([t.start_mm, t.end_mm]))
        for t in ctx.board.traces
        if t.net == net and t.width_mm > 0 and t.start_mm != t.end_mm
    ]
    lines = [g for _, g in tracks]
    index = sh.STRtree(lines)
    cuts = [{0.0, g.length} for g in lines]

    def join(a, b, length, width=None, is_arc=False):
        if a != b and (b not in graph[a] or length < graph[a][b][0]):
            graph[a][b] = graph[b][a] = (length, width)
            if is_arc:
                arc_edges.add((a, b))
                arc_edges.add((b, a))
            else:
                arc_edges.discard((a, b))
                arc_edges.discard((b, a))

    for i, (t, line) in enumerate(tracks):
        for j in index.query(line, predicate="intersects"):
            if j <= i or tracks[j][0].layer != t.layer:
                continue
            for xy in sh.get_coordinates(line.intersection(lines[j])):
                p = sh.Point(xy)
                cuts[i].add(line.project(p))
                cuts[j].add(lines[j].project(p))
    # A branch can stop inside the trunk's width without hitting its mathematical axis.
    # Only bridge unmatched ends, never shortcut adjacent bends along a routed path.
    ends = defaultdict(int)
    for trace, line in tracks:
        for xy in line.coords:
            ends[_point(trace.layer, xy)] += 1
    for i, (trace, line) in enumerate(tracks):
        for xy in line.coords:
            u = _point(trace.layer, xy)
            if ends[u] != 1:
                continue
            tip = sh.Point(xy)
            for j in index.query(tip, predicate="dwithin", distance=trace.width_mm / 2):
                other, axis = tracks[j]
                if j == i or other.layer != trace.layer or axis.distance(tip) >= other.width_mm / 2:
                    continue
                pos = axis.project(tip)
                cuts[j].add(pos)
                join(u, _point(trace.layer, axis.interpolate(pos).coords[0]), axis.distance(tip))

    layers = ctx.copper.layers
    contacts = []
    pads = [p for p in ctx.pads if p.net == net]
    for p in pads:
        levels = layers if p.drill_mm and p.plated else [p.layer]
        contacts.append((levels, (p.x_mm, p.y_mm), pad_shape(p)))
    for v in ctx.board.vias:
        if v.net != net or v.is_tht_pad or v.plating_m <= 0 or v.drill_mm <= 0:
            continue
        if v.start_layer not in layers or v.end_layer not in layers:
            continue
        lo, hi = sorted((layers.index(v.start_layer), layers.index(v.end_layer)))
        xy = (v.x_mm, v.y_mm)
        contacts.append((layers[lo : hi + 1], xy, sh.Point(xy).buffer(v.pad_mm / 2)))
    for levels, xy, shape in contacts:
        for low, high in pairwise(levels):
            join(_point(low, xy), _point(high, xy), abs(ctx.copper.z[low] - ctx.copper.z[high]))
        for i in index.query(shape, predicate="intersects"):
            t, g = tracks[i]
            if t.layer not in levels:
                continue
            at = nearest_points(sh.Point(xy), g.intersection(shape))[1]
            cuts[i].add(g.project(at))
            join(_point(t.layer, xy), _point(t.layer, at.coords[0]), sh.Point(xy).distance(at))
    for (t, g), cut in zip(tracks, cuts, strict=True):
        chord_len = g.length
        scale = (t.path_length_mm / chord_len) if chord_len > 0.0 else 1.0
        for start, end in pairwise(sorted(cut)):
            a, b = (_point(t.layer, g.interpolate(s).coords[0]) for s in (start, end))
            join(a, b, (end - start) * scale, t.width_mm, t.is_arc)
    return graph, pads, arc_edges


def route_tree(ctx, net):
    """Node centreline intersections including tees, contacts and plated transitions."""
    graph, pads, _ = _tree_with_arcs(ctx, net)
    return graph, pads


_tree = route_tree


def _distances(graph, starts):
    todo = [(0.0, s) for s in starts]
    heapq.heapify(todo)
    dist = {s: 0.0 for s in starts}
    prev = {}
    while todo:
        cost, u = heapq.heappop(todo)
        if cost > dist[u]:
            continue
        for v, (step, _) in sorted(graph.get(u, {}).items()):
            if cost + step < dist.get(v, math.inf):
                dist[v] = cost + step
                prev[v] = u
                heapq.heappush(todo, (cost + step, v))
    return dist, prev


def _path(prev, end):
    nodes = [end]
    while nodes[-1] in prev:
        nodes.append(prev[nodes[-1]])
    return nodes[::-1]


def _hops(nodes):
    return sum(
        a[0] != b[0] and (i == 0 or nodes[i - 1][0] == a[0])
        for i, (a, b) in enumerate(pairwise(nodes))
    )


def _physical_vias(ctx, net, nodes):
    """Count barrels used for vertical main-path edges, not pads or side tees."""
    layers = ctx.copper.layers
    edges = {
        (u[1:], *sorted((layers.index(u[0]), layers.index(v[0]))))
        for u, v in pairwise(nodes)
        if u[0] != v[0]
    }
    used = set()
    for v in ctx.board.vias:
        if (
            v.net != net
            or v.is_tht_pad
            or v.drill_mm <= 0
            or v.plating_m <= 0
            or v.start_layer not in layers
            or v.end_layer not in layers
        ):
            continue
        xy = (round(v.x_mm, 6), round(v.y_mm, 6))
        lo, hi = sorted((layers.index(v.start_layer), layers.index(v.end_layer)))
        if any(pos == xy and lo <= i < j <= hi for pos, i, j in edges):
            used.add((*xy, lo, hi))
    return [dict(xy_mm=[x, y], layers=[layers[lo], layers[hi]]) for x, y, lo, hi in sorted(used)]


def _contact_intervals(pad, segments, distances):
    """Intervals of routed centreline crossing a land, measured from the selected driver."""
    shape = pad_shape(pad)
    spans = []
    for start, end, _, length, _ in segments:
        if start[0] != pad.layer and not (pad.plated and pad.drill_mm):
            continue
        line = sh.LineString([start[1:], end[1:]])
        cut = line.intersection(shape)
        # A tangency or a side branch cannot establish an inline contact.
        if line.length <= _EPS or cut.length <= _EPS:
            continue
        for part in sh.get_parts(cut):
            if part.length <= _EPS:
                continue
            positions = [
                distances[start] + length * line.project(sh.Point(xy), normalized=True)
                for xy in sh.get_coordinates(part)
            ]
            lo, hi = min(positions), max(positions)
            if spans and lo <= spans[-1][1] + _EPS:
                spans[-1][1] = max(hi, spans[-1][1])
            else:
                spans.append([lo, hi])
    return [[round(a, 6), round(b, 6)] for a, b in spans]


def _trunk(ctx, net, endpoints, stub_limit, through_pads=()):
    g, pads, arc_edges = _tree_with_arcs(ctx, net)
    row = dict(net=net, endpoints=list(endpoints or ()), issues=[], branches=[], status="unchecked")
    if not endpoints or any(sum(name(p) == k for p in pads) != 1 for k in endpoints):
        row["reason"] = "specify unique main terminals with --trunk FROM TO"
        return row, []

    def terminals(p):
        # A JLC Multi-Layer plated pad names a barrel, not a physical layer.
        # Use the existing graph contacts without charging an arbitrary trip
        # through the barrel. Keep explicitly specified copper faces pinned.
        levels = ctx.copper.layers
        if p.layer in levels:
            levels = [p.layer]
        elif not (p.layer == "Multi-Layer" and p.plated and p.drill_mm > 0):
            return []
        return [_point(layer, (p.x_mm, p.y_mm)) for layer in levels]

    starts, targets = [terminals(next(p for p in pads if name(p) == k)) for k in endpoints]
    dist, prev = _distances(g, starts)
    b = min((n for n in targets if n in dist), key=dist.get, default=None)
    if b is None or b in starts:
        row["reason"] = "no trace/via tree between terminals; check pours and contacts"
        return row, []
    main = _path(prev, b)
    segments = [
        (u, v, g[u][v][1], g[u][v][0], (u, v) in arc_edges)
        for u, v in pairwise(main)
        if g[u][v][1]
    ]
    if not segments:
        row["reason"] = "no measured main trace"
        return row, []
    widths = [s[2] for s in segments]
    vias = _physical_vias(ctx, net, main)
    limit = stub_limit if stub_limit is not None else 3 * median(widths)
    row.update(
        length_mm=round(dist[b], 6),
        width_range_mm=[min(widths), max(widths)],
        layer_changes=_hops(main),
        physical_vias=vias,
        via_count=len(vias),
        layer_sequence=[
            s[0][0] for i, s in enumerate(segments) if not i or segments[i - 1][0][0] != s[0][0]
        ],
        stub_limit_mm=limit,
        status="pass",
    )
    from_driver = dist
    dist, prev = _distances(g, main)
    for p in sorted(pads, key=lambda p: (name(p), p.x_mm, p.y_mm)):
        if name(p) in endpoints:
            continue
        u = min((n for n in terminals(p) if n in dist), key=dist.get, default=None)
        found = u is not None
        branch = _path(prev, u) if found else []
        length = dist.get(u)
        # A main trace traversing the pad itself has no side stub.
        if found and any(
            (x[0] == p.layer or p.plated and p.drill_mm)
            and sh.LineString([x[1:], y[1:]]).intersects(pad_shape(p))
            for x, y, *_ in segments
        ):
            length = 0.0
        split = branch[0] if found else None
        planar = sum(g[x][y][0] for x, y in pairwise(branch) if x[0] == y[0]) if length else 0.0
        row["branches"].append(
            dict(
                pad=name(p),
                stub_mm=round(length, 6) if found else None,
                planar_mm=round(planar, 6) if found else None,
                split=split,
                layer_changes=_hops(branch),
            )
        )
        if name(p) in through_pads:
            row["branches"][-1]["main_intervals_mm"] = (
                _contact_intervals(p, segments, from_driver) if found else []
            )
        if not found:
            row["status"] = "unchecked"
            row["issues"].append("unresolved/" + name(p))
        elif length > limit + _EPS:
            row["issues"].append("stub/" + name(p))
    row["max_stub_mm"] = max((r["stub_mm"] or 0 for r in row["branches"]), default=0.0)
    row["dangling"] = [
        n
        for n in sorted(g)
        if len(g[n]) == 1
        and n in dist
        and not any(
            n in terminals(p)
            or (
                (p.layer == n[0] or p.plated and p.drill_mm)
                and pad_shape(p).covers(sh.Point(n[1:]))
            )
            for p in pads
        )
    ]
    if row["dangling"]:
        row["issues"].append("open_end")
    if row["issues"] and row["status"] == "pass":
        row["status"] = "review"
    return row, segments


def _seg_parts(seg):
    u, v, w = seg[0], seg[1], seg[2]
    chord = math.dist(u[1:], v[1:])
    path_len = seg[3] if len(seg) > 3 else chord
    is_arc = bool(seg[4]) if len(seg) > 4 else False
    return u, v, w, chord, path_len, is_arc


def _parallel(seg, others):
    """Tangential intervals of parallel straight segments or concentric arc chords on one layer."""
    u, v, w, length, _, is_arc = _seg_parts(seg)
    if length <= _EPS:
        return
    dx, dy = (v[1] - u[1]) / length, (v[2] - u[2]) / length
    if is_arc:
        aligned = []
        for other in others:
            x, y, width, o_chord, _, _ = _seg_parts(other)
            if x[0] != u[0] or o_chord <= _EPS:
                continue
            vx, vy = y[1] - x[1], y[2] - x[2]
            if abs(dx * vx + dy * vy) < _ARC_COS_MIN * o_chord:
                continue
            aligned.append((x[1], x[2], vx, vy, o_chord * o_chord, width))
        if not aligned:
            return
        n_sub = max(1, int(math.ceil(length / _ARC_SUB_STEP_MM - 1e-9)))
        for k in range(n_sub):
            lo = length * k / n_sub
            hi = length * (k + 1) / n_sub
            mid_t = 0.5 * (lo + hi)
            px = u[1] + dx * mid_t
            py = u[2] + dy * mid_t
            best_by_width: dict[float, float] = {}
            for x0, y0, vx, vy, len2, width in aligned:
                s = max(0.0, min(1.0, ((px - x0) * vx + (py - y0) * vy) / len2))
                rx = (x0 + s * vx) - px
                ry = (y0 + s * vy) - py
                dist = math.hypot(rx, ry)
                if dist > _EPS and abs(rx * dx + ry * dy) > _ARC_RADIAL_SIN_MAX * dist:
                    continue
                prev = best_by_width.get(width)
                if prev is None or dist < prev:
                    best_by_width[width] = dist
            for width, dist in sorted(best_by_width.items()):
                yield lo, hi, dist - (w + width) / 2, width
        return

    for other in others:
        x, y, width, _, _, _ = _seg_parts(other)
        if x[0] != u[0]:
            continue
        if abs((y[1] - x[1]) * dy - (y[2] - x[2]) * dx) > _EPS:
            continue
        lo, hi = sorted((pt[1] - u[1]) * dx + (pt[2] - u[2]) * dy for pt in [x, y])
        gap = abs((x[1] - u[1]) * dy - (x[2] - u[2]) * dx) - (w + width) / 2
        if min(hi, length) > max(0.0, lo) + _EPS:
            yield max(0.0, lo), min(length, hi), gap, width


def _coupling(side, other, target):
    total = coupled = run = worst = 0.0
    start = where = None
    spans = [list(_parallel(s, other)) for s in side]
    nominal = median(s[2] for s in side)
    bins = defaultdict(float)
    for seg, rows in zip(side, spans, strict=True):
        _, _, _, chord, path_len, _ = _seg_parts(seg)
        scale = (path_len / chord) if chord > _EPS else 1.0
        for a, b, gap, _ in rows:
            if -_EPS <= gap <= 4 * nominal:
                bins[round(gap, 4)] += (b - a) * scale
    gap = (
        target if target is not None else (min(bins, key=lambda k: (-bins[k], k)) if bins else None)
    )
    tolerance = max(_EPS, nominal * 0.1)
    for seg, rows in zip(side, spans, strict=True):
        a, b, width, length, path_len, _ = _seg_parts(seg)
        if length <= _EPS:
            continue
        scale = path_len / length
        matches = sorted(
            (lo, hi)
            for lo, hi, g, w in rows
            if gap is not None and abs(g - gap) <= tolerance and abs(w - width) < _EPS
        )
        pos = 0.0
        for lo, hi in [*matches, (length, length)]:
            if lo > pos + _EPS:
                if not run:
                    start = _point(a[0], [a[i] + (b[i] - a[i]) * pos / length for i in [1, 2]])
                run += (lo - pos) * scale
                if run > worst:
                    worst, where = run, start
            if hi > max(lo, pos) + _EPS:
                coupled += (hi - max(lo, pos)) * scale
                run = 0.0
            pos = max(pos, hi)
        total += path_len
    return dict(
        edge_gap_mm=gap,
        gap_tolerance_mm=tolerance,
        trace_mm=round(total, 6),
        coupled_mm=round(coupled, 6),
        uncoupled_mm=round(total - coupled, 6),
        longest_uncoupled_mm=round(worst, 6),
        start=where,
    )


def _crossings(ctx, signals):
    """Check actual intermediate ground fill for full-width trace overlaps."""
    if not signals:
        return []
    layers = ctx.copper.layers
    routed = defaultdict(list)
    for t in ctx.board.traces:
        if t.layer in layers and t.width_mm > 0 and t.net not in ctx.grounds:
            routed[t.net, layers.index(t.layer)].append(
                sh.LineString([t.start_mm, t.end_mm]).buffer(t.width_mm / 2)
            )
    metal = {key: sh.union_all(items) for key, items in routed.items()}
    ground = {}
    rows = []
    for (net, i), s in sorted(metal.items()):
        if net not in signals:
            continue
        for (other, j), line in sorted(metal.items()):
            if i == j or other == net or (other in signals and i > j) or not s.intersects(line):
                continue
            overlap = s.intersection(line)
            if overlap.area <= 1e-10:
                continue
            best = overlap
            plane = None
            for k in range(min(i, j) + 1, max(i, j)):
                for ref in sorted(ctx.grounds):
                    if (ref, k) not in ground:
                        ground[ref, k] = ctx.copper.plane(ref, layers[k])
                    missing = overlap.difference(ground[ref, k])
                    if missing.area < best.area:
                        plane, best = [ref, layers[k]], missing
            rows.append(
                dict(
                    net=net,
                    other=other,
                    layers=[layers[i], layers[j]],
                    reference=plane,
                    overlap_mm2=round(overlap.area, 10),
                    uncovered_mm2=round(best.area, 10),
                    bounds_mm=list(best.bounds) if not best.is_empty else [],
                    status="review" if best.area > 1e-10 else "covered",
                )
            )
    return rows


def _power_pin_nets(ctx):
    out = set()
    for p in ctx.pads:
        if not p.net:
            continue
        pin = ctx.pin.get((p.refdes, p.pin))
        if pin and (pin.electrical_type or "").lower() in _POWER_PIN_TYPES:
            out.add(p.net)
    return out


def _fill_area_mm2(ctx, net):
    ub = sum(ctx.copper._raw_fill_area_ub.get((net, layer), 0.0) for layer in ctx.copper.layers)
    if ub < _POWER_FILL_AREA_MM2:
        return 0.0
    return sum(
        ctx.copper.plane(net, layer).area
        for layer in ctx.copper.layers
        if (net, layer) in ctx.copper._raw_fills
    )


def _non_shunt_refs(ctx, net):
    return {
        p.refdes
        for p in ctx.pads
        if p.net == net and p.refdes in ctx.parts and ctx.parts[p.refdes].kind not in _SHUNT
    }


def _pairs(ctx, power_nets=None):
    groups = defaultdict(lambda: defaultdict(set))
    excluded = ctx.grounds | ctx.rails | _power_pin_nets(ctx) | set(power_nets or ())
    eligible = {
        n
        for n in ctx.copper.nets - excluded
        if not is_non_high_speed_net(n, has_complementary_mate=True)
        and not is_polar_power_bus_net(n)
    }

    def add(prefix, n, net):
        m = re.fullmatch(r"(.+?)([+-]|[_./][PN])([0-9]*)", n, re.I)
        if not m:
            m = re.fullmatch(
                r"(.+(?:TX|RX|CLK|DATA|DQS|USB|LAN|DIN|OUT)|TX|RX|CLK|DQS|DATA)([PN])([0-9]*)",
                n,
                re.I,
            )
        if m:
            groups[prefix, m[1].upper(), m[3]][m[2][-1].upper() in ("P", "+")].add(net)

    for n in sorted(eligible):
        add(None, n, n)
    for p in ctx.pads:
        if p.net in eligible:
            add(p.refdes, ctx.function(p), p.net)
    large_fills = {}
    non_shunt = {}

    def has_large_fill(net):
        if net not in large_fills:
            large_fills[net] = _fill_area_mm2(ctx, net) >= _POWER_FILL_AREA_MM2
        return large_fills[net]

    def refs_for(net):
        if net not in non_shunt:
            non_shunt[net] = _non_shunt_refs(ctx, net)
        return non_shunt[net]

    result = []
    for g in groups.values():
        if not (len(g) == 2 and len(g[True]) == len(g[False]) == 1 and g[True] != g[False]):
            continue
        pos, neg = next(iter(g[True])), next(iter(g[False]))
        if has_large_fill(pos) or has_large_fill(neg):
            continue
        refs_pos, refs_neg = refs_for(pos), refs_for(neg)
        if refs_pos and refs_neg and not (refs_pos & refs_neg):
            continue
        result.append((pos, neg))
    return result


def _drivers(ctx):
    """Find a three-terminal switch driven directly or through a series network.
    A common source/driver net is required; ambiguous switch pinouts stay explicit.
    """
    seen = set()
    for ref, dev in sorted(ctx.parts.items()):
        if dev.kind not in _SWITCH:
            continue
        pads = ctx.pads_for(ref)
        nets = {p.net for p in pads}
        if len(nets) != 3:
            continue
        for gate in sorted(nets - ctx.grounds - ctx.rails):
            candidates = {gate}
            for part in ctx.attached[gate]:
                if part.kind in {"resistor", "diode_esd"}:
                    candidates.update(p.net for p in ctx.pads_for(part.ref) if p.net not in nets)
            for drive in sorted(candidates - ctx.grounds - ctx.rails):
                for ic in ctx.attached[drive]:
                    if ic.ref == ref or ic.kind in _SHUNT | _SWITCH | {"connector"}:
                        continue
                    common = {p.net for p in ctx.pads_for(ic.ref)} & (nets - {gate})
                    sources = {
                        p.net for p in pads if ctx.function(p) in {"S", "SOURCE", "E", "EMITTER"}
                    }
                    if sources:
                        common &= sources
                    elif len(common) > 1 and len(common & ctx.grounds) == 1 and drive != gate:
                        # A grounded device with a switched drain can share both nets
                        # with the driver. Keep this inference visible for review.
                        common &= ctx.grounds
                    if len(common) != 1 or (
                        drive == gate
                        and not sources
                        and not any(
                            ctx.function(p) in {"G", "GATE", "B", "BASE"}
                            for p in ctx.pads_for(ref, gate)
                        )
                    ):
                        continue
                    ret = next(iter(common))
                    if ret == drive:
                        continue
                    # Exclude drain snubbers without an identified gate or a
                    # gate-like two-terminal series link to an output.
                    if drive != gate and not any(
                        part.kind == "resistor"
                        and any(p.net == drive for p in ctx.pads_for(part.ref))
                        for part in ctx.attached[gate]
                    ):
                        continue
                    if (ref, ic.ref, ret, gate, drive) in seen:
                        continue
                    seen.add((ref, ic.ref, ret, gate, drive))
                    yield (sorted({gate, drive}), ret, ref, ic.ref)


def _return(ctx, signals, ret, ref, driver, limit):
    signal = sh.union_all(
        [ctx.copper.solid(n, layer) for n in signals for layer in ctx.copper.layers]
    )
    row = dict(signals=signals, reference=ret, switch=ref, driver=driver, status="unchecked")
    if signal.is_empty or ret not in ctx.copper.nets:
        return dict(row, reason="missing signal or return")
    anchors = ctx.pads_for(ref, ret) if ref else []
    if ref and (
        not anchors
        or not any(ctx.copper.route_exact(a, b) for a in anchors for b in ctx.pads_for(driver, ret))
    ):
        return dict(row, reason="unverified driver to source path")
    pieces = {}
    source = set()
    for layer in ctx.copper.layers:
        for island in sh.get_parts(ctx.copper.solid(ret, layer)):
            key = len(pieces)
            pieces[key] = (layer, island)
            if not anchors or any(
                (p.layer == layer or p.plated and p.drill_mm)
                and pad_shape(p).intersection(island).area > 0
                for p in anchors
            ):
                source.add(key)
    if pieces:
        layers = ctx.copper.layers
        graph = defaultdict(set)
        for v in ctx.board.vias:
            if (
                v.net != ret
                or v.plating_m <= 0
                or v.drill_mm <= 0
                or v.start_layer not in layers
                or v.end_layer not in layers
            ):
                continue
            lo, hi = sorted((layers.index(v.start_layer), layers.index(v.end_layer)))
            pt = sh.Point(v.x_mm, v.y_mm)
            connected = {
                k
                for k, (layer, g) in pieces.items()
                if lo <= layers.index(layer) <= hi and g.covers(pt)
            }
            for k in connected:
                graph[k].update(connected)
        for p in ctx.pads:
            if p.net == ret and p.plated and p.drill_mm > 0:
                lands = {k for k, (_, g) in pieces.items() if g.intersection(pad_shape(p)).area > 0}
                for k in lands:
                    graph[k].update(lands)
        # An explicit reference without a source must not stitch unrelated
        # islands together in projection. Select one connected component.
        if not anchors:
            groups = []
            unseen = set(pieces)
            while unseen:
                group = {min(unseen)}
                stack = list(group)
                while stack:
                    visit = graph[stack.pop()] - group
                    stack.extend(visit)
                    group.update(visit)
                groups.append(group)
                unseen.difference_update(group)

            def rank(group):
                contacts = sum(
                    any(
                        (p.layer == pieces[k][0] or (p.plated and p.drill_mm))
                        and pad_shape(p).intersects(pieces[k][1])
                        for k in group
                    )
                    for p in ctx.pads
                    if p.net == ret
                )
                return contacts, sum(pieces[k][1].area for k in group), -min(group)

            source = max(groups, key=rank)
            row["reference_components"] = len(groups)
            row["reference_contacts"] = rank(source)[0]
        todo = list(source)
        while todo:
            peers = graph[todo.pop()] - source
            source.update(peers)
            todo.extend(peers)
    reference = sh.union_all([pieces[k][1] for k in sorted(source)])
    if reference.is_empty:
        return dict(row, reason="no projected return copper")
    lo = 0.0
    hi = 1.0
    while not reference.buffer(hi).covers(signal):
        hi *= 2
    for _ in range(17):
        mid = (hi + lo) / 2
        if reference.buffer(mid, quad_segs=32).covers(signal):
            hi = mid
        else:
            lo = mid
    residual = signal.difference(reference.buffer(max(0.0, lo - 1e-5), quad_segs=32))
    witness = list(residual.representative_point().coords[0]) if not residual.is_empty else None
    if limit is None and anchors:
        limit = max(
            math.hypot(p.x_mm - q.x_mm, p.y_mm - q.y_mm)
            for p in anchors
            for q in ctx.pads_for(ref)
            if q.net in signals
        )
    return dict(
        row,
        max_gap_mm=round(hi, 5),
        witness_mm=witness,
        reference_mm=list(nearest_points(sh.Point(witness), reference)[1].coords[0])
        if witness
        else None,
        limit_mm=limit,
        status="review"
        if limit is None or lo > limit or row.get("reference_components", 1) > 1
        else "pass",
        gap_exceeded=limit is not None and lo > limit,
        scope="Projected source-connected layer islands"
        if anchors
        else "Geometric projection only",
    )


def evaluate(
    ctx,
    *,
    pairs=(),
    trunks=(),
    through_pads=(),
    returns=(),
    gap=None,
    unpaired=None,
    stub=None,
    return_gap=None,
    balanced_vias=False,
    max_vias=None,
    max_skew=None,
    search_clearance=None,
    power_nets=None,
):
    if max_vias is not None and (type(max_vias) is not int or max_vias < 0):
        raise ValueError("pair via budget must be a nonnegative integer")
    for v in (gap, unpaired, stub, return_gap, max_skew, search_clearance):
        if v is not None and (not math.isfinite(v) or v <= 0):
            raise ValueError("route constraints require positive finite millimetres")
    by_name = defaultdict(list)
    for p in ctx.pads:
        by_name[name(p)].append(p)
    ends = {}
    for a, b in trunks:
        if (
            a == b
            or any(len(by_name[k]) != 1 for k in [a, b])
            or by_name[a][0].net != by_name[b][0].net
        ):
            raise ValueError("trunk requires two distinct unique pads on one net")
        net = by_name[a][0].net
        if net in ends:
            raise ValueError("only one main path per net")
        ends[net] = (a, b)
    auto = set(_pairs(ctx, power_nets=power_nets))
    selected = {tuple(row) for row in pairs}
    if any(a == b or a not in ctx.copper.nets or b not in ctx.copper.nets for a, b in selected):
        raise ValueError("expected two distinct routed pair nets")
    pairs = sorted(selected | {x for x in auto if x[::-1] not in selected})
    for a, b in pairs:
        for net in [a, b]:
            if net in ends:
                continue
            candidates = sorted(
                name(p)
                for p in ctx.pads
                if p.net == net and getattr(ctx.parts.get(p.refdes), "kind", "") not in _SHUNT
            )
            ends[net] = candidates if len(candidates) == 2 else None
    report = dict(trunks=[], pairs=[], crossings=[], returns=[])
    segments = {}
    for net, terminals in sorted(ends.items()):
        row, segments[net] = _trunk(ctx, net, terminals, stub, through_pads)
        report["trunks"].append(row)
    by_net = {r["net"]: r for r in report["trunks"]}
    for a, b in pairs:
        p, n = segments[a], segments[b]
        if not p or not n:
            report["pairs"].append(dict(nets=[a, b], status="unchecked"))
            continue
        limit = unpaired if unpaired is not None else 5 * median(t[2] for t in p + n)
        legs = [_coupling(p, n, gap), _coupling(n, p, gap)]
        issues = []
        counts = [by_net[n]["via_count"] for n in (a, b)]
        skew = abs(by_net[a]["length_mm"] - by_net[b]["length_mm"])
        if counts[0] != counts[1]:
            issues.append("via_imbalance")
        if max_vias is not None and max(counts) > max_vias:
            issues.append("via_budget")
        if max_skew is not None and skew > max_skew + _EPS:
            issues.append("skew")
        if any(r["longest_uncoupled_mm"] > limit + _EPS for r in legs):
            issues.append("separation")
        if by_net[a]["layer_changes"] != by_net[b]["layer_changes"]:
            issues.append("transitions")
        if {s[0][0] for s in p} != {s[0][0] for s in n}:
            issues.append("layers")
        if by_net[a]["width_range_mm"] != by_net[b]["width_range_mm"]:
            issues.append("width")
        report["pairs"].append(
            dict(
                nets=[a, b],
                legs=legs,
                via_counts=counts,
                via_imbalance=abs(counts[0] - counts[1]),
                worst_stub_mm=max(by_net[n]["max_stub_mm"] for n in (a, b)),
                hard_issues=[
                    k
                    for k in issues
                    if k in {"skew", "via_budget"}
                    or (k == "via_imbalance" and balanced_vias)
                    or (k == "separation" and unpaired is not None)
                ],
                limit_mm=limit,
                skew_mm=round(abs(by_net[a]["length_mm"] - by_net[b]["length_mm"]), 6),
                issues=issues,
                status="review" if issues else "pass",
            )
        )
    report["crossings"] = _crossings(ctx, set(ends))
    for signals, ret, ref, driver in _drivers(ctx):
        report["returns"].append(_return(ctx, signals, ret, ref, driver, return_gap))
    for signal, ret in returns:
        if signal == ret or signal not in ctx.copper.nets or ret not in ctx.copper.nets:
            raise ValueError("expected existing, distinct signal and return nets")
        report["returns"].append(_return(ctx, [signal], ret, None, None, return_gap))
    report["scope"] = (
        "Trace centreline tree with plated spans. Automatic thresholds are review heuristics. "
        "Coordinates mm, Y up. Fill coverage is geometric, not a return impedance model."
    )
    return report
