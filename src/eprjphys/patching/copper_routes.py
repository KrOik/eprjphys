"""Asymmetric shove, pad-boundary teardrop copper fill, and local strap planner.

Regular non-pad traces widen as ordinary native LINEs (or clean 45-deg/parallel
shoves when crowded). Traces touching a pad never modify or cover pad copper:
exact boundary nodes on the pad/via silhouette are linked via smooth, minimal-vertex
net-assigned solid copper fills (PCB_PrimitiveFill), eliminating stacked circular
LINE capsules.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

import shapely as shp
from shapely.geometry import LineString, Point

from eprjphys.core.ir import TraceSegment
from eprjphys.patching.corridor import Scene, Window
from eprjphys.patching.line_edits import BIND_MM, Route, parse_routes
from eprjphys.patching.models import AdditivePatch, PatchKind

# Prefer solutions slightly away from the limit to survive mil serialisation.
_GUARD = 0.00005
_CURVE_STEPS = 6


@dataclass(frozen=True, slots=True)
class _Terminal:
    kind: str  # "pad" | "via"
    geom: shp.Geometry
    s_center: float
    s_exit: float
    s_max: float
    s_sh_l: float
    y_l: float
    s_sh_r: float
    y_r: float


def _along(p, u, d, h=0.0):
    return (p[0] + d * u[0] - h * u[1], p[1] + d * u[1] + h * u[0])


def _frame_at(origin, d_vec, m_vec, s: float, y: float) -> tuple[float, float]:
    return (
        origin[0] + s * d_vec[0] + y * m_vec[0],
        origin[1] + s * d_vec[1] + y * m_vec[1],
    )


def _first_clear(assess, limit, lower):
    """Minimise |h| in a *one-sided* corridor, without a monotonicity assumption.

    With 45° shoulders each vertex moves at most sqrt(2)*dh. Distance to
    *every* obstacle is Lipschitz under this Hausdorff motion. A negative
    margin therefore excludes an interval on this side, not the other side.
    Each returned path is certified again, not accepted from a sampled buffer.
    """
    if limit < lower - 1e-9:
        return
    for sign in (1, -1):
        h = max(lower, BIND_MM * 2)
        for _ in range(32):
            if h > limit + 1e-10:
                break
            margin, proposal = assess(sign * h)
            if margin >= -1e-10:
                if margin < _GUARD and h + _GUARD * 2 <= limit:
                    better, guarded = assess(sign * (h + _GUARD * 2))
                    if better >= margin:
                        yield h + _GUARD * 2, guarded
                        break
                yield h, proposal
                break
            h += max(-margin / math.sqrt(2), 1e-6)
        else:
            h = limit
        if h >= limit and limit > 2 * BIND_MM:
            margin, proposal = assess(sign * limit)
            if margin >= -1e-10:
                yield limit, proposal


def _leads(window: Window, t, u, width):
    """Retain the terminal tangent at any non-collinear trace junction."""
    leads = []
    for vertex in (t.start_mm, t.end_mm):
        lead = 0.0
        for f in window.own:
            if f.trace_index is None or f.shape.distance(Point(vertex)) > BIND_MM:
                continue
            a, b = f.shape.coords
            if abs((b[0] - a[0]) * u[1] - (b[1] - a[1]) * u[0]) > 1e-7:
                lead = width / 2
                break
        leads.append(lead)
    return leads


def _terminal_at(
    win: Window,
    t: TraceSegment,
    origin: tuple[float, float],
    d_vec: tuple[float, float],
    m_vec: tuple[float, float],
    *,
    allow_via: bool = False,
) -> _Terminal | None:
    """Locate a touching same-net pad (or via) and extract its boundary anchor nodes."""
    pt = Point(origin)
    tol = t.width_mm / 2 + _GUARD
    pads = [f.shape for f in win.own if f.kind == "pad" and f.shape.distance(pt) <= tol]
    if pads:
        kind = "pad"
        geom = shp.union_all(pads)
    elif allow_via:
        vias = [
            f.shape.buffer(f.radius, quad_segs=32)
            for f in win.own
            if f.kind == "via" and f.shape.distance(pt) <= f.radius + tol
        ]
        if not vias:
            return None
        kind = "via"
        geom = shp.union_all(vias)
    else:
        return None

    coords = shp.get_coordinates(geom)
    if len(coords) == 0:
        return None
    s_vals = [(x - origin[0]) * d_vec[0] + (y - origin[1]) * d_vec[1] for x, y in coords]
    y_vals = [(x - origin[0]) * m_vec[0] + (y - origin[1]) * m_vec[1] for x, y in coords]
    s_min = float(min(s_vals))
    s_max = float(max(s_vals))
    s_center = 0.5 * (s_min + s_max)
    span_y = max(abs(min(y_vals)), abs(max(y_vals))) + 0.5

    # Exact centerline exit along the trace ray.
    ray = LineString([origin, _frame_at(origin, d_vec, m_vec, s_max + 0.5, 0.0)])
    hit = geom.intersection(ray)
    hit_coords = shp.get_coordinates(hit) if not hit.is_empty else ()
    if len(hit_coords) > 0:
        s_exit = float(
            max((x - origin[0]) * d_vec[0] + (y - origin[1]) * d_vec[1] for x, y in hit_coords)
        )
    else:
        s_exit = s_max

    # Front half starts at pad midpoint so elongated IC pins never pull teardrops
    # backward along the pin body beside neighboring pins.
    s_front_min = (
        s_center - 1e-6 if kind == "via" else max(s_center, s_min + 0.25 * (s_max - s_min))
    )
    if s_front_min > s_exit - 1e-6:
        s_front_min = min(0.0, s_center)

    # Sample cross-sections from front exit backward to find exact shoulder tangent nodes.
    samples: list[tuple[float, float, float]] = []
    n_slices = 14
    for k in range(n_slices + 1):
        frac = k / n_slices
        s = s_exit - 1e-4 - frac * max(0.0, s_exit - 1e-4 - s_front_min)
        cut = LineString(
            [
                _frame_at(origin, d_vec, m_vec, s, -span_y),
                _frame_at(origin, d_vec, m_vec, s, span_y),
            ]
        )
        inter = geom.intersection(cut)
        if inter.is_empty:
            continue
        ic = shp.get_coordinates(inter)
        if len(ic) == 0:
            continue
        ys = [(x - origin[0]) * m_vec[0] + (y - origin[1]) * m_vec[1] for x, y in ic]
        samples.append((s, float(max(ys)), float(min(ys))))

    for s, y in zip(s_vals, y_vals, strict=True):
        if s >= s_front_min - 1e-6:
            samples.append((float(s), float(y), float(y)))

    if not samples:
        return None
    max_y_l = max((yl for _, yl, _ in samples), default=0.0)
    min_y_r = min((yr for _, _, yr in samples), default=0.0)
    if max_y_l <= BIND_MM or min_y_r >= -BIND_MM:
        return None

    # Largest s (closest to front face) achieving >= 98% of front-half lateral extent.
    thresh_l = 0.98 * max_y_l
    thresh_r = 0.98 * min_y_r
    s_sh_l = max((s for s, yl, _ in samples if yl >= thresh_l), default=s_front_min)
    s_sh_r = max((s for s, _, yr in samples if yr <= thresh_r), default=s_front_min)
    s_sh_l = min(s_sh_l, s_exit)
    s_sh_r = min(s_sh_r, s_exit)
    return _Terminal(
        kind=kind,
        geom=geom,
        s_center=s_center,
        s_exit=s_exit,
        s_max=s_max,
        s_sh_l=s_sh_l,
        y_l=max_y_l,
        s_sh_r=s_sh_r,
        y_r=min_y_r,
    )


def _clearance_adapted_curve(
    win: Window,
    origin: tuple[float, float],
    d_vec: tuple[float, float],
    m_vec: tuple[float, float],
    s0: float,
    y0: float,
    s1: float,
    y1: float,
    y_safe0: float,
    y_safe1: float,
    steps: int = _CURVE_STEPS,
) -> list[tuple[float, float]]:
    """Smooth Hermite teardrop boundary curve pulled inside exact foreign clearances."""
    stations: list[float] = []
    ys: list[float] = []
    safes: list[float] = []
    for k in range(steps + 1):
        tau = k / steps
        blend = tau * tau * (3.0 - 2.0 * tau)
        s_k = s0 + (s1 - s0) * tau
        y_ideal = y0 + (y1 - y0) * blend
        y_safe = y_safe0 + (y_safe1 - y_safe0) * tau
        pt = Point(_frame_at(origin, d_vec, m_vec, s_k, y_ideal))
        if win.slack(pt, 0.0)[0] >= _GUARD:
            y_k = y_ideal
        else:
            lo, hi = 0.0, 1.0
            for _ in range(10):
                mid = 0.5 * (lo + hi)
                cand = y_safe + mid * (y_ideal - y_safe)
                if win.slack(Point(_frame_at(origin, d_vec, m_vec, s_k, cand)), 0.0)[0] >= _GUARD:
                    lo = mid
                else:
                    hi = mid
            y_k = y_safe + lo * (y_ideal - y_safe)
        stations.append(s_k)
        ys.append(y_k)
        safes.append(y_safe)

    # Pull in any chord that grazes a convex obstacle corner between sample stations.
    for _ in range(4):
        fixed = True
        for k in range(steps):
            p0 = _frame_at(origin, d_vec, m_vec, stations[k], ys[k])
            p1 = _frame_at(origin, d_vec, m_vec, stations[k + 1], ys[k + 1])
            if math.dist(p0, p1) <= 1e-9:
                continue
            if win.slack(LineString([p0, p1]), 0.0)[0] < _GUARD:
                fixed = False
                for idx in (k, k + 1):
                    ys[idx] = safes[idx] + 0.6 * (ys[idx] - safes[idx])
        if fixed:
            break

    return [_frame_at(origin, d_vec, m_vec, s, y) for s, y in zip(stations, ys, strict=True)]


def _finalize_fill_polygon(
    win: Window,
    raw_ring: list[tuple[float, float]],
    subtract_geom: shp.Geometry,
    own_pads: list[shp.Geometry],
    keep_probe: shp.Geometry,
    orig_copper: shp.Geometry,
) -> tuple[tuple[float, float], ...] | None:
    """Clip against pad/via silhouettes, simplify cleanly, and certify DRC + zero pad overlap."""
    if len(raw_ring) < 3:
        return None
    raw = shp.Polygon(raw_ring)
    if not raw.is_valid:
        raw = shp.make_valid(raw)
    if raw.is_empty:
        return None
    diff = raw.difference(subtract_geom) if not subtract_geom.is_empty else raw
    if diff.is_empty:
        return None
    if diff.geom_type == "Polygon":
        body = diff
    else:
        parts = [
            g
            for g in shp.get_parts(diff)
            if g.geom_type == "Polygon" and not g.is_empty and g.area > 1e-6
        ]
        if not parts:
            return None
        touching = [g for g in parts if g.distance(keep_probe) <= 1e-4]
        body = max(touching or parts, key=lambda g: g.area)

    if body.geom_type != "Polygon" or body.is_empty or body.interiors or not body.is_valid:
        return None

    def _ok(poly: shp.Polygon) -> bool:
        if poly.geom_type != "Polygon" or poly.is_empty or poly.interiors or not poly.is_valid:
            return False
        if poly.area <= 1e-5:
            return False
        if win.slack(poly, 0.0)[0] < -1e-10:
            return False
        return not any(poly.intersection(pad).area > 1e-10 for pad in own_pads)

    if not _ok(body):
        return None

    # Remove tiny redundant vertices without ever intruding into a pad or foreign clearance.
    for tol in (0.002, 0.004):
        if len(body.exterior.coords) - 1 <= 32 and tol > 0.002:
            break
        cand = body.simplify(tol, preserve_topology=True)
        if cand.geom_type == "Polygon" and cand.area >= 0.96 * body.area and _ok(cand):
            body = cand

    ring = tuple((float(x), float(y)) for x, y in body.exterior.coords)[:-1]
    if not 3 <= len(ring) <= 256:
        return None
    if body.difference(orig_copper).area <= 1e-4:
        return None
    return ring


def _build_pad_teardrop(
    win: Window,
    term: _Terminal,
    origin: tuple[float, float],
    d_vec: tuple[float, float],
    m_vec: tuple[float, float],
    *,
    stop: float,
    trunk_offset: float,
    trunk_width: float,
    orig_width: float,
    own_pads: list[shp.Geometry],
    orig_copper: shp.Geometry,
) -> tuple[tuple[float, float], ...] | None:
    """Mode B: smooth teardrop copper fill linking pad boundary nodes to widened trunk edges."""
    y1_l = trunk_offset + trunk_width / 2
    y1_r = trunk_offset - trunk_width / 2
    # Cap attach width to the actual pad boundary; allow gentle fillet flare on wide pads.
    y0_l = min(term.y_l, max(orig_width / 2, y1_l))
    y0_r = max(term.y_r, min(-orig_width / 2, y1_r))
    if y0_l <= y0_r + BIND_MM:
        return None
    s_l0 = term.s_sh_l
    s_r0 = term.s_sh_r
    s_ramp_end = max(max(s_l0, s_r0) + BIND_MM * 4, stop - trunk_width / 2 - _GUARD)
    if s_ramp_end >= stop - BIND_MM:
        s_ramp_end = stop
    if stop <= max(s_l0, s_r0) + BIND_MM * 4:
        return None

    left_pts = _clearance_adapted_curve(
        win,
        origin,
        d_vec,
        m_vec,
        s_l0,
        y0_l,
        s_ramp_end,
        y1_l,
        min(y0_l, orig_width / 2),
        orig_width / 2,
    )
    right_pts = _clearance_adapted_curve(
        win,
        origin,
        d_vec,
        m_vec,
        s_r0,
        y0_r,
        s_ramp_end,
        y1_r,
        max(y0_r, -orig_width / 2),
        -orig_width / 2,
    )
    if s_ramp_end < stop - BIND_MM:
        left_end = _frame_at(origin, d_vec, m_vec, stop, y1_l)
        right_end = _frame_at(origin, d_vec, m_vec, stop, y1_r)
        if win.slack(LineString([left_pts[-1], left_end]), 0.0)[0] >= _GUARD:
            left_pts.append(left_end)
        else:
            left_pts.append(_frame_at(origin, d_vec, m_vec, stop, trunk_offset + orig_width / 2))
        if win.slack(LineString([right_pts[-1], right_end]), 0.0)[0] >= _GUARD:
            right_pts.append(right_end)
        else:
            right_pts.append(_frame_at(origin, d_vec, m_vec, stop, trunk_offset - orig_width / 2))
    # Convex-wedge closure strictly inside the pad eliminates ears on curved/rotated pads.
    inner_s = min(s_l0, s_r0, term.s_center)
    if inner_s > 0.0:
        inner_s = 0.0
    anchor_in = _frame_at(origin, d_vec, m_vec, inner_s, 0.0)
    if not term.geom.covers(Point(anchor_in)):
        anchor_in = origin

    raw_ring = [anchor_in, *left_pts, *reversed(right_pts)]
    subtract = shp.union_all(own_pads)
    probe = LineString(
        [
            _frame_at(origin, d_vec, m_vec, min(term.s_exit + 0.01, stop), 0.0),
            _frame_at(origin, d_vec, m_vec, stop, trunk_offset),
        ]
    )
    return _finalize_fill_polygon(win, raw_ring, subtract, own_pads, probe, orig_copper)


def _mode_b_teardrop_route(
    win: Window,
    t: TraceSegment,
    width: float,
    axis: LineString,
    u: tuple[float, float],
    terms: tuple[_Terminal | None, _Terminal | None],
    own_pads: list[shp.Geometry],
    offset: float = 0.0,
) -> Route | None:
    """Pad-to-widened-trunk route: narrow pad stub(s) + clean trunk + teardrop FILL(s)."""
    a, b = t.start_mm, t.end_mm
    length = axis.length
    n_vec = (-u[1], u[0])
    pad_ends = [term if (term and term.kind == "pad") else None for term in terms]
    if not any(pad_ends):
        return None

    free = length - sum(e.s_max for e in pad_ends if e)
    count = sum(e is not None for e in pad_ends)
    min_trunk = max(0.025, t.width_mm / 4)
    avail = (free - min_trunk) / count - width / 2 - _GUARD
    min_shoulder = max(
        8 * BIND_MM,
        0.5 * max(width / 2 - min(e.y_l, -e.y_r, width / 2) for e in pad_ends if e),
    )
    if avail < min_shoulder:
        return None
    shoulder = min(width, avail)

    # Check non-pad end leads when laterally shifted.
    leads = _leads(win, t, u, width) if abs(offset) > 1e-9 else [0.0, 0.0]
    stops = [0.0, 0.0]
    for i, term in enumerate(pad_ends):
        if term is not None:
            stops[i] = term.s_max + shoulder + width / 2 + _GUARD
        elif abs(offset) > 1e-9:
            stops[i] = leads[i] + abs(offset)

    if stops[0] + stops[1] >= length - min_trunk:
        return None

    orig_copper = axis.buffer(t.width_mm / 2, quad_segs=16)
    chamfers: list[tuple[tuple[float, float], ...]] = []
    for i, term in enumerate(pad_ends):
        if term is None:
            continue
        origin = a if i == 0 else b
        d_vec = u if i == 0 else (-u[0], -u[1])
        m_vec = n_vec if i == 0 else (-n_vec[0], -n_vec[1])
        local_off = offset if i == 0 else -offset
        ring = _build_pad_teardrop(
            win,
            term,
            origin,
            d_vec,
            m_vec,
            stop=stops[i],
            trunk_offset=local_off,
            trunk_width=width,
            orig_width=t.width_mm,
            own_pads=own_pads,
            orig_copper=orig_copper,
        )
        if ring is None:
            return None
        chamfers.append(ring)

    # Build clean minimal LINE pieces (no stacked circular capsules).
    pts: list[tuple[float, float]] = [a]
    widths: list[float] = []
    if pad_ends[0] is not None:
        stub0_end = _along(a, u, stops[0], 0.0)
        pts.append(stub0_end)
        widths.append(t.width_mm)
        if abs(offset) > 1e-9:
            pts.append(_along(a, u, stops[0], offset))
            widths.append(t.width_mm)
    elif abs(offset) > 1e-9:
        if leads[0] > 0.0:
            pts.append(_along(a, u, leads[0], 0.0))
            widths.append(width)
        pts.append(_along(a, u, stops[0], offset))
        widths.append(width)

    if pad_ends[1] is not None:
        trunk_end = _along(b, u, -stops[1], offset)
        pts.append(trunk_end)
        widths.append(width)
        if abs(offset) > 1e-9:
            pts.append(_along(b, u, -stops[1], 0.0))
            widths.append(t.width_mm)
        pts.append(b)
        widths.append(t.width_mm)
    elif abs(offset) > 1e-9:
        pts.append(_along(b, u, -stops[1], offset))
        widths.append(width)
        if leads[1] > 0.0:
            pts.append(_along(b, u, -leads[1], 0.0))
            widths.append(width)
        pts.append(b)
        widths.append(width)
    else:
        pts.append(b)
        widths.append(width)

    pieces = tuple(
        replace(t, start_mm=p0, end_mm=p1, width_mm=w)
        for p0, p1, w in zip(pts[:-1], pts[1:], widths, strict=True)
    )
    for p in pieces:
        if win.check(p):
            return None
        if p.width_mm > t.width_mm and any(
            LineString([p.start_mm, p.end_mm]).distance(pad) < p.width_mm / 2 - 1e-9
            for pad in own_pads
        ):
            return None
    return Route(t, pieces, chamfers=tuple(chamfers))


def _mode_a_bridge_route(
    win: Window,
    t: TraceSegment,
    width: float,
    axis: LineString,
    u: tuple[float, float],
    terms: tuple[_Terminal | None, _Terminal | None],
    own_pads: list[shp.Geometry],
) -> Route | None:
    """Direct boundary-to-boundary teardrop copper fill for short pad-to-pad / via-to-pad spans.

    Leaves the original narrow trace untouched so centerline connectivity stays
    intact while 1 clean solid copper fill bridges the exact terminal boundaries.
    """
    a, b = t.start_mm, t.end_mm
    length = axis.length
    n_vec = (-u[1], u[0])
    t0, t1 = terms
    if not any(term and term.kind == "pad" for term in terms):
        return None

    def _bridge_half(term: _Terminal | None, side_extent: float) -> float:
        if term is None:
            return width / 2
        if term.kind == "via":
            return min(side_extent, max(width / 2, side_extent))
        # Wide SMD pads (e.g. Pad 2 -> narrow IC Pin 24) flare cleanly up to pad boundary.
        return min(side_extent, max(width / 2, min(side_extent, width * 0.95)))

    if t0 is not None:
        s0_l = t0.s_sh_l
        y0_l = _bridge_half(t0, t0.y_l)
        s0_r = t0.s_sh_r
        y0_r = -_bridge_half(t0, -t0.y_r)
        s_exit_0 = t0.s_exit
    else:
        s0_l = s0_r = 0.0
        y0_l = width / 2
        y0_r = -width / 2
        s_exit_0 = 0.0

    # Convert end-1 local frame (-u, -n_vec) back into end-0 frame (+u, +n_vec):
    # end-1 left (+m1 = -n_vec) is end-0 right (-n_vec), and vice versa.
    if t1 is not None:
        s1_l = length - t1.s_sh_r
        y1_l = _bridge_half(t1, -t1.y_r)
        s1_r = length - t1.s_sh_l
        y1_r = -_bridge_half(t1, t1.y_l)
        s_exit_1 = length - t1.s_exit
    else:
        s1_l = s1_r = length
        y1_l = width / 2
        y1_r = -width / 2
        s_exit_1 = length

    free_span = s_exit_1 - s_exit_0
    if (
        free_span <= 0.01
        or free_span > max(3.5 * width, 2.5)
        or s1_l <= s0_l + 0.01
        or s1_r <= s0_r + 0.01
    ):
        return None

    left_pts = _clearance_adapted_curve(
        win,
        a,
        u,
        n_vec,
        s0_l,
        y0_l,
        s1_l,
        y1_l,
        min(y0_l, t.width_mm / 2),
        min(y1_l, t.width_mm / 2),
    )
    right_pts = _clearance_adapted_curve(
        win,
        a,
        u,
        n_vec,
        s0_r,
        y0_r,
        s1_r,
        y1_r,
        max(y0_r, -t.width_mm / 2),
        max(y1_r, -t.width_mm / 2),
    )

    ring: list[tuple[float, float]] = []
    if t0 is not None:
        in0_s = min(s0_l, s0_r, t0.s_center, 0.0)
        in0 = _frame_at(a, u, n_vec, in0_s, 0.0)
        ring.append(in0 if t0.geom.covers(Point(in0)) else a)
    ring.extend(left_pts)
    if t1 is not None:
        in1_s = max(s1_l, s1_r, length - t1.s_center, length)
        in1 = _frame_at(a, u, n_vec, in1_s, 0.0)
        ring.append(in1 if t1.geom.covers(Point(in1)) else b)
    ring.extend(reversed(right_pts))

    subtract_parts = list(own_pads)
    for term in terms:
        if term is not None and term.kind == "via":
            subtract_parts.append(term.geom)
    subtract_geom = shp.union_all(subtract_parts)
    probe = LineString(
        [
            _frame_at(a, u, n_vec, 0.5 * (s_exit_0 + s_exit_1), 0.0),
            _frame_at(a, u, n_vec, s_exit_0 + 0.25 * (s_exit_1 - s_exit_0), 0.0),
        ]
    )
    orig_copper = axis.buffer(t.width_mm / 2, quad_segs=16)
    fill_ring = _finalize_fill_polygon(win, ring, subtract_geom, own_pads, probe, orig_copper)
    if fill_ring is None:
        return None
    return Route(t, (t,), chamfers=(fill_ring,))


def plan_widen(scene: Scene, t: TraceSegment, width: float) -> tuple[Route | None, str]:
    """Return only replayable routes, including the same-net drill wall checks."""
    route, reason = _plan_widen_candidate(scene, t, width)
    if route is not None:
        try:
            scene.validate((route,))
        except ValueError as exc:
            return None, str(exc)
    return route, reason


def _plan_widen_candidate(scene: Scene, t: TraceSegment, width: float) -> tuple[Route | None, str]:
    axis = LineString((t.start_mm, t.end_mm))
    win = scene.window(t.net, t.layer, axis, width)
    try:
        win.bind(scene.board, t)
    except ValueError as exc:
        return None, str(exc)
    if width <= t.width_mm + BIND_MM:
        return None, "insufficient_widen_delta"
    wide = replace(t, width_mm=width)
    reason = win.check(wide)

    if reason in {"degenerate_trace", "below_min_trace_width_rule", "exceeds_max_trace_width_rule"}:
        return None, reason

    a, b = t.start_mm, t.end_mm
    length = axis.length
    u = ((b[0] - a[0]) / length, (b[1] - a[1]) / length)
    n_vec = (-u[1], u[0])
    own_pads = [f.shape for f in win.own if f.kind == "pad"]

    # Detect pad terminals (and opposite-end vias for via-to-pad bridges).
    t0 = _terminal_at(win, t, a, u, n_vec, allow_via=False)
    t1 = _terminal_at(win, t, b, (-u[0], -u[1]), (-n_vec[0], -n_vec[1]), allow_via=False)
    if t0 is not None or t1 is not None:
        if t0 is None:
            t0 = _terminal_at(win, t, a, u, n_vec, allow_via=True)
        if t1 is None:
            t1 = _terminal_at(win, t, b, (-u[0], -u[1]), (-n_vec[0], -n_vec[1]), allow_via=True)
        terms = (t0, t1)

        # Mode B (centered): narrow pad stub + clean widened trunk + teardrop FILL(s).
        routed = _mode_b_teardrop_route(win, t, width, axis, u, terms, own_pads, offset=0.0)
        if routed is not None:
            return routed, "ok"

        # Mode B (laterally shifted): clear a one-sided obstacle with minimal LINEs + FILLs.
        limit = (width - t.width_mm) / 2
        gap, _ = win.slack(axis, width)
        if gap < -1e-10 and -gap <= limit + 1e-9:

            def _assess_shift(h: float):
                r_cand = _mode_b_teardrop_route(win, t, width, axis, u, terms, own_pads, offset=h)
                if r_cand is not None:
                    return 0.0, r_cand
                shifted_axis = LineString([_along(a, u, 0.0, h), _along(b, u, 0.0, h)])
                return win.slack(shifted_axis, width)[0], None

            for _, cand in sorted(
                _first_clear(_assess_shift, limit, max(-gap, BIND_MM * 2)),
                key=lambda item: item[0],
            ):
                if cand is not None:
                    return cand, "ok"

        # Mode A (direct bridge): short pad-to-pad / via-to-pad / pad-to-corner teardrop FILL.
        bridged = _mode_a_bridge_route(win, t, width, axis, u, terms, own_pads)
        if bridged is not None:
            return bridged, "ok"
        return None, reason or "short_pad_escape"

    # Regular non-pad trace: check for mid-span grazing pads too.
    def _clears_pads(pieces: tuple[TraceSegment, ...]) -> bool:
        return not any(
            p.width_mm > t.width_mm
            and LineString([p.start_mm, p.end_mm]).distance(pad) < p.width_mm / 2 - 1e-9
            for p in pieces
            for pad in own_pads
        )

    if not reason and _clears_pads((wide,)):
        return Route(t, (wide,)), "ok"

    left, right = _leads(win, t, u, width)
    limit = (width - t.width_mm) / 2
    gap, _ = win.slack(axis, width)
    if limit < -gap - 1e-9:
        return None, reason or "fixed_pad"

    def assess(h):
        path = [a]
        if left:
            path.append(_along(a, u, left))
        path.extend((_along(a, u, left + abs(h), h), _along(b, u, -right - abs(h), h)))
        if right:
            path.append(_along(b, u, -right))
        path.append(b)
        return win.slack(LineString(path), width)[0], path

    # Prefer a true 45-degree transition for crowded regular traces.
    if all(win.slack(Point(p), width)[0] >= -1e-10 for p in (a, b)):
        room = min(limit, (length - left - right - 4 * BIND_MM) / 2)
        for _, path in sorted(_first_clear(assess, room, max(-gap, 0.0)), key=lambda item: item[0]):
            pieces = tuple(
                replace(wide, start_mm=x, end_mm=y) for x, y in zip(path, path[1:], strict=False)
            )
            if all(not win.check(p) for p in pieces) and _clears_pads(pieces):
                return Route(t, pieces), "ok"

    # Translate the whole axis with buried perpendicular links (3 straight LINEs).
    if left or right or length <= 2 * limit:
        return None, reason or "fixed_pad"

    def parallel(h):
        x, y = _along(a, u, 0, h), _along(b, u, 0, h)
        return win.slack(LineString([x, y]), width)[0], (x, y)

    for _, (x, y) in sorted(
        _first_clear(parallel, limit, max(-gap, 0.0)), key=lambda item: item[0]
    ):
        pieces = (replace(t, end_mm=x), replace(wide, start_mm=x, end_mm=y), replace(t, start_mm=y))
        if all(not win.check(p) for p in pieces) and _clears_pads(pieces):
            return Route(t, pieces), "ok"
    return None, reason or "fixed_pad"


def widen_patch(scene: Scene, chain, seed, width, patch_id, *, reserved=()):
    """Extend from the seed in both directions, stopping at the first blocker."""
    pos = chain.index(seed)
    route, reason = plan_widen(scene, seed, width)
    if not route or seed in reserved:
        return None, reason
    routes = [route]
    for step in (-1, 1):
        i = pos + step
        while 0 <= i < len(chain):
            if chain[i] in reserved:
                break
            extra, _ = plan_widen(scene, chain[i], width)
            if not extra:
                break
            if step < 0:
                routes.insert(0, extra)
            else:
                routes.append(extra)
            i += step
    originals = [r.source for r in routes]
    has_fills = any(bool(r.chamfers) for r in routes)
    shifted = any(len(r.pieces) > 1 or bool(r.chamfers) for r in routes)
    kind = PatchKind.SHOVE_TRACE if shifted else PatchKind.WIDEN_TRACE
    params = {
        "start_mm": seed.start_mm,
        "end_mm": seed.end_mm,
        "segments_mm": [[t.start_mm, t.end_mm] for t in originals],
        "segment_count": len(routes),
        "original_width_mm": seed.width_mm,
        "target_width_mm": width,
        "routes_mm": [r.params() for r in routes],
        "clearances_mm": scene.limits.params(),
    }
    if shifted:
        params["max_offset_mm"] = max(
            LineString([r.source.start_mm, r.source.end_mm]).distance(Point(p.start_mm))
            for r in routes
            for p in r.pieces
        )
    if has_fills:
        verb = "泪滴铺铜加宽"
        tail_note = f"保留 {len(routes)} 段焊盘边界，未覆盖或修改焊盘。"
    elif shifted:
        verb = "平滑加宽"
        tail_note = f"保留 {len(routes)} 段原接点，请复检焊盘出口电流密度。"
    else:
        verb = "加宽"
        tail_note = f"保留 {len(routes)} 段原接点。"
    patch = AdditivePatch(
        patch_id,
        kind,
        seed.net,
        seed.layer,
        params,
        f"{seed.net}（{seed.layer}）从 {seed.width_mm:.3f} mm {verb}至 {width:.3f} mm，{tail_note}",
    )
    try:
        scene.validate(parse_routes(patch))
    except ValueError as exc:
        return None, str(exc)
    return patch, "ok"


def _sections(shape, origin, u, span):
    axis = LineString([_along(origin, u, -span), _along(origin, u, span)])
    for piece in shp.get_parts(shape.intersection(axis)):
        if piece.geom_type == "LineString" and piece.length > 1e-6:
            a, b = (axis.project(Point(p)) - span for p in (piece.coords[0], piece.coords[-1]))
            yield min(a, b), max(a, b)


def _axes(metal, point):
    # Long edges of the *local* throat determine the tangent. This also
    # handles arbitrary rotations, rather than just orthogonal pours.
    near = metal.boundary.intersection(point.buffer(1.5))
    choices = []
    for edge in shp.get_parts(near):
        if edge.geom_type != "LineString":
            continue
        for a, b in zip(edge.coords, edge.coords[1:], strict=False):
            d = math.dist(a, b)
            if d >= 0.08:
                angle = math.atan2(b[1] - a[1], b[0] - a[0]) % math.pi
                choices.append((LineString((a, b)).distance(point), angle))
    angles = []
    for _, angle in sorted(choices) + [(0, 0.0), (0, math.pi / 2)]:
        if len(angles) < 10 and all(abs(math.sin(angle - a)) > 0.001 for a in angles):
            angles.append(angle)
            yield math.cos(angle), math.sin(angle)


def _throats(metal, p, width, span):
    # Two robust banks (possibly on the same annulus) separated by a gap
    # after erosion. A true slot is not a throat: the un-eroded chord MUST
    # be copper continuously from one bank to the other.
    banks = metal.buffer(-width / 2)
    if banks.is_empty:
        return
    for u in _axes(metal, Point(p)):
        cross = (-u[1], u[0])
        for lo, hi in _sections(metal, p, cross, span):
            neck = hi - lo
            if lo > 1e-6 or hi < -1e-6 or not 0.015 < neck < width - 0.01:
                continue
            origin = _along(p, cross, (lo + hi) / 2)
            sides = list(_sections(banks, origin, u, span))
            before = max((b - min(0.06, (b - a) / 2) for a, b in sides if b < 0), default=None)
            after = min((a + min(0.06, (b - a) / 2) for a, b in sides if a > 0), default=None)
            if before is None or after is None:
                continue
            a, b = _along(origin, u, before), _along(origin, u, after)
            if not metal.covers(LineString((a, b))):
                continue
            yield a, b, u, neck


def strap_patch(scene: Scene, net, layer, xy, width, patch_id):
    """Find a local neck/spoke at a hot cell and bridge two *existing* banks."""
    if not scene.limits.minimum <= width <= scene.limits.maximum:
        return None
    span = min(8.0, max(3.0, width * 6))
    probe = Point(xy)
    win = scene.window(net, layer, probe, span * 1.6 + width)
    metal = win.metal(probe.buffer(span * 1.5 + width))
    if metal.is_empty or metal.distance(probe) > 0.12:
        return None
    if not metal.covers(probe):
        probe = shp.shortest_line(probe, metal).boundary.geoms[-1]
    candidates = []
    for a, b, u, neck in _throats(metal, probe.coords[0], width, span):

        def assess(h, a=a, b=b, u=u):
            start, end = _along(a, u, 0, h), _along(b, u, 0, h)
            line = LineString([start, end])
            return win.slack(line, width)[0], TraceSegment(net, layer, start, end, width)

        margin, t = assess(0)
        options = (
            [(0.0, t)] if margin >= -1e-10 else _first_clear(assess, (width - neck) / 2, -margin)
        )
        for offset, t in options:
            route = Route(None, (t,), (a, b))
            try:
                scene.validate((route,))
            except ValueError:
                continue
            candidates.append((math.dist(a, b), offset, neck, route))
    if not candidates:
        return None
    length, offset, neck, route = min(candidates, key=lambda item: item[:3])
    t = route.main
    return AdditivePatch(
        patch_id,
        PatchKind.ADD_COPPER_STRAP,
        net,
        layer,
        {
            "start_mm": t.start_mm,
            "end_mm": t.end_mm,
            "target_width_mm": width,
            "neck_width_mm": neck,
            "max_offset_mm": offset,
            "routes_mm": [route.params()],
            "clearances_mm": scene.limits.params(),
        },
        f"{net}（{layer}）在 ({xy[0]:.2f}, {xy[1]:.2f}) mm 的 {neck:.3f} mm 细颈"
        f"两端并接 {length:.2f} mm 长、{width:.3f} mm 宽的铜线，保留原铜皮。",
    )
