"""Checks that require component semantics as well as physical copper evidence."""

from __future__ import annotations

import math
import re
from itertools import pairwise

import shapely as sh

from eprjphys.core.layout_limits import LAYOUT_LIMITS
from eprjphys.core.net_classification import classify_high_speed_net_name, is_unassigned_net_name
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
    by_net = {}
    islands = {}
    overlap_area = {}
    for ref, part in ctx.parts.items():
        if part.kind not in ICS | {"active_discrete"}:
            continue
        for p in ctx.grounds_for(ref):
            if not _exposed(ctx, part, p):
                continue
            shape = pad_shape(p)
            total = connected = 0
            if p.net not in by_net:
                rows = [(v, span) for v, span in ctx.copper.spans[p.net] if not v.is_tht_pad]
                by_net[p.net] = (
                    rows,
                    sh.STRtree(sh.points([xy(v) for v, _ in rows]) if rows else []),
                )
            rows, tree = by_net[p.net]
            for pos in sorted(tree.query(shape, predicate="covers")):
                v, span = rows[pos]
                if p.layer not in span:
                    continue
                point = tree.geometries[pos]
                total += 1
                # The via's own copper disc, or a round isolated land, does
                # not constitute a heat-spreading destination.
                for layer in span:
                    if layer == p.layer:
                        continue
                    plane = ctx.copper.plane(p.net, layer)
                    if plane.is_empty:
                        continue
                    key = p.net, layer
                    if key not in islands:
                        islands[key] = sh.STRtree(sh.get_parts(ctx.copper.solid(*key)))
                    parts = islands[key]
                    threshold = max(1.0, math.pi * (v.pad_mm / 2) ** 2 * 2)
                    for hit in sorted(parts.query(point, predicate="covered_by")):
                        if (key, hit) not in overlap_area:
                            overlap_area[key, hit] = parts.geometries[hit].intersection(plane).area
                        if overlap_area[key, hit] > threshold:
                            connected += 1
                            break
                    else:
                        continue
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


def _bbox_overlaps(
    a: tuple[float, float, float, float], b: tuple[float, float, float, float]
) -> bool:
    return a[0] <= b[2] and a[2] >= b[0] and a[1] <= b[3] and a[3] >= b[1]


def _ring_bbox(pts) -> tuple[float, float, float, float] | None:
    if not pts:
        return None
    xs = [float(p[0]) for p in pts]
    ys = [float(p[1]) for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _polygon_from_copper(poly):
    if len(poly.exterior_mm) < 3:
        return None
    holes = [h for h in poly.holes_mm if len(h) >= 3]
    geom = sh.Polygon(poly.exterior_mm, holes)
    if not geom.is_valid:
        geom = geom.buffer(0)
    return None if geom.is_empty else geom


def _max_inscribed_width(poly, upper_mm: float) -> float:
    """Binary-search the maximum inscribed circle diameter of *poly* up to *upper_mm*."""
    lo, hi = 0.0, max(0.0, float(upper_mm))
    for _ in range(10):
        mid = 0.5 * (lo + hi)
        if poly.buffer(-0.5 * mid).is_empty:
            hi = mid
        else:
            lo = mid
    return round(lo, 6)


def _mrr_long_side(poly) -> float:
    mrr = poly.minimum_rotated_rectangle
    if mrr.geom_type != "Polygon":
        return float(mrr.length)
    coords = list(mrr.exterior.coords)
    if len(coords) < 4:
        return 0.0
    e1 = math.hypot(coords[1][0] - coords[0][0], coords[1][1] - coords[0][1])
    e2 = math.hypot(coords[2][0] - coords[1][0], coords[2][1] - coords[1][1])
    return max(e1, e2)


def _next_adjacent_layer(layers: list[str], level: str) -> str | None:
    if len(layers) < 2 or level not in layers:
        return None
    idx = layers.index(level)
    if idx == 0:
        return layers[1]
    if idx == len(layers) - 1:
        return layers[-2]
    return layers[idx + 1]


def check_crystal_keepout(ctx):
    """Check crystal body keepout: no internal vias, next-layer voiding, no thin internal pours."""
    layers = list(ctx.copper.layers)
    layer_idx = {name: i for i, name in enumerate(layers)}
    via_limit = LAYOUT_LIMITS["LAY_CRYSTAL_VIA"]
    void_limit = LAYOUT_LIMITS["LAY_CRYSTAL_NEXT_LAYER_VOID"]
    thin_limit = LAYOUT_LIMITS["LAY_CRYSTAL_THIN_POUR"]

    for ref, part in sorted(ctx.parts.items()):
        if part.placement and part.placement.dnp:
            continue
        if _sensitive(ctx, part) != "crystal":
            continue
        pads = ctx.pad_map[ref]
        level = ctx.layer(ref)
        if not pads or level not in layer_idx:
            continue
        region = ctx.hull(ref)
        if region.is_empty or region.area <= 1e-6:
            continue
        rbounds = region.bounds
        next_layer = _next_adjacent_layer(layers, level)
        level_i = layer_idx[level]
        next_i = layer_idx[next_layer] if next_layer is not None else None

        # 1) No vias inside crystal footprint projection
        if via_limit.enabled:
            bad_vias = []
            for v in ctx.board.vias:
                if getattr(v, "is_tht_pad", False):
                    continue
                if not (rbounds[0] <= v.x_mm <= rbounds[2] and rbounds[1] <= v.y_mm <= rbounds[3]):
                    continue
                if v.start_layer in layer_idx and v.end_layer in layer_idx:
                    lo_i, hi_i = sorted((layer_idx[v.start_layer], layer_idx[v.end_layer]))
                    hits_level = lo_i <= level_i <= hi_i
                    hits_next = next_i is not None and lo_i <= next_i <= hi_i
                    if not (hits_level or hits_next):
                        continue
                if region.covers(sh.Point(v.x_mm, v.y_mm)):
                    bad_vias.append(v)
            bad_vias.sort(key=lambda v: (v.x_mm, v.y_mm, v.net))
            if bad_vias:
                first_via = bad_vias[0]
                ctx.audit.record(
                    "LAY_CRYSTAL_VIA",
                    len(bad_vias),
                    pad=pads[0],
                    net=first_via.net or pads[0].net,
                    layer=level,
                    loc=(first_via.x_mm, first_via.y_mm),
                    device_layer=level,
                    via_count=len(bad_vias),
                    via_nets=sorted({v.net for v in bad_vias if v.net}),
                )
            else:
                ctx.audit.record(
                    "LAY_CRYSTAL_VIA",
                    0,
                    pad=pads[0],
                    layer=level,
                    device_layer=level,
                    via_count=0,
                    via_nets=[],
                )

        # 2) Next adjacent layer must be voided under the crystal projection
        if void_limit.enabled and next_layer is not None:
            cand_nets: set[str] = set()
            unassigned_geoms = []
            for poly in ctx.board.polygons:
                if poly.layer != next_layer:
                    continue
                pb = _ring_bbox(poly.exterior_mm)
                if pb is None or not _bbox_overlaps(rbounds, pb):
                    continue
                if is_unassigned_net_name(poly.net):
                    geom = _polygon_from_copper(poly)
                    if geom is not None:
                        unassigned_geoms.append(geom)
                else:
                    cand_nets.add(poly.net)
            for tr in ctx.board.traces:
                if tr.layer != next_layer or tr.width_mm <= 0:
                    continue
                hw = 0.5 * float(tr.width_mm)
                tb = (
                    min(tr.start_mm[0], tr.end_mm[0]) - hw,
                    min(tr.start_mm[1], tr.end_mm[1]) - hw,
                    max(tr.start_mm[0], tr.end_mm[0]) + hw,
                    max(tr.start_mm[1], tr.end_mm[1]) + hw,
                )
                if not _bbox_overlaps(rbounds, tb):
                    continue
                if is_unassigned_net_name(tr.net):
                    seg = sh.LineString([tr.start_mm, tr.end_mm])
                    tr_geom = (
                        seg.buffer(hw) if seg.length > 0 else sh.Point(tr.start_mm).buffer(hw)
                    )
                    unassigned_geoms.append(tr_geom)
                else:
                    cand_nets.add(tr.net)
            for p in ctx.board.pads:
                if p.layer != next_layer and not p.drill_mm:
                    continue
                if p.refdes == ref:
                    continue
                hw = 0.5 * max(float(p.width_mm), float(p.drill_mm), 0.05)
                hh = 0.5 * max(float(p.height_mm), float(p.drill_mm), 0.05)
                pb = (p.x_mm - hw, p.y_mm - hh, p.x_mm + hw, p.y_mm + hh)
                if _bbox_overlaps(rbounds, pb) and not is_unassigned_net_name(p.net):
                    cand_nets.add(p.net)

            overlaps: list[tuple[float, str, object]] = []
            for net in sorted(cand_nets):
                metal = ctx.copper.solid(net, next_layer)
                if metal.is_empty:
                    continue
                inter = region.intersection(metal)
                if not inter.is_empty and inter.area > 1e-6:
                    overlaps.append((float(inter.area), net, inter))
            if unassigned_geoms:
                u_inter = region.intersection(sh.union_all(unassigned_geoms))
                if not u_inter.is_empty and u_inter.area > 1e-6:
                    overlaps.append((float(u_inter.area), "", u_inter))

            total_area = (
                float(sh.union_all([g for _, _, g in overlaps]).area) if overlaps else 0.0
            )
            if total_area > 1e-3:
                overlaps.sort(key=lambda item: (-item[0], item[1]))
                _, primary_net, primary_geom = overlaps[0]
                rep = primary_geom.representative_point()
                ctx.audit.record(
                    "LAY_CRYSTAL_NEXT_LAYER_VOID",
                    total_area,
                    pad=pads[0],
                    net=primary_net or pads[0].net,
                    layer=next_layer,
                    loc=(float(rep.x), float(rep.y)),
                    device_layer=level,
                    next_layer=next_layer,
                    overlap_area_mm2=round(total_area, 6),
                    overlap_ratio=round(min(1.0, total_area / region.area), 4),
                    overlap_nets=[n for _, n, _ in overlaps if n],
                )
            else:
                ctx.audit.record(
                    "LAY_CRYSTAL_NEXT_LAYER_VOID",
                    0.0,
                    pad=pads[0],
                    layer=next_layer,
                    device_layer=level,
                    next_layer=next_layer,
                    overlap_area_mm2=0.0,
                    overlap_ratio=0.0,
                    overlap_nets=[],
                )

        # 3) No thin copper pour strips/slivers inside crystal body on its own layer
        if thin_limit.enabled and thin_limit.value > 0.0:
            threshold = float(thin_limit.value)
            pour_nets: set[str] = set()
            unassigned_pours = []
            for poly in ctx.board.polygons:
                if poly.layer != level:
                    continue
                pb = _ring_bbox(poly.exterior_mm)
                if pb is None or not _bbox_overlaps(rbounds, pb):
                    continue
                if is_unassigned_net_name(poly.net):
                    geom = _polygon_from_copper(poly)
                    if geom is not None:
                        unassigned_pours.append(geom)
                else:
                    pour_nets.add(poly.net)

            own_pads = sh.unary_union([pad_shape(p) for p in pads])
            interior = region.difference(own_pads)
            thin_hits: list[tuple[float, float, str, tuple[float, float]]] = []

            if not interior.is_empty:
                pour_sources: list[tuple[str, object]] = []
                for net in sorted(pour_nets):
                    plane = ctx.copper.plane(net, level)
                    if not plane.is_empty:
                        pour_sources.append((net, plane))
                if unassigned_pours:
                    pour_sources.append(("", sh.union_all(unassigned_pours)))

                half_t = 0.5 * threshold
                min_sliver_len = max(threshold, 0.3)
                for net, pour_geom in pour_sources:
                    clipped = pour_geom.intersection(interior)
                    if clipped.is_empty:
                        continue
                    for piece in sh.get_parts(clipped):
                        if piece.geom_type != "Polygon" or piece.area <= 0.005:
                            continue
                        eroded = piece.buffer(-half_t)
                        if eroded.is_empty:
                            width_mm = _max_inscribed_width(piece, threshold)
                            if width_mm < threshold - 1e-6:
                                rep = piece.representative_point()
                                thin_hits.append(
                                    (width_mm, float(piece.area), net, (float(rep.x), float(rep.y)))
                                )
                        else:
                            opened = eroded.buffer(half_t)
                            sliver = piece.difference(opened)
                            for part_s in sh.get_parts(sliver):
                                if part_s.geom_type != "Polygon" or part_s.area <= 0.01:
                                    continue
                                if _mrr_long_side(part_s) < min_sliver_len:
                                    continue
                                width_mm = _max_inscribed_width(part_s, threshold)
                                if width_mm < threshold - 1e-6:
                                    rep = part_s.representative_point()
                                    thin_hits.append(
                                        (
                                            width_mm,
                                            float(part_s.area),
                                            net,
                                            (float(rep.x), float(rep.y)),
                                        )
                                    )

            if thin_hits:
                thin_hits.sort(
                    key=lambda item: (item[0], -item[1], item[2], item[3][0], item[3][1])
                )
                worst_w, worst_area, worst_net, worst_loc = thin_hits[0]
                ctx.audit.record(
                    "LAY_CRYSTAL_THIN_POUR",
                    worst_w,
                    pad=pads[0],
                    net=worst_net or pads[0].net,
                    layer=level,
                    loc=worst_loc,
                    device_layer=level,
                    pour_area_mm2=round(worst_area, 6),
                    thin_pour_count=len(thin_hits),
                )
            else:
                ctx.audit.checked["LAY_CRYSTAL_THIN_POUR"] += 1
