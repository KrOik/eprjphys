"""Conditional parallel and layer-changing paths. Never issue thermal signoff."""

from __future__ import annotations

import math
from collections import defaultdict, deque

import shapely as sh

from eprjphys.solvers.analytical import ipc2152_approx_current_a
from eprjphys.solvers.stitch_coverage import pad_shape


def drilled(atlas, board, net, layer):
    levels = {name: i for i, name in enumerate(atlas.layers)}
    copper = atlas.solid(net, layer)
    holes = []
    for v in board.vias:
        first, last = sorted((levels.get(v.start_layer, -1), levels.get(v.end_layer, math.inf)))
        if v.drill_mm > 0 and first <= levels[layer] <= last:
            holes.append(sh.Point(v.x_mm, v.y_mm).buffer(v.drill_mm / 2))
    for p in board.pads:
        if p.drill_mm > 0 and p.plated:
            holes.append(
                sh.Polygon(p.drill_outline_mm)
                if p.drill_outline_mm
                else sh.Point(p.x_mm, p.y_mm).buffer(p.drill_mm / 2)
            )
    if holes:
        copper = copper.difference(sh.union_all([h for h in holes if copper.intersects(h)]))
    return [g for g in sh.get_parts(copper) if g.area > 0]


def _as_pads(terminal):
    return (terminal,) if hasattr(terminal, "refdes") else tuple(terminal)


def _layer_pads(pads, layer):
    return [p for p in pads if p.layer == layer or (p.plated and p.drill_mm > 0)]


def _terminal_shape(pads, layer):
    shapes = [pad_shape(p) for p in _layer_pads(pads, layer)]
    return sh.union_all(shapes) if shapes else sh.GeometryCollection()


def assess(atlas, board, a, b, amps, rise, thickness, plating, probe, cache):
    """Parallel only for independent layer paths between both terminal lands.
    For series transfers retain one connected witness and account for its barrels.
    """
    a_pads, b_pads = _as_pads(a), _as_pads(b)
    stack = board.copper_layers()
    names = [s.name for s in stack]
    if not a_pads or not b_pads or len(names) < 2 or rise > 100 or not amps:
        return dict(status="unknown", reason="missing demand or unsupported stack/rise")
    net = a_pads[0].net
    links = defaultdict(set)
    sections = {}
    via_ports = {}
    terminal_ports = {}
    vias = {}
    for i, v in enumerate(board.vias):
        if v.net != net or v.drill_mm <= 0 or v.plating_m <= 0 or v.pad_mm <= v.drill_mm:
            continue
        if v.start_layer not in names or v.end_layer not in names:
            continue
        lo, hi = sorted((names.index(v.start_layer), names.index(v.end_layer)))
        key = f"v{i}"
        vias[key] = (v, lo, hi)
        via_ports[key] = sh.Point(v.x_mm, v.y_mm).buffer(v.pad_mm / 2)

    def link(x, y):
        links[x].add(y)
        links[y].add(x)

    def port_geom(port, layer):
        if port in ("a", "b"):
            return terminal_ports.get((port, layer), sh.GeometryCollection())
        return via_ports[port]

    def measure(key, x, y):
        i, shape = sections[key]
        metal = stack[i]
        inner = 0 < i < len(stack) - 1
        t = thickness.get(metal.name, metal.thickness_m * 1e6)
        px, py = port_geom(x, metal.name), port_geom(y, metal.name)
        if not math.isfinite(t) or t <= 0 or px.is_empty or py.is_empty or px.intersects(py):
            return None
        width, hint = probe(shape, px, py)
        unit = ipc2152_approx_current_a(t / 25.4 / 0.0254, rise, inner)
        capacity = min(17.5 if inner else 35, unit * width**0.725)
        return dict(
            layer=metal.name,
            copper_um=round(t, 6),
            internal=inner,
            thickness_source="override"
            if metal.name in thickness
            else "assumed"
            if metal.assumed
            else "stackup",
            width_mm=round(width, 5),
            neck_hint_mm=hint,
            capacity_a=round(capacity, 6),
            search_capped=width > 9.999,
        )

    for i, layer in enumerate(names):
        if (net, layer) not in cache:
            cache[net, layer] = drilled(atlas, board, net, layer)
        for port, pads in (("a", a_pads), ("b", b_pads)):
            geom = _terminal_shape(pads, layer)
            if not geom.is_empty:
                terminal_ports[port, layer] = geom
        for k, shape in enumerate(cache[net, layer]):
            key = f"l{i}.{k}"
            sections[key] = i, shape
            for port in ("a", "b"):
                geom = terminal_ports.get((port, layer))
                if geom is not None and shape.intersection(geom).area > 0:
                    link(key, port)
    direct = sorted(links["a"] & links["b"])
    branches = {}
    for k in direct:
        row = measure(k, "a", "b")
        if row and row["capacity_a"] > branches.get(row["layer"], {}).get("capacity_a", 0):
            branches[row["layer"]] = row
    out = dict(
        status="unknown",
        branches=list(branches.values()),
        scope="Layer corridors and plated spans only. Verify sharing, contacts and heating.",
    )
    if branches:
        total = sum(r["capacity_a"] for r in branches.values())
        for branch in branches.values():
            share = amps / len(branches)
            branch["equal_share_a"] = round(share, 6)
            branch["equal_share_margin_a"] = round(branch["capacity_a"] - share, 6)
            branch["min_width_equal_share_mm"] = round(
                (
                    share
                    / ipc2152_approx_current_a(
                        branch["copper_um"] / 25.4 / 0.0254, rise, branch["internal"]
                    )
                )
                ** (1 / 0.725),
                5,
            )
        out.update(
            status="review" if total + 1e-5 >= amps else "insufficient",
            model="independent_layers",
            ideal_sum_a=round(total, 6),
            ideal_margin_a=round(total - amps, 6),
            terminal_condition="Both lands inject on each layer. Verify barrels and division.",
        )
        return out
    # Resistive sharing between vias on a common pour cannot be inferred by
    # multiplying one route by the via count. Find a single route through islands.
    for key, (i, shape) in sections.items():
        for port, (_, lo, hi) in vias.items():
            if lo <= i <= hi and shape.intersection(via_ports[port]).area > 0:
                link(key, port)
    prev = {"a": None}
    todo = deque(["a"])
    while todo and "b" not in prev:
        u = todo.popleft()
        for v in sorted(links[u]):
            if v not in prev:
                prev[v] = u
                todo.append(v)
    if "b" not in prev:
        return dict(out, reason="no continuous plated path")
    route = ["b"]
    while route[-1] != "a":
        route.append(prev[route[-1]])
    route.reverse()
    barrels = []
    spans = []
    caps = []
    for x, k, y in zip(route, route[1:], route[2:], strict=False):
        if k in sections:
            row = measure(k, x, y)
            if not row:
                return dict(out, reason="overlapping access lands or unknown metal")
            spans.append(row)
            caps.append(row["capacity_a"])
        else:
            v = vias[k][0]
            t = (plating or v.plating_m * 1e6) / 1000
            if t <= 0 or t >= v.drill_mm / 2:
                return dict(out, reason="invalid plating geometry")
            area = math.pi * t * (v.drill_mm - t)
            val = min(17.5, ipc2152_approx_current_a(area / 0.0254**2, rise, True))
            barrels.append(
                dict(
                    xy_mm=[v.x_mm, v.y_mm],
                    plating_um=round(t * 1000, 6),
                    source="override" if plating else "model",
                    wall_mm2=round(area, 7),
                    from_layer=names[sections[x][0]],
                    to_layer=names[sections[y][0]],
                    proxy_a=round(val, 6),
                )
            )
            caps.append(val)
    return dict(
        out,
        model="series_witness",
        spans=spans,
        barrels=barrels,
        witness_limit_a=round(min(caps), 6),
        status="review" if min(caps) >= amps else "insufficient",
        reason="One path only. Barrel uses an internal-strip proxy. Verify sharing and heat.",
    )
