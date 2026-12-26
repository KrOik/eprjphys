"""Planar route cycles supported by real copper and by noded centreline/land contacts."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import pairwise

import shapely as sh
from shapely.ops import nearest_points, polygonize

from eprjphys.formats import kicad_geometry as k
from eprjphys.solvers.stitch_coverage import pad_shape

_GRID = 1e-6  # mm, KiCad nanometre database precision


@dataclass
class _Metal:
    name: str
    shape: sh.Geometry
    axis: sh.Geometry | None = None
    width: float | None = None

    def describe(self):
        if self.axis is not None:
            return dict(id=self.name, line_mm=list(self.axis.coords), width_mm=self.width)
        return dict(id=self.name, bounds_mm=list(self.shape.bounds))


def _parts(geometry):
    return [p for p in sh.get_parts(geometry) if p.geom_type == "Polygon" and p.area > 0]


def _ingredients(board):
    layers = [layer.name for layer in board.copper_layers()]
    metal, drills, fills = defaultdict(list), defaultdict(list), defaultdict(list)
    unknown = []
    for i, tr in enumerate(board.traces):
        shape = sh.LineString([tr.start_mm, tr.end_mm])
        if not tr.net or tr.layer not in layers or tr.width_mm <= 0 or not shape.length:
            unknown.append(f"trace:{i}: missing layer, net or geometry")
            continue
        metal[tr.layer, tr.net].append(
            _Metal(f"trace:{i}", shape.buffer(tr.width_mm / 2, quad_segs=32), shape, tr.width_mm)
        )
    for i, p in enumerate(board.pads):
        name = f"pad:{p.refdes}.{p.pin}#{i}"
        if p.is_placeholder:
            unknown.append(name + ": missing geometry")
            continue
        if p.drill_mm > 0:
            bore = (
                sh.Polygon(p.drill_outline_mm)
                if p.drill_outline_mm
                else sh.Point(p.x_mm, p.y_mm).buffer(p.drill_mm / 2, quad_segs=32)
            )
            for layer in layers:
                drills[layer].append(_Metal("drill:" + name, bore))
        if p.is_conductive:
            for layer in layers if p.drill_mm > 0 else [p.layer]:
                metal[layer, p.net].append(_Metal(name, pad_shape(p)))
    for i, via in enumerate(board.vias):
        if via.is_tht_pad:
            continue  # already included using the real land, not a circumscribed disk
        if via.start_layer not in layers or via.end_layer not in layers:
            unknown.append(f"via:{i}: unknown span")
            continue
        a, b = sorted((layers.index(via.start_layer), layers.index(via.end_layer)))
        pos = sh.Point(via.x_mm, via.y_mm)
        for layer in layers[a : b + 1]:
            metal[layer, via.net].append(_Metal(f"via:{i}", pos.buffer(via.pad_mm / 2, 32)))
            if via.drill_mm:
                drills[layer].append(_Metal(f"drill:via:{i}", pos.buffer(via.drill_mm / 2, 32)))
    for poly in board.polygons:
        g = sh.Polygon(poly.exterior_mm, poly.holes_mm)
        fills[poly.layer, poly.net].append(g if g.is_valid else g.buffer(0))
    return metal, drills, {key: sh.union_all(v) for key, v in fills.items()}, unknown


def _faces(items, tree):
    """Node crossings and tees. Land boundaries contract internal paths.

    If two tracks only touch by their flanks, connect closest axis points
    *only* when the two actual copper shapes share positive area.
    """
    lands = sh.union_all([o.shape for o in items if o.axis is None])
    lines = []
    if not lands.is_empty:
        lines.append(lands.boundary)
    for i, obj in enumerate(items):
        if obj.axis is None:
            continue
        lines.append(obj.axis)
        for j in sorted(tree.query(obj.shape, predicate="intersects")):
            other = items[j]
            if other.axis is not None and j <= i:
                continue
            target = other.axis if other.axis is not None else other.shape
            if obj.axis.intersects(target) or obj.shape.touches(other.shape):
                continue
            a, b = nearest_points(obj.axis, target)
            if a.distance(b) > 0:
                lines.append(sh.LineString([a, b]))
    if not lines:
        return []
    network = sh.union_all(lines, grid_size=_GRID)
    # Exclude faces inside lands. A polarity pad, by itself, is never a loop.
    return [face for face in polygonize(network) if not lands.covers(face.representative_point())]


def _boundary_items(ring, items, tree):
    # Use actual boundary spans, not the bounding box of the enclosed region.
    # Overlay intersections can introduce sub-nanometre error at oblique joins.
    candidates = sorted(tree.query(ring, predicate="dwithin", distance=_GRID))
    band = ring.buffer(_GRID)
    return [
        items[i]
        for i in candidates
        if items[i].shape.boundary.intersection(band).length > 2 * _GRID
    ]


def _context(layer, net, opening, nearby, index):
    obstacles = []
    for i in sorted(index.query(opening, predicate="intersects")):
        other_net, obj = nearby[i]
        if other_net == net or not obj.shape.intersection(opening).area:
            continue
        obstacles.append(dict(id=obj.name, layer=layer, net=other_net))
    return obstacles


def _land_envelopes(items, openings, plane, net, layer):
    """Locate apparent closures caused *only* by rectangular land envelopes.

    Do not invent a copper connection: report the actual open gap, its
    endpoints and the counterfactual void area in separate fields. A gap
    between arbitrary tracks is not a candidate for this diagnostic.
    """
    expanded = {}
    for i, obj in enumerate(items):
        if obj.name.startswith("pad:"):
            envelope = obj.shape.minimum_rotated_rectangle
            if envelope.area - obj.shape.area > _GRID**2:
                expanded[i] = _Metal(obj.name, envelope)
    if not expanded:
        return []
    broad = [expanded.get(i, o) for i, o in enumerate(items)]
    tree = sh.STRtree([o.shape for o in broad])
    actual = {o.name: o for o in items}
    rows = []
    for part in _parts(sh.union_all([o.shape for o in broad], grid_size=_GRID)):
        for ring in part.interiors:
            hole = sh.Polygon(ring)
            pos = hole.representative_point()
            if plane.covers(hole) or any(g.covers(pos) for g in openings):
                continue
            owners = _boundary_items(ring, broad, tree)
            tracks = [o for o in owners if o.axis is not None]
            gaps = []
            for pad in owners:
                if not pad.name.startswith("pad:"):
                    continue
                land = actual[pad.name].shape
                for tr in tracks:
                    if not pad.shape.intersects(tr.shape) or land.intersects(tr.shape):
                        continue
                    connector = sh.shortest_line(land, tr.shape)
                    gaps.append(
                        dict(
                            objects=[pad.name, tr.name],
                            distance_mm=round(connector.length, 9),
                            endpoints_mm=list(connector.coords),
                        )
                    )
            if gaps:
                rows.append(
                    dict(
                        kind="land_envelope_only",
                        status="review",
                        net=net,
                        layer=layer,
                        location_mm=list(pos.coords[0]),
                        bounds_mm=list(hole.bounds),
                        objects=[actual[o.name].describe() for o in owners],
                        area_mm2=0,
                        envelope_area_mm2=round(hole.area, 12),
                        open_gaps=gaps,
                        evidence="No closed copper void. A rectangular pad envelope alone "
                        "would close this region. Inspect the measured open gap.",
                    )
                )
    return rows


def _evidence(net, layer, contour, opening, owners, obstacles, face):
    traces = [o for o in owners if o.axis is not None]
    terminals = [o for o in owners if o.axis is None]
    axes = sh.union_all([o.axis for o in traces], grid_size=_GRID)
    degree = Counter()
    for piece in sh.get_parts(axes):
        for a, b in pairwise(piece.coords):
            degree.update([a, b])
    kind = "route_cycle"
    if obstacles:
        kind = "obstacle_enclosed"
    elif not opening.area:
        kind = "merged_or_poured_cycle"
    elif not terminals and degree and all(d == 2 for d in degree.values()):
        kind = "closed_ring"
    return dict(
        status="review",
        kind=kind,
        net=net,
        layer=layer,
        location_mm=list(contour.representative_point().coords[0]),
        bounds_mm=list(contour.bounds),
        area_mm2=round(opening.area, 12),
        routed_void_mm2=round(contour.area, 12) if opening.area else 0,
        face_mm2=round(face.area, 12) if face is not None else None,
        objects=[o.describe() for o in owners],
        junctions_mm=[list(pt) for pt, d in sorted(degree.items()) if d > 2],
        obstacles=obstacles,
        evidence=(
            "Noded trace and land cycle"
            if face is not None
            else "Closed copper boundary with finite-width contacts; centreline unconfirmed"
        )
        + (" through lands" if terminals else "")
        + (
            ". Check obstacle clearance and path intent."
            if obstacles
            else ". Check ring intent and parallel current before any edit."
        ),
    )


def _kicad_unknown(root):
    """Do not certify copper the adapter could only approximate or skip."""
    issues = []
    for i, item in enumerate(root[1:]):
        head = k._head(item)
        layer = k._child_str(item, "layer") or ""
        if head in {"segment", "arc"}:
            points = [k._xy(k._child(item, tag)) for tag in ("start", "end")]
            if (
                not layer.endswith(".Cu")
                or not all(points)
                or points[0] == points[1]
                or (k._first_number(k._child(item, "width"), 0) or 0) <= 0
                or head == "arc"
                and not k._xy(k._child(item, "mid"))
            ):
                issues.append(f"{head}#{i}: invalid trace geometry")
        if head == "via" and (
            not k._xy(k._child(item, "at"))
            or not k._child(item, "size")
            or len(k._atoms(k._child(item, "layers"))) != 2
            or k._child(item, "padstack")
            or k._child_str(item, "remove_unused_layers") == "yes"
        ):
            issues.append(f"via#{i}: incomplete or layer-specific land")
        if (head or "").startswith("gr_") and layer.endswith(".Cu"):
            issues.append(f"{head}#{i}: copper graphic")
        if head not in {"footprint", "module"}:
            continue
        ref = k._footprint_text(item, "reference")
        for p in k._children(item, "pad"):
            atoms = k._atoms(p)
            layers = k._atoms(k._child(p, "layers"))
            if not any(name.endswith(".Cu") for name in layers):
                if k._child(p, "net"):
                    issues.append(f"{ref}: net on non-copper pad")
                continue
            if (
                len(atoms) < 3
                or atoms[2] not in {"circle", "oval", "rect", "roundrect"}
                and not (atoms[2] == "custom" and k._custom_land(p) is not None)
                or len(k._numbers(k._child(p, "size"))) != 2
                or not k._xy(k._child(p, "at"))
                or k._child(p, "chamfer")
                or k._child(p, "padstack")
                or k._child_str(p, "remove_unused_layers") == "yes"
                or atoms[2] == "roundrect"
                and not k._child(p, "roundrect_rratio")
            ):
                issues.append(f"{ref}.{atoms[0] if atoms else '?'}: incomplete or complex pad")
        for g in item[1:]:
            if (k._child_str(g, "layer") or "").endswith(".Cu") and (
                (k._head(g) or "").startswith("fp_") or k._head(g) == "zone"
            ):
                issues.append(f"{ref}: copper graphic or footprint zone")
    return issues


def check_loops(board, root=None):
    """Review paths closed by routes, separately from ordinary pour windows."""
    metal, drills, fills, unknown = _ingredients(board)
    if root is not None:
        unknown.extend(_kicad_unknown(root))
    unknown.extend(w for w in board.parse_warnings if "filled_polygon" in w)
    if not board.copper_layers():
        unknown.append("no copper stack")
    by_layer = defaultdict(list)
    for (layer, net), items in metal.items():
        by_layer[layer].extend((net, o) for o in items)
    for (layer, net), plane in fills.items():
        by_layer[layer].append((net, _Metal("fill", plane)))
    for layer, holes in drills.items():
        by_layer[layer].extend((None, hole) for hole in holes)
    for i, ko in enumerate(board.keepouts):
        by_layer[ko.layer].append((None, _Metal(f"keepout:{i}", sh.Polygon(ko.exterior_mm))))
    indexes = {
        layer: sh.STRtree([obj.shape for _, obj in rows]) for layer, rows in by_layer.items()
    }
    findings, groups = [], []
    for layer, net in sorted(set(metal) | set(fills)):
        items = metal[layer, net]
        traces = [o for o in items if o.axis is not None]
        plane = fills.get((layer, net), sh.Polygon())
        groups.append(
            dict(
                net=net,
                layer=layer,
                traces=len(traces),
                contacts=len(items) - len(traces),
                fill_windows=sum(len(p.interiors) for p in _parts(plane)),
                route_cycles=0,
                submerged=0,
            )
        )
        if not traces:
            continue
        tree = sh.STRtree([o.shape for o in items])
        faces = _faces(items, tree)
        face_tree = sh.STRtree(faces)
        # Model solid lands first: bores must never create a spurious path.
        # Pour outlines (including thermal spokes) do not create graph edges.
        routed = sh.union_all([o.shape for o in items], grid_size=_GRID)
        openings = []
        for part in _parts(routed):
            for ring in part.interiors:
                contour = sh.Polygon(ring)
                openings.append(contour)
                owners = _boundary_items(ring, items, tree)
                if not any(o.axis is not None for o in owners):
                    continue
                point = contour.representative_point()
                matches = sorted(face_tree.query(point, predicate="within"))
                face = faces[matches[0]] if matches else None
                visible = contour.difference(plane).difference(routed)
                if not visible.area and all(plane.covers(o.shape) for o in owners):
                    groups[-1]["submerged"] += 1
                    continue
                obstacles = _context(layer, net, contour, by_layer[layer], indexes[layer])
                findings.append(_evidence(net, layer, contour, visible, owners, obstacles, face))
                groups[-1]["route_cycles"] += 1
        # For a void-free solid require a genuine closed centreline. A
        # shoulder contacting a nearby land, or two axes inside a single
        # widened bend, must not create a second branch via a virtual seam.
        network = sh.union_all([o.axis for o in traces], grid_size=_GRID)
        for face in polygonize(network):
            if not routed.covers(face):
                continue
            region = face.boundary.buffer(_GRID)
            owners = [
                items[j]
                for j in sorted(tree.query(face.boundary, predicate="intersects"))
                if items[j].axis is not None
                and items[j].axis.intersection(region).length > 2 * _GRID
            ]
            if len(owners) < 3 or any(
                items[j].axis is None and items[j].shape.covers(face) for j in tree.query(face)
            ):
                continue
            if plane.covers(face) and all(plane.covers(o.shape) for o in owners):
                groups[-1]["submerged"] += 1
                continue
            findings.append(_evidence(net, layer, face, sh.Polygon(), owners, [], face))
            groups[-1]["route_cycles"] += 1
        apparent = _land_envelopes(items, openings, plane, net, layer)
        groups[-1]["apparent_only"] = len(apparent)
        findings.extend(apparent)
    findings.sort(key=lambda f: (f["net"], f["layer"], f["bounds_mm"]))
    return dict(
        status="unchecked" if unknown else "review" if findings else "pass",
        findings=findings,
        groups=groups,
        unknown=unknown,
        scope="Per net and physical layer, mm Y-up. Via lands participate only within their "
        "span. Cycles needing a vertical transition are outside this planar check. "
        "Fill-only windows and drilled holes do not imply redundant routes.",
    )
