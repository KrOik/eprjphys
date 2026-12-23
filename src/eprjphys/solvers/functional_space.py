"""Topology-derived placement corridors and in-plane isolation evidence."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from itertools import combinations

import shapely as sh
from shapely import affinity
from shapely.ops import nearest_points

from .stitch_coverage import pad_shape

_GUARD = re.compile(
    r"(?:^|[^A-Z0-9])(?:SHIELD|SHLD|CHASSIS|CASE_GND|EARTH|PE|FGND|ISOGND|GND_ISO|PGND_ISO|SCREEN)(?:$|[^A-Z0-9])"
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
        for side in "FB" if p.drill_mm else p.layer[:1]:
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
            if k.layer in (face + ".Cu", "*.Cu")
            and (not k.prohibit_types or "FOOTPRINTS" in k.prohibit_types)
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
                any(p.layer.startswith(s) for p in ctx.pads_for(ref))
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
        if p.net == net and (p.layer == layer or (p.plated and p.drill_mm > 0))
    ]
    for v in ctx.board.vias:
        if v.net != net or v.is_tht_pad or v.start_layer not in stack or v.end_layer not in stack:
            continue
        lo, hi = sorted([stack.index(v.start_layer), stack.index(v.end_layer)])
        if lo <= stack.index(layer) <= hi:
            lands.append(sh.Point(v.x_mm, v.y_mm).buffer(v.pad_mm / 2, quad_segs=32))
    return dict(
        track=sh.union_all(tracks), land=sh.union_all(lands), fill=ctx.copper.plane(net, layer)
    )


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
    auto = {tuple(sorted((a, b))) for a in guards for b in nets - {a}}
    if default and not auto:
        raise ValueError("no automatic isolation pair, use --isolate NET NET MM")
    rows = []
    cache = {}

    def shapes(n, layer):
        if (n, layer) not in cache:
            cache[n, layer] = copper_shapes(ctx, n, layer)
        return cache[n, layer]

    for a, b in sorted(auto | set(selected)):
        limit = selected.get((a, b), default)
        layers = []
        for layer in ctx.copper.layers:
            p, q = shapes(a, layer), shapes(b, layer)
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
            layers.append(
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
        if not layers and (a, b) not in selected:
            continue
        minimum = min((r["gap_mm"] for r in layers), default=None)
        rows.append(
            dict(
                nets=[a, b],
                limit_mm=limit,
                minimum_mm=minimum,
                layers=layers,
                inferred=(a, b) not in selected,
                status="unchecked"
                if minimum is None
                else "blocked"
                if limit is not None and minimum < limit - 1e-6
                else "review"
                if limit is None
                else "pass",
            )
        )
    return rows


def evaluate(ctx, quality, placement, *, keep_clear=(), isolate=(), isolation_mm=None):
    return dict(
        corridors=corridors(ctx, quality, placement, keep_clear),
        isolation=isolation(ctx, isolate, isolation_mm),
        scope="Same-face envelopes and same-layer copper only. "
        "Hulls, courtyards and inferred domains need confirmation. "
        "Exit vectors clear the band only. This is not a creepage or voltage rating.",
    )
