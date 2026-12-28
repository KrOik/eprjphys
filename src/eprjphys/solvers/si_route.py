"""Reduce a routed tree to ordered two-ports and nested open or loaded taps."""

import math
import re
from collections import defaultdict
from dataclasses import dataclass, field, replace

from shapely import STRtree
from shapely import points as make_points
from shapely.geometry import LineString

from eprjphys.core.pinout import PinRecord, build_project_pin_netlist
from eprjphys.core.topology import extract_board_topology

from .gnd_return import parse_capacitance_farads
from .impedance import (
    DEFAULT_ETCH_FACTOR,
    _prepare_board_for_scan,
    _ScanContext,
)
from .si_line_rlgc import C0, LineSpec
from .si_pair import (
    PairSection,
    ReferenceCuts,
    Span,
    chain_elements,
    corner_capacitance,
    pair_sections,
)
from .si_via_ladder import ReturnIndex, via_from_board, via_summary


@dataclass
class Lane:
    nets: tuple[str, ...]
    modes: list
    skew_ps: float
    vias: list
    warnings: list
    route: list
    # Absent for hand-built legacy odd/even networks. Routed pairs store physical
    # chains in modes and their ordered, coupled partition in sections.
    sections: list[PairSection] | None = None
    partner_route: list = field(default_factory=list)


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
    return extract_board_topology(pinout, board, include_hash=False).edges


DEFAULT_SERIES_RESISTANCE_OHM = 22.0

_RESISTOR_ATTR_PRIORITY = (
    ("Value", False),
    ("value", False),
    ("Resistance", False),
    ("resistance", False),
    ("BOM_Value", False),
    ("Comment", True),
    ("comment", True),
    ("Name", True),
    ("name", True),
    ("Device", True),
    ("device", True),
    ("Description", True),
    ("description", True),
    ("Part", True),
    ("MPN", True),
    ("Manufacturer Part", True),
    ("Supplier Part", True),
)

_RES_IEC_RE = re.compile(r"(?<![A-Za-z0-9.])(\d+)([RrKkMm])(\d+)(?![A-Za-z0-9%])")
_RES_UNIT_RE = re.compile(
    r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)\s*(?:([kKmM]?)\s*(?:Ω|Ω|ohms?|OHMS?|Ohm)|([RrKkMm]))(?![A-Za-z0-9])"
)
_RES_BARE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*$")
_SMD_PKG_ZERO_RE = re.compile(r"^0\d{3}$")


def _scale_resistance(unit: str) -> float:
    if unit == "m":
        return 1e-3
    if unit in ("k", "K"):
        return 1e3
    if unit == "M":
        return 1e6
    return 1.0


def _parse_resistance_text(text: str, *, require_unit: bool = False) -> float | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    m_iec = _RES_IEC_RE.search(raw)
    if m_iec:
        whole, unit, frac = m_iec.group(1), m_iec.group(2), m_iec.group(3)
        ohm = float(f"{whole}.{frac}") * _scale_resistance(unit)
        if 0.0 <= ohm <= 1e9:
            return ohm
    m_unit = _RES_UNIT_RE.search(raw)
    if m_unit:
        num = float(m_unit.group(1))
        unit = m_unit.group(2) or m_unit.group(3) or ""
        ohm = num * _scale_resistance(unit)
        if 0.0 <= ohm <= 1e9:
            return ohm
    if not require_unit:
        m_bare = _RES_BARE_RE.match(raw)
        if m_bare and not _SMD_PKG_ZERO_RE.match(raw):
            ohm = float(m_bare.group(1))
            if 0.0 <= ohm <= 1e9:
                return ohm
    return None


def parse_series_resistance_ohm(
    component,
    *,
    overrides: dict[str, float] | None = None,
    default_ohm: float = DEFAULT_SERIES_RESISTANCE_OHM,
) -> tuple[float, bool]:
    """Return ``(resistance_ohm, is_assumed)`` for a series resistor component."""
    if isinstance(overrides, dict):
        for key in (component.refdes, component.refdes.upper(), component.refdes.lower()):
            if key in overrides and overrides[key] is not None:
                val = float(overrides[key])
                if math.isfinite(val) and val >= 0.0:
                    return val, False

    parsed = _parse_resistance_text(getattr(component, "value", ""), require_unit=False)
    if parsed is not None:
        return parsed, False

    attrs = getattr(component, "attributes", None)
    if isinstance(attrs, dict) and attrs:
        for attr_key, req_unit in _RESISTOR_ATTR_PRIORITY:
            if attr_key in attrs:
                parsed = _parse_resistance_text(attrs[attr_key], require_unit=req_unit)
                if parsed is not None:
                    return parsed, False

    fallback = float(default_ohm)
    if not math.isfinite(fallback) or fallback < 0.0:
        fallback = DEFAULT_SERIES_RESISTANCE_OHM
    return fallback, True


def _passive(
    c,
    *,
    resistance_overrides: dict[str, float] | None = None,
    default_series_resistance_ohm: float = DEFAULT_SERIES_RESISTANCE_OHM,
    warnings: list[str] | None = None,
):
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
        ohm, assumed = parse_series_resistance_ohm(
            c,
            overrides=resistance_overrides,
            default_ohm=default_series_resistance_ohm,
        )
        if assumed and warnings is not None:
            warnings.append(f"assumed_series_resistance:{c.refdes}={ohm:g}ohm")
        elements.append(("res", ohm))
    return [*elements, ("cap", pad)]


class RouteIndex:
    """Stable board-order lookup, scoped to one assembly and its material stack."""

    def __init__(self, board):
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

        self.parts = parts
        self.links = links
        self.adjacent = defaultdict(set)
        for p, q in links.values():
            self.adjacent[p.net].add(q.net)
            self.adjacent[q.net].add(p.net)
        self.traces = self._group(board.traces)
        self.vias = self._group(board.vias)
        self.pads = self._group(board.pads)
        self.returns = ReturnIndex(board)

    @staticmethod
    def _group(rows):
        index = defaultdict(list)
        for i, row in enumerate(rows):
            index[row.net].append((i, row))
        return index

    @staticmethod
    def selected(index, nets):
        # Preserve the original order for equal distances and branch ties.
        return (row for _, row in sorted(pair for n in nets for pair in index.get(n, ())))


def _path(board, net, edges, index=None):
    edge = next((e for e in edges if net in e.nets), None)
    index = index or RouteIndex(board)
    parts, links = index.parts, index.links
    nets = {net}
    pending = [net]
    while pending:
        added = index.adjacent[pending.pop()] - nets
        pending.extend(added)
        nets.update(added)
    graph = defaultdict(dict)

    def key(net, layer, pt):
        return net, layer, round(pt[0], 4), round(pt[1], 4)

    def connect(a, b, obj):
        if a != b:
            graph[a][b] = graph[b][a] = obj

    traces = [t for t in index.selected(index.traces, nets) if t.start_mm != t.end_mm]
    if not traces:
        raise ValueError(f"No routed segments for {net}")
    points = defaultdict(set)
    for t in traces:
        points[t.net, t.layer].update([t.start_mm, t.end_mm])
    # A via may tap the interior of a routed segment. Restrict the split
    # and subsequent layer links to this barrel's actual plated span.
    layers = [layer.name for layer in board.copper_layers()]
    barrels = []
    for via in index.selected(index.vias, nets):
        if via.start_layer not in layers or via.end_layer not in layers:
            raise ValueError("Signal via has no mapped copper span")
        lo, hi = sorted((layers.index(via.start_layer), layers.index(via.end_layer)))
        span = layers[lo : hi + 1]
        barrels.append((via, span))
        for layer in span:
            if (via.net, layer) in points:
                points[via.net, layer].add((via.x_mm, via.y_mm))
    indices = {}
    for group, coords in points.items():
        ordered = sorted(coords)
        indices[group] = STRtree(make_points(ordered)), ordered
    for t in traces:
        line = LineString([t.start_mm, t.end_mm])
        tree, ordered = indices[t.net, t.layer]
        pts = sorted(
            (ordered[i] for i in tree.query(line, predicate="dwithin", distance=1e-5)),
            key=lambda p: math.dist(t.start_mm, p),
        )
        sub_chords = [math.dist(a, b) for a, b in zip(pts, pts[1:], strict=False)]
        total_chord = sum(sub_chords)
        total_arc = t.path_length_mm
        for (a, b), sub_c in zip(zip(pts, pts[1:], strict=False), sub_chords, strict=False):
            sub_arc = (
                total_arc * (sub_c / total_chord)
                if t.arc_length_mm is not None and total_chord > 1e-12
                else None
            )
            connect(
                key(t.net, t.layer, a),
                key(t.net, t.layer, b),
                replace(t, start_mm=a, end_mm=b, arc_length_mm=sub_arc, arc_mid_mm=None),
            )
    for via, span in barrels:
        hits = [k for layer in span if (k := key(via.net, layer, (via.x_mm, via.y_mm))) in graph]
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
        for p in index.selected(index.pads, nets)
        if p.refdes in parts and not p.refdes.startswith(("R", "C", "TP")) and (k := node(p))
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
                edge_obj = graph[k][child]
                step_len = getattr(edge_obj, "path_length_mm", None)
                if step_len is None:
                    step_len = math.dist(k[2:], child[2:])
                distance[child] = distance[k] + float(step_len)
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


def build_lane(
    board,
    nets,
    *,
    roughness="hvlp",
    roughness_model="huray",
    rq_um=None,
    backdrill_to_layer=None,
    edges=None,
    references=None,
    route_index=None,
    series_resistance_overrides=None,
    default_series_resistance_ohm=DEFAULT_SERIES_RESISTANCE_OHM,
    include_soldermask=None,
    detect_cpwg=True,
):
    if isinstance(nets, str):
        nets = (nets,)
    if len(nets) not in (1, 2) or len(set(nets)) != len(nets):
        raise ValueError("Select one signal or two distinct differential legs")
    working_board, _, sm_er, sm_c1, sm_c2, sm_c3 = _prepare_board_for_scan(
        board,
        stackup_preset=None,
        auto_detect_stackup=True,
    )
    eff_soldermask = True if include_soldermask is None else bool(include_soldermask)
    scan_ctx = _ScanContext(
        working_board,
        4.2,
        include_soldermask=eff_soldermask,
        soldermask_er=sm_er,
        soldermask_c1_mm=sm_c1,
        soldermask_c2_mm=sm_c2,
        soldermask_c3_mm=sm_c3,
        etch_factor=DEFAULT_ETCH_FACTOR if eff_soldermask else None,
        detect_cpwg=detect_cpwg,
    )
    edges = topology_edges(working_board) if edges is None else edges
    route_index = route_index or RouteIndex(working_board)
    pair = len(nets) == 2
    refs_map = references
    vias, warnings, routes, legs, delays = [], [], [], [], []
    tan = [
        s.loss_tangent
        for s in working_board.stackup
        if s.kind == "dielectric" and s.loss_tangent is not None
    ]

    def leg(graph, path, refs):
        def primitives(a, b):
            obj = graph[a][b]
            if hasattr(obj, "refdes"):
                return _passive(
                    obj,
                    resistance_overrides=series_resistance_overrides,
                    default_series_resistance_ohm=default_series_resistance_ohm,
                    warnings=warnings,
                )
            if hasattr(obj, "drill_mm"):
                spec = via_from_board(
                    working_board,
                    obj,
                    a[1],
                    b[1],
                    backdrill_to_layer,
                    returns=route_index.returns,
                )
                vias.append(dict(via_summary(spec), point_mm=a[2:], net=a[0]))
                warnings.extend(vias[-1]["warnings"])
                return [("barrel", spec, a[2:])]
            g = scan_ctx.geometry(a[1])
            w = obj.width_mm
            cpwg_gap = scan_ctx.coplanar_gap_mm(obj) if not pair else None
            z, eps = scan_ctx.z0(a[1], w, coplanar_gap_mm=cpwg_gap)
            chord_len = math.dist(a[2:], b[2:])
            phys_len = obj.path_length_mm if hasattr(obj, "path_length_mm") else chord_len
            line = LineSpec(
                phys_len,
                z,
                eps,
                w,
                g.t_mm,
                g.er,
                sum(tan) / len(tan) if tan else 0.018,
                roughness,
                g.h_mm,
                g.topology == "microstrip",
                roughness_model=roughness_model,
                rq_um=rq_um,
            )
            if refs_map is None:
                return [Span(a[2:], b[2:], g, line, False)]
            spans = list(refs_map.split(a[2:], b[2:], g, line))
            if chord_len > 1e-12 and abs(phys_len - chord_len) > 1e-9 and spans:
                scale = phys_len / chord_len
                spans = [
                    Span(
                        sp.start,
                        sp.end,
                        sp.geometry,
                        replace(sp.line, length_mm=sp.line.length_mm * scale),
                        sp.void,
                    )
                    for sp in spans
                ]
            if any(span.void for span in spans):
                warnings.append("local_reference_detour_estimate")
            return spans

        def taps(k, exclude):
            elements = []
            for child in graph[k]:
                if child in exclude:
                    continue
                branch = chain_elements(primitives(k, child))
                branch.extend(taps(child, {k}))
                branch.append(("cap", 1e-12 if child in refs else 0.08e-12))
                elements.append(("tap", branch))
            return elements

        chain = []
        last = None
        for i, k in enumerate(path):
            chain.extend(taps(k, set(path[max(0, i - 1) : i + 2])))
            if i + 1 == len(path):
                break
            for item in primitives(k, path[i + 1]):
                if pair and isinstance(last, Span) and isinstance(item, Span):
                    cap = corner_capacitance(last, item)
                    if cap:
                        chain.append(("cap", cap))
                chain.append(item)
                last = item
        return chain

    for net in nets:
        graph, path, refs, notes = _path(working_board, net, edges, route_index)
        # Reject unrouted nets before building plane unions. Passive-linked
        # routes can still reach traces even when the selected net has none.
        if refs_map is None and (pair or working_board.polygons):
            refs_map = ReferenceCuts(working_board)
        warnings.extend(notes)
        if routes:
            # Reference designators outrank geometry when a lane turns back on itself.
            def alignment(order, positive=routes[0], endpoints=refs):
                matches = sum(
                    bool(endpoints.get(order[k])) and endpoints[order[k]] == positive[k]["refdes"]
                    for k in (0, -1)
                )
                separation = sum(math.dist(order[k][2:], positive[k]["point_mm"]) for k in (0, -1))
                return -matches, separation

            if alignment(path[::-1]) < alignment(path):
                path.reverse()
        route = [dict(net=k[0], layer=k[1], point_mm=k[2:], refdes=refs.get(k)) for k in path]
        routes.append(route)
        chain = leg(graph, path, refs)
        legs.append(chain)
        # Exclude dangling taps, isolated fragments and other nets sharing a class.
        delay = sum(x.line.delay_s for x in chain if isinstance(x, Span))
        delay += sum(
            sum(x[1].spans_mm) * 1e-3 * math.sqrt(x[1].er) / C0
            for x in chain
            if not isinstance(x, Span) and x[0] == "barrel"
        )
        delays.append(delay)
    return Lane(
        tuple(nets),
        [chain_elements(chain) for chain in legs],
        float((delays[-1] - delays[0]) * 1e12),
        vias,
        sorted(set(warnings)),
        routes[0],
        pair_sections(*legs) if pair else None,
        routes[1] if pair else [],
    )
