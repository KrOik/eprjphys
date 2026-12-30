"""Bounded, read-only geometry search and metal repair targets for layout-audit."""

from __future__ import annotations

import math
from collections import defaultdict
from statistics import mean

import shapely as sh
from shapely import affinity

from eprjphys.core.pcb_geometry import placement_faces
from eprjphys.core.units import MIL_TO_MM, MM_TO_METERS

from .analytical import ipc2152_approx_current_a
from .stitch_coverage import pad_shape


def _pos(p):
    return p.x_mm, p.y_mm


def _vector(a, b):
    return [round(y - x, 6) for x, y in zip(a, b, strict=True)]


def _envelopes(board, placement):
    # Pad hulls are additional conservative placement obstacles, never assembly evidence.
    shapes = defaultdict(lambda: defaultdict(list))
    missing = set()
    for ref, part in placement.items():
        for (side, _), body in part["shapes"].items():
            shapes[ref][side].append(body)
    for p in board.pads:
        if p.is_placeholder:
            missing.add(p.refdes)
            continue
        sides = "FB" if p.drill_mm else placement_faces(p.layer, board=board)
        for side in sides:
            shapes[p.refdes][side].append(pad_shape(p))
            if not all(
                (side, k) in placement.get(p.refdes, {}).get("shapes", {})
                for k in ("fab", "courtyard")
            ):
                missing.add(p.refdes)
    return {
        r: {s: sh.union_all(v).convex_hull for s, v in by.items()} for r, by in shapes.items()
    }, missing


def _search(board, placement, ref, goals, env, outline, gap):
    part = placement.get(ref)
    row = dict(
        ref=ref,
        tested=0,
        legal=0,
        candidates=[],
        goals=[dict(pad=p.pin, target_mm=list(t)) for p, t in goals],
    )
    if not part or ref not in env or outline is None:
        return dict(row, reason="missing placement or valid board perimeter")
    if part["locked"]:
        return dict(row, reason="locked")
    anchor = part["anchor"]
    obstacles = {}
    for side in env[ref]:
        fixed = [g[side] for r, g in env.items() if r != ref and side in g]
        fixed.extend(sh.Point(v.x_mm, v.y_mm).buffer(v.pad_mm / 2) for v in board.vias)
        fixed.extend(
            sh.Polygon(k.exterior_mm)
            for k in board.keepouts
            if side in placement_faces(k.layer, board=board) and k.blocks_placement
        )
        obstacles[side] = sh.STRtree([g.buffer(gap) if gap else g for g in fixed])
    before = [math.dist(_pos(p), t) for p, t in goals]
    row["before_mm"] = [round(d, 6) for d in before]
    step = max(max(p.width_mm, p.height_mm) for p, _ in goals)
    options = []
    for angle in (0, 90, 180, 270):
        rotated = [affinity.rotate(sh.Point(_pos(p)), angle, anchor).coords[0] for p, _ in goals]
        offsets = [_vector(q, t) for q, (_, t) in zip(rotated, goals, strict=True)]
        dx, dy = map(mean, zip(*offsets, strict=True))
        shapes = {s: affinity.rotate(g, angle, anchor) for s, g in env[ref].items()}
        for fraction in (1, 0.875, 0.75, 0.5, 0.25, 0):
            for i, j in (
                (0, 0),
                (1, 0),
                (-1, 0),
                (0, 1),
                (0, -1),
                (2, 0),
                (-2, 0),
                (0, 2),
                (0, -2),
            ):
                x = round(dx * fraction + i * step, 6)
                y = round(dy * fraction + j * step, 6)
                after = [math.hypot(x - u, y - v) for u, v in offsets]
                row["tested"] += 1
                saving = sum(before) - sum(after)
                if saving < 1e-5 or any(a > b + 1e-6 for a, b in zip(after, before, strict=True)):
                    continue
                for s, g in shapes.items():
                    moved = affinity.translate(g, x, y)
                    if not outline.covers(moved) or len(
                        obstacles[s].query(moved, predicate="intersects")
                    ):
                        break
                else:
                    row["legal"] += 1
                    options.append(
                        dict(
                            x_mm=round(anchor[0] + x, 6),
                            y_mm=round(anchor[1] + y, 6),
                            delta_mm=[x, y],
                            angle_deg=(part["angle"] + angle) % 360,
                            after_mm=[round(d, 6) for d in after],
                            center_saving_mm=round(saving, 6),
                        )
                    )
    options.sort(
        key=lambda q: (max(q["after_mm"]), -q["center_saving_mm"], math.hypot(*q["delta_mm"]))
    )
    for q in options:
        if q not in row["candidates"]:
            row["candidates"].append(q)
            if len(row["candidates"]) == 3:
                break
    if not options:
        row["reason"] = "no envelope-safe joint improvement sampled"
    return row


def _widen(board, power):
    for row in (power or {}).get("paths", []):
        amps = row.get("demand_a")
        if not amps or "net" not in row:
            continue
        metal = row.get("multilayer", {})
        branches = metal.get("branches", [])
        spans = branches or metal.get("spans") or [row]
        for span in spans:
            if "width_mm" not in span or not span.get("copper_um"):
                continue
            share = amps / len(branches) if branches else amps
            internal = span["internal"]
            if power["rise_c"] > 100 or share > (17.5 if internal else 35):
                continue
            unit = ipc2152_approx_current_a(
                span["copper_um"] * MM_TO_METERS / MIL_TO_MM**2, power["rise_c"], internal
            )
            target = math.ceil((share / unit) ** (1 / 0.725) * 1000) / 1000
            if target <= span["width_mm"]:
                continue
            loc = span.get("neck_hint_mm")
            origin = "corridor"
            if not loc:
                trace = min(
                    (t for t in board.traces if t.net == row["net"] and t.layer == span["layer"]),
                    key=lambda t: abs(t.width_mm - span["width_mm"]),
                    default=None,
                )
                if trace:
                    loc = list(map(mean, zip(trace.start_mm, trace.end_mm, strict=True)))
                origin = "trace width proxy" if trace else "unlocalized"
            yield dict(
                net=row["net"],
                start=row.get("from"),
                end=row.get("to"),
                layer=span["layer"],
                witness_mm=loc,
                location_source=origin,
                width_mm=span["width_mm"],
                target_mm=target if target <= 10 else None,
                increase_mm=round(target - span["width_mm"], 6) if target <= 10 else None,
                share_a=share,
                assumption="outside width model"
                if target > 10
                else "equal injection"
                if len(branches) > 1
                else "full current",
            )
        for barrel in metal.get("barrels", []):
            if 0 < barrel["proxy_a"] < amps:
                yield dict(
                    net=row["net"],
                    start=row.get("from"),
                    end=row.get("to"),
                    witness_mm=barrel["xy_mm"],
                    parallel_barrels=math.ceil(amps / barrel["proxy_a"]),
                    assumption="equal sharing, internal-strip proxy",
                )


def plan(ctx, quality, loops, power, placement, gaps):
    board = ctx.board
    pads = defaultdict(list)
    for p in ctx.pads:
        pads[f"{p.refdes}.{p.pin}"].append(p)
    goals = defaultdict(dict)
    active = set()
    reroute = []
    for trunk in quality["trunks"]:
        for leg in trunk.get("branches", []):
            if leg["split"] is None or len(pads[leg["pad"]]) != 1:
                continue
            p = pads[leg["pad"]][0]
            layer, *xy = leg["split"]
            goals[p.refdes][leg["pad"], tuple(xy)] = (p, xy)
            if leg["stub_mm"] > trunk["stub_limit_mm"]:
                active.add(p.refdes)
                reroute.append(
                    dict(
                        kind="stub",
                        pad=leg["pad"],
                        layer=layer,
                        net=p.net,
                        split_mm=xy,
                        delta_mm=_vector(_pos(p), xy),
                        limit_mm=trunk["stub_limit_mm"],
                    )
                )
    for loop in loops["loops"]:
        for i, leg in enumerate(loop["legs"]):
            a, b = leg["start"], leg["end"]
            if len(pads[a]) != 1 or len(pads[b]) != 1:
                continue
            p, q = pads[a][0], pads[b][0]
            for name, x, y in ((a, p, q), (b, q, p)):
                if ctx.parts.get(x.refdes) and ctx.parts[x.refdes].kind in {
                    "capacitor",
                    "resistor",
                    "inductor_bead",
                    "diode_esd",
                }:
                    goals[x.refdes][name, _pos(y)] = (x, _pos(y))
                    if loop["status"] != "pass":
                        active.add(x.refdes)
            if loop["violations"] or any(v.endswith(f"/{i}") for v in loop["issues"]):
                reroute.append(
                    dict(
                        kind="loop",
                        loop=loop["id"],
                        net=p.net,
                        start=a,
                        end=b,
                        from_mm=_pos(p),
                        to_mm=_pos(q),
                        lower_bound_mm=leg["direct_mm"],
                        route_mm=leg["route_mm"],
                        excess_mm=leg["excess_mm"],
                    )
                )
    for row in quality["returns"]:
        if row.get("reference_mm") and row["status"] == "review":
            a, b = row["reference_mm"], row["witness_mm"]
            reroute.append(
                dict(
                    kind="reference",
                    net=row["reference"],
                    from_mm=a,
                    to_mm=b,
                    delta_mm=_vector(a, b),
                    limit_mm=row["limit_mm"],
                )
            )
    outline = None
    if board.outline and board.outline.exterior_mm:
        boundary = sh.Polygon(board.outline.exterior_mm, board.outline.cutouts_mm)
        if boundary.is_valid and not boundary.is_empty:
            outline = boundary
    env, missing = _envelopes(board, placement) if active else ({}, set())
    moves = [
        _search(
            board,
            placement,
            r,
            list(goals[r].values()),
            env,
            outline,
            max(gaps.values(), default=0),
        )
        for r in sorted(active)
    ]
    return dict(
        moves=moves,
        reroute=reroute,
        widen=list(_widen(board, power)),
        incomplete_contours=sorted(missing),
        scope="Independent alternatives, Y-up mm. Rigid pad/body hulls, not routing clearance. "
        "Distances target fixed points. Incomplete contours are conditional only. "
        "Re-route, refill, check sharing, assembly and native DRC after each edit.",
    )
