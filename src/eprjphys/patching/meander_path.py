"""Validate a whole-net delay sum against the physical trace graph."""

from collections import defaultdict
from math import isclose

from shapely import LineString

from eprjphys.solvers.route_quality import route_point as _point
from eprjphys.solvers.route_quality import route_tree as _tree
from eprjphys.solvers.stitch_coverage import pad_shape


def trace_path_error(ctx, net, ports=(), bridge=(), *, ledgers=()) -> str | None:
    """Require a simple path, preserving via transitions and inline lands."""
    graph, pads = _tree(ctx, net)
    lands = [(p, pad_shape(p).buffer(1e-6)) for p in pads]
    contacts = defaultdict(set)
    segments = []
    measured = 0.0
    for a, neighbors in graph.items():
        for b, (length, width) in neighbors.items():
            if b <= a:
                continue
            if width:
                measured += length
                # Traces can continue past the pad centre while still on its land.
                if not any(
                    (p.layer == a[0] or (p.drill_mm and p.plated))
                    and shape.covers(LineString([a[1:], b[1:]]))
                    for p, shape in lands
                ):
                    segments.append((a, b))
                    continue
            # Contract contact edges, including unused via barrel ends.
            contacts[a].add(b)
            contacts[b].add(a)

    # The centreline graph merges duplicate edges. The delay sum counts both.
    total = sum(t.path_length_mm for t in ctx.board.traces if t.net == net)
    if not isclose(total, measured, abs_tol=1e-5, rel_tol=1e-6):
        return f"{net}: overlapping or unresolved trace segments; verify main path."

    def terminal(p):
        layer = ctx.copper.layers[0] if p.plated and p.drill_mm else p.layer
        return _point(layer, (p.x_mm, p.y_mm))

    if bridge:
        a, b = map(terminal, bridge)
        contacts[a].add(b)
        contacts[b].add(a)

    nodes = {}
    for start in graph:
        if start in nodes:
            continue
        todo = [start]
        while todo:
            node = todo.pop()
            if node not in nodes:
                nodes[node] = start
                todo.extend(contacts[node])

    # Keep parallel edges and self-loops: both can inflate the delay sum.
    adjacent = defaultdict(list)
    for a, b in segments:
        adjacent[nodes[a]].append(nodes[b])
        adjacent[nodes[b]].append(nodes[a])
    if not adjacent:
        return f"{net}: no measurable trace between terminals."
    remaining = set(adjacent)
    sections = []
    while remaining:
        section = set()
        todo = [next(iter(remaining))]
        while todo:
            node = todo.pop()
            if node in remaining:
                remaining.remove(node)
                section.add(node)
                todo.extend(adjacent[node])
        sections.append(section)

    if len(sections) > 1:
        # A trace-only cumulative ledger can explicitly describe separated
        # sections (e.g. entry and trunk on opposite sides of an ESD device).
        bounds = [
            tuple(map(float, s["bbox_mm"]))
            for s in ledgers
            if net in (s.get("nets") or ()) and s.get("bbox_mm")
        ]
        matched = set()
        for section in sections:
            candidates = [
                i
                for i, (x0, y0, x1, y1) in enumerate(bounds)
                if all(x0 <= x <= x1 and y0 <= y <= y1 for _, x, y in section)
            ]
            if len(candidates) == 1:
                matched.add(candidates[0])
        if len(matched) != len(sections) or len(bounds) != len(sections):
            return f"{net}: disconnected trace segments; verify path contacts."

    for section in sections:
        ends = {node for node in section if len(adjacent[node]) == 1}
        if len(ends) != 2 or any(len(adjacent[node]) > 2 for node in section):
            return f"{net}: branch or loop on measured path; specify explicit spans."
        if ports and ends != {nodes.get(terminal(p)) for p in ports}:
            return f"{net}: dangling trace beyond terminal; verify main path."
    return None
