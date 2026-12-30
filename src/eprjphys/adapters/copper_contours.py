"""Copper contours shared by the board adapters: tessellation, path decoding and nesting.

All coordinates are right-handed Y-up millimetres.
"""

from __future__ import annotations

import json
import math
from typing import Any

import numpy as np
import shapely
from shapely.geometry import MultiPolygon, Polygon
from shapely.validation import make_valid

from eprjphys.adapters.format_errors import BoardFormatError
from eprjphys.core.arc_geometry import tessellate_arc_mm as _tessellate_arc_mm
from eprjphys.core.ir import CopperPolygon, NetInfo, Point2D
from eprjphys.core.net_classification import (
    classify_high_speed_net_name,
    is_ground_like_net,
    is_power_or_supply_net,
)
from eprjphys.core.units import MIL_TO_MM


def _parse_keyed_id(rid: Any) -> list[Any]:
    if isinstance(rid, list):
        return rid
    if isinstance(rid, str) and rid.startswith("["):
        try:
            decoded = json.loads(rid)
            if isinstance(decoded, list):
                return decoded
        except json.JSONDecodeError:
            pass
    return [rid]


def _classify_net(name: str, net_names: set[str] | None = None) -> NetInfo:
    return NetInfo(
        name=name,
        is_ground=is_ground_like_net(name),
        is_power=is_power_or_supply_net(name),
        is_high_speed=classify_high_speed_net_name(name, board_net_names=net_names),
        high_speed_inferred=True,
    )


def _arc_midpoint_and_length_mm(
    p1: Point2D,
    p2: Point2D,
    angle_deg: float,
) -> tuple[Point2D, float]:
    """Return ``(arc_mid_mm, exact_arc_length_mm)`` for a circular arc in Y-up mm."""
    dx = p2[0] - p1[0]
    dy = p2[1] - p1[1]
    chord = math.hypot(dx, dy)
    mid_chord = (0.5 * (p1[0] + p2[0]), 0.5 * (p1[1] + p2[1]))
    if not math.isfinite(angle_deg) or chord < 1.0e-9 or abs(angle_deg) < 1.0e-6:
        return mid_chord, chord

    sweep_deg = max(-359.999, min(359.999, float(angle_deg)))
    theta = math.radians(sweep_deg)
    sin_half = math.sin(abs(theta) * 0.5)
    if sin_half < 1.0e-9:
        return mid_chord, chord

    radius = chord / (2.0 * sin_half)
    tan_half_signed = math.tan(theta * 0.5)
    h = 0.0 if abs(tan_half_signed) > 1.0e12 else (chord * 0.5) / tan_half_signed
    nx = -dy / chord
    ny = dx / chord
    cx = mid_chord[0] + h * nx
    cy = mid_chord[1] + h * ny
    a_mid = math.atan2(p1[1] - cy, p1[0] - cx) + 0.5 * theta
    return (cx + radius * math.cos(a_mid), cy + radius * math.sin(a_mid)), radius * abs(theta)


def _tessellate_circle_mm(
    cx: float,
    cy: float,
    radius_mm: float,
    max_chord_error_mm: float = 0.05,
) -> tuple[Point2D, ...]:
    if radius_mm <= 1.0e-9:
        return ()
    if radius_mm <= max_chord_error_mm:
        n_segs = 12
    else:
        cos_arg = max(-1.0, min(1.0, 1.0 - max_chord_error_mm / radius_mm))
        dtheta = 2.0 * math.acos(cos_arg)
        n_segs = max(12, int(math.ceil(2.0 * math.pi / max(dtheta, 1.0e-3))))
    n_segs = min(n_segs, 72)
    pts = [
        (
            cx + radius_mm * math.cos(2.0 * math.pi * k / n_segs),
            cy + radius_mm * math.sin(2.0 * math.pi * k / n_segs),
        )
        for k in range(n_segs)
    ]
    pts.append(pts[0])
    return tuple(pts)


def _tessellate_rect_mm(
    x_mm: float,
    y_mm: float,
    w_mm: float,
    h_mm: float,
    angle_deg: float = 0.0,
    corner_radius_mm: float = 0.0,
    max_chord_error_mm: float = 0.05,
) -> tuple[Point2D, ...]:
    """Tessellate JLC EDA rectangle `["R", x, y, w, h, angle, radius]` in Y-up mm.

    Verified empirically on real JLC EDA boards: unrotated local corners run from
    `(0, 0)` across `+w` and down `-h`, then rotate CCW by `angle_deg` around `(x, y)`.
    """
    if w_mm <= 0.0 or h_mm <= 0.0:
        return ()

    r = max(0.0, min(float(corner_radius_mm), 0.5 * min(w_mm, h_mm)))
    if r <= 1.0e-6:
        local_pts: list[Point2D] = [
            (0.0, 0.0),
            (w_mm, 0.0),
            (w_mm, -h_mm),
            (0.0, -h_mm),
            (0.0, 0.0),
        ]
    else:
        # Four quarter-circle rounded corners in CW order around local box [0..w] x [-h..0].
        local_pts = [(r, 0.0), (w_mm - r, 0.0)]
        local_pts.extend(
            _tessellate_arc_mm((w_mm - r, 0.0), (w_mm, -r), -90.0, max_chord_error_mm)
        )
        local_pts.append((w_mm, -(h_mm - r)))
        local_pts.extend(
            _tessellate_arc_mm((w_mm, -(h_mm - r)), (w_mm - r, -h_mm), -90.0, max_chord_error_mm)
        )
        local_pts.append((r, -h_mm))
        local_pts.extend(
            _tessellate_arc_mm((r, -h_mm), (0.0, -(h_mm - r)), -90.0, max_chord_error_mm)
        )
        local_pts.append((0.0, -r))
        local_pts.extend(_tessellate_arc_mm((0.0, -r), (r, 0.0), -90.0, max_chord_error_mm))

    rad = math.radians(angle_deg)
    ca = math.cos(rad)
    sa = math.sin(rad)
    return tuple((x_mm + lx * ca - ly * sa, y_mm + lx * sa + ly * ca) for lx, ly in local_pts)


def _contour_number(value: Any) -> float:
    number = float(value)
    if isinstance(value, bool) or not math.isfinite(number):
        raise ValueError("expected a finite number")
    return number


def _decode_subpath(
    tokens: list[Any],
    unit_mil: float,
    max_chord_error_mm: float,
    arc_angle_scale: float,
) -> tuple[Point2D, ...]:
    """Decode one JLC EDA path token array into Y-up mm vertices."""
    if not tokens:
        return ()

    scale = unit_mil * MIL_TO_MM
    first = tokens[0]
    if isinstance(first, str):
        op = first.upper()
        if op == "CIRCLE" and len(tokens) >= 4:
            return _tessellate_circle_mm(
                _contour_number(tokens[1]) * scale,
                _contour_number(tokens[2]) * scale,
                _contour_number(tokens[3]) * scale,
                max_chord_error_mm=max_chord_error_mm,
            )
        if op == "R" and len(tokens) >= 5:
            angle = _contour_number(tokens[5]) if len(tokens) >= 6 else 0.0
            radius = _contour_number(tokens[6]) * scale if len(tokens) >= 7 else 0.0
            return _tessellate_rect_mm(
                _contour_number(tokens[1]) * scale,
                _contour_number(tokens[2]) * scale,
                _contour_number(tokens[3]) * scale,
                _contour_number(tokens[4]) * scale,
                angle_deg=angle,
                corner_radius_mm=radius,
                max_chord_error_mm=max_chord_error_mm,
            )

    pts: list[Point2D] = []
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if isinstance(tok, str):
            op = tok.upper()
            if op in ("ARC", "CARC"):
                if i + 3 < n and pts:
                    angle = _contour_number(tokens[i + 1]) * arc_angle_scale
                    end_pt = (
                        _contour_number(tokens[i + 2]) * scale,
                        _contour_number(tokens[i + 3]) * scale,
                    )
                    pts.extend(_tessellate_arc_mm(pts[-1], end_pt, angle, max_chord_error_mm))
                    i += 4
                    continue
                i += 1
            elif op == "L":
                i += 1
            elif op == "CIRCLE" and i + 3 < n:
                return _tessellate_circle_mm(
                    _contour_number(tokens[i + 1]) * scale,
                    _contour_number(tokens[i + 2]) * scale,
                    _contour_number(tokens[i + 3]) * scale,
                    max_chord_error_mm=max_chord_error_mm,
                )
            elif op == "R" and i + 4 < n:
                angle = _contour_number(tokens[i + 5]) if i + 5 < n else 0.0
                radius = _contour_number(tokens[i + 6]) * scale if i + 6 < n else 0.0
                return _tessellate_rect_mm(
                    _contour_number(tokens[i + 1]) * scale,
                    _contour_number(tokens[i + 2]) * scale,
                    _contour_number(tokens[i + 3]) * scale,
                    _contour_number(tokens[i + 4]) * scale,
                    angle_deg=angle,
                    corner_radius_mm=radius,
                    max_chord_error_mm=max_chord_error_mm,
                )
            else:
                i += 1
        elif (
            isinstance(tok, (int, float))
            and i + 1 < n
            and isinstance(tokens[i + 1], (int, float))
        ):
            pt = (_contour_number(tok) * scale, _contour_number(tokens[i + 1]) * scale)
            if not pts or abs(pt[0] - pts[-1][0]) > 1.0e-9 or abs(pt[1] - pts[-1][1]) > 1.0e-9:
                pts.append(pt)
            i += 2
        else:
            i += 1

    return tuple(pts)


def _parse_single_subpath(
    tokens: list[Any], unit_mil: float, max_chord_error_mm: float, arc_angle_scale: float,
) -> tuple[Point2D, ...]:
    try:
        points = _decode_subpath(tokens, unit_mil, max_chord_error_mm, arc_angle_scale)
        if not all(math.isfinite(x) and math.isfinite(y) for x, y in points):
            raise ValueError("coordinates exceed the numeric range")
        return points
    except (ValueError, TypeError, OverflowError) as exc:
        raise BoardFormatError(f"Invalid copper contour: {exc}") from exc


def parse_path_list(
    raw_path: Any,
    unit_mil: float,
    max_chord_error_mm: float,
    *,
    arc_angle_scale: float = 1.0,
) -> list[tuple[Point2D, ...]]:
    """Decode either a single path token array or a list of subpaths."""
    if not isinstance(raw_path, list) or not raw_path:
        return []
    if isinstance(raw_path[0], list):
        out: list[tuple[Point2D, ...]] = []
        for sub in raw_path:
            if isinstance(sub, list):
                pts = _parse_single_subpath(sub, unit_mil, max_chord_error_mm, arc_angle_scale)
                if pts:
                    out.append(pts)
        return out
    pts = _parse_single_subpath(raw_path, unit_mil, max_chord_error_mm, arc_angle_scale)
    return [pts] if pts else []


_parse_path_list = parse_path_list


def _ring_bbox(ring: tuple[Point2D, ...]) -> tuple[float, float, float, float]:
    xs = [p[0] for p in ring]
    ys = [p[1] for p in ring]
    return (min(xs), min(ys), max(xs), max(ys))


def _bbox_contains(
    outer: tuple[float, float, float, float],
    inner: tuple[float, float, float, float],
    tol: float = 0.0,
) -> bool:
    return (
        inner[0] >= outer[0] - tol
        and inner[1] >= outer[1] - tol
        and inner[2] <= outer[2] + tol
        and inner[3] <= outer[3] + tol
    )


def _extract_shapely_polygons(geom: Any) -> list[Polygon]:
    if geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [geom] if geom.area > 1.0e-9 else []
    if isinstance(geom, MultiPolygon):
        return [g for g in geom.geoms if g.area > 1.0e-9]
    if hasattr(geom, "geoms"):
        res: list[Polygon] = []
        for sub in geom.geoms:
            res.extend(_extract_shapely_polygons(sub))
        return res
    return []


def _ring_of(ring: Any) -> tuple[Point2D, ...]:
    return tuple(map(tuple, shapely.get_coordinates(ring).tolist()))


def _polygon_to_copper_polygons(geom: Any, net: str, layer: str) -> list[CopperPolygon]:
    out: list[CopperPolygon] = []
    for poly in _extract_shapely_polygons(geom):
        exterior = _ring_of(poly.exterior)
        if len(exterior) < 4:
            continue
        holes = tuple(ring for r in poly.interiors if len(ring := _ring_of(r)) >= 4)
        out.append(CopperPolygon(net=net, layer=layer, exterior_mm=exterior, holes_mm=holes))
    return out


def _contour(
    rings: list[tuple[Point2D, ...]], shapes: Any, net: str, layer: str
) -> list[CopperPolygon] | None:
    """Copper bounded by `rings[0]` with the other rings as holes; None if that is invalid."""
    poly = shapely.polygons(shapes[0], holes=shapes[1:] if len(shapes) > 1 else None)
    if not poly.is_valid:
        return None
    if poly.is_empty or poly.area <= 1.0e-9:
        return []
    # A valid polygon keeps its input vertices, so share them instead of copying them back.
    return [
        CopperPolygon(net=net, layer=layer, exterior_mm=rings[0], holes_mm=tuple(rings[1:]))
    ]


def _rings_to_copper_polygons(
    rings: list[tuple[Point2D, ...]],
    net: str,
    layer: str,
) -> list[CopperPolygon]:
    """Build valid CopperPolygon(s) from exterior + hole rings using `make_valid`."""
    closed: list[tuple[Point2D, ...]] = []
    for ring in rings:
        if len(ring) < 3:
            continue
        if ring[0] != ring[-1]:
            ring = (*ring, ring[0])
        if len(ring) >= 4:
            closed.append(ring)
    if not closed:
        return []

    coords = np.array([pt for ring in closed for pt in ring], dtype=np.float64)
    owner = np.repeat(np.arange(len(closed)), [len(ring) for ring in closed])
    shapes = shapely.linearrings(coords, indices=owner)
    if len(closed) == 1:
        simple = _contour(closed, shapes, net, layer)
        if simple is not None:
            return simple
        repaired = make_valid(shapely.polygons(shapes[0]))
        return _polygon_to_copper_polygons(repaired, net=net, layer=layer)

    # Fast path: ring 0 is the exterior and all others are holes strictly inside its bbox.
    boxes = shapely.bounds(shapes)
    low, high = boxes[0, :2] - 1.0e-3, boxes[0, 2:] + 1.0e-3
    if (boxes[1:, :2] >= low).all() and (boxes[1:, 2:] <= high).all():
        simple = _contour(closed, shapes, net, layer)
        if simple is not None:
            return simple
    return _nested_copper_polygons(closed, shapes, net, layer)


def _nested_copper_polygons(
    rings: list[tuple[Point2D, ...]], shapes: Any, net: str, layer: str
) -> list[CopperPolygon]:
    """General contours: sort by descending area and apply even-odd nesting parity."""
    flat: list[Polygon] = []
    outlines: list[tuple[Point2D, ...]] = []
    polys = shapely.polygons(shapes)
    for ring, poly, valid in zip(rings, polys, shapely.is_valid(polys), strict=True):
        if valid:
            if poly.area > 1.0e-9:
                flat.append(poly)
                outlines.append(ring)
            continue
        for part in _extract_shapely_polygons(make_valid(poly)):
            flat.append(part)
            outlines.append(_ring_of(part.exterior))
    if not flat:
        return []
    order = sorted(range(len(flat)), key=lambda i: flat[i].area, reverse=True)
    flat = [flat[i] for i in order]
    outlines = [outlines[i] for i in order]

    parents = _innermost_parents(flat)
    depths = [0] * len(flat)
    holes_by_parent: dict[int, list[tuple[Point2D, ...]]] = {}
    for i, parent in enumerate(parents):
        if parent is None:
            continue
        depths[i] = depths[parent] + 1
        if depths[i] % 2 == 1:
            holes_by_parent.setdefault(parent, []).append(outlines[i])

    result: list[CopperPolygon] = []
    for i, poly in enumerate(flat):
        if depths[i] % 2:
            continue
        contour = [
            outlines[i],
            *(_ring_of(ring) for ring in poly.interiors),
            *holes_by_parent.get(i, ()),
        ]
        simple = _contour(contour, [shapely.linearrings(r) for r in contour], net, layer)
        if simple is None:
            repaired = make_valid(Polygon(contour[0], holes=contour[1:]))
            simple = _polygon_to_copper_polygons(repaired, net=net, layer=layer)
        result.extend(simple)
    return result


def _innermost_parents(flat: list[Polygon]) -> list[int | None]:
    """For polygons sorted by descending area, find the smallest earlier one covering each."""
    boxes = shapely.bounds(np.array(flat, dtype=object))
    shapely.prepare(flat)
    parents: list[int | None] = [None] * len(flat)
    for i, poly in enumerate(flat):
        # Covering implies bounding-box containment, which rules out nearly every pair.
        inside = (boxes[:i, :2] <= boxes[i, :2]).all(axis=1) & (
            boxes[:i, 2:] >= boxes[i, 2:]
        ).all(axis=1)
        for j in np.flatnonzero(inside)[::-1].tolist():
            if flat[j].covers(poly):
                parents[i] = j
                break
    return parents
