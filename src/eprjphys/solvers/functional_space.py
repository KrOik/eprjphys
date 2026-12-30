"""Topology-derived placement corridors and in-plane isolation evidence."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from itertools import combinations

import shapely as sh
from shapely import affinity
from shapely.ops import nearest_points

from eprjphys.core.pcb_geometry import placement_faces

from .stitch_coverage import pad_shape

_GUARD = re.compile(
    r"(?:^|[^A-Z0-9])(?:SHIELD|SHLD|CHASSIS|CASE_GND|EARTH|PE|FGND|ISOGND|GND_ISO|PGND_ISO|SCREEN)(?:$|[^A-Z0-9])"
)
_CHASSIS_GUARD = re.compile(
    r"(?:^|[^A-Z0-9])(?:SHIELD|SHLD|CHASSIS|CASE_GND|PE|FGND|SCREEN)(?:$|[^A-Z0-9])"
)
_BARRIER_PART = re.compile(
    r"(?:^|[^A-Z0-9])(?:"
    r"ISOLAT(?:ED|OR|ION)?|(?<!NON[_ -])ISO[_ -]?DC[/_ -]?DC|"
    r"OPTO(?:COUPLER)?|PHOTOCOUPLER|"
    r"TRANSFORMER|XFMR|FLYBACK|"
    r"ADUM\d+|ISO\d{3,4}|SI8[246]\d*|CA-?IS\d+|NSI\d+|"
    r"PC817|EL817|LTV-?8\d{2}|6N13\d|TLP\d{3,4}|HCPL-?\d+|ACPL-?\d+|"
    r"UCC21\d{3}|UCC53\d{2}|[BF]\d{4}S"
    r")(?:$|[^A-Z0-9])|隔离|光耦|变压器",
    re.I,
)
_YCAP_DESC = re.compile(
    r"(?:^|[^A-Z0-9])(?:(?:CLASS[_ -]?)?Y[12](?:[_ -]?CAP)?|Y[_ -]?CAP|"
    r"SAFETY(?:[_ -]?CAP)?)(?:$|[^A-Z0-9])|安规",
    re.I,
)


def _pair_sources(ctx, quality):
    switches = [r for r in quality["returns"] if r.get("switch") and r.get("driver")]
    for a, b in combinations(switches, 2):
        u, v = a["switch"], b["switch"]
        if u == v:
            continue
        shared = {p.net for p in ctx.pads_for(u)} & {p.net for p in ctx.pads_for(v)}
        # A half bridge has one switch return tied to the other power terminal.
        for net in sorted(shared - ctx.grounds - set(a["signals"]) - set(b["signals"])):
            if (net == a["reference"]) != (net == b["reference"]):
                yield tuple(sorted((u, v))), net
    for stage in ctx.stages.values():
        if stage.high_side and stage.low_side and stage.high_side != stage.low_side:
            yield tuple(sorted((stage.high_side, stage.low_side))), stage.switch


def _bridge(first, second):
    """Use opposed faces where they overlap, otherwise the convex connecting band."""
    a, b = first.bounds, second.bounds
    for x, y in ((a, b), (b, a)):
        if x[2] < y[0] and max(x[1], y[1]) < min(x[3], y[3]):
            return sh.box(x[2], max(x[1], y[1]), y[0], min(x[3], y[3]))
        if x[3] < y[1] and max(x[0], y[0]) < min(x[2], y[2]):
            return sh.box(max(x[0], y[0]), x[3], min(x[2], y[2]), y[1])
    joint = first.union(second)
    return joint.convex_hull.difference(joint)


def _contours(ctx, placement):
    shapes = defaultdict(dict)
    pads = defaultdict(list)
    for p in ctx.board.pads:
        if p.is_placeholder:
            continue
        for side in "FB" if p.drill_mm else placement_faces(p.layer, board=ctx.board):
            pads[side, p.refdes].append((p.pin, pad_shape(p)))
    for ref, part in placement.items():
        for (face, kind), shape in part["shapes"].items():
            shapes[face, ref][kind] = shape
    for key, lands in pads.items():
        shapes[key]["pad_hull"] = sh.union_all([p for _, p in lands]).convex_hull
    result = {}
    for key, models in shapes.items():
        kind = next(k for k in ("fab", "courtyard", "pad_hull") if k in models)
        result[key] = (kind, models[kind])
    return result, pads


def _escape(box, region):
    a, b = box.bounds, region.bounds
    return min(
        ([b[0] - a[2], 0], [b[2] - a[0], 0], [0, b[1] - a[3]], [0, b[3] - a[1]]),
        key=lambda v: math.hypot(*v),
    )


def _evacuate(ctx, placement, band, side, hits):
    """Translate intruders as a single group, preserving their relative placements."""
    from .layout_repairs import _envelopes

    refs = sorted({hit["ref"] for hit in hits})
    result = dict(refs=refs, candidates=[], tested=0)
    if not refs or any(r not in placement or placement[r]["locked"] for r in refs):
        return dict(result, reason="no group or fixed member")
    board = ctx.board
    if not board.outline or not board.outline.exterior_mm:
        return dict(result, reason="no outline")
    boundary = sh.Polygon(board.outline.exterior_mm, board.outline.cutouts_mm)
    if not boundary.is_valid:
        return dict(result, reason="invalid outline")
    env, missing = _envelopes(board, placement)
    result["conditional"] = bool(missing)
    moving = {}
    obstacles = {}
    for face in ("F", "B"):
        pieces = [env[r][face] for r in refs if face in env[r]]
        if not pieces:
            continue
        moving[face] = sh.union_all(pieces)
        fixed = [v[face] for r, v in env.items() if r not in refs and face in v]
        fixed.extend(
            sh.Point(v.x_mm, v.y_mm).buffer(v.pad_mm / 2) for v in board.vias if not v.is_tht_pad
        )
        fixed.extend(
            sh.Polygon(k.exterior_mm)
            for k in board.keepouts
            if face in placement_faces(k.layer, board=board)
            and k.blocks_placement
        )
        if face == side:
            fixed.append(band)
        obstacles[face] = sh.STRtree(fixed)
    if side not in moving:
        return dict(result, reason="missing component envelopes")
    x, y, x2, y2 = moving[side].bounds
    step = max(0.05, min(x2 - x, y2 - y) / 4)
    a, b, c, d = band.bounds
    trials = []
    for i in range(-6, 7):
        for j in range(1, 9):
            trials.extend(
                [
                    (a - x2 - j * step, i * step),
                    (c - x + j * step, i * step),
                    (i * step, b - y2 - j * step),
                    (i * step, d - y + j * step),
                ]
            )
    for dx, dy in sorted(trials, key=lambda v: math.hypot(*v)):
        result["tested"] += 1
        dx, dy = round(dx, 6), round(dy, 6)
        for face, body in moving.items():
            translated = affinity.translate(body, dx, dy)
            if not boundary.covers(translated) or len(
                obstacles[face].query(translated, predicate="intersects")
            ):
                break
        else:
            result["candidates"].append(
                dict(
                    delta_mm=[dx, dy],
                    anchors_mm={
                        r: [
                            round(placement[r]["anchor"][0] + dx, 6),
                            round(placement[r]["anchor"][1] + dy, 6),
                        ]
                        for r in refs
                    },
                )
            )
            if len(result["candidates"]) == 3:
                break
    return result


def corridors(ctx, quality, placement, requested):
    auto = dict(_pair_sources(ctx, quality))
    explicit = set()
    for a, b in requested:
        if a == b or not ctx.pads_for(a) or not ctx.pads_for(b):
            raise ValueError("a corridor needs two distinct fitted references")
        explicit.add(tuple(sorted((a, b))))
    if not auto and not explicit:
        return []
    shapes, pads = _contours(ctx, placement)
    out = []
    for key in sorted(set(auto) | explicit):
        a, b = key
        # A through-hole power terminal alone does not locate the component body.
        facing = [
            s
            for s in ("F", "B")
            if (s, a) in shapes
            and (s, b) in shapes
            and all(
                any(placement_faces(p.layer, board=ctx.board) == s for p in ctx.pads_for(ref))
                or shapes[s, ref][0] != "pad_hull"
                for ref in key
            )
        ]
        meta = dict(refs=list(key), net=auto.get(key), explicit=key in explicit)
        if not facing:
            out.append(
                dict(meta, status="unchecked", reason="no common component face", intrusions=[])
            )
        for side in facing:
            (k1, g1), (k2, g2) = shapes[side, a], shapes[side, b]
            band = _bridge(g1, g2)
            if band.is_empty or band.area < 1e-10 or g1.intersection(g2).area > 1e-9:
                out.append(
                    dict(
                        meta,
                        face=side,
                        status="unchecked",
                        reason="indeterminate or overlapping envelopes",
                        intrusions=[],
                    )
                )
                continue
            hits = []
            for (face, ref), (kind, geom) in sorted(shapes.items()):
                if face != side or ref in key:
                    continue
                lands = pads[side, ref]
                pins = sorted(pin for pin, g in lands if g.intersection(band).area > 1e-9)
                physical = [g for _, g in lands]
                if kind != "pad_hull":
                    physical.append(geom)
                whole = sh.union_all(physical)
                overlap = whole.intersection(band)
                if overlap.area < 1e-9:
                    continue
                hits.append(
                    dict(
                        ref=ref,
                        pins=pins,
                        model=kind,
                        area_mm2=round(overlap.area, 7),
                        witness_mm=list(overlap.representative_point().coords[0]),
                        locked=placement.get(ref, {}).get("locked"),
                        min_axis_exit_mm=[round(v, 6) for v in _escape(whole, band)],
                    )
                )
            exact = k1 == k2 == "fab"
            state = (
                "blocked"
                if hits
                and key in explicit
                and exact
                and any(h["pins"] or h["model"] == "fab" for h in hits)
                else ("review" if hits else "pass" if exact else "unchecked")
            )
            out.append(
                dict(
                    meta,
                    face=side,
                    models=[k1, k2],
                    bounds_mm=list(band.bounds),
                    region_mm=[
                        sh.get_coordinates(g.exterior).tolist()
                        for g in sh.get_parts(band)
                        if g.geom_type == "Polygon"
                    ],
                    gap_mm=round(g1.distance(g2), 6),
                    intrusions=hits,
                    group_search=_evacuate(ctx, placement, band, side, hits) if hits else None,
                    status=state,
                )
            )
    return out


def _guard_nets(ctx):
    for n in ctx.copper.nets:
        if n and _GUARD.search(n.upper()):
            yield n
    for p in ctx.pads:
        if p.net and _GUARD.search(ctx.function(p).upper()):
            yield p.net


def _is_chassis_guard(ctx, net):
    if _CHASSIS_GUARD.search(net.upper()):
        return True
    return any(
        p.net == net and _CHASSIS_GUARD.search(ctx.function(p).upper())
        for p in ctx.pads
    )


def _is_barrier_part(ctx, part):
    stage = ctx.stages.get(part.ref)
    if stage is not None and stage.kind == "isolated":
        return True
    fields = [
        part.model,
        part.value,
        part.symbol,
        part.footprint,
        *(str(v) for v in part.device.values()),
    ]
    if part.placement:
        fields.append(part.placement.part_class)
    desc = " ".join(f for f in fields if f)
    if part.kind != "clock_source" and re.match(r"^CY\d", part.ref, re.I):
        return True
    if part.kind in {"capacitor", "passive_hub"} and _YCAP_DESC.search(desc):
        return True
    if _BARRIER_PART.search(desc):
        return True
    pin_names = {ctx.function(p) for p in ctx.pads_for(part.ref)} - {""}
    return {"AN", "CAT"} <= pin_names and bool({"VO", "C", "E", "COL", "EMIT", "OUT"} & pin_names)


def _galvanic_domains(ctx, nets):
    """Partition board nets across isolation barriers using non-barrier netlist BFS."""
    part_nets = {
        ref: {p.net for p in ctx.pads_for(ref) if p.net in nets} for ref in ctx.parts
    }
    barriers = {ref for ref, part in ctx.parts.items() if _is_barrier_part(ctx, part)}
    chassis_nets = {n for n in nets if _is_chassis_guard(ctx, n)}
    guards = set(_guard_nets(ctx)) & nets

    isolated_seeds = []
    for stage in ctx.stages.values():
        if stage.kind != "isolated":
            continue
        p_seed = {stage.src, stage.ground_in} & nets
        s_seed = {stage.dst, stage.ground_out} & nets
        if p_seed and s_seed and p_seed.isdisjoint(s_seed):
            isolated_seeds.append((p_seed, s_seed))
            for ref, pn in part_nets.items():
                if (pn & p_seed) and (pn & s_seed):
                    barriers.add(ref)

    non_barriers = [
        part
        for ref, part in ctx.parts.items()
        if ref not in barriers and part.kind != "mechanical" and len(part_nets[ref]) >= 2
    ]

    def traversable(part, current_dom):
        pn = part_nets[part.ref]
        if part.kind == "connector":
            return {n for n in pn if n in current_dom or n not in chassis_nets}
        return pn

    stage_domains = []
    for p_seed, s_seed in isolated_seeds:
        p_dom = set(p_seed)
        s_dom = set(s_seed)
        while True:
            p_next = set()
            for part in non_barriers:
                pn = traversable(part, p_dom)
                if (pn & p_dom) and not (pn & s_dom):
                    p_next.update(pn - p_dom)
            s_next = set()
            for part in non_barriers:
                sn = traversable(part, s_dom)
                if (sn & s_dom) and not (sn & p_dom):
                    s_next.update(sn - s_dom)
            conflict = p_next & s_next
            p_next -= conflict
            s_next -= conflict
            if not p_next and not s_next:
                break
            p_dom |= p_next
            s_dom |= s_next
        stage_domains.append((frozenset(p_dom), frozenset(s_dom)))

    adj = defaultdict(set)
    for part in non_barriers:
        pn = part_nets[part.ref]
        if part.kind == "connector":
            pn = pn - chassis_nets
        if len(pn) < 2:
            continue
        if any((pn & p_dom) and (pn & s_dom) for p_dom, s_dom in stage_domains):
            continue
        ordered_pn = sorted(pn)
        head = ordered_pn[0]
        for other in ordered_pn[1:]:
            adj[head].add(other)
            adj[other].add(head)
    for p_dom, s_dom in stage_domains:
        for dom in (p_dom, s_dom):
            ordered_dom = sorted(dom)
            if len(ordered_dom) >= 2:
                head = ordered_dom[0]
                for other in ordered_dom[1:]:
                    adj[head].add(other)
                    adj[other].add(head)

    comp_of = {}
    for n in sorted(nets):
        if n in comp_of:
            continue
        seen = {n}
        stack = [n]
        while stack:
            u = stack.pop()
            for v in adj[u]:
                if v not in seen:
                    seen.add(v)
                    stack.append(v)
        comp = frozenset(seen)
        for member in comp:
            comp_of[member] = comp

    raw_domains = []
    cross_pairs = set()

    def record_cross(d1, d2):
        if d1.isdisjoint(d2):
            raw_domains.append(d1)
            raw_domains.append(d2)
            for a in d1:
                for b in d2:
                    cross_pairs.add(tuple(sorted((a, b))))

    for p_dom, s_dom in stage_domains:
        record_cross(p_dom, s_dom)

    stage_refs = {ref for ref, s in ctx.stages.items() if s.kind == "isolated"}
    for ref in sorted(barriers - stage_refs):
        part = ctx.parts[ref]
        pn = part_nets[ref]
        if len(pn) < 2:
            continue
        comps = sorted({comp_of[n] for n in pn}, key=lambda c: sorted(c))
        if len(comps) < 2:
            continue
        if len(comps) == 2:
            record_cross(comps[0], comps[1])
        else:
            anchor_comps = [
                c for c in comps if (c & ctx.grounds) or (c & guards) or (c & ctx.rails)
            ]
            for d1, d2 in combinations(anchor_comps, 2):
                record_cross(d1, d2)

    merged = []
    for dom in raw_domains:
        cur = set(dom)
        kept = []
        for existing in merged:
            if existing & cur:
                cur |= existing
            else:
                kept.append(existing)
        kept.append(frozenset(cur))
        merged = kept
    domains = sorted(merged, key=lambda d: sorted(d))

    for d1, d2 in combinations(domains, 2):
        for a in d1:
            for b in d2:
                cross_pairs.add(tuple(sorted((a, b))))

    same_domain = {
        tuple(sorted((a, b)))
        for dom in domains
        for a, b in combinations(sorted(dom), 2)
    }
    cross_pairs.difference_update(same_domain)
    return domains, cross_pairs, same_domain


def copper_shapes(ctx, net, layer):
    """Keep actual plated-pad outlines. Synthetic drill vias have oversized discs."""
    stack = ctx.copper.layers
    tracks = [
        sh.LineString([t.start_mm, t.end_mm]).buffer(t.width_mm / 2, quad_segs=32)
        for t in ctx.board.traces
        if t.layer == layer and t.net == net and t.width_mm > 0
    ]
    lands = [
        pad_shape(p)
        for p in ctx.board.pads
        if p.net == net and p.is_conductive and (p.layer == layer or p.drill_mm > 0)
    ]
    for v in ctx.board.vias:
        if v.net != net or v.is_tht_pad or v.start_layer not in stack or v.end_layer not in stack:
            continue
        lo, hi = sorted([stack.index(v.start_layer), stack.index(v.end_layer)])
        if lo <= stack.index(layer) <= hi:
            lands.append(sh.Point(v.x_mm, v.y_mm).buffer(v.pad_mm / 2, quad_segs=32))
    return dict(
        track=sh.union_all(tracks),
        land=sh.union_all(lands),
        fill=ctx.copper._fill_union((net, layer)),
    )


def _isolation_layers(shapes, layers, a, b, limit):
    measured = []
    for layer in layers:
        p, q = shapes[a, layer], shapes[b, layer]
        gaps = sorted(
            (u.distance(v), i, j)
            for i, u in p.items()
            for j, v in q.items()
            if not u.is_empty and not v.is_empty
        )
        if not gaps:
            continue
        _, i, j = gaps[0]
        first, second = p[i], q[j]
        x, y = nearest_points(first, second)
        d = x.distance(y)
        overlap = first.intersection(second).area if d < 1e-8 else 0.0
        deficit = max(0.0, limit - d) if limit is not None else None
        direction = (
            [(v - u) / d for u, v in zip(x.coords[0], y.coords[0], strict=True)]
            if d > 1e-8
            else None
        )
        measured.append(
            dict(
                layer=layer,
                gap_mm=round(d, 7),
                witness_mm=[list(x.coords[0]), list(y.coords[0])],
                deficit_mm=round(deficit, 7) if deficit is not None else None,
                overlap_mm2=round(overlap, 9),
                away_vector=direction,
                copper_types=[i, j],
                by_type_mm={f"{m}/{n}": round(g, 7) for g, m, n in gaps},
            )
        )
    return measured


def isolation(ctx, requested, default):
    nets = set(ctx.copper.nets) - {""}
    selected = {}
    if default is not None and (not math.isfinite(default) or default <= 0):
        raise ValueError("positive finite isolation distance required")
    for a, b, d in requested:
        k = tuple(sorted((a, b)))
        if (
            a == b
            or not {a, b} <= nets
            or k in selected
            or not math.isfinite(float(d))
            or float(d) <= 0
        ):
            raise ValueError("expected one positive distance for each distinct isolation net pair")
        selected[k] = float(d)
    guards = set(_guard_nets(ctx)) & nets
    domains, cross_pairs, same_domain = _galvanic_domains(ctx, nets)
    auto = set(cross_pairs)
    for g in guards:
        host = next((d for d in domains if g in d), None)
        if host is not None:
            auto.update(tuple(sorted((a, b))) for a in host for b in nets - host)
        else:
            auto.update(tuple(sorted((g, b))) for b in nets - {g})
    auto.difference_update(same_domain)
    if default and not auto:
        raise ValueError("no automatic isolation pair, use --isolate NET NET MM")
    rows = []
    outline = ctx.copper.outline
    has_outline = outline is not None and outline.is_valid and outline.area > 0
    placeholders = {p.net for p in ctx.board.pads if p.is_placeholder}
    raw = {}
    inside = {}
    outside = defaultdict(list)
    pairs = sorted(auto | set(selected))
    for net in sorted({n for pair in pairs for n in pair}):
        for layer in ctx.copper.layers:
            key = net, layer
            raw[key] = copper_shapes(ctx, net, layer)
            inside[key] = {}
            if not has_outline:
                continue
            for kind, geom in raw[key].items():
                extends_outside = not geom.is_empty and not outline.covers(geom)
                if extends_outside:
                    outside[net].append(dict(net=net, layer=layer, copper_type=kind))
                if kind == "fill":
                    # The atlas plane also subtracts non-plated holes.
                    geom = ctx.copper.plane(net, layer)
                elif extends_outside:
                    geom = geom.intersection(outline)
                if geom.geom_type not in ("Polygon", "MultiPolygon") and not geom.is_empty:
                    # Tangencies from outside leave no copper on the board.
                    geom = sh.union_all([g for g in sh.get_parts(geom) if g.area > 0])
                inside[key][kind] = geom

    for a, b in pairs:
        limit = selected.get((a, b), default)
        off_board = outside[a] + outside[b]
        layers = _isolation_layers(inside, ctx.copper.layers, a, b, limit)
        original = []
        if off_board or not has_outline:
            original = _isolation_layers(raw, ctx.copper.layers, a, b, limit)
        if not layers and not original and (a, b) not in selected:
            continue
        minimum = min((r["gap_mm"] for r in layers), default=None)
        reasons = []
        if not has_outline:
            reasons.append("missing_board_outline")
        if off_board:
            reasons.append("off_board_copper")
        if placeholders.intersection((a, b)):
            reasons.append("placeholder_pad")
        if minimum is None:
            reasons.append("no_measured_board_gap")
        if minimum is not None and limit is not None and minimum < limit - 1e-6:
            status = "blocked"
        elif reasons:
            status = "unchecked"
        else:
            status = "review" if limit is None else "pass"
        row = dict(
            nets=[a, b],
            limit_mm=limit,
            minimum_mm=minimum,
            layers=layers,
            inferred=(a, b) not in selected,
            status=status,
        )
        if reasons:
            row["coverage_issues"] = reasons
        if off_board:
            row["off_board_copper"] = off_board
        if original:
            row["unclipped_witness"] = min(original, key=lambda r: r["gap_mm"])
        rows.append(row)
    return rows


def evaluate(ctx, quality, placement, *, keep_clear=(), isolate=(), isolation_mm=None):
    return dict(
        corridors=corridors(ctx, quality, placement, keep_clear),
        isolation=isolation(ctx, isolate, isolation_mm),
        scope="Same-face envelopes and same-layer copper only. "
        "Hulls, courtyards and inferred domains need confirmation. "
        "Exit vectors clear the band only. This is not a creepage or voltage rating.",
    )
