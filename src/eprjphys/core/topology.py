"""Deterministic, offline board topology and bounded pathway queries.

Only a physical two-terminal channel can connect signal nets. Supplies have a
separate directed graph. In particular a shunt is metadata, never an adjacency.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, fields, replace
from typing import TYPE_CHECKING, Any, Literal

from .ir import BoardGeometry
from .net_classification import (
    guess_voltage_from_net_name,
    is_ground_like_net,
    is_power_or_supply_net,
)
from .pinout import ProjectPinNetlist, classify_universal_net, detect_diff_pairs, natural_sort_key
from .topology_parts import (
    ROLES,
    SUPPLY_INPUT,
    SUPPLY_OUTPUT,
    SWITCHING,
    bus_group,
    clock_signal,
    control_net,
    device_category,
    fuse_parts,
    is_indicator,
    ordered,
    signal_bus,
    signal_direction,
    signal_groups,
)

if TYPE_CHECKING:
    from .intent import PowerIntent
    from .topology_parts import Part

SCHEMA_VERSION = "eprjphys/topology/v1"
DOMAINS = ("all", "data", "power", "clock")
DEFAULT_DECAP_PROXIMITY_MM = 10.0
NodeKind = Literal[
    "connector",
    "power_converter",
    "power_switch",
    "clock_source",
    "mcu_soc",
    "transceiver_ic",
    "active_discrete",
    "passive_hub",
]
PortDirection = Literal[
    "input", "output", "bidirectional", "power_in", "power_out", "ground", "passive"
]
Domain = Literal["power", "clock", "data"]


def validate_decap_proximity_mm(value: object) -> float:
    """Normalize before looking up a cached graph or testing PCB distances."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.5 <= value <= 100:
        raise ValueError("decap_proximity_mm must be between 0.5 and 100 mm.")
    return float(value)


@dataclass(frozen=True, slots=True)
class TopologyPort:
    pin_number: str
    pin_name: str
    net: str
    net_class: str
    direction: PortDirection
    bus_group: str


@dataclass(frozen=True, slots=True)
class TopologyNode:
    refdes: str
    kind: NodeKind
    role_label_zh: str
    value: str
    symbol: str
    footprint: str
    layer: str
    x_mm: float | None
    y_mm: float | None
    input_ports: tuple[TopologyPort, ...]
    output_ports: tuple[TopologyPort, ...]
    bidir_ports: tuple[TopologyPort, ...]
    power_ports: tuple[TopologyPort, ...]
    local_decoupling_refs: tuple[str, ...]
    category_zh: str
    category_source: str
    model: str
    manufacturer: str
    supplier_part: str
    part_name: str
    description: str
    package: str
    same_page_decoupling_refs: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PassiveAttachment:
    refdes: str
    part_kind: str
    role: Literal["series", "shunt_gnd", "shunt_power"]
    value: str
    nets: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TopologyEdge:
    edge_id: str
    domain: Domain
    source_ref: str
    target_ref: str
    direction: Literal["forward", "bidirectional"]
    label: str
    nets: tuple[str, ...]
    pin_pairs: tuple[dict[str, str], ...]
    series_components: tuple[PassiveAttachment, ...]
    shunt_components: tuple[PassiveAttachment, ...]
    component_counts: dict[str, int]
    signal_groups: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PowerTreeStage:
    stage_id: str
    rail_net: str
    nominal_voltage_v: float | None
    parent_rail_net: str | None
    feeder_ref: str
    feeder_kind: str
    inductor_or_bead_refs: tuple[str, ...]
    protection_refs: tuple[str, ...]
    decoupling_cap_refs: tuple[str, ...]
    load_refs: tuple[str, ...]
    depth: int
    component_counts: dict[str, int]
    decoupling_cap_values: dict[str, tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class ClockBranch:
    clock_id: str
    source_ref: str
    source_value: str
    load_cap_refs: tuple[str, ...]
    damping_resistor_refs: tuple[str, ...]
    primary_targets: tuple[str, ...]
    downstream_fanout: tuple[dict[str, Any], ...]
    nets: tuple[str, ...]
    component_counts: dict[str, int]


@dataclass(frozen=True, slots=True)
class CascadePath:
    path_id: str
    domain: Domain
    node_chain: tuple[str, ...]
    edge_ids: tuple[str, ...]
    hops: tuple[dict[str, Any], ...]
    core_refs: tuple[str, ...]
    series_refs: tuple[str, ...]
    shunt_refs: tuple[str, ...]
    all_refs: tuple[str, ...]
    counts: dict[str, int]


def _json(value: Any) -> str:
    return json.dumps(
        value,
        default=lambda obj: {f.name: getattr(obj, f.name) for f in fields(obj)},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


@dataclass(frozen=True, slots=True)
class BoardTopology:
    project_name: str
    source_kind: str
    summary: dict[str, int]
    nodes: tuple[TopologyNode, ...]
    edges: tuple[TopologyEdge, ...]
    power_tree: tuple[PowerTreeStage, ...]
    clock_tree: tuple[ClockBranch, ...]
    data_paths: tuple[CascadePath, ...]
    net_directory: dict[str, dict[str, Any]]
    parse_warnings: tuple[str, ...]
    query_paths: tuple[CascadePath, ...] = ()
    schema_version: str = SCHEMA_VERSION
    content_hash: str = ""
    decap_proximity_mm: float = DEFAULT_DECAP_PROXIMITY_MM

    def to_canonical_dict(self) -> dict[str, Any]:
        return json.loads(_json(self))


def _path(chain: tuple[str, ...], edges: tuple[TopologyEdge, ...]) -> CascadePath:
    hops = []
    series = set()
    shunt = set()
    nets = set()
    for i, e in enumerate(edges):
        s = tuple(c.refdes for c in e.series_components)
        h = tuple(c.refdes for c in e.shunt_components)
        series.update(s)
        shunt.update(h)
        nets.update(e.nets)
        pairs = e.pin_pairs
        if chain[i] != e.source_ref:
            pairs = tuple(
                {
                    "source_pin": p["target_pin"],
                    "target_pin": p["source_pin"],
                    "source_net": p["target_net"],
                    "target_net": p["source_net"],
                }
                for p in pairs
            )
        hops.append(
            dict(
                edge_id=e.edge_id,
                source_ref=chain[i],
                target_ref=chain[i + 1],
                label=e.label,
                nets=e.nets,
                pin_pairs=pairs,
                series_refs=s,
                shunt_refs=h,
                component_counts={
                    **e.component_counts,
                    "core_nodes": 2,
                    "total_components": 2 + e.component_counts["total_passive"],
                },
            )
        )
    shunt -= series
    refs = ordered(set(chain) | series | shunt)
    ids = tuple(e.edge_id for e in edges)
    key = hashlib.sha256(_json([chain, ids]).encode()).hexdigest()[:12]
    return CascadePath(
        "path_" + key,
        edges[0].domain,
        chain,
        ids,
        tuple(hops),
        ordered(chain),
        ordered(series),
        ordered(shunt),
        refs,
        dict(
            core_nodes=len(chain),
            series_passives=len(series),
            shunt_passives=len(shunt),
            total_components=len(refs),
            net_count=len(nets),
        ),
    )


def _walk(
    nodes, edges, starts, goal, *, max_hops, limit, automatic=False, first_net="", via_net=""
):
    """Breadth-first simple paths. Avoid expanding a shared bus back through a third tap."""
    adjacent = defaultdict(list)
    for e in edges:
        adjacent[e.source_ref].append((e.target_ref, e))
        if e.direction == "bidirectional":
            adjacent[e.target_ref].append((e.source_ref, e))
    # Prefer buses over reset pins when two equally short routes reach a header.
    for row in adjacent.values():
        row.sort(key=lambda item: bool(re.search("RST|BOOT|RESET", item[1].label, re.I)))
    # Reverse distances prune branches that cannot reach the requested destination.
    # Use the same direction restrictions as the forward walk.
    distances = {}
    if goal:
        reverse_graph = defaultdict(set)
        for ref, row in adjacent.items():
            for dest, _ in row:
                reverse_graph[dest].add(ref)
        distances[goal] = 0
        pending = deque([goal])
        while pending:
            dest = pending.popleft()
            for ref in reverse_graph[dest]:
                if ref not in distances:
                    distances[ref] = distances[dest] + 1
                    if nodes[ref] != "connector":
                        pending.append(ref)
    paths = []
    queue = deque(((ref,), ()) for ref in starts if ref in adjacent)
    # Bound the number of frontier states on dense headers and cyclic fabrics.
    budget = 20000
    seen = set()
    while queue and budget:
        chain, used = queue.popleft()
        for dest, e in adjacent[chain[-1]]:
            if goal and distances.get(dest, max_hops) + len(used) + 1 > max_hops:
                continue
            if dest in chain or (used and e.domain != used[0].domain):
                continue
            if not used and first_net and first_net not in e.nets:
                continue
            if used and any(n in used[-1].nets for n in e.nets) and e.domain != "power":
                continue
            new = (*chain, dest)
            route = (*used, e)
            reached = not goal or goal == dest
            connector = nodes[dest] == "connector"
            if automatic:
                reached = connector or not any(n not in new for n, _ in adjacent[dest])
            if reached and (not via_net or any(via_net in edge.nets for edge in route)):
                key = (new, tuple(x.edge_id for x in route))
                reverse = (new[::-1], key[1][::-1])
                if not automatic or reverse not in seen:
                    seen.add(key)
                    paths.append(_path(new, route))
                    if len(paths) >= limit:
                        return paths
            if len(route) < max_hops and dest != goal and not connector:
                queue.append((new, route))
                budget -= 1
                if not budget:
                    break
    return paths


def query_topology_paths(
    topo: BoardTopology,
    from_ref: str = "",
    to_ref: str = "",
    *,
    domain: str = "all",
    net_filter: str = "",
    max_hops: int = 6,
    include_power_in_query: bool = False,
    limit: int = 20,
    pass_series: bool = True,
) -> tuple[CascadePath, ...]:
    if domain not in DOMAINS or not 1 <= max_hops <= 8 or not 1 <= limit <= 200:
        raise ValueError("Expected a topology domain, max_hops 1..8 and limit 1..200.")
    kinds = {n.refdes: n.kind for n in topo.nodes}
    by_name = {r.upper(): r for r in kinds}
    start = from_ref.strip().upper()
    goal = to_ref.strip().upper()
    first_net = ""
    if start and start not in by_name:
        first_net = next((n for n in topo.net_directory if n.upper() == start), "")
        if not first_net:
            return ()
    if goal and goal not in by_name:
        return ()
    starts = [by_name[start]] if start in by_name else list(kinds)
    allowed = [
        e
        for e in topo.edges
        if (domain == "all" or domain == e.domain)
        and (e.domain != "power" or include_power_in_query or domain == "power")
        and (pass_series or not e.series_components)
    ]
    return tuple(
        _walk(
            kinds,
            allowed,
            starts,
            by_name.get(goal, ""),
            max_hops=max_hops,
            limit=limit,
            first_net=first_net,
            via_net=net_filter,
        )
    )


def topology_view(
    topo: BoardTopology,
    *,
    domain: str = "all",
    from_ref: str = "",
    to_ref: str = "",
    net_filter: str = "",
    max_hops: int = 6,
    include_power_in_query: bool = False,
    pass_series: bool = True,
    limit: int = 20,
) -> BoardTopology:
    """Select a projection without mutating the cached physical snapshot."""
    if domain not in DOMAINS or not 1 <= max_hops <= 8 or not 1 <= limit <= 200:
        raise ValueError("Expected a topology domain, max_hops 1..8 and limit 1..200.")
    query = ()
    if from_ref or to_ref:
        query = query_topology_paths(
            topo,
            from_ref,
            to_ref,
            domain=domain,
            net_filter=net_filter,
            max_hops=max_hops,
            include_power_in_query=include_power_in_query,
            pass_series=pass_series,
            limit=limit,
        )
    if domain == "all" and not net_filter and pass_series and max_hops == 6:
        return replace(topo, query_paths=query)
    query_ids = {eid for path in query for eid in path.edge_ids}
    edges = tuple(
        e
        for e in topo.edges
        if (domain in ("all", e.domain))
        and (not net_filter or net_filter in e.nets or e.edge_id in query_ids)
        and (pass_series or not e.series_components)
    )
    ids = {e.edge_id for e in edges}
    refs = {r for e in edges for r in (e.source_ref, e.target_ref)}
    nets = {n for e in edges for n in e.nets}
    power = tuple(
        s
        for s in topo.power_tree
        if domain in ("all", "power")
        and (not net_filter or s.rail_net in nets or s.rail_net == net_filter)
    )
    clock = tuple(
        c
        for c in topo.clock_tree
        if domain in ("all", "clock")
        and (not net_filter or net_filter in c.nets)
        and (pass_series or not c.damping_resistor_refs)
    )
    for stage in power:
        refs.update((stage.feeder_ref, *stage.load_refs))
        nets.add(stage.rail_net)
    nodes = tuple(n for n in topo.nodes if n.refdes in refs)
    data = tuple(
        p for p in topo.data_paths if len(p.edge_ids) <= max_hops and ids.issuperset(p.edge_ids)
    )
    return replace(
        topo,
        edges=edges,
        nodes=nodes,
        power_tree=power,
        clock_tree=clock,
        data_paths=data,
        net_directory={n: v for n, v in topo.net_directory.items() if n in nets},
        summary=_summary(nodes, edges, power, clock, data),
        query_paths=query,
    )


def _summary(nodes, edges, power, clock, data):
    return dict(
        core_nodes=len(nodes),
        edges=len(edges),
        power_rails=len(power),
        clock_branches=len(clock),
        data_paths=len(data),
    )


_REGULATED_OUT = re.compile(r"(?:VREG_?OUT|(?:VDD|VD|VCC)\d+_(?:O|OUT)|[A-Z]*LDO_OUT)\d*", re.I)
_CONTROL_PIN = re.compile(
    r"(?:EN(?:ABLE)?|PG(?:OOD)?|FB|SENSE|OVC(?:UR)?|FAULT|RESET|CE|SHDN|NC)\d*#?", re.I
)


def _classify(parts, board, intent):
    names = {p.net for c in parts.values() for p in c.pins if p.net}
    gnd = {n for n in names if is_ground_like_net(n)}
    power = {n for n in names if is_power_or_supply_net(n)}
    if board:
        gnd.update(n for n, v in board.nets.items() if v.is_ground)
        power.update(n for n, v in board.nets.items() if v.is_power)
    # Voltage suffixes on enables, power-good and sense lines specify a
    # logic level. The parser and auto-drafted intent share this name heuristic.
    controls = {
        n
        for n in names
        if control_net(n)
        and not re.search(
            r"(?:^|[_/-])[ADP]?V(?:CC|DD)|^[+-]?\d+(?:[._]\d+)?V\d*[_/-](?:LED|ADC)", n, re.I
        )
    }
    power.update(n for n in names if re.fullmatch(r"[AD]\d+V\d+|[ABCDNP]?LDO\d+", n, re.I))
    power.difference_update(controls)
    if intent:
        gnd.update(intent.ground_nets)
        power.update(
            r.net
            for r in intent.rails
            if r.net not in controls or r.confirmed or not r.note.startswith("Auto-drafted")
        )
    links = defaultdict(set)
    for c in parts.values():
        if c.kind in ("inductor_bead", "fuse"):
            for a, b in c.channels():
                links[a].add(b)
                links[b].add(a)
        if c.kind not in ROLES:
            continue
        for pin in c.pins:
            name = pin.pin_name.upper()
            if not pin.net:
                continue
            if re.fullmatch(r"[ADPS]?GND\d*|VSS[ASQ]?\d*", name):
                gnd.add(pin.net)
            elif (
                re.fullmatch(r"(?:A|D|P|IO)?V(?:CC|DD|BUS|BAT|IN)[AQS]?\d*", name)
                or (
                    c.kind != "connector"
                    and re.fullmatch(r"(?:A|D|P|IO)?V(?:CC|DD)\d*[-_]\w+", name)
                )
                or re.fullmatch(r"[ABCDNP]?LDO(?:IN|OUT|\d+)", name)
                or _REGULATED_OUT.fullmatch(name)
                or pin.electrical_type in {"power", "power_in", "power_out"}
                or (c.converter and (SUPPLY_INPUT.fullmatch(name) or SUPPLY_OUTPUT.fullmatch(name)))
            ):
                power.add(pin.net)
    power = (power & names) - gnd
    queue = deque(power)
    while queue:
        for n in links[queue.popleft()] - gnd - power:
            power.add(n)
            queue.append(n)
    mates = detect_diff_pairs(ordered(names))
    classes = {
        n: (
            "ground"
            if n in gnd
            else "power"
            if n in power
            else "signal"
            if n in controls
            else classify_universal_net(n, is_diff_pair=n in mates)
        )
        for n in ordered(names)
    }
    return classes, mates


def _channels(parts, classes):
    shunts = defaultdict(dict)
    signals = defaultdict(list)
    supply = defaultdict(list)
    for part in parts.values():
        if part.kind in ROLES:
            continue
        nets = ordered(p.net for p in part.pins if p.net)
        paired = set()
        for a, b in part.channels():
            types = {classes[a], classes[b]}
            if "ground" in types or part.kind == "test_point":
                continue
            jumper = (
                part.kind == "resistor"
                and len(part.pins) == 2
                and not (part.placement and part.placement.dnp)
                and re.fullmatch(r"0(?:[.R]0+)?\s*(?:R|Ω|OHMS?)?", part.value.strip(), re.I)
            )
            if types == {"power"} and (
                jumper
                or part.kind
                in (
                    "inductor_bead",
                    "fuse",
                    "diode_esd",
                    "cm_choke",
                )
            ):
                graph = supply
            elif "power" not in types and part.kind != "diode_esd":
                graph = signals
            else:
                continue
            link = PassiveAttachment(part.ref, part.kind, "series", part.value, (a, b))
            graph[a].append((b, link))
            graph[b].append((a, link))
            paired.update((a, b))
        ground = any(classes[n] == "ground" for n in nets)
        if (
            not ground
            and not any(classes[n] == "power" for n in nets)
            and part.kind != "test_point"
        ):
            continue
        for n in nets:
            if n not in paired and classes[n] != "ground":
                # A pull-up belongs to its signal, not to every consumer of VCC.
                if (
                    classes[n] == "power"
                    and not ground
                    and any(classes[m] != "power" for m in nets)
                ):
                    continue
                shunts[n][part.ref] = PassiveAttachment(
                    part.ref, part.kind, "shunt_gnd" if ground else "shunt_power", part.value, nets
                )
    return signals, supply, shunts


def _indicator_legs(parts, classes, shunts):
    """Resolve a private LED-to-resistor junction without relabeling its copper net."""
    counts = Counter(p.net for c in parts.values() for p in c.pins if p.net)
    legs = {}
    for c in parts.values():
        if not is_indicator(c) or len(c.pins) != 2:
            continue
        for p in c.pins:
            if counts[p.net] != 2 or classes.get(p.net) in {"power", "ground"}:
                continue
            for link in shunts.get(p.net, {}).values():
                resistor = parts[link.refdes]
                if link.part_kind != "resistor" or len(resistor.pins) != 2:
                    continue
                if resistor.placement and resistor.placement.dnp:
                    continue
                rail = next((n for n in link.nets if n != p.net), "")
                if classes.get(rail) in {"power", "ground"}:
                    legs[c.ref, p.pin_number] = (rail, replace(link, role="series"))
    return legs


def _power_tree(parts, classes, supply, shunts, intent, indicator_legs=None):
    rails = [n for n in classes if classes[n] == "power"]
    specified = {r.net: r for r in intent.rails} if intent else {}
    volts = {n: guess_voltage_from_net_name(n) for n in rails}
    members = defaultdict(dict)
    load_links = {}
    for (ref, pin), (rail, link) in (indicator_legs or {}).items():
        if classes[rail] == "power":
            members[rail][ref] = pin
            load_links[rail, ref] = link
    # Keep switching nodes in the pin directory, but collapse LX -> L -> rail into one stage.
    roots = {}
    switches = set()
    declared_loads = {
        rail.net: set(rail.load_refs) | set(rail.sink_currents)
        for rail in specified.values()
        if rail.confirmed or not rail.note.startswith("Auto-drafted")
    }
    for c in parts.values():
        if c.kind not in ROLES:
            continue
        pins = [p for p in c.pins if classes.get(p.net) == "power"]
        for p in pins:
            if not _CONTROL_PIN.fullmatch(p.pin_name) or c.ref in declared_loads.get(p.net, ()):
                members[p.net].setdefault(c.ref, p.pin_number)
        inputs = [p for p in pins if SUPPLY_INPUT.fullmatch(p.pin_name)]
        outputs = [
            p
            for p in pins
            if SUPPLY_OUTPUT.fullmatch(p.pin_name)
            or _REGULATED_OUT.fullmatch(p.pin_name)
            or p.electrical_type == "power_out"
        ]
        if c.converter and not outputs and len({p.net for p in pins}) == 2:
            # PCB-only LDO: explicit regulator identity and two named supply rails.
            ranked = sorted(pins, key=lambda p: volts[p.net] or 0)
            if (volts[ranked[-1].net] or 0) > (volts[ranked[0].net] or 0):
                outputs = [ranked[0]]
                inputs = [ranked[-1]]
        if not c.converter:
            outputs = [
                p
                for p in pins
                if p.electrical_type == "power_out" or _REGULATED_OUT.fullmatch(p.pin_name)
            ]
        for p in outputs:
            target = p.net
            path = ()
            tag = "filter_switch" if c.kind == "power_switch" else "ldo"
            category, _ = device_category(c)
            if category in {"隔离电源", "降压转换器", "升压转换器", "升降压转换器"}:
                tag = "buck_boost"
            if SWITCHING.fullmatch(p.pin_name):
                tag = "buck_boost"
                legs = [(n, x) for n, x in supply[p.net] if x.part_kind == "inductor_bead"]
                if len(legs) == 1:
                    target, inductor = legs[0]
                    switches.add(p.net)
                    path = (inductor,)
            parent = next((i.net for i in inputs if i.net not in {target, p.net}), None)
            if c.ref not in declared_loads.get(target, ()):
                roots.setdefault(target, (parent, c.ref, tag, p.net, path))
    for n in rails:
        spec = specified.get(n)
        if spec:
            if spec.nominal_voltage_v is not None:
                volts[n] = spec.nominal_voltage_v
            # Auto-draft lists *candidates*, not user-confirmed drivers.
            if spec.confirmed or not spec.note.startswith("Auto-drafted"):
                driver = next((r for r in spec.source_refs if r in members[n]), None)
                if driver and (n not in roots or driver != roots[n][1]):
                    tag = "connector" if parts[driver].kind == "connector" else "filter_switch"
                    roots[n] = (None, driver, tag, n, ())
    stages = {}

    def feed(net):
        queue = deque([net])
        while queue:
            a = queue.popleft()
            for b, link in supply[a]:
                if b in roots or b in switches:
                    continue
                roots[b] = (a, link.refdes, "filter_switch", b, ())
                queue.append(b)

    for n in list(roots):
        feed(n)
    candidates = []
    for n in rails:
        for r in members[n]:
            if parts[r].kind == "connector" and r not in declared_loads.get(n, ()):
                priority = 0 if re.match("USB|BAT|DC|PWR", r, re.I) else 1
                candidates.append((priority, -(volts[n] or 0), natural_sort_key(r), r, n))
    for _, _, _, r, n in sorted(candidates):
        if n not in roots and n not in switches:
            roots[n] = (None, r, "connector", n, ())
            feed(n)
    for n in sorted(rails, key=lambda n: -(volts[n] or 0)):
        if n not in roots and n not in switches:
            roots[n] = (None, "", "inferred_root", n, ())
            feed(n)
    # A feedback network or competing drivers can imply cycles. Break at a stable root.
    for n in ordered(roots):
        trail = set()
        cur = n
        while cur in roots:
            parent, *rest = roots[cur]
            trail.add(cur)
            if parent in trail or parent not in roots:
                if rest[0] and parts[rest[0]].kind not in ROLES:
                    roots[cur] = (None, "", "inferred_root", cur, ())
                else:
                    roots[cur] = (None, *rest)
                break
            cur = parent

    def lineage(n):
        while n:
            yield n
            n = roots[n][0]

    paths = []
    for net in sorted(ordered(roots), key=lambda n: len(list(lineage(n)))):
        parent, ref, kind, source_net, series = roots[net]
        attached = shunts[net]
        caps = ordered(
            r for r, x in attached.items() if x.part_kind == "capacitor" and x.role == "shunt_gnd"
        )
        protection = {r for r, x in attached.items() if x.part_kind == "diode_esd"}
        coils = {x.refdes for x in series}
        feeder = ref
        chain = [net]
        if ref and parts[ref].kind not in ROLES:
            if parts[ref].kind in {"diode_esd", "fuse"}:
                protection.add(ref)
            elif parts[ref].kind != "resistor":
                coils.add(ref)
            for n in lineage(net):
                prev, feeder, _, source_net, upstream = roots[n]
                if not feeder or parts[feeder].kind in ROLES:
                    series = upstream + series
                    break
                link = next(x for m, x in supply[n] if m == prev and x.refdes == feeder)
                series = (link, *series)
                chain.append(prev)
        loads = ordered(set(members[net]) - {feeder})
        if feeder:
            for load in loads:
                link = load_links.get((net, load))
                target = next(n for n in link.nets if n != net) if link else net
                paths.append(
                    (
                        feeder,
                        load,
                        net,
                        ordered([source_net, *chain, target]),
                        (*series, link) if link else series,
                        dict(
                            source_pin=members[source_net].get(feeder, ""),
                            target_pin=members[net][load],
                            source_net=source_net,
                            target_net=target,
                        ),
                    )
                )
        depth = stages[parent].depth + 1 if parent else 0
        stages[net] = PowerTreeStage(
            f"rail_{len(stages) + 1}",
            net,
            volts[net],
            parent,
            ref,
            kind,
            ordered(coils),
            ordered(protection),
            caps,
            loads,
            depth,
            dict(
                loads=len(loads),
                decoupling=len(caps),
                protection=len(protection),
                inductors=len(coils),
                series=len(coils | ({ref} if ref in protection else set())),
                shunt=len(attached),
                total_components=len(
                    set(loads) | set(attached) | coils | protection | ({ref} if ref else set())
                ),
            ),
            decoupling_cap_values={r: _cap_value_candidates(parts[r]) for r in caps},
        )
    return tuple(stages.values()), paths


def _cap_value_candidates(part: Part) -> tuple[str, ...]:
    # A rail without a load path has no edge carrying its shunt values.
    attrs = part.placement.attributes if part.placement else {}
    values = [
        part.value,
        *(v for k, v in attrs.items() if k.lower() in {"value", "capacitance", "容值", "电容量"}),
        part.device.get("value"),
        part.device.get("description"),
        part.model,
    ]
    return tuple(dict.fromkeys(v for v in values if v))


def refine_draft_boundaries(
    board: BoardGeometry, draft: PowerIntent, pinout: ProjectPinNetlist | None
) -> dict:
    """Reuse only the power-tree stage, without building signal paths or a UI graph."""
    from_schematic = pinout is not None and pinout.source_kind != "pcb_pad_fallback"
    if pinout is None:
        from .pinout import build_project_pin_netlist

        pinout = build_project_pin_netlist(
            (), project_name=board.name, source_kind="pcb_pad_fallback"
        )
    parts = fuse_parts(pinout, board)
    # Do not feed the refdes guesses back into the graph as declared sources.
    classes, _ = _classify(parts, board, None)
    _, supply, shunts = _channels(parts, classes)
    stages, _ = _power_tree(parts, classes, supply, shunts, None)
    excluded = {c.refdes for c in board.components if c.dnp}
    pads = board.net_to_refs()
    drivers = defaultdict(set)
    for part in parts.values():
        for pin in part.pins:
            if pin.electrical_type == "power_out" or (
                part.converter and SUPPLY_OUTPUT.fullmatch(pin.pin_name)
            ):
                drivers[pin.net].add(part.ref)
    for stage in stages:
        rail = draft.get_rail(stage.rail_net)
        source = stage.feeder_ref
        members = set(pads.get(stage.rail_net, ())) - excluded
        if not rail or not source or source not in members:
            continue
        outputs = drivers[rail.net] & members
        if outputs and outputs != {source}:
            rail.role_source = "conflict"
            continue
        # Connector priority alone cannot resolve competing source candidates.
        if stage.feeder_kind == "connector" and rail.source_refs != [source]:
            continue
        loads = sorted((set(stage.load_refs) & members) - {source})
        optional = [r for r in loads if parts[r].kind == "connector"]
        onboard = [r for r in loads if r not in optional]
        if not onboard:
            continue
        rail.source_refs = [source]
        rail.load_refs = onboard
        rail.optional_load_refs = optional
        rail.role_source = "schematic" if outputs and from_schematic else "pcb_topology"
    return parts


def _nodes(parts, classes, mates, shunts, power, indicator_legs, decap_proximity_mm):
    drivers = {(s.feeder_ref, s.rail_net) for s in power}
    # Allow for coordinate round-off when a mil conversion lands on the boundary.
    radius_sq = (decap_proximity_mm + 1e-9) ** 2
    nodes = []
    terminals = defaultdict(list)
    for c in parts.values():
        if c.kind not in ROLES:
            continue
        location = c.placement
        category_info = device_category(c)
        ethernet = c.kind == "connector" and (
            re.match(r"RJ\d", c.ref, re.I) or category_info[0] == "网口"
        )
        spi_display = category_info[0] == "显示屏接口" and {"CS", "DC"} <= {
            p.pin_name.upper() for p in c.pins
        }
        ports = defaultdict(list)
        local = set()
        same_page = set()
        for p in c.pins:
            if not p.net:
                continue
            category = classes[p.net]
            group = ""
            leg = indicator_legs.get((c.ref, p.pin_number))
            if leg:
                direction = "ground" if classes[leg[0]] == "ground" else "power_in"
            elif category == "ground":
                direction = "ground"
            elif category == "power":
                driver = (c.ref, p.net) in drivers or (
                    c.converter and SWITCHING.fullmatch(p.pin_name)
                )
                direction = "power_out" if driver else "power_in"
                if _CONTROL_PIN.fullmatch(p.pin_name) and not driver:
                    direction = "input"
                for ref, cap in shunts[p.net].items():
                    if cap.part_kind != "capacitor" or cap.role != "shunt_gnd":
                        continue
                    other = parts[ref].placement
                    if location and other:
                        if (location.x_mm - other.x_mm) ** 2 + (
                            location.y_mm - other.y_mm
                        ) ** 2 <= radius_sq:
                            local.add(ref)
                    elif p.page_title and any(
                        k.page_title == p.page_title for k in parts[ref].pins
                    ):
                        # A schematic page alone cannot establish a distance in mm.
                        same_page.add(ref)
            else:
                direction = signal_direction(c, p)
                group = bus_group(p.net, p.pin_name, mates)
                if ethernet and re.fullmatch(r"D[PN]_\d+", p.net, re.I):
                    group = "ETH"
                if spi_display and group == "I2C" and p.pin_name.upper() in {"SDA", "SCL"}:
                    group = "SPI"
            port = TopologyPort(p.pin_number, p.pin_name, p.net, category, direction, group)
            if leg or category in {"ground", "power"}:
                ports["power"].append(port)
            else:
                ports[direction if direction in {"input", "output"} else "bidir"].append(port)
                terminals[p.net].append((c.ref, port))
        if (
            is_indicator(c)
            and len(c.pins) == 2
            and {p.direction for p in ports["power"]} == {"ground", "power_in"}
        ):
            category_info = ("电源指示灯", "pinout")
        nodes.append(
            TopologyNode(
                c.ref,
                c.kind,
                ROLES[c.kind],
                c.value,
                c.symbol,
                c.footprint,
                location.layer if location else "",
                location.x_mm if location else None,
                location.y_mm if location else None,
                tuple(ports["input"]),
                tuple(ports["output"]),
                tuple(ports["bidir"]),
                tuple(ports["power"]),
                ordered(local),
                *category_info,
                c.model,
                c.device.get("manufacturer", ""),
                c.device.get("supplier_part", ""),
                c.device.get("part_name", ""),
                c.device.get("description", ""),
                c.device.get("package", ""),
                ordered(same_page),
            )
        )
    return tuple(nodes), terminals


def _channels_from(net, signals):
    """Shortest physical branch per pair of nets, without counting adjacent stubs."""
    queue = deque([(net, (net,), ())])
    seen = {net}
    while queue:
        current, nets, series = queue.popleft()
        yield current, nets, series
        for target, x in signals[current]:
            if target not in seen:
                seen.add(target)
                queue.append((target, (*nets, target), (*series, x)))


def _signal_edges(parts, signals, terminals):
    groups = defaultdict(list)
    indicators = {c.ref for c in parts.values() if is_indicator(c)}
    oscillator_nets = {
        net
        for net, pins in terminals.items()
        if any(parts[r].kind == "clock_source" for r, _ in pins)
    }
    for a in ordered(terminals):
        for b, nets, series in _channels_from(a, signals):
            if b < a or b not in terminals:
                continue
            for left, p in terminals[a]:
                for right, q in terminals[b]:
                    if left == right or (a == b and left > right):
                        continue
                    source = parts[left].kind == "clock_source"
                    target = parts[right].kind == "clock_source"
                    clock = (
                        source
                        or target
                        or clock_signal(a, p.pin_name)
                        or clock_signal(b, q.pin_name)
                    )
                    group = signal_bus(a, b, p.bus_group, q.bus_group)
                    if a != b and a in oscillator_nets and b in oscillator_nets:
                        continue
                    if not (source or target) and (a in oscillator_nets or b in oscillator_nets):
                        # Multiple taps of the same crystal are not downstream clocks.
                        continue
                    if clock:
                        group = "时钟"
                    elif not group:
                        group = (
                            "GPIO"
                            if re.match(r"^P[A-Z]\d+", a, re.I)
                            else (b if a.startswith("$") else a)
                        )
                    # Preserve both directions when TX and RX belong to one bus.
                    sign = {"output": 1, "input": -1}
                    delta = sign.get(p.direction, 0) - sign.get(q.direction, 0)
                    if source or target:
                        delta = int(source) - int(target)
                    elif (left in indicators) != (right in indicators):
                        lamp = p if left in indicators else q
                        delta = (1 if lamp is p else -1) * sign.get(lamp.direction, 0)
                    if left > right:
                        left_pair, right_pair = (right, q), (left, p)
                        delta = -delta
                    else:
                        left_pair, right_pair = (left, p), (right, q)
                    groups["clock" if clock else "data", left_pair[0], right_pair[0], group].append(
                        (delta, left_pair[1], right_pair[1], nets, series)
                    )

    def rank(ref):
        c = parts[ref]
        if c.kind == "connector":
            sink = re.search(r"USB-A|OUTPUT|HDMI", c.footprint, re.I)
            return 3 if sink or ref.startswith("H") else 0
        return 2 if c.kind == "mcu_soc" else 1

    for (domain, a, b, label), channels in groups.items():
        signs = {delta > 0 for delta, *_ in channels if delta}
        bidir = len(signs) != 1
        reverse = (rank(b) < rank(a)) if bidir else False in signs
        if reverse:
            a, b = b, a
        nets = set()
        series = {}
        pairs = []
        for _, p, q, branch, links in channels:
            if reverse:
                p, q = q, p
            nets.update(branch)
            series.update((x.refdes, x) for x in links)
            pairs.append(
                dict(
                    source_pin=p.pin_number,
                    target_pin=q.pin_number,
                    source_net=p.net,
                    target_net=q.net,
                )
            )
        yield (
            domain,
            a,
            b,
            bidir,
            label,
            ordered(nets),
            tuple(pairs),
            tuple(series[r] for r in ordered(series)),
        )


def _clock_branches(parts, edges):
    out = defaultdict(list)
    for edge in edges:
        if edge.domain == "clock":
            out[edge.source_ref].append(edge)
    branches = []
    for ref in ordered(out):
        initial = out[ref]
        if parts[ref].kind != "clock_source" and any(
            ref == e.target_ref for group in out.values() for e in group
        ):
            continue
        targets = ordered(e.target_ref for e in initial)
        reached = {ref, *targets}
        queue = deque(targets)
        fanout = []
        all_edges = list(initial)
        while queue:
            for e in out.get(queue.popleft(), ()):
                if e.target_ref in reached:
                    continue
                reached.add(e.target_ref)
                queue.append(e.target_ref)
                all_edges.append(e)
                fanout.append(dict(source_ref=e.source_ref, target_ref=e.target_ref, nets=e.nets))
        caps = ordered(
            x.refdes for e in initial for x in e.shunt_components if x.part_kind == "capacitor"
        )
        resistors = ordered(
            x.refdes for e in all_edges for x in e.series_components if x.part_kind == "resistor"
        )
        nets = ordered(n for e in all_edges for n in e.nets)
        branches.append(
            ClockBranch(
                f"clock_{len(branches) + 1}",
                ref,
                parts[ref].value,
                caps,
                resistors,
                targets,
                tuple(fanout),
                nets,
                dict(
                    load_caps=len(caps),
                    damping=len(resistors),
                    targets=len(targets),
                    total_components=len(reached | set(caps) | set(resistors)),
                ),
            )
        )
    return tuple(branches)


def extract_board_topology(
    pinout: ProjectPinNetlist,
    board: BoardGeometry | None = None,
    intent: PowerIntent | None = None,
    *,
    decap_proximity_mm: float = DEFAULT_DECAP_PROXIMITY_MM,
    include_hash: bool = True,
) -> BoardTopology:
    decap_proximity_mm = validate_decap_proximity_mm(decap_proximity_mm)
    parts = fuse_parts(pinout, board)
    classes, mates = _classify(parts, board, intent)
    signals, supply, shunts = _channels(parts, classes)
    indicator_legs = _indicator_legs(parts, classes, shunts)
    power, feeds = _power_tree(parts, classes, supply, shunts, intent, indicator_legs)
    nodes, terminals = _nodes(
        parts, classes, mates, shunts, power, indicator_legs, decap_proximity_mm
    )
    edges = []

    def connect(domain, a, b, bidir, label, nets, pairs, series):
        inline = {x.refdes for x in series}
        attached = {r: x for n in nets for r, x in shunts[n].items() if r not in inline}
        edges.append(
            TopologyEdge(
                f"edge_{len(edges) + 1}",
                domain,
                a,
                b,
                "bidirectional" if bidir else "forward",
                label,
                nets,
                pairs,
                series,
                tuple(attached[r] for r in ordered(attached)),
                dict(
                    series=len(inline),
                    shunt=len(attached),
                    total_passive=len(inline) + len(attached),
                ),
                signal_groups(label, nets, mates) if domain == "data" else (),
            )
        )

    for a, b, label, nets, series, pair in feeds:
        connect("power", a, b, False, label, nets, (pair,), series)
    for row in _signal_edges(parts, signals, terminals):
        connect(*row)
    clock = _clock_branches(parts, edges)
    kinds = {n.refdes: n.kind for n in nodes}
    starts = sorted(
        (r for r in kinds if kinds[r] == "connector"), key=lambda r: not r.startswith("USB")
    )
    paths = _walk(
        kinds,
        [e for e in edges if e.domain == "data"],
        starts,
        "",
        max_hops=6,
        limit=128,
        automatic=True,
    )
    paths.sort(
        key=lambda p: (
            not p.node_chain[0].startswith("USB"),
            kinds[p.node_chain[-1]] != "connector",
            not p.node_chain[-1].startswith("USB"),
            -len(p.edge_ids),
            not any(h["label"] == "GPIO" for h in p.hops),
        )
    )
    directory = {
        n: dict(net_class=k, pins=[], shunt_refs=ordered(shunts[n])) for n, k in classes.items()
    }
    for c in parts.values():
        for p in c.pins:
            if p.net:
                directory[p.net]["pins"].append(f"{c.ref}.{p.pin_number}")
    topo = BoardTopology(
        pinout.project_name,
        pinout.source_kind,
        _summary(nodes, edges, power, clock, paths),
        nodes,
        tuple(edges),
        power,
        clock,
        tuple(paths),
        directory,
        pinout.parse_warnings,
        decap_proximity_mm=decap_proximity_mm,
    )
    if not include_hash:
        return topo
    return replace(topo, content_hash=hashlib.sha256(_json(topo).encode()).hexdigest())
