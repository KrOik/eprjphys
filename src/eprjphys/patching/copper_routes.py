"""Asymmetric shove and local parallel-strap planner.

All paths are ordinary native LINEs. Fixed original terminals plus two 45°
shoulders protect pad entries. The displacement bound is half the width gain:
the new copper contains the original even at an interior branch. A blocked
terminal cap can instead use a perpendicular link buried INSIDE the wider
span: no protruding tail, no exterior right/acute-angle corner.
"""

from __future__ import annotations

import math
from dataclasses import replace

import shapely as shp
from shapely.geometry import LineString, Point

from eprjphys.core.ir import TraceSegment
from eprjphys.patching.corridor import Scene, Window
from eprjphys.patching.line_edits import BIND_MM, Route, parse_routes
from eprjphys.patching.models import AdditivePatch, PatchKind

# Prefer solutions slightly away from the limit to survive mil serialisation.
_GUARD = 0.00005


def _along(p, u, d, h=0.0):
    return (p[0] + d * u[0] - h * u[1], p[1] + d * u[1] + h * u[0])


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


def plan_widen(scene: Scene, t: TraceSegment, width: float) -> tuple[Route | None, str]:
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
    if not reason:
        return Route(t, (wide,)), "ok"
    if reason in {"degenerate_trace", "below_min_trace_width_rule", "exceeds_max_trace_width_rule"}:
        return None, reason

    a, b = t.start_mm, t.end_mm
    length = axis.length
    u = ((b[0] - a[0]) / length, (b[1] - a[1]) / length)
    left, right = _leads(win, t, u, width)
    limit = (width - t.width_mm) / 2
    gap, _ = win.slack(axis, width)
    if limit < -gap - 1e-9:
        return None, reason

    def assess(h):
        path = [a]
        if left:
            path.append(_along(a, u, left))
        path.extend((_along(a, u, left + abs(h), h), _along(b, u, -right - abs(h), h)))
        if right:
            path.append(_along(b, u, -right))
        path.append(b)
        return win.slack(LineString(path), width)[0], path

    # Prefer a true 45-degree transition. At a blocked terminal, forcing
    # the full-width cap through the original pad centre is not necessary.
    if all(win.slack(Point(p), width)[0] >= -1e-10 for p in (a, b)):
        room = min(limit, (length - left - right - 4 * BIND_MM) / 2)
        for _, path in sorted(_first_clear(assess, room, -gap), key=lambda item: item[0]):
            pieces = tuple(
                replace(wide, start_mm=x, end_mm=y) for x, y in zip(path, path[1:], strict=False)
            )
            if all(not win.check(p) for p in pieces):
                return Route(t, pieces), "ok"

    # Translate the whole axis. Each old-width terminal bridge (including
    # both round caps) is a subset of the new span's end disc since
    # abs(h)+old_radius <= new_radius. This also preserves all T contacts.
    # Do not create a coincident bridge along an existing angled junction.
    if left or right or length <= 2 * limit:
        return None, reason

    def parallel(h):
        x, y = _along(a, u, 0, h), _along(b, u, 0, h)
        return win.slack(LineString([x, y]), width)[0], (x, y)

    for _, (x, y) in sorted(_first_clear(parallel, limit, -gap), key=lambda item: item[0]):
        pieces = (replace(t, end_mm=x), replace(wide, start_mm=x, end_mm=y), replace(t, start_mm=y))
        if all(not win.check(p) for p in pieces):
            return Route(t, pieces), "ok"
    return None, reason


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
    shifted = any(len(r.pieces) > 1 for r in routes)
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
    verb = "向空闲侧让位并加宽" if shifted else "加宽"
    patch = AdditivePatch(
        patch_id,
        kind,
        seed.net,
        seed.layer,
        params,
        f"{seed.net}（{seed.layer}）从 {seed.width_mm:.3f} mm {verb}至 {width:.3f} mm，"
        f"保留 {len(routes)} 段原接点，减小压降。",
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
