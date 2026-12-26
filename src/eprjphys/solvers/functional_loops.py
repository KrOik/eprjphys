"""Functional loops from fitted pin networks. No reference design or task constants."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from itertools import pairwise

import shapely as sh

from .layout_model import ICS
from .stitch_coverage import pad_shape


def _id(p):
    return f"{p.refdes}.{p.pin}"


def _xy(p):
    return p.x_mm, p.y_mm


def _supply(ctx, p):
    return p.net in ctx.rails or bool(
        re.fullmatch(
            r"(?:VDD|VCC|VIN|VSUP|VBAT|AVDD|DVDD|VIO|VAA|VDDA|VCCA|VDDIO|BOOT|BST|HB|VB)[A-Z0-9]*",
            ctx.function(p),
        )
    )


def _choose(ctx, ref, net, near):
    pads = ctx.pads_for(ref, net)
    if net in ctx.grounds:
        returns = ctx.grounds_for(ref, net, terminals=True)
        if returns:
            pads = returns
    return min(pads, key=lambda p: (math.dist(_xy(p), _xy(near)), _id(p)), default=None)


def _links(ctx, net, kinds):
    for dev in sorted(ctx.attached[net], key=lambda q: q.ref):
        if dev.kind not in kinds:
            continue
        pads = ctx.pads_for(dev.ref)
        if len(pads) != 2 or pads[0].net == pads[1].net:
            continue
        a, b = pads
        yield (a, b) if a.net == net else (b, a)


def _discover(ctx, quality):
    """Follow both a drive and its parallel turn-off legs, then find local storage."""
    floating = defaultdict(set)
    drivers = set()
    for row in quality["returns"]:
        driver, switch = row["driver"], row["switch"]
        if not switch or not driver:
            continue
        drivers.add(driver)
        ret = row["reference"]
        if ret not in ctx.grounds:
            floating[driver].add(ret)
        for g in ctx.pads_for(switch):
            if g.net not in row["signals"]:
                continue
            source = _choose(ctx, switch, ret, g)
            for out in ctx.pads_for(driver):
                if out.net not in row["signals"]:
                    continue
                rtn = _choose(ctx, driver, ret, out)
                if source is None or rtn is None:
                    continue
                if out.net == g.net:
                    yield "drive", [(out, g), (source, rtn)]
                else:
                    for x, y in _links(ctx, out.net, {"resistor", "diode_esd"}):
                        if y.net == g.net:
                            yield "drive", [(out, x), (y, g), (source, rtn)]
    for ref, dev in sorted(ctx.parts.items()):
        if ref not in drivers and dev.kind not in ICS:
            continue
        return_nets = {p.net for p in ctx.pads_for(ref) if p.net in ctx.grounds} | floating[ref]
        for ret in sorted(return_nets):
            for low, high in _links(ctx, ret, {"capacitor"}):
                if high.net in ctx.grounds or high.net in return_nets:
                    continue
                back = _choose(ctx, ref, ret, low)
                if back is None:
                    continue
                floating_supply = ret in floating[ref]
                kind = "floating_supply" if floating_supply else "bypass"
                # Do not traverse shunt terminations off an already identified supply.
                pin = _choose(ctx, ref, high.net, high)
                if pin and (
                    floating_supply
                    or _supply(ctx, pin)
                    or (
                        ref in drivers
                        and high.net not in ctx.switch
                        and not any(high.net in r["signals"] for r in quality["returns"])
                    )
                ):
                    yield kind, [(pin, high), (low, back)]
                    continue
                if pin:
                    continue
                for x, y in _links(ctx, high.net, {"resistor", "inductor_bead"}):
                    pin = _choose(ctx, ref, y.net, y)
                    if (
                        pin
                        and pin.net not in return_nets
                        and (floating_supply or _supply(ctx, pin))
                    ):
                        yield kind, [(pin, y), (x, high), (low, back)]


def _explicit(ctx, entries):
    index = defaultdict(list)
    for p in ctx.pads:
        index[_id(p)].append(p)
    for entry in entries:
        ids = [tok.strip() for tok in entry.split(",")]
        if (
            len(ids) < 4
            or len(ids) % 2
            or len(set(ids)) != len(ids)
            or any(len(index[k]) != 1 for k in ids)
        ):
            raise ValueError("loop requires unique, unambiguous copper endpoint pairs")
        pads = [index[k][0] for k in ids]
        legs = list(zip(pads[::2], pads[1::2], strict=True))
        for (a, b), (c, _) in pairwise(legs + [legs[0]]):
            if a.net != b.net or a.refdes == b.refdes or b.refdes != c.refdes or b.net == c.net:
                raise ValueError("each loop leg must share a net and close through the next part")
        yield "explicit", legs


def _area(points):
    # Polygonize the projected walk. Opposite lobes must not cancel each other.
    if len(points) < 3:
        return 0.0
    edges = sh.node(sh.LineString([*points, points[0]]))
    return float(sh.polygonize(sh.get_parts(edges)).area)


def evaluate(
    ctx,
    quality,
    *,
    loops=(),
    max_stretch=None,
    max_length=None,
    max_area=None,
    include_inferred=True,
):
    for n in (max_stretch, max_length, max_area):
        if n is not None and (not math.isfinite(n) or n <= 0):
            raise ValueError("positive finite loop limits required")
    if max_stretch is not None and max_stretch < 1:
        raise ValueError("loop stretch must be at least one")
    out = []
    seen = set()
    cache = {}
    inferred = _discover(ctx, quality) if include_inferred else ()
    for kind, pairs in [*_explicit(ctx, loops), *inferred]:
        refs = [_id(p) for pair in pairs for p in pair]
        key = tuple(refs)
        if key in seen:
            continue
        seen.add(key)
        legs = []
        points = []
        issues = []
        violations = []
        total = 0.0
        complete = True
        for i, (a, b) in enumerate(pairs):
            last = i == len(pairs) - 1
            direct = math.dist(_xy(a), _xy(b))
            gap = pad_shape(a).distance(pad_shape(b))
            span = max(a.width_mm, a.height_mm, b.width_mm, b.height_mm)
            k = (a.refdes, a.pin, _xy(a), b.refdes, b.pin, _xy(b), a.net)
            if k not in cache:
                cache[k] = ctx.copper.route_exact(a, b)
            path = cache[k]
            leg = dict(
                role="return" if last else "outbound",
                start=_id(a),
                end=_id(b),
                net=a.net,
                gap_mm=round(gap, 6),
                direct_mm=round(direct, 6),
                span_mm=round(span, 6),
                route_mm=None,
                excess_mm=None,
                stretch=None,
                hops=None,
            )
            if path is None:
                complete = False
                issues.append(f"open/{i}")
            else:
                ratio = path.length / direct if direct > 1e-6 else None
                leg.update(
                    route_mm=round(path.length, 6),
                    hops=path.hops,
                    stretch=round(ratio, 6) if ratio is not None else None,
                    excess_mm=round(max(0.0, path.length - direct), 6),
                    path_mm=[[round(v, 6) for v in pt] for pt in path.points],
                )
                points.extend(pt[:2] for pt in path.points)
                total += path.length
                if max_stretch is not None and ratio is not None and ratio > max_stretch + 1e-6:
                    violations.append(f"stretch/{i}")
                if path.length - direct > span and path.length > 1.2 * direct:
                    issues.append(f"detour/{i}")
                if path.hops:
                    issues.append(f"transition/{i}")
            if gap > span:
                issues.append(f"spacing/{i}")
            legs.append(leg)
        area = _area(points) if complete else None
        if complete:
            if max_length is not None and total > max_length + 1e-6:
                violations.append("length")
            if max_area is not None and area > max_area + 1e-6:
                violations.append("area")
        out.append(
            dict(
                kind=kind,
                id="/".join([kind, *refs]),
                legs=legs,
                complete=complete,
                outbound_gap_mm=round(sum(leg["gap_mm"] for leg in legs[:-1]), 6),
                total_copper_mm=round(total, 6) if complete else None,
                projected_area_mm2=round(area, 6) if complete else None,
                issues=issues,
                violations=violations,
                status="blocked"
                if violations
                else "unchecked"
                if not complete
                else "review"
                if issues
                else "pass",
            )
        )
    return dict(
        loops=out,
        scope="Shortest copper between land centres, including layer changes. "
        "Component transfers are straight chords in projected area only. "
        "Inferred loops require pin and schematic confirmation.",
    )
