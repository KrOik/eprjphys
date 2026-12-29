"""Board-coordinate projections for user-specified placements. No edits or routing."""

from __future__ import annotations

import math
from dataclasses import dataclass

import shapely as sh
from shapely import affinity

from eprjphys.core.net_classification import are_same_assigned_net
from eprjphys.core.pcb_geometry import pad_copper_polygon, pad_drill_polygon
from eprjphys.core.units import MIL_TO_MM

from .layout_copper import CopperAtlas, layout_pads
from .pad_probes import MAX_PARTS, PadIndex, fields, items, label, number

_ABSOLUTE_POSES = {"pose_mm": 1.0, "pose_mil": MIL_TO_MM}
MOVE_FIELDS = ("about", "dx_mm", "dy_mm", "rotate_deg", *_ABSOLUTE_POSES)


@dataclass(frozen=True)
class Motion:
    origin: tuple[float, float]
    dx: float
    dy: float
    degrees: float

    def apply(self, shape):
        if self.degrees:
            shape = affinity.rotate(shape, self.degrees, origin=self.origin)
        return affinity.translate(shape, self.dx, self.dy)

    def center(self, obj):
        return tuple(self.apply(sh.Point(obj.x_mm, obj.y_mm)).coords[0])


def _absolute_motion(part, row, key):
    if row.keys() != {"refdes", key}:
        raise ValueError(f"Use {key} alone. Do not mix absolute poses and relative moves.")
    pose = row[key]
    if not isinstance(pose, list) or len(pose) != 3:
        raise ValueError(f"{key} requires [X, Y, CCW degrees] in the board frame.")
    scale = _ABSOLUTE_POSES[key]
    bound = 1e5 / scale
    x, y = (number(v, key, -bound, bound) * scale for v in pose[:2])
    angle = number(pose[2], f"{key} angle", -360, 360)
    return Motion(
        (part.x_mm, part.y_mm),
        x - part.x_mm,
        y - part.y_mm,
        (angle - part.angle_deg) % 360,
    )


def motions(index: PadIndex, rows: list[dict]) -> dict[str, Motion]:
    result = {}
    for i, row in enumerate(items(rows, "moves", MAX_PARTS)):
        fields(row, f"moves[{i}]", {"refdes"}, MOVE_FIELDS)
        part = index.part(row["refdes"])
        if part.refdes in result:
            raise ValueError(f"Specify each part once. Repeated {part.refdes}.")
        if key := next((k for k in _ABSOLUTE_POSES if k in row), None):
            result[part.refdes] = _absolute_motion(part, row, key)
            continue
        anchor = index.part(row.get("about", part.refdes))
        result[part.refdes] = Motion(
            (anchor.x_mm, anchor.y_mm),
            number(row.get("dx_mm", 0), "dx_mm", -1e5, 1e5),
            number(row.get("dy_mm", 0), "dy_mm", -1e5, 1e5),
            number(row.get("rotate_deg", 0), "rotate_deg", -360, 360) % 360,
        )
    return result


def project(obj, moves):
    transform = moves.get(obj.refdes)
    xy = transform.center(obj) if transform else (obj.x_mm, obj.y_mm)
    return [round(x, 6) for x in xy]


def outline_shape(outline):
    """Unknown and self-intersecting boundaries cannot establish an inside/overhang result."""
    if not outline or len(outline.exterior_mm) < 3 or any(len(h) < 3 for h in outline.cutouts_mm):
        return None
    poly = sh.Polygon(outline.exterior_mm, outline.cutouts_mm)
    return poly if poly.is_valid and poly.area > 0 else None


def land_shape(pad, moves):
    geom = pad_copper_polygon(pad)
    if geom is None:
        geom = pad_drill_polygon(pad)
    if geom is None or geom.is_empty:
        raise ValueError(f"Missing usable geometry for {label(pad)}.")
    if pad.refdes in moves:
        return moves[pad.refdes].apply(geom)
    return geom


def _route(atlas, start, end):
    if not are_same_assigned_net(start.net, end.net):
        return {"status": "not_same_assigned_net"}
    if not start.is_conductive or not end.is_conductive:
        return {"status": "nonconductive_endpoint"}
    route = atlas.route(start, end)
    if route is None:
        return {"status": "unresolved"}
    return dict(
        status="found",
        length_mm=round(route.length, 6),
        layer_changes=route.hops,
        sparse=bool(route.sparse),
        points_mm=[list(map(float, pt)) for pt in route.points],
        layers=list(route.layers),
    )


def pair_metrics(board, pairs, moves, include_routes):
    """Only saved endpoints may use the copper graph. Count interior XY crossings."""
    segments = []
    rows = []
    atlas = CopperAtlas(board, layout_pads(board)) if include_routes and not moves else None
    for a, b in pairs:
        start, end = project(a, moves), project(b, moves)
        distance = math.dist(start, end)
        segments.append(sh.LineString([start, end]) if distance else sh.Point(start))
        row = dict(
            from_pad=label(a),
            to_pad=label(b),
            from_xy_mm=start,
            to_xy_mm=end,
            from_layer=a.layer,
            to_layer=b.layer,
            from_net=a.net,
            to_net=b.net,
            same_assigned_net=are_same_assigned_net(a.net, b.net),
            distance_mm=round(distance, 6),
            projected_gap_mm=round(land_shape(a, moves).distance(land_shape(b, moves)), 6),
        )
        if atlas:
            row["copper_path"] = _route(atlas, a, b)
        elif include_routes:
            row["copper_path"] = {"status": "not_rerouted"}
        rows.append(row)
    crossings = [
        [i, j]
        for i, line in enumerate(segments)
        for j in range(i + 1, len(segments))
        if line.length and segments[j].length and line.crosses(segments[j])
    ]
    return dict(
        pairs=rows,
        total_distance_mm=round(math.fsum(row["distance_mm"] for row in rows), 6),
        crossing_count=len(crossings),
        crossing_pair_indices=crossings,
    )
