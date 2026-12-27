"""Decode KiCad Y-down coordinates, footprints and copper primitives into board space."""

from __future__ import annotations

import math
from collections.abc import Sequence

from shapely.geometry import Point, Polygon, box
from shapely.ops import unary_union

from eprjphys.core.arc_geometry import _tessellate_arc_mm
from eprjphys.core.ir import Point2D
from eprjphys.formats.kicad_sexpr import SExpr, _to_float
from eprjphys.formats.kicad_sexpr import (
    _atoms as _atoms,
)
from eprjphys.formats.kicad_sexpr import (
    _child as _child,
)
from eprjphys.formats.kicad_sexpr import (
    _child_str as _child_str,
)
from eprjphys.formats.kicad_sexpr import (
    _children as _children,
)
from eprjphys.formats.kicad_sexpr import (
    _first_number as _first_number,
)
from eprjphys.formats.kicad_sexpr import (
    _footprint_text as _footprint_text,
)
from eprjphys.formats.kicad_sexpr import (
    _head as _head,
)
from eprjphys.formats.kicad_sexpr import (
    _numbers as _numbers,
)
from eprjphys.formats.kicad_sexpr import (
    parse_sexpr as parse_sexpr,
)

_ARC_CHORD_ERROR_MM = 0.05
_LAND_QUAD_SEGS = 24


def _flip_y(y_kicad: float) -> float:
    return 0.0 - y_kicad  # `0.0 - y` avoids emitting -0.0 for y == 0


def _xy(node: SExpr | None) -> Point2D | None:
    if not isinstance(node, list) or len(node) < 3:
        return None
    x_raw, y_raw = node[1:3]
    if not isinstance(x_raw, str) or not isinstance(y_raw, str):
        return None
    x, y = _to_float(x_raw), _to_float(y_raw)
    return None if x is None or y is None else (x, _flip_y(y))


def _arc_geometry(
    start: Point2D, mid: Point2D, end: Point2D, *, error_mm: float = _ARC_CHORD_ERROR_MM
) -> tuple[list[Point2D], float]:
    """Tessellate a 3-point arc (Y-up coords), returning ``(points, exact_arc_length_mm)``."""
    ax, ay = start
    bx, by = mid
    cx, cy = end
    d = 2.0 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1.0e-12:
        return [start, end], math.dist(start, end)
    a2 = ax * ax + ay * ay
    b2 = bx * bx + by * by
    c2 = cx * cx + cy * cy
    ux = (a2 * (by - cy) + b2 * (cy - ay) + c2 * (ay - by)) / d
    uy = (a2 * (cx - bx) + b2 * (ax - cx) + c2 * (bx - ax)) / d
    radius = math.hypot(ax - ux, ay - uy)
    a_s = math.atan2(ay - uy, ax - ux)
    two_pi = 2.0 * math.pi
    d_m = (math.atan2(by - uy, bx - ux) - a_s) % two_pi
    d_e = (math.atan2(cy - uy, cx - ux) - a_s) % two_pi
    sweep = d_e if d_m <= d_e else d_e - two_pi
    pts = [start, *_tessellate_arc_mm(start, end, math.degrees(sweep), error_mm)]
    return pts, radius * abs(sweep)


def _arc_points(
    start: Point2D, mid: Point2D, end: Point2D, *, error_mm: float = _ARC_CHORD_ERROR_MM
) -> list[Point2D]:
    """Tessellate a 3-point arc (Y-up coords), returning points from `start` to `end`."""
    return _arc_geometry(start, mid, end, error_mm=error_mm)[0]


def _pts_ring(node: SExpr | None) -> list[Point2D]:
    """Decode `(pts (xy x y) ... (arc (start ..) (mid ..) (end ..)))` into Y-up points."""
    pts_node = _child(node, "pts") if node is not None else None
    if pts_node is None:
        return []
    out: list[Point2D] = []
    for item in pts_node[1:]:
        head = _head(item)
        if head == "xy":
            pt = _xy(item)
            if pt is not None:
                out.append(pt)
        elif head == "arc":
            s, m, e = (_xy(_child(item, k)) for k in ("start", "mid", "end"))
            if s is not None and m is not None and e is not None:
                arc = _arc_points(s, m, e)
                if out and math.dist(out[-1], arc[0]) < 1.0e-9:
                    arc = arc[1:]
                out.extend(arc)
    return out


def _close(ring: Sequence[Point2D]) -> tuple[Point2D, ...]:
    if ring and ring[0] != ring[-1]:
        return (*ring, ring[0])
    return tuple(ring)


def _custom_land(node: list[SExpr]) -> Polygon | None:
    """Exact polygon primitives plus the KiCad anchor. Reject partial decoding."""
    options = _child(node, "options")
    mode = _child_str(options or [], "anchor")
    size = _numbers(_child(node, "size"))
    primitives = _child(node, "primitives")
    if (
        mode not in {"circle", "rect"}
        or len(size) != 2
        or min(size) <= 0
        or not primitives
        or len(primitives) < 2
        or _child(node, "drill")
    ):
        return None
    w, h = size
    if mode == "circle" and w != h:
        return None
    pieces = [
        Point(0, 0).buffer(w / 2, quad_segs=64)
        if mode == "circle"
        else box(-w / 2, -h / 2, w / 2, h / 2)
    ]
    for item in primitives[1:]:
        if (
            _head(item) != "gr_poly"
            or _child_str(item, "fill") != "yes"
            or _numbers(_child(item, "width")) != [0]
        ):
            return None
        pts = _child(item, "pts")
        if (
            not pts
            or len(pts) < 4
            or any(_head(t) != "xy" or len(_numbers(t)) != 2 for t in pts[1:])
        ):
            return None
        poly = Polygon(_pts_ring(item))
        if not poly.is_valid or poly.area <= 0:
            return None
        pieces.append(poly)
    land = unary_union(pieces)
    return land if land.geom_type == "Polygon" and land.is_valid else None


def _rotate_local(lx: float, ly_kicad: float, angle_deg: float) -> tuple[float, float]:
    """Rotate a KiCad (Y-down) local offset by a screen-CCW angle; returns Y-down offset."""
    rad = math.radians(angle_deg)
    ca = math.cos(rad)
    sa = math.sin(rad)
    return (lx * ca + ly_kicad * sa, -lx * sa + ly_kicad * ca)


def _net_name(node: SExpr | None, net_table: dict[str, str]) -> str:
    """Resolve `(net <id>)`, `(net <id> "<name>")` or KiCad 9+ `(net "<name>")`."""
    atoms = _atoms(node)
    if not atoms:
        return ""
    if len(atoms) >= 2:
        return atoms[1]
    token = atoms[0]
    if token in net_table:
        return net_table[token]
    # In the name-only format a numeric name is just as valid as any other.
    return "" if net_table and _to_float(token) is not None else token


def _land_outline(
    x: float, y: float, w: float, h: float, angle: float, radius: float
) -> tuple[Point2D, ...]:
    """Pure-math rounded rectangle / capsule / circle outline (CCW, Y-up mm).

    Replaces per-pad Shapely `buffer` + `affinity.rotate/translate` allocations for
    dramatically lower large-board parse latency while keeping sub-micron fidelity.
    """
    r = max(0.0, min(float(radius), 0.5 * min(w, h)))
    a = max(0.0, w * 0.5 - r)
    b = max(0.0, h * 0.5 - r)
    if r <= 1.0e-9:
        local: list[Point2D] = [(a, -b), (a, b), (-a, b), (-a, -b)]
    elif a <= 1.0e-9 and b <= 1.0e-9:
        steps = _LAND_QUAD_SEGS * 4
        local = [
            (r * math.cos(math.tau * k / steps), r * math.sin(math.tau * k / steps))
            for k in range(steps)
        ]
    else:
        local = []
        corners = (
            (a, -b, -0.5 * math.pi, 0.0),
            (a, b, 0.0, 0.5 * math.pi),
            (-a, b, 0.5 * math.pi, math.pi),
            (-a, -b, math.pi, 1.5 * math.pi),
        )
        n = _LAND_QUAD_SEGS
        for cx, cy, start_a, end_a in corners:
            span = end_a - start_a
            for k in range(n + 1):
                theta = start_a + span * (k / n)
                pt = (cx + r * math.cos(theta), cy + r * math.sin(theta))
                if (
                    not local
                    or abs(pt[0] - local[-1][0]) > 1.0e-9
                    or abs(pt[1] - local[-1][1]) > 1.0e-9
                ):
                    local.append(pt)
        if len(local) > 1 and math.dist(local[0], local[-1]) <= 1.0e-9:
            local.pop()

    rad = math.radians(angle)
    ca = math.cos(rad)
    sa = math.sin(rad)
    world = [(x + lx * ca - ly * sa, y + lx * sa + ly * ca) for lx, ly in local]
    if world:
        world.append(world[0])
    return tuple(world)
