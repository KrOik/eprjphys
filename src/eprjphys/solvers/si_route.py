"""Reduce a routed tree to ordered two-ports and nested open or loaded taps."""

import math
import re
from collections import defaultdict
from dataclasses import dataclass, replace

from shapely import STRtree
from shapely.geometry import LineString, Point

from eprjphys.core.pinout import PinRecord, build_project_pin_netlist
from eprjphys.core.topology import extract_board_topology

from .gnd_return import parse_capacitance_farads
from .impedance import _resolve_layer_transmission_geometry
from .si_line_rlgc import LineSpec
from .si_via_ladder import via_elements, via_from_board, via_summary


@dataclass
class Lane:
    nets: tuple[str, ...]
    modes: list
    skew_ps: float
    vias: list
    warnings: list
    route: list


def topology_edges(board):
    parts = {c.refdes: c for c in board.components if not c.dnp}
    pins = [
        PinRecord(
            p.refdes,
            p.pin,
            net=p.net,
            value=parts[p.refdes].value,
            footprint=parts[p.refdes].footprint,
        )
        for p in board.pads
        if p.refdes in parts
    ]
    pinout = build_project_pin_netlist(pins, project_name=board.name, source_kind=board.source_eda)
    return extract_board_topology(pinout, board).edges


def _passive(c):
    fp = c.footprint_name or c.footprint
    cap, ind, esr = parse_capacitance_farads(c.value, fp)
    pad = (
        next(
            (
                v
                for k, v in {"0201": 0.04, "0402": 0.08, "0603": 0.13, "0805": 0.2}.items()
                if k in fp
            ),
            0.1,
        )
        * 1e-12
    )
    elements = [("cap", pad), ("ind", ind)]
    if c.refdes.startswith("C"):
        elements.extend([("res", esr), ("block", cap)])
    else:
        value = re.match(r"(\d+(?:\.\d+)?)([RrKk]?)(\d*)", c.value)
        if not value:
            raise ValueError(f"Missing series resistance {c.refdes}")
        ohm = float(value[1]) + float("0." + value[3])
        elements.append(("res", ohm * (1000 if value[2].lower() == "k" else 1)))
    return [*elements, ("cap", pad)]


def _path(board, net, edges):
    edge = next((e for e in edges if net in e.nets), None)
    parts = {c.refdes: c for c in board.components if not c.dnp}
    pads = defaultdict(list)
    for p in board.pads:
        pads[p.refdes].append(p)
    links = {}
    for ref, ps in pads.items():
        if ref not in parts or not re.match(r"^[RC]\d", ref) or len(ps) != 2:
            continue
        if any((n := board.nets.get(p.net)) and (n.is_power or n.is_ground) for p in ps):
            continue
        if ps[0].net != ps[1].net:
            links[ref] = ps
    nets = {net}
    while True:
        new = {p.net for ps in links.values() if any(p.net in nets for p in ps) for p in ps}
        if new <= nets:
            break
        nets.update(new)
    graph = defaultdict(dict)

    def key(net, layer, pt):
        return net, layer, round(pt[0], 4), round(pt[1], 4)

    def connect(a, b, obj):
        if a != b:
            graph[a][b] = graph[b][a] = obj

    traces = [t for t in board.traces if t.net in nets and t.start_mm != t.end_mm]
    if not traces:
        raise ValueError(f"No routed segments for {net}")
    points = defaultdict(set)
    for t in traces:
        points[t.net, t.layer].update([t.start_mm, t.end_mm])
    indices = {}
    for group, coords in points.items():
        indices[group] = STRtree([Point(p) for p in sorted(coords)])
    for t in traces:
        line = LineString([t.start_mm, t.end_mm])
        tree = indices[t.net, t.layer]
        pts = sorted(
            (
                tree.geometries[i].coords[0]
                for i in tree.query(line, predicate="dwithin", distance=1e-5)
            ),
            key=lambda p: math.dist(t.start_mm, p),
        )
        for a, b in zip(pts, pts[1:], strict=False):
            connect(
                key(t.net, t.layer, a), key(t.net, t.layer, b), replace(t, start_mm=a, end_mm=b)
            )
    for via in board.vias:
        if via.net not in nets:
            continue
        hits = [
            k
            for layer in board.copper_layers()
            if (k := key(via.net, layer.name, (via.x_mm, via.y_mm))) in graph
        ]
        for a, b in zip(hits, hits[1:], strict=False):
            connect(a, b, via)

    def node(p):
        candidates = [k for k in graph if k[0] == p.net and (k[1] == p.layer or p.drill_mm)]
        near = min(candidates, key=lambda k: math.dist(k[2:], (p.x_mm, p.y_mm)), default=None)
        if (
            near
            and math.dist(near[2:], (p.x_mm, p.y_mm))
            <= math.hypot(p.width_mm, p.height_mm) / 2 + 0.05
        ):
            return near

    for ref, (p, q) in links.items():
        if p.net in nets and (a := node(p)) and (b := node(q)):
            connect(a, b, parts[ref])
    refs = {
        k: p.refdes
        for p in board.pads
        if p.net in nets
        and p.refdes in parts
        and not p.refdes.startswith(("R", "C", "TP"))
        and (k := node(p))
    }
    ends = sorted(k for k in graph if len(graph[k]) == 1)
    source = next((k for k, r in refs.items() if edge and r == edge.source_ref), None)
    source = (
        source or next(iter(sorted(refs)), None) or next((k for k in ends if k[0] == net), None)
    )
    if not source:
        raise ValueError(f"No routed endpoint on {net}")
    parent = {source: None}
    distance = {source: 0.0}
    queue = [source]
    for k in queue:
        for child in graph[k]:
            if child not in parent:
                parent[child] = k
                distance[child] = distance[k] + math.dist(k[2:], child[2:])
                queue.append(child)
            elif child != parent[k]:
                raise ValueError("Meshed signal nets require explicit path isolation")
    targets = [k for k in refs if k in parent and k != source]
    dest = max(
        targets or [k for k in ends if k in parent and k != source],
        key=lambda k: (bool(edge and refs.get(k) == edge.target_ref), distance[k]),
        default=None,
    )
    if not dest:
        raise ValueError(f"No through path on {net}")
    path = [dest]
    while path[-1] != source:
        path.append(parent[path[-1]])
    warnings = ["disconnected_segments"] if len(parent) != len(graph) else []
    return graph, path[::-1], refs, warnings


def build_lane(board, nets, *, roughness="hvlp", backdrill_to_layer=None, edges=None):
    if isinstance(nets, str):
        nets = (nets,)
    edges = topology_edges(board) if edges is None else edges
    graph, path, refs, warnings = _path(board, nets[0], edges)
    pair = len(nets) == 2
    partner = board.traces_on_net(nets[1]) if pair else []
    trees = {}
    for layer in {p.layer for p in partner}:
        group = [p for p in partner if p.layer == layer]
        trees[layer] = (group, STRtree([LineString([p.start_mm, p.end_mm]) for p in group]))
    vias = []
    route = []
    tan = [
        s.loss_tangent
        for s in board.stackup
        if s.kind == "dielectric" and s.loss_tangent is not None
    ]

    def primitives(a, b, mode):
        obj = graph[a][b]
        if hasattr(obj, "refdes"):
            return _passive(obj)
        if hasattr(obj, "drill_mm"):
            pitch = (
                min(
                    (
                        math.hypot(v.x_mm - obj.x_mm, v.y_mm - obj.y_mm)
                        for v in board.vias_on_net(nets[1])
                    ),
                    default=None,
                )
                if pair
                else None
            )
            spec = via_from_board(board, obj, a[1], b[1], backdrill_to_layer, pair_pitch_mm=pitch)
            if mode <= 0:
                vias.append(dict(via_summary(spec), point_mm=a[2:]))
                warnings.extend(vias[-1]["warnings"])
            return via_elements(spec, mode)
        g = _resolve_layer_transmission_geometry(board, a[1])
        w = obj.width_mm
        z, eps = g.z0(w)
        if mode and a[1] in trees:
            others, tree = trees[a[1]]
            mid = LineString([a[2:], b[2:]]).interpolate(0.5, normalized=True)
            other = others[tree.nearest(mid)]
            gap = (
                mid.distance(LineString([other.start_mm, other.end_mm])) - (w + other.width_mm) / 2
            )
            if 0 < gap < 5 * g.h_mm:
                even, odd, *_ = g.coupled(w, gap)
                z = even if mode > 0 else odd
        return [
            (
                "line",
                LineSpec(
                    math.dist(a[2:], b[2:]),
                    z,
                    eps,
                    w,
                    g.t_mm,
                    g.er,
                    sum(tan) / len(tan) if tan else 0.018,
                    roughness,
                    g.h_mm,
                    g.topology == "microstrip",
                ),
            )
        ]

    def taps(k, exclude, mode):
        elements = []
        for child in graph[k]:
            if child in exclude:
                continue
            branch = primitives(k, child, mode)
            branch.extend(taps(child, {k}, mode))
            branch.append(("cap", 1e-12 if child in refs else 0.08e-12))
            elements.append(("tap", branch))
        return elements

    modes = []
    for mode in (-1, 1) if pair else (0,):
        chain = []
        for i, k in enumerate(path):
            chain.extend(taps(k, set(path[max(0, i - 1) : i + 2]), mode))
            if i + 1 < len(path):
                chain.extend(primitives(k, path[i + 1], mode))
        modes.append(chain)
    for k in path:
        route.append(dict(net=k[0], layer=k[1], point_mm=k[2:], refdes=refs.get(k)))
    skew = 0.0
    if pair:

        def delay(name):
            return sum(
                math.dist(t.start_mm, t.end_mm)
                * math.sqrt(_resolve_layer_transmission_geometry(board, t.layer).z0(t.width_mm)[1])
                / 0.299792458
                for t in board.traces_on_net(name)
            )

        skew = delay(nets[1]) - delay(nets[0])
        if not partner:
            raise ValueError("Missing differential partner")
    return Lane(tuple(nets), modes, skew, vias, sorted(set(warnings)), route)
