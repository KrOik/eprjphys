"""Read-only functional placement, interference and candidate regression checks."""

from __future__ import annotations

import hashlib
import heapq
import json
import math
import re
from collections import defaultdict
from itertools import pairwise
from pathlib import Path

import shapely as sh
from shapely import affinity
from shapely.ops import polygonize

from eprjphys.core.layout_limits import LAYOUT_LIMITS
from eprjphys.core.power_components import nets, other
from eprjphys.solvers import ampacity
from eprjphys.solvers.layout_model import LayoutContext
from eprjphys.solvers.stitch_coverage import pad_shape

SCHEMA = "eprjphys.layout-audit.v1"
_SENSITIVE = re.compile(
    r"(?:V?FB|FDBK|FEEDBACK|ADJ|COMP|V?SENSE[PN+-]?|V?REF[PN+-]?|XI|XO|XIN|XOUT|OSCIN|OSCOUT|XTAL|RESET|NRST|AIN[PN+-]?)\d*"
)


def fab_bodies(path):
    """Closed, stroked fabrication contours only. Never substitute a pad hull."""
    from eprjphys.adapters.kicad_pcb import (
        _arc_points,
        _child,
        _child_str,
        _children,
        _footprint_text,
        _head,
        _numbers,
        _pts_ring,
        _xy,
        parse_sexpr,
    )

    root = next(
        n for n in parse_sexpr(path.read_text(encoding="utf-8-sig")) if _head(n) == "kicad_pcb"
    )
    bodies = {}
    for fp in (*_children(root, "footprint"), *_children(root, "module")):
        ref = _footprint_text(fp, "reference")
        at = _numbers(_child(fp, "at"))
        if not ref or len(at) < 2:
            continue
        side = "B.Fab" if (_child_str(fp, "layer") or "").startswith("B.") else "F.Fab"
        strokes = []
        for g in fp[1:]:
            kind = _head(g)
            if (
                kind not in {"fp_line", "fp_arc", "fp_rect", "fp_poly", "fp_circle"}
                or _child_str(g, "layer") != side
            ):
                continue
            a, m, b, c = (_xy(_child(g, k)) for k in ("start", "mid", "end", "center"))
            if kind == "fp_poly":
                pts = _pts_ring(g)
                if len(pts) < 3:
                    continue
                geom = sh.Polygon(pts).boundary
            elif kind == "fp_circle" and c and b:
                geom = sh.Point(c).buffer(math.dist(c, b), quad_segs=48).boundary
            elif a and b and kind == "fp_rect":
                geom = sh.box(*a, *b).boundary
            elif a and b and kind == "fp_line":
                geom = sh.LineString([a, b])
            elif a and m and b and kind == "fp_arc":
                geom = sh.LineString(_arc_points(a, m, b))
            else:
                continue
            width = _numbers(_child(_child(g, "stroke") or [], "width") or _child(g, "width"))
            strokes.append((geom, width[0] if width else 0))
        if not strokes:
            continue
        shell = sh.union_all(list(polygonize(sh.union_all([g for g, _ in strokes]))))
        if shell.is_empty:
            continue
        # Ignore closed polarity symbols inside the outline, and detached legends.
        if shell.geom_type == "MultiPolygon":
            shell = max(shell.geoms, key=lambda poly: poly.area)
        edge = shell.boundary
        body = sh.union_all(
            [shell] + [line.intersection(edge).buffer(w / 2) for line, w in strokes if w > 0]
        )
        body = affinity.rotate(body, at[2] if len(at) > 2 else 0, origin=(0, 0))
        bodies[ref] = affinity.translate(body, at[0], -at[1])
    return bodies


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
            for a in ctx.pads_for(ref, net):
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
    return dict(decision=decision, **changes)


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

    for (role, left, right), (a, b) in sorted(pairs.items()):
        k = f"{role}/{left}/{right}"
        gap = pad_shape(a).distance(pad_shape(b))
        route = ctx.copper.route_exact(a, b)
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
    if not links and not signals:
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
        for layer, metal in by_layer.items():
            if metal.is_empty:
                continue
            for sw in sorted(ctx.switch):
                noise = ctx.copper.solid(sw, layer)
                if noise.is_empty:
                    continue
                k = f"{signal}/{sw}/{layer}"
                gap = metal.distance(noise)
                metric("clearance/" + k, gap)
                if LAYOUT_LIMITS["LAY_SENSITIVE_CLEARANCE"].tripped(gap):
                    findings.append("close/" + k)
            for ref in sorted(aggressors & bodies.keys() & ctx.parts.keys()):
                body = bodies[ref]
                face = ctx.layer(ref)
                overlap = metal.intersection(body)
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
    if ctx.stages or ratings or loads:
        power = ampacity.screen_board(
            board, ratings=ratings, loads=loads, rise_c=rise_c, descriptions=descriptions
        )
        unknown.extend(power["unresolved"])
        for r in power["paths"]:
            k = "/".join([r["role"], r.get("from", r["source"]), r.get("to", "")])
            metric("margin/" + k, r.get("margin_a"))
            if r["status"] == "fail":
                findings.append("ampacity/" + k)
            elif r["status"] == "unknown":
                unknown.append("ampacity/" + k)
    signature = sorted((p.refdes, p.pin, p.net, p.width_mm, p.height_mm) for p in ctx.pads)
    conditions = dict(
        topology=hashlib.sha256(json.dumps(signature).encode()).hexdigest(),
        layers=[[level.name, level.thickness_m] for level in board.copper_layers()],
        rise_c=rise_c,
        ratings=ratings or {},
        loads=loads or {},
        stages=[[s["ref"], s["design_a"]] for s in power["stages"]] if power else [],
        signals=sorted(signals),
        emitters=sorted(aggressors),
    )
    result = dict(
        schema=SCHEMA,
        conditions=conditions,
        links=links,
        overlaps=checks,
        metrics=metrics,
        findings=sorted(set(findings)),
        unknown=sorted(set(unknown)),
        status="review" if findings else "unknown" if unknown else "clear",
        scope=(
            "Screening only. Millimetres Y-up. Route and planar trace centreline "
            "are separate measurements. Run native DRC separately."
        ),
    )
    if baseline is not None:
        result["comparison"] = compare(baseline, result)
    return result


def add_arguments(parser):
    parser.add_argument("board", type=Path)
    parser.add_argument("--baseline", type=Path, help="Earlier layout-audit JSON for this circuit")
    parser.add_argument("--sensitive", action="append", default=[], metavar="NET")
    parser.add_argument("--emitter", action="append", default=[], metavar="REF")
    parser.add_argument("--sheet", help="Adjacent KiCad schematic basename with rating metadata")
    parser.add_argument("--rating", action="append", default=[], metavar="REF=AMPS")
    parser.add_argument("--load", action="append", default=[], metavar="REF=AMPS")
    parser.add_argument("--rise-c", type=float, default=10.0)
    parser.add_argument("--pretty", action="store_true")
    parser.add_argument("--strict", action="store_true")


def execute(args):
    from eprjphys.adapters import load_board
    from eprjphys.adapters.kicad_pcb import _resolve_source_path

    board = load_board(args.board)
    bodies = {}
    path = args.board
    if path.suffix.lower() in {".kicad_pcb", ".kicad_pro"}:
        path = _resolve_source_path(path)
        bodies = fab_bodies(path)
    descriptions = {}
    if args.sheet:
        sheet = path.parent / args.sheet
        if (
            sheet.name != args.sheet
            or sheet.suffix != ".kicad_sch"
            or sheet.resolve().parent != path.resolve().parent
            or sheet.is_symlink()
        ):
            raise ValueError("expected a local schematic basename")
        descriptions = ampacity._sheet_ratings(board, sheet)

    def mapping(rows):
        out = {}
        for row in rows:
            ref, _, value = row.partition("=")
            if not ref or ref in out:
                raise ValueError("expected unique REF=AMPS")
            out[ref] = ampacity._positive(value)
        return out

    result = audit(
        board,
        bodies=bodies,
        sensitive=args.sensitive,
        emitters=args.emitter,
        ratings=mapping(args.rating),
        loads=mapping(args.load),
        rise_c=ampacity._positive(args.rise_c),
        descriptions=descriptions,
        baseline=json.loads(args.baseline.read_text(encoding="utf-8-sig"))
        if args.baseline
        else None,
    )
    result["board_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    print(
        json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None, allow_nan=False)
    )
    if args.strict:
        decision = result.get("comparison", {}).get("decision")
        if result["findings"] or decision in {"keep_baseline", "review_tradeoff"}:
            return 1
        if result["unknown"] or decision == "incomplete":
            return 2
    return 0
