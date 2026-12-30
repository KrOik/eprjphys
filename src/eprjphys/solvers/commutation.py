"""Read-only commutation legs and bounded placement trials on nominal contours."""

from __future__ import annotations

import math
from collections import Counter
from copy import copy

import shapely as sh
from shapely import affinity

from eprjphys.core.pcb_geometry import placement_faces

from .stitch_coverage import pad_shape

# Engineering policy for compact switching loops, independent of task scoring.
MAX_STRETCH = 1.20


def _xy(p):
    return p.x_mm, p.y_mm


def _name(p):
    return f"{p.refdes}.{p.pin}"


def _leg(atlas, role, a, b):
    direct = math.dist(_xy(a), _xy(b))
    span = max(a.width_mm, a.height_mm, b.width_mm, b.height_mm)
    gap = pad_shape(a).distance(pad_shape(b))
    route = None
    if a.layer == b.layer:
        route = atlas.route_exact(a, b)
        if route and route.hops:
            # A shorter multilayer shortcut must not hide a planar detour.
            plane = copy(atlas)
            plane.layers = [a.layer]
            plane._routes = {}
            route = plane.route_exact(a, b)
    length = route.length if route and not route.hops else None
    ratio = length / direct if length is not None and direct > 1e-6 else None
    state = (
        "unchecked"
        if ratio is None or ratio < 1 - 1e-5
        else ("blocked" if ratio > MAX_STRETCH + 1e-6 else "pass")
    )
    return dict(
        role=role,
        start=_name(a),
        end=_name(b),
        layer=a.layer,
        net=a.net,
        center_mm=round(direct, 6),
        gap_mm=round(gap, 6),
        span_mm=round(span, 6),
        planar_mm=None if length is None else round(length, 6),
        stretch=None if ratio is None else round(ratio, 6),
        status=state,
    )


def _trials(board, placement, a, b, peer, gaps):
    """Relocate b around a. Distance to peer is evaluated at b's other terminal."""
    target = placement.get(b.refdes)
    if not target or not board.outline or not board.outline.exterior_mm:
        return dict(reason="no nominal placement or board outline", candidates=[])
    if target["locked"]:
        return dict(reason="locked", candidates=[])
    face = placement_faces(b.layer, board=board)
    shapes = target["shapes"]
    if (face, "courtyard") not in shapes or (face, "fab") not in shapes:
        return dict(reason="incomplete moving contours", candidates=[])
    outline = sh.Polygon(board.outline.exterior_mm, board.outline.cutouts_mm)
    if not outline.is_valid or outline.is_empty:
        return dict(reason="invalid board boundary", candidates=[])
    sh.prepare(outline)
    obstacles = {}
    indices = {}
    for key in shapes:
        side, kind = key
        fixed = [
            part["shapes"][key]
            for ref, part in placement.items()
            if ref != b.refdes and key in part["shapes"]
        ]
        gap = gaps.get(kind, 0)
        forbidden = [g.buffer(gap) if gap else g for g in fixed]
        names = [
            ref for ref, part in placement.items() if ref != b.refdes and key in part["shapes"]
        ]
        indices[key] = sh.STRtree(forbidden), names
        forbidden.extend(
            sh.Polygon(k.exterior_mm)
            for k in board.keepouts
            if side in placement_faces(k.layer, board=board) and k.blocks_placement
        )
        forbidden.extend(
            sh.Point(*_xy(p)).buffer(p.drill_mm / 2)
            for p in board.pads
            if p.refdes != b.refdes and p.drill_mm > 0
        )
        obstacles[key] = sh.union_all(forbidden)
        sh.prepare(obstacles[key])
    anchor = target["anchor"]
    # Angular rays plus the current direction, scaled by land and body dimensions.
    origin = _xy(a)
    base = math.atan2(b.y_mm - a.y_mm, b.x_mm - a.x_mm)
    angles = sorted({base, *(i * math.pi / 8 for i in range(16))})
    scale = max(a.width_mm, a.height_mm, b.width_mm, b.height_mm)
    box = sh.union_all(list(shapes.values())).bounds
    extent = math.hypot(box[2] - box[0], box[3] - box[1])
    current = math.dist(origin, _xy(b))
    step = max(0.1, min(scale / 3, extent / 6))
    maximum = min(current, 2 * extent + 3 * scale)
    radii = sorted(
        {step * i for i in range(1, min(32, math.ceil(maximum / step)) + 1)}
        | {maximum * f for f in (0.25, 0.5, 0.75, 1)}
        | {current - step * f for f in (0.25, 0.5, 1, 2) if 0 < current - step * f <= maximum}
    )
    old_gap = pad_shape(a).distance(pad_shape(b))
    other = None
    if peer and outline.covers(sh.Point(*_xy(peer[1]))):
        other = math.dist(_xy(peer[0]), _xy(peer[1]))
    pad_a = pad_shape(a)
    options = []
    checked = 0
    legal = 0
    blockers = Counter()
    for turn in (0, 90, 180, 270):

        def rotate(shape, turn=turn):
            return affinity.rotate(shape, turn, origin=anchor)

        center = rotate(sh.Point(*_xy(b)))
        rest = rotate(sh.Point(*_xy(peer[0]))) if peer else None
        local = {key: rotate(g) for key, g in shapes.items()}
        land = rotate(pad_shape(b))
        offsets = [
            (origin[0] + r * math.cos(t), origin[1] + r * math.sin(t))
            for t in angles
            for r in radii
        ]
        if not turn and current <= 2 * maximum:
            offsets.extend(
                (b.x_mm + step * i / 4, b.y_mm + step * j / 4)
                for i in range(-6, 7)
                for j in range(-6, 7)
            )
        for px, py in offsets:
            distance = math.dist(origin, (px, py))
            if distance >= current - 1e-6:
                continue
            dx = px - center.x
            dy = py - center.y
            checked += 1
            for key, g in local.items():
                moved = affinity.translate(g, dx, dy)
                if not outline.covers(moved) or obstacles[key].intersects(moved):
                    tree, refs = indices[key]
                    blockers.update(refs[i] for i in tree.query(moved, predicate="intersects"))
                    break
            else:
                legal += 1
                gap = pad_a.distance(affinity.translate(land, dx, dy))
                if gap >= old_gap - 1e-6:
                    continue
                new_peer = (
                    None if other is None else math.dist((rest.x + dx, rest.y + dy), _xy(peer[1]))
                )
                saving = current - distance + (other - new_peer if other is not None else 0)
                options.append(
                    dict(
                        ref=b.refdes,
                        x_mm=round(anchor[0] + dx, 6),
                        y_mm=round(anchor[1] + dy, 6),
                        angle_deg=(target["angle"] + turn) % 360,
                        gap_mm=round(gap, 6),
                        center_mm=round(distance, 6),
                        peer_mm=None if new_peer is None else round(new_peer, 6),
                        total_center_saving_mm=round(saving, 6),
                        dominant=gap < old_gap - 0.1 * scale
                        and saving > 0
                        and (other is None or new_peer <= other + 1e-6),
                    )
                )
    options.sort(key=lambda q: (not q["dominant"], -q["total_center_saving_mm"], q["gap_mm"]))
    selected = []
    for q in options:
        if all(
            q["angle_deg"] != r["angle_deg"]
            or math.hypot(q["x_mm"] - r["x_mm"], q["y_mm"] - r["y_mm"]) >= step
            for r in selected
        ):
            selected.append(q)
            if len(selected) == 5:
                break
    return dict(
        tested=checked,
        legal_envelopes=legal,
        peer_before_mm=other,
        candidates=selected,
        conflicts=[
            dict(ref=ref, count=n, locked=placement[ref]["locked"])
            for ref, n in sorted(blockers.items(), key=lambda t: (-t[1], t[0]))[:5]
        ],
    )


def optimize(ctx, pairs, placement, gaps):
    loops = []
    for key, (a, b) in sorted(pairs.items()):
        if key[0] != "commutation":
            continue
        stage = ctx.stages[a.refdes]
        caps = [
            (x, y)
            for (role, _, _), (x, y) in pairs.items()
            if role == "input_bypass"
            and x.refdes == (stage.high_side or stage.ref)
            and x.net == stage.src
        ]
        legs = [("switch", a, b)]
        if caps:
            x, y = min(
                caps,
                key=lambda pair: (
                    pad_shape(pair[0]).distance(pad_shape(pair[1])),
                    _name(pair[0]),
                    _name(pair[1]),
                ),
            )
            legs.append(("bypass", x, y))
            grounds = [
                (p, q)
                for p in ctx.pads_for(b.refdes, stage.ground_in)
                for q in ctx.pads_for(y.refdes, stage.ground_in)
                if p.net == q.net
            ]
            if grounds:
                legs.append(("return", *min(grounds, key=lambda pair: math.dist(*map(_xy, pair)))))
        measured = [_leg(ctx.copper, *leg) for leg in legs]
        searches = []
        for i, (role, fixed, moving) in enumerate(legs[:2]):
            peer = None
            if len(legs) == 3:
                peer = legs[2][1:] if i == 0 else legs[2][1:][::-1]
            trial = _trials(ctx.board, placement, fixed, moving, peer, gaps)
            leg = measured[i]
            if leg["gap_mm"] > leg["span_mm"]:
                if any(q["dominant"] for q in trial["candidates"]):
                    leg["avoidable_spacing"] = True
                    if leg["status"] == "pass":
                        leg["status"] = "blocked"
                else:
                    leg["spacing_review"] = True
            searches.append(dict(role=role, **trial))
        loops.append(
            dict(
                stage=stage.ref,
                device=b.refdes,
                legs=measured,
                searches=searches,
                complete=len(legs) == 3,
            )
        )
    return dict(
        loops=loops,
        max_stretch=MAX_STRETCH,
        scope="Planar copper length / centre distance. Nearest input land by edge gap. "
        "Candidate anchors in mm Y-up, absolute CCW degrees; nominal placement only. "
        "Re-route, refill and verify all clearances, vias and power paths before use.",
    )
