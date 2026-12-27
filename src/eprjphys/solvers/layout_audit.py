"""Read-only functional placement, interference and candidate regression checks."""

from __future__ import annotations

import hashlib
import heapq
import inspect
import json
import math
import re
from collections import defaultdict
from itertools import pairwise

import shapely as sh

from eprjphys.core.layout_limits import LAYOUT_LIMITS
from eprjphys.core.net_classification import (
    is_ground_like_net,
    is_power_or_supply_net,
    is_unassigned_net_name,
)
from eprjphys.core.power_components import nets, other, stage_contacts
from eprjphys.solvers import (
    ampacity,
    commutation,
    decap_escape,
    diff_geometry_rules,
    functional_loops,
    functional_space,
    layout_choice,
    layout_gate,
    layout_repairs,
    route_quality,
    routing_search,
    sense_pair,
    thermal_escape,
)
from eprjphys.solvers.assembly_check import check_assembly, read_root
from eprjphys.solvers.layout_model import LayoutContext
from eprjphys.solvers.stitch_coverage import pad_shape

SCHEMA = "eprjphys.layout-audit.v1"
_SENSITIVE = re.compile(
    r"(?:V?FB|FDBK|FEEDBACK|ADJ|COMP|V?SENSE[PN+-]?|V?REF[PN+-]?|XI|XO|XIN|XOUT|OSCIN|OSCOUT|XTAL|RESET|NRST|AIN[PN+-]?)\d*"
)
_DIFF_GEOMETRY_AUDIT_RULES = (
    diff_geometry_rules.SI_MEANDER_GEOMETRY,
    diff_geometry_rules.SI_DIFF_ASYMMETRIC_FANOUT,
    diff_geometry_rules.SI_DIFF_WIDTH_UNIFORMITY,
    diff_geometry_rules.SI_DIFF_GAP_UNIFORMITY,
    diff_geometry_rules.SI_TRACE_RIGHT_OR_ACUTE_ANGLE,
)


def _is_diff_geometry_blocking(finding: diff_geometry_rules.DiffGeometryFinding) -> bool:
    if finding.blocking:
        return True
    if finding.rule_id == diff_geometry_rules.SI_MEANDER_GEOMETRY:
        return True
    details = finding.details or {}
    if finding.rule_id == diff_geometry_rules.SI_DIFF_WIDTH_UNIFORMITY:
        rel_pct = float(details.get("rel_deviation_pct") or 0.0)
        abs_dev = float(details.get("abs_deviation_mm") or 0.0)
        delta_z = abs(float(details.get("delta_z_diff_ohm") or 0.0))
        return rel_pct > 15.0 or abs_dev > 0.03 or delta_z >= 5.0
    if finding.rule_id == diff_geometry_rules.SI_DIFF_GAP_UNIFORMITY:
        span = float(details.get("span_mm") or 0.0)
        max_gap = float(details.get("max_gap_mm") or 0.0)
        s_nom = float(details.get("nominal_gap_mm") or 0.0)
        two_sided = bool(details.get("two_sided"))
        return span > 2.5 or (s_nom > 0.0 and max_gap > 2.5 * s_nom) or two_sided
    return False


def _diff_geometry_scope(finding: diff_geometry_rules.DiffGeometryFinding) -> str:
    if finding.rule_id in {
        diff_geometry_rules.SI_DIFF_GAP_UNIFORMITY,
        diff_geometry_rules.SI_DIFF_ASYMMETRIC_FANOUT,
    }:
        primary = finding.pair or finding.net
    else:
        primary = finding.net or finding.pair
    parts = [p for p in (primary, finding.refdes, finding.layer) if p]
    return "/".join(parts) or "board"


def fab_bodies(path):
    """Stroked projection model, distinct from nominal collision envelopes."""
    return check_assembly(read_root(path))[1]


def _id(p):
    return f"{p.refdes}.{p.pin}"


def _connections(ctx):
    """Pair actual same-net lands from pin functions and converter terminal roles."""
    pairs = {}
    sensitive = set()
    taps = {}
    emitters = {r for r, part in ctx.parts.items() if part.kind == "inductor_bead"}

    def link(role, a, b):
        if a.net == b.net and a.refdes != b.refdes:
            pairs[role, _id(a), _id(b)] = (a, b)

    for a in ctx.pads:
        if a.refdes not in ctx.parts or a.net in ctx.grounds:
            continue
        fn = ctx.function(a)
        if not _SENSITIVE.fullmatch(fn):
            continue
        if a.net not in ctx.rails:
            sensitive.add(a.net)
        for dev in ctx.attached[a.net]:
            if dev.kind not in {"resistor", "capacitor", "clock_source", "inductor_bead"}:
                continue
            for b in ctx.pads_for(dev.ref, a.net):
                link(fn, a, b)
            remote = other(dev, a.net)
            if dev.kind == "resistor" and remote in ctx.rails:
                for p in ctx.pads_for(dev.ref, remote):
                    taps[_id(p)] = p
    for stage in ctx.stages.values():
        for ref in (stage.coil, stage.rectifier, stage.high_side, stage.low_side):
            if ref and ref != stage.ref:
                emitters.add(ref)
        for a in ctx.pads_for(stage.ref, stage.switch) if stage.switch else []:
            for ref in sorted(
                {stage.coil, stage.rectifier, stage.high_side, stage.low_side} - {stage.ref, ""}
            ):
                for b in ctx.pads_for(ref, stage.switch):
                    link("commutation" if ref != stage.coil else "magnetic", a, b)
        for ref, net, ground, role in (
            (stage.high_side or stage.ref, stage.src, stage.ground_in, "input_bypass"),
            (stage.terminal, stage.dst, stage.ground_out, "output_filter"),
        ):
            terminals = ctx.pads_for(ref, net)
            if ref == stage.ref:
                terminals = stage_contacts(
                    ctx.parts[ref], terminals, "input" if role == "input_bypass" else "output"
                )
            for a in terminals:
                for dev in ctx.attached[net]:
                    if dev.kind == "capacitor" and ground in nets(dev):
                        for b in ctx.pads_for(dev.ref, net):
                            link(role, a, b)
    return pairs, sensitive, taps, emitters


def _branch(ctx, pad):
    """Follow the unbranched sense stub to the first pad, junction or plane."""
    tracks = [t for t in ctx.board.traces if t.net == pad.net]
    spans = [sh.LineString([t.start_mm, t.end_mm]) for t in tracks]
    copper = defaultdict(list)
    copper[pad.layer].append(pad_shape(pad))
    ends = defaultdict(list)
    for p in ctx.pads:
        if p.net == pad.net and p != pad:
            ends[p.layer].append(pad_shape(p))
    pos = sh.Point(pad.x_mm, pad.y_mm)
    layer = pad.layer
    used = set()
    vias = [v for v in ctx.board.vias if v.net == pad.net]
    visited = set()
    complete = False
    while True:
        if used and (
            any(g.distance(pos) < 1e-6 for g in ends[layer])
            or ctx.copper.plane(pad.net, layer).covers(pos)
        ):
            complete = True
            break
        choices = [
            i
            for i, t in enumerate(tracks)
            if i not in used
            and t.layer == layer
            and (
                spans[i].distance(pos) < 1e-6 or (not used and pad_shape(pad).intersects(spans[i]))
            )
        ]
        if len(choices) > 1:
            complete = bool(used)
            break
        if not choices:
            nearby = [
                (i, v)
                for i, v in enumerate(vias)
                if i not in visited and math.dist((v.x_mm, v.y_mm), pos.coords[0]) < 1e-6
            ]
            if len(nearby) != 1:
                break
            i, v = nearby[0]
            visited.add(i)
            layers = ctx.copper.layers
            if v.start_layer not in layers or v.end_layer not in layers:
                break
            lo, hi = sorted([layers.index(v.start_layer), layers.index(v.end_layer)])
            through = layers[lo : hi + 1]
            if layer not in through:
                break
            for level in through:
                copper[level].append(pos.buffer(v.pad_mm / 2))
            outgoing = {
                t.layer
                for k, t in enumerate(tracks)
                if k not in used and t.layer in through and spans[k].distance(pos) < 1e-6
            }
            if len(outgoing) != 1:
                break
            layer = outgoing.pop()
            continue
        i = choices[0]
        t = tracks[i]
        # A branch can end on the interior of a single unsplit trunk. In that
        # case there is one geometry but two outgoing directions, not a stub.
        if used and all(pos.distance(sh.Point(pt)) > 1e-6 for pt in spans[i].coords):
            complete = True
            break
        used.add(i)
        a, b = sorted(spans[i].coords, key=lambda x: pos.distance(sh.Point(x)))
        line = sh.LineString([a, b])
        stop = line.length
        # A tee may lie in the middle of a long unsplit segment.
        for k, tr in enumerate(tracks):
            if k in used or tr.layer != layer:
                continue
            inter = line.intersection(spans[k])
            if inter.geom_type == "Point" and not inter.is_empty:
                distance = line.project(inter)
                if 1e-6 < distance < stop - 1e-6:
                    stop = distance
        pos = line.interpolate(stop)
        copper[layer].append(sh.LineString([a, pos.coords[0]]).buffer(t.width_mm / 2, quad_segs=24))
        if stop < line.length - 1e-6:
            complete = True
            break
    return {k: sh.union_all(v) for k, v in copper.items()}, complete


def _shield(ctx, overlap, layer, face):
    levels = ctx.copper.layers
    i, j = sorted((levels.index(layer), levels.index(face)))
    for middle in levels[i + 1 : j]:
        if any(
            p.drill_mm and overlap.distance(sh.Point(p.x_mm, p.y_mm)) < p.drill_mm / 2
            for p in ctx.board.pads
        ):
            continue
        if any(
            v.drill_mm
            and overlap.distance(sh.Point(v.x_mm, v.y_mm)) < v.drill_mm / 2
            and v.start_layer in levels
            and v.end_layer in levels
            and min(levels.index(v.start_layer), levels.index(v.end_layer))
            <= levels.index(middle)
            <= max(levels.index(v.start_layer), levels.index(v.end_layer))
            for v in ctx.board.vias
        ):
            continue
        for ground in sorted(ctx.grounds):
            fill = ctx.copper.plane(ground, middle)
            if any(poly.covers(overlap) for poly in sh.get_parts(fill)):
                return middle
    return None


def _centerline(ctx, a, b):
    """Planar trace graph with T-junctions split and pad-centre access lengths."""
    if a.layer != b.layer:
        return None
    lines = [
        sh.LineString([t.start_mm, t.end_mm])
        for t in ctx.board.traces
        if t.net == a.net and t.layer == a.layer
    ]
    if not lines:
        return None
    graph = defaultdict(dict)

    def point(pt):
        return tuple(round(c, 7) for c in pt)

    def link(u, v):
        graph[u][v] = graph[v][u] = math.dist(u, v)

    for piece in sh.get_parts(sh.union_all(lines)):
        for u, v in pairwise(piece.coords):
            link(point(u), point(v))
    for p in ctx.pads:
        if p.layer != a.layer or p.net != a.net:
            continue
        land = pad_shape(p).buffer(1e-7)
        for node in list(graph):
            if land.covers(sh.Point(node)):
                link(point((p.x_mm, p.y_mm)), node)
    dest = point((b.x_mm, b.y_mm))
    queue = [(0.0, point((a.x_mm, a.y_mm)))]
    visited = set()
    while queue:
        d, k = heapq.heappop(queue)
        if k in visited:
            continue
        if k == dest:
            return d
        visited.add(k)
        for node, cost in graph[k].items():
            if node not in visited:
                heapq.heappush(queue, (d + cost, node))
    return None


def compare(baseline, current):
    """Keep the incumbent on tradeoffs. Never turn missing endpoints into gains."""
    if baseline.get("schema") != SCHEMA or baseline.get("conditions") != current["conditions"]:
        raise ValueError("incompatible topology, schema or operating conditions")
    before, after = baseline["metrics"], current["metrics"]
    changes = {"improved": [], "regressed": [], "unverified": []}
    for key in sorted(before.keys() | after.keys()):
        a, b = before.get(key), after.get(key)
        if a is None or b is None:
            changes["unverified"].append(key)
            continue
        if abs(a - b) < 1e-6:
            continue
        more = key.startswith(("clearance/", "margin/"))
        changes["improved" if (b > a) == more else "regressed"].append(
            dict(metric=key, before=a, after=b)
        )
    changes["new_findings"] = sorted(set(current["findings"]) - set(baseline["findings"]))
    changes["resolved"] = sorted(set(baseline["findings"]) - set(current["findings"]))
    if changes["new_findings"] or changes["regressed"]:
        decision = (
            "review_tradeoff" if changes["improved"] or changes["resolved"] else "keep_baseline"
        )
    elif changes["unverified"] or current["unknown"]:
        decision = "incomplete"
    elif changes["improved"] or changes["resolved"]:
        decision = "prefer_candidate"
    else:
        decision = "equivalent"
    losses = layout_choice.safeguards(baseline, current)
    return dict(decision="unsafe_regression" if losses else decision, lost_paths=losses, **changes)


def audit(
    board,
    *,
    bodies=None,
    sensitive=(),
    emitters=(),
    ratings=None,
    loads=None,
    rise_c=10.0,
    descriptions=None,
    baseline=None,
    paths=(),
    heating=False,
    assembly=None,
    copper_loops=None,
    placement=None,
    routing=None,
    metal=None,
    loop_options=None,
    space_options=None,
    decap_escape_max_mm=None,
):
    ctx = LayoutContext(board)
    pairs, signals, taps, aggressors = _connections(ctx)
    signals.update(sensitive)
    aggressors.update(emitters)
    bodies = bodies or {}
    findings, unknown, links, checks = [], [], [], []
    metrics = {}

    def metric(key, value):
        metrics[key] = None if value is None else round(float(value), 6)

    routes = ctx.copper.routes_exact(pairs.values())
    for (role, left, right), (a, b) in sorted(pairs.items()):
        k = f"{role}/{left}/{right}"
        gap = pad_shape(a).distance(pad_shape(b))
        route = routes[a, b]
        direct = math.hypot(a.x_mm - b.x_mm, a.y_mm - b.y_mm)
        length = route.length if route else None
        centerline = _centerline(ctx, a, b) if route and _SENSITIVE.fullmatch(role) else None
        if _SENSITIVE.fullmatch(role):
            metric("centerline/" + k, centerline)
        metric("gap/" + k, gap)
        metric("length/" + k, length)
        links.append(
            dict(
                role=role,
                start=left,
                end=right,
                net=a.net,
                gap_mm=round(gap, 5),
                center_mm=round(direct, 5),
                route_mm=metrics["length/" + k],
                trace_centerline_mm=metrics.get("centerline/" + k),
                vias=route.hops if route else None,
            )
        )
        if route is None:
            unknown.append("unrouted/" + k)
        if role in {"FB", "VFB", "ADJ", "FEEDBACK", "FDBK", "VSENSE"} and LAYOUT_LIMITS[
            "LAY_FEEDBACK_LENGTH"
        ].tripped(centerline or length or direct):
            findings.append("long_control/" + k)
        # The mounting distance is a ranking cue, not a universal millimetre rule.
        if role in {"commutation", "input_bypass", "magnetic", "output_filter"}:
            span = max(a.width_mm, a.height_mm, b.width_mm, b.height_mm)
            if gap > span:
                findings.append("review_spacing/" + k)
    switching = commutation.optimize(
        ctx, pairs, placement or {}, (assembly or {}).get("required_gaps_mm", {})
    )
    for loop in switching["loops"]:
        if not loop["complete"]:
            findings.append("review_loop_scope/" + loop["stage"] + "/" + loop["device"])
        for leg in loop["legs"]:
            leg_id = "/".join([leg["role"], leg["start"], leg["end"]])
            metric("stretch/" + leg_id, leg["stretch"])
            if leg["status"] == "unchecked":
                unknown.append("planar_loop/" + leg_id)
            elif leg["status"] == "blocked":
                findings.append("critical_loop/" + leg_id)
    pickups = sense_pair.evaluate(ctx, _centerline)
    for row in pickups:
        key = "sense_pair/" + "/".join(row["inputs"])
        if row["status"] == "unchecked":
            unknown.append(key)
            continue
        for side in ("positive", "negative"):
            signals.update(seg["net"] for seg in row[side]["segments"])
            metric(key + "/" + side, row[side]["copper_mm"])
        metric(key + "/skew", row["skew_mm"])
        if row["projected_loop_mm2"] is not None:
            metric(key + "/loop_area", row["projected_loop_mm2"])
        for issue in row["issues"]:
            findings.append(key + "/" + issue)
    cooling = thermal_escape.evaluate(ctx)
    for item in cooling:
        key = "thermal_escape/" + item["ref"] + "." + item["pin"]
        metric("unconnected/" + key, item["inside_count"] - item["connected_count"])
        if item["status"] != "pass":
            findings.append(key)
    routing = routing or {}
    by_pad_id = defaultdict(set)
    for p in ctx.pads:
        if p.net:
            by_pad_id[_id(p)].add(p.net)
    power_nets = set()
    for left, right, amps in paths:
        if amps >= 1.0:
            left_nets = by_pad_id.get(left, set())
            right_nets = by_pad_id.get(right, set())
            power_nets.update((left_nets & right_nets) or (left_nets | right_nets))
    rq_kwargs = dict(routing)
    if "power_nets" in inspect.signature(route_quality.evaluate).parameters:
        rq_kwargs["power_nets"] = set(rq_kwargs.get("power_nets") or ()) | power_nets
    quality = route_quality.evaluate(ctx, **rq_kwargs)
    if not quality["pairs"] and (
        routing.get("balanced_vias")
        or any(routing.get(k) is not None for k in ("max_vias", "max_skew", "gap", "unpaired"))
    ):
        unknown.append("unresolved_pair_scope")
    if not quality["returns"] and routing.get("return_gap") is not None:
        unknown.append("unresolved_return_scope")
    if not quality["trunks"] and routing.get("stub") is not None:
        unknown.append("unresolved_trunk_scope")
    for row in quality["trunks"]:
        key = "trunk/" + row["net"]
        metric(key + "/stub", row.get("max_stub_mm"))
        metric(key + "/length", row.get("length_mm"))
        metric(key + "/vias", row.get("via_count"))
        if row["status"] == "unchecked":
            unknown.append(key)
        for issue in row["issues"]:
            critical = issue.startswith("stub/") and routing.get("stub") is not None
            findings.append(("route_limit/" if critical else "") + key + "/" + issue)
    for row in quality["pairs"]:
        key = "differential/" + "/".join(row["nets"])
        metric(key + "/skew", row.get("skew_mm"))
        metric(key + "/via_imbalance", row.get("via_imbalance"))
        metric(key + "/worst_stub", row.get("worst_stub_mm"))
        if row["status"] == "unchecked":
            unknown.append(key)
            continue
        for net, leg in zip(row["nets"], row["legs"], strict=True):
            metric(key + "/break/" + net, leg["longest_uncoupled_mm"])
            metric(key + "/uncoupled/" + net, leg["uncoupled_mm"])
        for issue in row["issues"]:
            critical = issue in row["hard_issues"]
            findings.append(("route_limit/" if critical else "") + key + "/" + issue)
    for row in quality["crossings"]:
        key = "crossing/" + "/".join([row["net"], row["other"], *row["layers"]])
        metric(key, row["uncovered_mm2"])
        if row["status"] == "review":
            findings.append(key)
    for row in quality["returns"]:
        key = "return_gap/" + "/".join(
            [*row["signals"], row["reference"], row["switch"] or "specified"]
        )
        metric(key, row.get("max_gap_mm"))
        if row["status"] == "unchecked":
            unknown.append(key)
        elif row["status"] == "review":
            findings.append(
                (
                    "route_limit/"
                    if routing.get("return_gap") is not None and row["gap_exceeded"]
                    else ""
                )
                + key
            )
        if row.get("reference_components", 1) > 1:
            unknown.append("split_reference/" + key)

    validated_pairs = [
        (f"{row['nets'][0]}/{row['nets'][1]}", row["nets"][0], row["nets"][1])
        for row in quality["pairs"]
        if len(row.get("nets") or ()) == 2
    ]
    diff_pair_nets = {n for _, pos_net, neg_net in validated_pairs for n in (pos_net, neg_net)}
    explicit_hs_trunks: set[str] = set()
    for a, b in routing.get("trunks") or ():
        common = by_pad_id.get(a, set()) & by_pad_id.get(b, set())
        if len(common) != 1:
            continue
        net = next(iter(common))
        if (
            not net
            or is_unassigned_net_name(net)
            or net in ctx.grounds
            or net in ctx.rails
            or net in power_nets
            or is_ground_like_net(net)
            or is_power_or_supply_net(net)
        ):
            continue
        ref_a, _, _ = a.partition(".")
        ref_b, _, _ = b.partition(".")
        if any(getattr(ctx.parts.get(ref), "kind", "") == "capacitor" for ref in (ref_a, ref_b)):
            continue
        if any(
            (pin := ctx.pin.get((p.refdes, p.pin))) is not None
            and (pin.electrical_type or "").lower() in {"power_in", "power_out"}
            for p in ctx.pads
            if p.net == net
        ):
            continue
        attached_parts = ctx.attached.get(net, ())
        if attached_parts and all(part.kind == "capacitor" for part in attached_parts):
            continue
        explicit_hs_trunks.add(net)

    scope_nets = diff_pair_nets | explicit_hs_trunks
    if validated_pairs or explicit_hs_trunks:
        dg_report = diff_geometry_rules.evaluate_diff_geometry_rules(
            board,
            pairs=validated_pairs,
            nets=sorted(scope_nets),
            rules=_DIFF_GEOMETRY_AUDIT_RULES,
            require_arc_meander=True,
            meander_spacing_ratio=3.5,
        )
        dg_findings_out = []
        dg_counts = {rid: 0 for rid in _DIFF_GEOMETRY_AUDIT_RULES}
        dg_blocking_count = 0
        dg_warning_count = 0
        for item in dg_report.findings:
            is_blocking = _is_diff_geometry_blocking(item)
            scope = _diff_geometry_scope(item)
            finding_key = (
                f"route_limit/diff_geometry/{item.rule_id}/{scope}"
                if is_blocking
                else f"diff_geometry/{item.rule_id}/{scope}"
            )
            findings.append(finding_key)
            dg_counts[item.rule_id] = dg_counts.get(item.rule_id, 0) + 1
            if is_blocking:
                dg_blocking_count += 1
            else:
                dg_warning_count += 1
            entry = item.to_dict()
            entry["blocking"] = is_blocking
            entry["severity"] = "error" if is_blocking else "warning"
            entry["finding_key"] = finding_key
            dg_findings_out.append(entry)
        metric("diff_geometry/blocking", dg_blocking_count)
        metric("diff_geometry/warnings", dg_warning_count)
        diff_geometry = dict(
            pairs_checked=len(validated_pairs),
            passed=dg_blocking_count == 0,
            blocking_count=dg_blocking_count,
            error_count=dg_blocking_count,
            warning_count=dg_warning_count,
            counts_by_rule=dg_counts,
            findings=dg_findings_out,
        )
    else:
        diff_geometry = dict(
            pairs_checked=0,
            passed=True,
            blocking_count=0,
            error_count=0,
            warning_count=0,
            counts_by_rule={},
            findings=[],
        )

    space = functional_space.evaluate(ctx, quality, placement or {}, **(space_options or {}))
    for zone in space["corridors"]:
        key = "corridor/" + "/".join([*zone["refs"], zone.get("face", "unknown")])
        if zone["status"] == "unchecked":
            unknown.append(key)
            continue
        metric(key + "/intrusions", len(zone["intrusions"]))
        metric(key + "/area", sum(i["area_mm2"] for i in zone["intrusions"]))
        if zone["status"] != "pass":
            findings.append(("space_limit/" if zone["status"] == "blocked" else "") + key)
        if any(k != "fab" for k in zone["models"]):
            unknown.append("corridor_model/" + key)
    for check in space["isolation"]:
        key = "isolation/" + "/".join(check["nets"])
        metric("clearance/" + key, check["minimum_mm"])
        if check["status"] == "unchecked":
            unknown.append(key)
        elif check["status"] != "pass":
            findings.append(("space_limit/" if check["status"] == "blocked" else "") + key)
    functional = functional_loops.evaluate(ctx, quality, **(loop_options or {}))
    for loop in functional["loops"]:
        key = "functional/" + loop["id"]
        metric(key + "/copper", loop["total_copper_mm"])
        metric(key + "/area", loop["projected_area_mm2"])
        for i, leg in enumerate(loop["legs"]):
            for field in ("route_mm", "gap_mm", "hops", "stretch"):
                metric(f"{key}/{i}/{field}", leg[field])
        for issue in loop["issues"]:
            (unknown if issue.startswith("open/") else findings).append(key + "/" + issue)
        findings.extend("loop_limit/" + key + "/" + v for v in loop["violations"])
    decaps = decap_escape.evaluate(ctx, functional, max_escape_mm=decap_escape_max_mm)
    for item in decaps["pads"]:
        key = "decap_escape/" + item["pad"]
        if item["connection_kind"] != "same_layer_direct":
            metric(key, item["edge_to_via_mm"])
        if item["status"] == "blocked":
            findings.append("route_limit/" + key)
        elif item["status"] == "review":
            findings.append(key)
    if (
        not functional["loops"]
        and not links
        and not signals
        and not pickups
        and not cooling
        and not decaps["capacitors"]
        and not quality["trunks"]
        and not quality["returns"]
    ):
        unknown.append("no_functional_endpoints")
    domains = {}
    for net in sorted(signals):
        if net not in ctx.copper.nets:
            unknown.append("missing_net/" + net)
            continue
        domains["signal:" + net] = {
            layer: ctx.copper.solid(net, layer) for layer in ctx.copper.layers
        }
    for name, p in sorted(taps.items()):
        domains["tap:" + name], complete = _branch(ctx, p)
        if not complete:
            unknown.append("ambiguous_tap/" + name)
    for ref in sorted(aggressors):
        if ref not in bodies or ref not in ctx.parts:
            unknown.append("missing_body/" + ref)
    for sw in sorted(ctx.switch):
        metric("area/" + sw, sum(ctx.copper.solid(sw, level).area for level in ctx.copper.layers))
    for signal, by_layer in domains.items():
        for layer, signal_copper in by_layer.items():
            if signal_copper.is_empty:
                continue
            for sw in sorted(ctx.switch):
                noise = ctx.copper.solid(sw, layer)
                if noise.is_empty:
                    continue
                k = f"{signal}/{sw}/{layer}"
                gap = signal_copper.distance(noise)
                metric("clearance/" + k, gap)
                if LAYOUT_LIMITS["LAY_SENSITIVE_CLEARANCE"].tripped(gap):
                    findings.append("close/" + k)
            for ref in sorted(aggressors & bodies.keys() & ctx.parts.keys()):
                body = bodies[ref]
                face = ctx.layer(ref)
                overlap = signal_copper.intersection(body)
                shield = _shield(ctx, overlap, layer, face) if overlap.area > 1e-10 else None
                key = f"{signal}/{ref}/{layer}"
                metric("unshielded/" + key, 0 if shield else overlap.area)
                if overlap.area > 1e-10 and not shield:
                    findings.append("projection/" + key)
                if overlap.area > 1e-10:
                    checks.append(
                        dict(
                            signal=signal,
                            layer=layer,
                            body=ref,
                            face=face,
                            area_mm2=round(overlap.area, 8),
                            bounds_mm=list(overlap.bounds),
                            shield=shield,
                        )
                    )
    power = None
    if ctx.stages or ratings or loads or paths:
        power = ampacity.screen_board(
            board,
            ratings=ratings,
            loads=loads,
            rise_c=rise_c,
            descriptions=descriptions,
            paths=paths,
            heating=heating,
            **(metal or {}),
        )
        unknown.extend(power["unresolved"])
        for r in power["paths"]:
            k = "/".join([r["role"], r.get("from", r["source"]), r.get("to", "")])
            metric("margin/" + k, r.get("margin_a"))
            metric("margin/available/" + k, layout_choice.current_reserve(r))
            if r.get("pad_gap_mm") is not None and "from" in r and "to" in r:
                metric(f"ampacity_span/{r['from']}->{r['to']}", r["pad_gap_mm"])
            if r["status"] == "fail":
                findings.append("ampacity/" + k)
            elif r["status"] == "unknown":
                unknown.append("ampacity/" + k)
    repair = layout_repairs.plan(
        ctx,
        quality,
        functional,
        power,
        placement or {},
        (assembly or {}).get("required_gaps_mm", {}),
    )
    repair.update(routing_search.search(ctx, quality, routing))
    # The IR stores axis-aligned pad bounds. A placement rotation changes both
    # dimensions (and even a half-turn introduces floating point noise).
    signature = {
        "connections": sorted((p.refdes, p.pin, p.net, round(p.drill_mm, 6)) for p in ctx.pads),
        "parts": sorted((c.refdes, c.footprint, c.value, c.dnp) for c in board.components),
    }
    conditions = dict(
        routing=routing,
        functional_limits=loop_options or {},
        functional_space=space_options or {},
        metal=metal or {},
        topology=hashlib.sha256(json.dumps(signature).encode()).hexdigest(),
        layers=[[level.name, level.thickness_m] for level in board.copper_layers()],
        rise_c=rise_c,
        ratings=ratings or {},
        loads=loads or {},
        stages=[[s["ref"], s["design_a"]] for s in power["stages"]] if power else [],
        paths=[list(p) for p in paths],
        local_heating=heating,
        loop_stretch_limit=switching["max_stretch"],
        assembly_gaps=assembly.get("required_gaps_mm") if assembly else None,
        signals=sorted(signals),
        emitters=sorted(aggressors),
    )
    if decap_escape_max_mm is not None:
        conditions["decap_escape_max_mm"] = decap_escape_max_mm
    functional_findings = sorted(set(findings))
    functional_unknown = sorted(set(unknown))
    if assembly is not None and copper_loops is not None:
        for name, state, detail in layout_gate.physical_issues(assembly, copper_loops):
            key = name + "/" + layout_gate.fingerprint([state, detail])[:16]
            (unknown if state == "unchecked" else findings).append(key)
    result = dict(
        schema=SCHEMA,
        assembly=assembly,
        copper_loops=copper_loops,
        ampacity=power,
        functional_findings=functional_findings,
        functional_unknown=functional_unknown,
        conditions=conditions,
        links=links,
        commutation=switching,
        sense_pairs=pickups,
        thermal_escape=cooling,
        decap_escape=decaps,
        route_quality=quality,
        diff_geometry=diff_geometry,
        functional_loops=functional,
        functional_space=space,
        repair_plan=repair,
        overlaps=checks,
        metrics=metrics,
        findings=sorted(set(findings)),
        unknown=sorted(set(unknown)),
        status="review" if findings else "unknown" if unknown else "clear",
        scope=(
            "Screening only. Millimetres Y-up. Route and planar trace centreline "
            "are separate measurements. Only --gate includes native DRC."
        ),
    )
    if baseline is not None:
        result["comparison"] = compare(baseline, result)
    return result
