"""Lossless LINE edit ledger shared by planning, simulation and the native writer.

Lengths are mm, not display mils. A path replaces exactly one addressable LINE
(or adds a strap). Its longest span keeps the primitive ID; the other spans are
new objects. No coordinate snapping or nearest-trace lookup at execution time.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.core.ir import CopperPolygon, Point2D, TraceSegment
from eprjphys.core.net_classification import is_unassigned_net_name
from eprjphys.patching.models import AdditivePatch, PatchKind

ROUTED_KINDS = frozenset({PatchKind.SHOVE_TRACE, PatchKind.ADD_COPPER_STRAP})
LINE_KINDS = ROUTED_KINDS | {PatchKind.WIDEN_TRACE}
# Display/solver serialization rounds to 6 decimals. Never use the 2 mil UI
# picking tolerance to identify an object for a destructive modification.
BIND_MM = 0.000002


def is_line_plan(patch: AdditivePatch) -> bool:
    return patch.kind in ROUTED_KINDS or "routes_mm" in patch.params


def line_values(t: TraceSegment) -> list[float]:
    return [*t.start_mm, *t.end_mm, t.width_mm]


def same_line(a: TraceSegment, b: TraceSegment) -> bool:
    if a.net != b.net or a.layer != b.layer or abs(a.width_mm - b.width_mm) > BIND_MM:
        return False
    return any(
        math.dist(a.start_mm, start) <= BIND_MM and math.dist(a.end_mm, end) <= BIND_MM
        for start, end in ((b.start_mm, b.end_mm), (b.end_mm, b.start_mm))
    )


@dataclass(frozen=True, slots=True)
class Route:
    source: TraceSegment | None
    pieces: tuple[TraceSegment, ...]
    support: tuple[Point2D, Point2D] | None = None

    chamfers: tuple[tuple[Point2D, ...], ...] = ()

    @property
    def main(self) -> TraceSegment:
        return max(self.pieces, key=lambda t: math.dist(t.start_mm, t.end_mm))

    @property
    def is_fill_only(self) -> bool:
        return (
            self.source is not None
            and len(self.pieces) == 1
            and same_line(self.source, self.pieces[0])
            and bool(self.chamfers)
        )

    def params(self) -> dict[str, Any]:
        raw = {
            "points": [self.pieces[0].start_mm, *(t.end_mm for t in self.pieces)],
            "widths": [t.width_mm for t in self.pieces],
        }
        if self.source is not None:
            raw["original"] = line_values(self.source)
        if self.support is not None:
            raw["support"] = list(self.support)
        if self.chamfers:
            raw["chamfers"] = self.chamfers
        return raw


def _numbers(values, size: int) -> tuple[float, ...]:
    if not isinstance(values, (list, tuple)) or len(values) != size:
        raise ValueError("invalid_route_size")
    if not all(type(v) in (int, float) and math.isfinite(v) and abs(v) <= 1e6 for v in values):
        raise ValueError("invalid_route_number")
    return tuple(float(v) for v in values)


def _validate_replacement(
    old: TraceSegment,
    pts: tuple[Point2D, ...],
    widths: tuple[float, ...],
    *,
    has_chamfers: bool = False,
) -> None:
    if pts[0] != old.start_mm or pts[-1] != old.end_mm:
        raise ValueError("unanchored_route")
    ax, ay = old.start_mm
    span = math.dist(old.start_mm, old.end_mm)
    if span < BIND_MM or old.width_mm <= 0:
        raise ValueError("invalid_widen_delta")
    if has_chamfers and len(pts) == 2 and abs(widths[0] - old.width_mm) <= BIND_MM:
        return
    if max(widths) <= old.width_mm:
        raise ValueError("invalid_widen_delta")
    ux, uy = (old.end_mm[0] - ax) / span, (old.end_mm[1] - ay) / span
    stations = [(x - ax) * ux + (y - ay) * uy for x, y in pts]
    offsets = [(y - ay) * ux - (x - ax) * uy for x, y in pts]
    for j, w in enumerate(widths):
        ds = stations[j + 1] - stations[j]
        dy = offsets[j + 1] - offsets[j]
        if abs(ds) <= 1e-9 and abs(dy) >= BIND_MM:
            # A perpendicular link is permitted only when it bridges the
            # original centerline to a wider adjacent span whose end disc
            # completely encloses the link (no protruding tail).
            if abs(w - old.width_mm) > BIND_MM:
                raise ValueError("non_additive_bridge")
            if abs(offsets[j]) <= 1e-9:
                side_off = abs(offsets[j + 1])
                adj_w = widths[j + 1] if j + 1 < len(widths) else 0.0
            elif abs(offsets[j + 1]) <= 1e-9:
                side_off = abs(offsets[j])
                adj_w = widths[j - 1] if j > 0 else 0.0
            else:
                raise ValueError("non_additive_bridge")
            if side_off * 2 + old.width_mm > adj_w + 1e-9:
                raise ValueError("non_additive_bridge")
            continue
        if ds < BIND_MM:
            raise ValueError("non_additive_route")
        if max(abs(offsets[j]), abs(offsets[j + 1])) * 2 + old.width_mm > w + BIND_MM:
            raise ValueError("non_additive_route")


def _parse(patch: AdditivePatch, raw: dict, target: float) -> Route:
    if not isinstance(raw, dict) or not isinstance(raw.get("points"), (list, tuple)):
        raise ValueError("invalid_route")
    n = len(raw["points"])
    if not 2 <= n <= 32:
        raise ValueError("invalid_route_size")
    points = tuple(_numbers(p, 2) for p in raw["points"])
    widths = _numbers(raw.get("widths"), n - 1)
    if min(widths) <= 0:
        raise ValueError("invalid_route_width")
    shapes = raw.get("chamfers", ())
    if (
        not isinstance(shapes, (list, tuple))
        or len(shapes) > 4
        or (shapes and patch.kind != PatchKind.SHOVE_TRACE)
    ):
        raise ValueError("invalid_chamfer")
    if any(not isinstance(poly, (tuple, list)) or not 3 <= len(poly) <= 256 for poly in shapes):
        raise ValueError("invalid_chamfer")
    has_chamfers = bool(shapes)
    source = support = None
    if patch.kind == PatchKind.ADD_COPPER_STRAP:
        if n != 2 or "original" in raw:
            raise ValueError("invalid_strap")
        if abs(max(widths) - target) > BIND_MM:
            raise ValueError("invalid_route_width")
        chord = raw.get("support")
        if not isinstance(chord, (tuple, list)) or len(chord) != 2:
            raise ValueError("missing_strap_support")
        a, b = _numbers(chord[0], 2), _numbers(chord[1], 2)
        shift = points[0][0] - a[0], points[0][1] - a[1]
        if (
            math.dist(shift, (points[1][0] - b[0], points[1][1] - b[1])) > 1e-9
            or math.hypot(*shift) >= widths[0] / 2
            or abs(shift[0] * (b[0] - a[0]) + shift[1] * (b[1] - a[1])) > 1e-9
        ):
            raise ValueError("invalid_strap_support")
        support = (a, b)
    else:
        a, b, c, d, w = _numbers(raw.get("original"), 5)
        source = TraceSegment(patch.net, patch.layer, (a, b), (c, d), w)
        _validate_replacement(source, points, widths, has_chamfers=has_chamfers)
        fill_only = has_chamfers and n == 2 and abs(widths[0] - source.width_mm) <= BIND_MM
        if fill_only:
            if target <= source.width_mm + BIND_MM:
                raise ValueError("invalid_route_width")
        elif abs(max(widths) - target) > BIND_MM:
            raise ValueError("invalid_route_width")
        if patch.kind == PatchKind.WIDEN_TRACE and n != 2:
            raise ValueError("unexpected_offset")
    pieces = []
    for i, width in enumerate(widths):
        p = points[i]
        q = points[i + 1]
        if math.dist(p, q) < BIND_MM:
            raise ValueError("degenerate_trace")
        if i:
            last = points[i - 1]
            dot = (p[0] - last[0]) * (q[0] - p[0]) + (p[1] - last[1]) * (q[1] - p[1])
            if dot < -1e-10:
                raise ValueError("acute_route")
        pieces.append(TraceSegment(patch.net, patch.layer, p, q, width))
    return Route(
        source,
        tuple(pieces),
        support,
        tuple(tuple(_numbers(p, 2) for p in poly) for poly in shapes),
    )


def parse_routes(patch: AdditivePatch) -> tuple[Route, ...]:
    raw = patch.params.get("routes_mm")
    if (
        patch.kind not in LINE_KINDS
        or is_unassigned_net_name(patch.net)
        or not patch.layer
        or not isinstance(raw, (list, tuple))
        or not 1 <= len(raw) <= 16
        or patch.params.get("segment_count", len(raw)) != len(raw)
        or (patch.kind == PatchKind.ADD_COPPER_STRAP and len(raw) != 1)
    ):
        raise ValueError("invalid_route_ledger")
    (target,) = _numbers((patch.params.get("target_width_mm"),), 1)
    return tuple(_parse(patch, r, target) for r in raw)


def line_edits(patch: AdditivePatch) -> tuple[tuple[TraceSegment | None, TraceSegment], ...]:
    """Ordered expand/contract operations. The exact inverse is their reverse."""
    routes = parse_routes(patch)
    creates = [
        (None, t)
        for r in routes
        if not r.is_fill_only
        for t in r.pieces
        if not r.source or t is not r.main
    ]
    modifies = [(r.source, r.main) for r in routes if r.source and not r.is_fill_only]
    return tuple(creates + modifies)


def fill_polygons(patch: AdditivePatch) -> tuple[CopperPolygon, ...]:
    """Solid net-assigned copper fills carried by a LINE edit ledger."""
    return tuple(
        CopperPolygon(patch.net, patch.layer, (*ring, ring[0]))
        for route in parse_routes(patch)
        for ring in route.chamfers
    )
