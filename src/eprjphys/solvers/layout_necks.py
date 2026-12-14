"""Local cuts of actual copper islands and the summed width of relief spokes."""

from __future__ import annotations

import math
from itertools import pairwise

import shapely as sh

from eprjphys.core.layout_limits import LAYOUT_LIMITS

from .layout_copper import xy
from .layout_model import pad_key
from .stitch_coverage import pad_shape

# Ignore ornament, single thin traces and isolated thermal lands. A reported
# cut must separate substantial copper on both sides after all parallel copper
# on the same layer (including pads and traces) has been restored.
_MIN_BANK_MM2 = 1.0


def _banks(geometry, fill):
    return [
        g
        for g in sh.get_parts(geometry)
        if g.geom_type == "Polygon"
        and g.area >= _MIN_BANK_MM2
        and g.intersection(fill).area >= _MIN_BANK_MM2
    ]


def _across(a, b):
    """Opposing parallel banks have an interval of equally short cuts.

    Use its centre so the marker lands *inside* the neck, not on a corner.
    For a taper the extremum is a vertex/segment or vertex/vertex distance.
    """
    if a.intersects(b):
        return None
    p, q = a.coords
    x, y = q[0] - p[0], q[1] - p[1]
    length = math.hypot(x, y)
    if length < 1e-8 or b.length < 1e-8:
        return None
    x, y = x / length, y / length
    s, t = b.coords
    if abs(x * (t[1] - s[1]) - y * (t[0] - s[0])) < 1e-8 * b.length:
        low, high = sorted((u - p[0]) * x + (v - p[1]) * y for u, v in b.coords)
        low, high = max(0, low), min(length, high)
        if low <= high:
            return sh.shortest_line(a.interpolate((low + high) / 2), b)
    return sh.shortest_line(a, b)


def _cuts(island, fill, limit):
    # GEOS approximates each quarter circle with 8 chords. Compensate
    # for their sagitta in the *candidate* stage only; the measured width
    # and the acceptance threshold below use the original polygon exactly.
    radius = limit / (2 * math.cos(math.pi / 32))
    cores = _banks(island.buffer(-radius, quad_segs=8), fill)
    if len(cores) < 2:
        return
    # Only locations joining two eroded banks are candidates. Validate a
    # physical cross-cut on the original geometry; erosion alone overreports
    # parallel paths, cutouts, pad notches and fine decorative fillets.
    grown = [core.buffer(radius + 1e-5, quad_segs=8) for core in cores]
    residue = island.difference(sh.union_all(grown))
    tree = sh.STRtree(grown)
    # A short, tapered waist can be covered completely when the banks grow
    # back. Its midpoint belongs to *both* grown banks, not to the residue.
    overlaps = [
        bank.intersection(grown[j])
        for i, bank in enumerate(grown)
        for j in tree.query(bank, predicate="intersects")
        if j > i
    ]
    if overlaps:
        residue = residue.union(island.intersection(sh.union_all(overlaps)))
    segments = [
        sh.LineString([p, q])
        for ring in (island.exterior, *island.interiors)
        for p, q in pairwise(ring.coords)
        if p != q
    ]
    edges = sh.STRtree(segments)
    envelope = island.buffer(1e-8)
    sh.prepare(envelope)
    for region in sh.get_parts(residue):
        if (
            region.geom_type != "Polygon"
            or region.area < 1e-7
            or len(tree.query(region, predicate="dwithin", distance=2e-5)) < 2
        ):
            continue
        ids = sorted(edges.query(region, predicate="dwithin", distance=radius + 1e-5))
        interior = region.buffer(1e-6)
        selected = set(ids)
        candidates = []
        for i in ids:
            a = segments[i]
            for j in edges.query(a, predicate="dwithin", distance=limit):
                if j <= i or j not in selected:
                    continue
                section = _across(a, segments[j])
                if section is None or section.length < 1e-6 or section.length >= limit - 1e-7:
                    continue
                pt = section.interpolate(0.5, normalized=True)
                if not island.contains(pt) or not interior.covers(pt):
                    continue
                if not envelope.covers(section):
                    continue
                candidates.append((section.length, pt.x, pt.y, section))
        for width, x, y, section in sorted(candidates, key=lambda item: item[:3]):
            split = island.difference(section.buffer(1e-6))
            lobes = _banks(split, fill)
            # A narrow bridge around only one side of a void is not a cut.
            if len(lobes) >= 2:
                yield (x, y), width, sorted(round(g.area, 5) for g in lobes)
                break


def check_necks(ctx):
    limit = LAYOUT_LIMITS["LAY_POUR_NECK"]
    for n, layer in sorted(ctx.copper.fills):
        if n not in ctx.grounds | ctx.rails:
            continue
        fill = ctx.copper.plane(n, layer)
        if fill.area < 2 * _MIN_BANK_MM2:
            continue
        ctx.audit.checked["pour_layers"] += 1
        for island in sh.get_parts(ctx.copper.solid(n, layer)):
            if island.geom_type != "Polygon" or island.area < 2 * _MIN_BANK_MM2:
                continue
            for loc, width, lobes in _cuts(island, fill, limit.value):
                nearby = [
                    (math.dist(xy(p), loc), pad_key(p))
                    for p in ctx.copper.pads[n, layer]
                    if p.refdes
                ]
                marker = {}
                if nearby:
                    distance, (ref, pin, *_) = min(nearby)
                    if distance <= 2:
                        marker.update(near_ref=ref, near_pin=pin, near_mm=round(distance, 6))
                ctx.audit.record(
                    "LAY_POUR_NECK",
                    width,
                    net=n,
                    layer=layer,
                    loc=loc,
                    bank_areas_mm2=lobes,
                    **marker,
                )


def _power_pad(ctx, p):
    part = ctx.parts.get(p.refdes)
    if not part or p.net not in ctx.rails | ctx.grounds:
        return False
    if part.kind in {"inductor_bead", "connector", "fuse", "power_converter", "power_switch"}:
        return True
    rail = ctx.intent.get_rail(p.net)
    if rail and rail.max_current_a and rail.max_current_a >= 1:
        return p.refdes in rail.source_refs or p.refdes in rail.load_refs
    return False


def _relief(pad, copper, plane):
    """Follow the pad contour at successively larger stand-offs.

    A thermal relief has several narrow, separated and opposed exits. Reject
    one-sided traces, a complete ring and unrelated islands near a pad.
    """
    best = None
    centre = sh.Point(xy(pad))
    shape = pad_shape(pad)
    island = next((g for g in sh.get_parts(copper) if g.covers(centre)), None)
    if not island or island.intersection(plane).area < _MIN_BANK_MM2:
        return None
    for distance in (0.04, 0.08, 0.12, 0.18, 0.24, 0.32, 0.45):
        collar = shape.buffer(distance)
        local = next(
            (g for g in sh.get_parts(island.intersection(collar)) if g.covers(centre)), None
        )
        if not local:
            continue
        gate = sh.line_merge(collar.boundary.intersection(local))
        exits = [s for s in sh.get_parts(gate) if s.length > 1e-5]
        if not 2 <= len(exits) <= 8 or gate.length > collar.length * 0.55:
            continue
        if max(e.length for e in exits) > min(e.length for e in exits) * 3:
            continue
        # Adjacent parallel escapes are not a thermal cross. Require that the
        # origin be bracketed by exits in opposing directions.
        angles = sorted(math.atan2(e.centroid.y - pad.y_mm, e.centroid.x - pad.x_mm) for e in exits)
        if max(b - a for a, b in pairwise([*angles, angles[0] + 2 * math.pi])) > math.pi + 0.2:
            continue
        row = gate.length, len(exits), distance, sorted(round(x.length, 5) for x in exits)
        best = min(row, best) if best else row
    return best


def check_spokes(ctx):
    for p in ctx.pads:
        if not _power_pad(ctx, p):
            continue
        for layer in ctx.copper.layers if p.drill_mm else [p.layer]:
            if (p.net, layer) not in ctx.copper.fills:
                continue
            plane = ctx.copper.plane(p.net, layer)
            if plane.area < 2 or plane.distance(pad_shape(p)) > 0.5:
                continue
            ctx.audit.checked["power_pads"] += 1
            result = _relief(p, ctx.copper.solid(p.net, layer), plane)
            if result:
                total, count, offset, widths = result
                ctx.audit.record(
                    "LAY_PAD_SPOKES",
                    total,
                    pad=p,
                    layer=layer,
                    spoke_count=count,
                    spoke_widths_mm=widths,
                    offset_mm=offset,
                )
