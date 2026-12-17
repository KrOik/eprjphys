"""Checks that require component semantics as well as physical copper evidence."""

from __future__ import annotations

import math
import re
from itertools import pairwise

import shapely as sh

from eprjphys.core.net_classification import classify_high_speed_net_name
from eprjphys.core.power_components import nets, other, resistor

from .layout_copper import xy
from .layout_model import ICS, description, pad_key
from .stitch_coverage import pad_shape


def _closest(footprint, metal):
    line = sh.shortest_line(footprint, metal)
    return line.length, tuple(line.coords[-1])


def check_feedback(ctx):
    for ref, stage in ctx.stages.items():
        if not stage.switch or not stage.coil:
            continue
        for fb in ctx.pad_map[ref]:
            if ctx.function(fb) not in {"FB", "VFB", "FDBK", "FEEDBACK", "VSENSE", "ADJ"}:
                continue
            arms = [
                r
                for r in ctx.attached[fb.net]
                if r.kind == "resistor" and other(r, fb.net) in {stage.dst, stage.ground_out}
            ]
            if {other(r, fb.net) for r in arms} != {stage.dst, stage.ground_out}:
                continue
            if any(resistor(r) == 0 for r in arms):
                continue
            paths = [
                (r.length, pad_key(p), p)
                for arm in arms
                for p in ctx.pads_for(arm.ref, fb.net)
                if (r := ctx.copper.route(fb, p))
            ]
            if {p.refdes for _, _, p in paths} != {a.ref for a in arms}:
                ctx.audit.skipped["feedback_unrouted"] += 1
                continue
            length, _, end = max(paths, key=lambda x: x[:2])
            detail = dict(
                coil=stage.coil,
                switch_net=stage.switch,
                divider=end.refdes,
                divider_refs=sorted(a.ref for a in arms),
            )
            ctx.audit.record("LAY_FEEDBACK_LENGTH", length, pad=fb, **detail)
            # Exclude just the unavoidable pad launch. Test the *width* of all
            # routed feedback copper, not only the centre line or resistor sites.
            launch = pad_shape(fb).buffer(0.2)
            coil = ctx.hull(stage.coil)
            sources = [(stage.coil, ctx.layer(stage.coil), coil)]
            for layer in ctx.copper.layers:
                sw = ctx.copper.solid(stage.switch, layer)
                if not sw.is_empty:
                    sources.append((stage.switch, layer, sw))
            choices = []
            for layer in ctx.copper.layers:
                feedback = ctx.copper.solid(fb.net, layer)
                if layer == fb.layer:
                    feedback = feedback.difference(launch)
                if feedback.is_empty:
                    continue
                for name, level, hazard in sources:
                    if hazard.is_empty:
                        continue
                    gap, loc = _closest(hazard, feedback)
                    dz = abs(ctx.copper.z[layer] - ctx.copper.z[level])
                    choices.append((gap, dz, name, loc, layer, level))
            if choices:
                gap, dz, name, loc, layer, level = min(choices)
                ctx.audit.record(
                    "LAY_FEEDBACK_CLEARANCE",
                    gap,
                    pad=fb,
                    loc=loc,
                    layer=layer,
                    adjacent=name,
                    aggressor_layer=level,
                    separation_z_mm=round(dz, 6),
                    **detail,
                )


_SENSE_POS = {
    "IN+",
    "VIN+",
    "ISP",
    "IS+",
    "SEN+",
    "SENSE+",
    "SENSEP",
    "CS+",
    "CSP",
    "ISEN+",
    "SENSEIN+",
    "SHUNT+",
    "SHUNTP",
    "INP",
    "IP+",
}
_SENSE_NEG = {
    "IN-",
    "VIN-",
    "ISN",
    "IS-",
    "SEN-",
    "SENSE-",
    "SENSEN",
    "CS-",
    "CSN",
    "ISEN-",
    "SENSEIN-",
    "SHUNT-",
    "SHUNTN",
    "INN",
    "IP-",
}


def _effective_sense_pins() -> tuple[set[str], set[str]]:
    from eprjphys.core.ota_registry import get_ota_domain

    domain = get_ota_domain("protection_and_audit")
    extra_pos = domain.get("kelvin_sense_pos")
    extra_neg = domain.get("kelvin_sense_neg")
    pos = _SENSE_POS | set(extra_pos) if extra_pos else _SENSE_POS
    neg = _SENSE_NEG | set(extra_neg) if extra_neg else _SENSE_NEG
    return pos, neg


def _receivers(ctx, shunt):
    sense_pos, sense_neg = _effective_sense_pins()
    for amp in ctx.attached[shunt.pins[0].net]:
        if amp.kind not in ICS or not nets(shunt) <= nets(amp):
            continue
        pos = [p for p in ctx.pad_map[amp.ref] if ctx.function(p) in sense_pos]
        neg = [p for p in ctx.pad_map[amp.ref] if ctx.function(p) in sense_neg]
        for a in pos:
            for b in neg:
                if {a.net, b.net} == nets(shunt):
                    yield a, b


def _line_parts(route):
    for (a, b), (s, t) in zip(pairwise(route.points), pairwise(route.layers), strict=True):
        if s == t:
            yield s, sh.LineString([a[:2], b[:2]])


def _common_track(axis, width, branch, main, land, metal):
    """Project both routes onto *one actual trace* before measuring overlap.

    A shortest path turns around the inside edge of a T and need not coincide
    with the main route's centre line, even on a very thin trace. Conversely
    mere proximity between two different, parallel tracks is not sharing.
    """
    corridor = axis.buffer(width / 2 + 1e-7, cap_style="flat")
    intervals = []
    for line in (branch, main):
        cut = corridor.intersection(line)
        if cut.is_empty or cut.length < 1e-7:
            return None
        proj = [axis.project(sh.Point(p)) for p in sh.get_coordinates(cut)]
        lo, hi = min(proj), max(proj)
        if hi - lo < cut.length * 0.85:
            return None
        intervals.append((lo, hi))
    lo = max(i[0] for i in intervals)
    hi = min(i[1] for i in intervals)
    if hi - lo <= 1e-7:
        return None
    span = sh.LineString([axis.interpolate(lo), axis.interpolate(hi)])
    if not metal.covers(span):
        return None
    # A continuous underlying plane makes motion in this direction optional.
    mid = span.interpolate(0.5, normalized=True)
    if mid.distance(metal.boundary) > width / 2 + 1e-5:
        return None
    return span.difference(land)


def _shared_copper(ctx, origin, sense, load):
    """Only a common departure *outside* the pad is evidence of a bad pickoff."""
    land = pad_shape(origin)
    lengths = []
    for layer in {origin.layer} if not origin.drill_mm else ctx.copper.layers:
        metal = ctx.copper.solid(origin.net, layer)
        tracks = [
            (sh.LineString([t.start_mm, t.end_mm]), t.width_mm)
            for t in ctx.board.traces_on_net(origin.net)
            if t.layer == layer and t.width_mm > 0 and t.start_mm != t.end_mm
        ]
        common = []
        for level, branch in _line_parts(sense):
            if level != layer:
                continue
            for level, main in _line_parts(load):
                if level != layer:
                    continue
                for axis, width in tracks:
                    if axis.distance(main) > width / 2 or axis.distance(branch) > width / 2:
                        continue
                    shared = _common_track(axis, width, branch, main, land, metal)
                    if shared is not None and not shared.is_empty:
                        common.append(shared)
                # Without an explicit trace, require an actual collinear
                # overlap and a narrow local cross-section in poured copper.
                if not tracks:
                    overlap = branch.intersection(main).difference(land)
                    for edge in sh.get_parts(overlap):
                        if edge.geom_type == "LineString" and edge.length > 0:
                            mid = edge.interpolate(0.5, normalized=True)
                            if mid.distance(metal.boundary) <= 0.7:
                                common.append(edge)
        for edge in sh.get_parts(sh.line_merge(sh.union_all(common))):
            if edge.distance(land) < 1e-5 and edge.length > 0:
                mid = edge.interpolate(0.5, normalized=True)
                lengths.append((edge.length, (mid.x, mid.y)))
    return max(lengths, default=(0, xy(origin)))


def check_kelvin(ctx):
    for ref, part in ctx.parts.items():
        if len(part.pins) != 2 or len(nets(part)) != 2:
            continue
        if part.kind != "resistor" and not re.fullmatch(r"(?:RS|SHUNT)\d+", ref, re.I):
            continue
        value = resistor(part)
        if (
            value == 0
            or (
                value is None
                and not re.search(r"SHUNT|CURRENT.?SENSE|检流|采样电阻", description(part))
            )
            or (value is not None and value > 0.25)
        ):
            continue
        for pair in _receivers(ctx, part):
            for sense in pair:
                home = ctx.pads_for(ref, sense.net)
                if len(home) != 1:
                    continue
                p = home[0]
                path = ctx.copper.route(p, sense)
                mains = []
                for q in ctx.attached[p.net]:
                    if q.ref in {ref, sense.refdes} or q.kind not in (
                        ICS | {"connector", "inductor_bead", "active_discrete", "fuse"}
                    ):
                        continue
                    sense_pos, sense_neg = _effective_sense_pins()
                    all_sense = sense_pos | sense_neg
                    for endpoint in ctx.pads_for(q.ref, p.net):
                        if ctx.function(endpoint) in all_sense:
                            continue
                        main = ctx.copper.route(p, endpoint)
                        if path and main:
                            length, loc = _shared_copper(ctx, p, path, main)
                            mains.append((length, loc, endpoint.refdes, endpoint.pin))
                if not mains:
                    ctx.audit.skipped["shunt_main_unresolved"] += 1
                    continue
                length, loc, target, pin = max(mains)
                ctx.audit.record(
                    "LAY_SHUNT_SHARED",
                    length,
                    pad=p,
                    loc=loc,
                    receiver=sense.refdes,
                    sense_pin=sense.pin,
                    main_ref=target,
                    main_pin=pin,
                    resistance_ohm=value,
                )


def _exposed(ctx, part, p):
    if p.drill_mm or p.layer not in ctx.copper.layers:
        return False
    label = ctx.function(p).replace("-", "")
    if re.fullmatch(
        r"(?:EP|EPAD|EXP|EXPOSED(?:PAD)?|THERMAL(?:PAD)?|PADGND|DAP|TPAD|GNDPA[D]?|GND(?:EP|PAD))\d*",
        label,
    ):
        return True
    # Unlabelled large ground lands require both a package family and
    # geometry consistent with a central cooling pad, not a corner GND.
    place = part.placement
    if not place or not re.search(r"QFN|DFN|QFP.?EP|POWERPAD|WSON", description(part)):
        return False
    areas = sorted(pad_shape(q).area for q in ctx.pad_map[part.ref] if q != p)
    return bool(
        len(areas) >= 3
        and pad_shape(p).area >= 3 * areas[len(areas) // 2]
        and pad_shape(p).covers(sh.Point(xy(place)))
    )


def check_thermal_pads(ctx):
    if len(ctx.copper.layers) < 2:
        return
    for ref, part in ctx.parts.items():
        if part.kind not in ICS | {"active_discrete"}:
            continue
        for p in ctx.grounds_for(ref):
            if not _exposed(ctx, part, p):
                continue
            shape = pad_shape(p)
            total = connected = 0
            for v, span in ctx.copper.spans[p.net]:
                point = sh.Point(xy(v))
                if v.is_tht_pad or p.layer not in span or not shape.covers(point):
                    continue
                total += 1
                # The via's own copper disc, or a round isolated land, does
                # not constitute a heat-spreading destination.
                for layer in span:
                    if layer == p.layer:
                        continue
                    plane = ctx.copper.plane(p.net, layer)
                    if plane.is_empty:
                        continue
                    if any(
                        island.covers(point)
                        and island.intersection(plane).area
                        > max(1.0, math.pi * (v.pad_mm / 2) ** 2 * 2)
                        for island in sh.get_parts(ctx.copper.solid(p.net, layer))
                    ):
                        connected += 1
                        break
            ctx.audit.record(
                "LAY_THERMAL_VIAS",
                connected,
                pad=p,
                drilled=total,
                pad_area_mm2=round(shape.area, 6),
            )


def _sensitive(ctx, part):
    if part.kind == "clock_source":
        nodes = nets(part) - ctx.grounds
        # Exclude powered oscillators and clock generators.
        if (
            len(nodes) == 2
            and not nodes & ctx.rails
            and not any(
                ctx.function(p) in {"VDD", "VCC", "VOUT", "OUT", "EN", "OE"}
                for p in ctx.pad_map[part.ref]
            )
        ):
            return "crystal"
    if part.kind in ICS | {"passive_hub"} and re.search(
        r"VOLTAGE.?REF|PRECISION.?REF|电压基准|基准源|高精度基准|"
        r"\b(?:REF[0-9]{3,5}|ADR[0-9]{3,5}|LM40[34][01]|MAX60\d\d|TL431)",
        description(part),
    ):
        return "reference"
    return None


def _aggressors(ctx):
    fast = set(ctx.switch)
    for cls in ctx.board.net_classes:
        if cls.interface_profile or cls.target_z0_ohm or cls.target_zdiff_ohm:
            fast.update(cls.nets)
    for n in ctx.copper.nets - ctx.grounds - ctx.rails:
        info = ctx.board.nets.get(n)
        if (info and info.is_high_speed) or classify_high_speed_net_name(
            n, board_net_names=ctx.copper.nets
        ):
            fast.add(n)
    for ref, part in ctx.parts.items():
        if part.kind not in ICS:
            continue
        for p in ctx.pad_map[ref]:
            if re.fullmatch(
                r"(?:[HL]?PWM|HRPWM|TIM\d+CH)\d*[ABHLN]?", ctx.function(p)
            ) or re.fullmatch(r"(?:[A-Z0-9]+_)?PWM\d*(?:_[ABHLN])?", p.net.upper()):
                fast.add(p.net)
    return fast - ctx.grounds - ctx.rails


def check_sensitive(ctx):
    aggressors = _aggressors(ctx)
    layers = ctx.copper.layers
    for ref, part in ctx.parts.items():
        kind = _sensitive(ctx, part)
        if not kind:
            continue
        region = ctx.hull(ref)
        level = ctx.layer(ref)
        if level not in layers or region.is_empty:
            continue
        i = layers.index(level)
        ctx.audit.checked["sensitive_devices"] += 1
        for n in sorted(aggressors - nets(part)):
            options = []
            for layer in layers[max(0, i - 1) : i + 2]:
                metal = ctx.copper.solid(n, layer)
                if metal.is_empty:
                    continue
                distance, loc = _closest(region, metal)
                options.append((distance, loc, layer))
            if options:
                dist, loc, layer = min(options)
                ctx.audit.record(
                    "LAY_SENSITIVE_CLEARANCE",
                    dist,
                    pad=ctx.pad_map[ref][0],
                    net=n,
                    layer=layer,
                    loc=loc,
                    device=kind,
                    device_layer=level,
                    crossing=dist < 1e-9,
                )
