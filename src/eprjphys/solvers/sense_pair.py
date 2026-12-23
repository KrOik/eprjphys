"""Identify filtered differential shunt pickups by contact connectivity."""

import re
from itertools import product

import shapely as sh

from eprjphys.core.power_components import nets, other, resistor

from .layout_model import description
from .layout_switching import _effective_sense_pins
from .stitch_coverage import pad_shape


def _id(p):
    return f"{p.refdes}.{p.pin}"


def _is_sensor(part):
    if part.kind != "resistor":
        return False
    ohms = resistor(part)
    return bool(re.search("KELVIN|SHUNT|CURRENT.?SENSE|采样电阻", description(part))) or (
        ohms is not None and 0 < ohms <= 0.25
    )


def _channels(ctx, pin):
    """Direct pickup or exactly one two-terminal series resistor."""
    for part in ctx.attached[pin.net]:
        if part.ref == pin.refdes or part.kind != "resistor":
            continue
        near = ctx.pads_for(part.ref, pin.net)
        if len(near) != 1:
            continue
        if _is_sensor(part):
            yield part.ref, [(pin, near[0])]
            continue
        if len(nets(part)) != 2:
            continue
        net = other(part, pin.net)
        far = ctx.pads_for(part.ref, net)
        if len(far) != 1 or net in ctx.grounds:
            continue
        for dev in ctx.attached[net]:
            pickup = ctx.pads_for(dev.ref, net)
            if dev.ref != part.ref and _is_sensor(dev) and len(pickup) == 1:
                yield dev.ref, [(pin, near[0]), (far[0], pickup[0])]


def _measure(ctx, segments, centerline):
    result = []
    points = []
    for a, b in segments:
        route = ctx.copper.route_exact(a, b)
        length = centerline(ctx, a, b) if route and not route.hops else None
        result.append(
            dict(
                start=_id(a),
                end=_id(b),
                net=a.net,
                gap_mm=round(pad_shape(a).distance(pad_shape(b)), 6),
                copper_mm=round(route.length, 6) if route else None,
                centerline_mm=round(length, 6) if length is not None else None,
                hops=route.hops if route else None,
            )
        )
        if route:
            points.extend(pt[:2] for pt in route.points)
    valid = all(s["copper_mm"] is not None for s in result)
    return dict(
        segments=result,
        copper_mm=sum(s["copper_mm"] for s in result) if valid else None,
        centerline_mm=sum(s["centerline_mm"] for s in result)
        if all(s["centerline_mm"] is not None for s in result)
        else None,
        hops=sum(s["hops"] for s in result) if valid else None,
    ), points


def evaluate(ctx, centerline):
    pos, neg = _effective_sense_pins()
    pos = pos | {"SRP", "SENSP", "ISENSEP", "CSPIN"}
    neg = neg | {"SRN", "SENSN", "ISENSEN", "CSNIN"}
    rows = []
    for ref in sorted(ctx.parts):
        pins = ctx.pad_map[ref]
        plus = [p for p in pins if ctx.function(p) in pos and p.net]
        minus = [p for p in pins if ctx.function(p) in neg and p.net]
        for a, b in product(plus, minus):
            if a.net == b.net:
                continue
            matches = [
                (x, u, v)
                for (x, u), (y, v) in product(_channels(ctx, a), _channels(ctx, b))
                if x == y and u[-1][1].net != v[-1][1].net
            ]
            if not matches:
                continue
            if len(matches) > 1:
                rows.append(
                    dict(
                        receiver=ref,
                        inputs=[_id(a), _id(b)],
                        status="unchecked",
                        reason="ambiguous sense network",
                    )
                )
                continue
            sensor, u, v = matches[0]
            p, pp = _measure(ctx, u, centerline)
            n, np = _measure(ctx, v, centerline)
            issues = []
            if len(u) != len(v):
                issues.append("asymmetric_filter")
            if len(u) == len(v) == 2:
                values = [resistor(ctx.parts[leg[0][1].refdes]) for leg in (u, v)]
                if None in values or values[0] != values[1]:
                    issues.append("check_series_values")
            caps = []
            for dev in ctx.attached[a.net]:
                if dev.kind != "capacitor" or b.net not in nets(dev):
                    continue
                for pin in (a, b):
                    for land in ctx.pads_for(dev.ref, pin.net):
                        route = ctx.copper.route_exact(pin, land)
                        caps.append(
                            dict(
                                pin=_id(pin),
                                land=_id(land),
                                gap_mm=round(pad_shape(pin).distance(pad_shape(land)), 6),
                                copper_mm=round(route.length, 6) if route else None,
                            )
                        )
            complete = None not in (p["copper_mm"], n["copper_mm"]) and all(
                c["copper_mm"] is not None for c in caps
            )
            area = skew = relative = None
            if complete:
                skew = abs(p["copper_mm"] - n["copper_mm"])
                relative = skew / max(p["copper_mm"], n["copper_mm"], 1e-9)
                if relative > 0.1:
                    issues.append("length_imbalance")
                if p["hops"] or n["hops"]:
                    issues.append("layer_transition")
                elif len(pp + np) >= 3 and len({x.layer for seg in u + v for x in seg}) == 1:
                    shape = sh.Polygon(pp + np[::-1])
                    area = round(sh.make_valid(shape).area, 6)
                if p["centerline_mm"] is None or n["centerline_mm"] is None:
                    issues.append("check_trace_axes")
                if caps and max(c["copper_mm"] for c in caps) > min(p["copper_mm"], n["copper_mm"]):
                    issues.append("remote_filter")
            rows.append(
                dict(
                    receiver=ref,
                    sensor=sensor,
                    inputs=[_id(a), _id(b)],
                    positive=p,
                    negative=n,
                    filter_contacts=caps,
                    skew_mm=skew,
                    relative_skew=relative,
                    projected_loop_mm2=area,
                    issues=issues,
                    status="unchecked" if not complete else "review" if issues else "pass",
                )
            )
    return rows
