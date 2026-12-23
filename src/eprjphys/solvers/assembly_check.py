"""Nominal KiCad footprint envelopes, independent of native DRC preferences."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from pathlib import Path

import shapely as sh
from shapely import affinity

from eprjphys.adapters import kicad_pcb as k

# KiCad stores integer nanometres. Do not close gaps with a fabrication tolerance.
_GRID = 1e-6
_ARC_ERROR = 0.0001
_KINDS = {"fab": "Fab", "courtyard": "CrtYd"}


def read_root(path: Path):
    roots = k.parse_sexpr(path.read_text(encoding="utf-8-sig"))
    if len(roots) != 1 or k._head(roots[0]) != "kicad_pcb":
        raise ValueError("expected one KiCad PCB")
    return roots[0]


def _arc(node):
    a, m, b = (k._xy(k._child(node, key)) for key in ("start", "mid", "end"))
    if not a or not m or not b or not sh.Polygon([a, m, b]).area:
        raise ValueError("invalid three-point arc")
    return k._arc_points(a, m, b, error_mm=_ARC_ERROR)


def _outline(node):
    kind = k._head(node)
    a, b, c = (k._xy(k._child(node, name)) for name in ("start", "end", "center"))
    if kind == "fp_poly":
        points = []
        for part in (k._child(node, "pts") or [])[1:]:
            if k._head(part) == "xy" and (xy := k._xy(part)):
                points.append(xy)
            elif k._head(part) == "arc":
                points.extend(_arc(part))
            else:
                raise ValueError("unreadable polygon vertex")
        if len(points) >= 3 and (poly := sh.Polygon(points)).is_valid:
            return poly.boundary
    elif kind == "fp_circle" and c and b and b != c:
        r = math.dist(b, c)
        n = math.ceil(math.pi / (4 * math.acos(max(0.0, 1 - _ARC_ERROR / r))))
        return sh.Point(c).buffer(r, quad_segs=max(n, 8)).boundary
    elif kind == "fp_rect" and a and b and a[0] != b[0] and a[1] != b[1]:
        return sh.box(*a, *b).boundary
    elif kind == "fp_line" and a and b and a != b:
        return sh.LineString([a, b])
    elif kind == "fp_arc":
        return sh.LineString(_arc(node))
    raise ValueError(f"invalid or unsupported {kind}")


def _shape(items, courtyard):
    strokes = []
    for node in items:
        width = k._first_number(
            k._child(k._child(node, "stroke") or [], "width") or k._child(node, "width"), 0
        )
        line = _outline(node)
        if not line.is_simple or line.is_empty:
            raise ValueError("self-intersecting or empty primitive")
        strokes.append((line, width))
    if not strokes:
        raise ValueError("missing contour")
    # Polygonize original endpoints first. Noding an open bow-tie at the
    # crossing would manufacture two fictitious closed bodies.
    polygons, cuts, dangles, invalid = sh.polygonize_full([g for g, _ in strokes])
    if polygons.is_empty or not invalid.is_empty:
        raise ValueError("open or self-intersecting contour")
    hull = sh.union_all(sh.get_parts(polygons))
    if not hull.is_valid or hull.area <= 0:
        raise ValueError("degenerate contour")
    # Internal Fab marks (polarity, pin 1, schematic graphics) have no
    # mechanical extent of their own. An exterior fragment cannot be ignored.
    for remnant in (cuts, dangles):
        if not remnant.is_empty and (courtyard or not hull.covers(remnant)):
            raise ValueError("unclosed contour fragments")
    if courtyard:
        hull = sh.build_area(sh.MultiLineString([g for g, _ in strokes]))
        if hull.is_empty or not hull.is_valid:
            raise ValueError("invalid courtyard")
        return hull, hull
    # Preserve a separate stroked contour for the existing EMI projection.
    edge = hull.boundary
    ink = [g.intersection(edge).buffer(w / 2) for g, w in strokes if w and w > 0]
    return hull, sh.union_all([hull, *ink])


def _placed(g, at):
    # KiCad stores flipped footprint graphics already mirrored in local
    # coordinates. The adapter has flipped local Y. Do not mirror B twice.
    shape = affinity.rotate(g, at[2] if len(at) >= 3 else 0, origin=(0, 0))
    return sh.set_precision(affinity.translate(shape, at[0], -at[1]), _GRID)


def _region(g):
    return dict(
        bounds_mm=list(g.bounds),
        location_mm=list(g.representative_point().coords[0]),
        geometry_mm=sh.geometry.mapping(g),
    )


def _pair(refs, face, kind, a, b, gap, sources):
    distance = a.distance(b)
    if distance > gap + _GRID / 2:
        return None
    shared = sh.intersection(a, b, grid_size=_GRID)
    if shared.area > 0:
        relation = "overlap"
    elif not shared.is_empty:
        relation = "touch"
    elif distance < gap:
        relation = "insufficient_clearance"
    else:
        return None
    return dict(
        refs=refs,
        face=face,
        kind=kind,
        sources=sources,
        relation=relation,
        area_mm2=round(shared.area, 12),
        distance_mm=round(distance, 9),
        required_mm=gap,
        region=_region(shared if not shared.is_empty else sh.shortest_line(a, b)),
        status="review" if kind == "penetration" or relation == "touch" and not gap else "blocked",
    )


def _compare(groups, gaps):
    findings, minima = [], []
    for (face, kind), rows in sorted(groups.items()):
        if len(rows) < 2:
            continue
        rows.sort(key=lambda row: row[0])
        shapes = [row[1] for row in rows]
        tree = sh.STRtree(shapes)
        minimum = None
        for i, (ref, a) in enumerate(rows):
            # query_nearest(exclusive=True) also omits coincident envelopes,
            # so include every intersecting envelope in the comparison.
            candidates = set(tree.query(a, predicate="dwithin", distance=gaps[kind] + _GRID))
            candidates.update(tree.query_nearest(a, exclusive=True))
            for j in sorted(candidates):
                if i == j:
                    continue
                other, b = rows[j]
                pair = sorted([ref, other])
                value = (a.distance(b), pair)
                if minimum is None or value < minimum:
                    minimum = value
                if i > j:
                    continue
                sources = [face + "." + _KINDS[kind]] * 2
                row = _pair(pair, face, kind, a, b, gaps[kind], sources)
                if row:
                    findings.append(row)
        if minimum is not None:
            minima.append(
                dict(face=face, kind=kind, refs=minimum[1], distance_mm=round(minimum[0], 9))
            )
    return findings, minima


def _penetrations(board, groups, fitted):
    """A THT does not duplicate the entire component on the other face."""
    rows = []
    if board is None:
        return rows
    for (face, kind), bodies in sorted(groups.items()):
        tree = sh.STRtree([g for _, g in bodies])
        for p in board.pads:
            if p.drill_mm <= 0 or (p.plated and p.refdes not in fitted):
                continue
            bore = (
                sh.Polygon(p.drill_outline_mm)
                if p.drill_outline_mm
                else sh.Point(p.x_mm, p.y_mm).buffer(p.drill_mm / 2, quad_segs=32)
            )
            for idx in sorted(tree.query(bore, predicate="intersects")):
                ref, body = bodies[idx]
                if ref != p.refdes:
                    source = f"{'PTH' if p.plated else 'NPTH'}:{p.refdes}.{p.pin}"
                    row = _pair(
                        [p.refdes, ref],
                        face,
                        "penetration",
                        bore,
                        body,
                        0,
                        [source, face + "." + _KINDS[kind]],
                    )
                    if row:
                        rows.append(row)
    return rows


def check_assembly(root, board=None, *, fab_gap=0.0, courtyard_gap=0.0, placement=None):
    """Return auditable same-face collisions and the stroked projection model."""
    gaps = dict(fab=fab_gap, courtyard=courtyard_gap)
    if any(not math.isfinite(v) or v < 0 for v in gaps.values()):
        raise ValueError("assembly gaps must be finite and non-negative")
    fps = [*k._children(root, "footprint"), *k._children(root, "module")]
    identity = Counter(k._footprint_text(fp, "reference") for fp in fps)
    fitted, skipped, unknown, records = set(), [], [], []
    dnp = {c.refdes for c in board.components if c.dnp} if board else set()
    groups, bodies = defaultdict(list), {}
    nonphysical = []
    for i, fp in enumerate(fps):
        ref = k._footprint_text(fp, "reference")
        attrs = k._atoms(k._child(fp, "attr"))
        if "dnp" in attrs or k._child_str(fp, "dnp") == "yes" or ref in dnp:
            skipped.append(dict(ref=ref, reason="DNP", index=i))
            continue
        at = k._numbers(k._child(fp, "at"))
        lands = list(k._children(fp, "pad"))
        probe_only = (
            {"exclude_from_pos_files", "exclude_from_bom"}.issubset(attrs)
            and len(lands) == 1
            and k._child_str(lands[0], "property") == "pad_prop_testpoint"
            and "smd" in k._atoms(lands[0])
            and not any("Paste" in s for s in k._atoms(k._child(lands[0], "layers")))
            and k._child(fp, "model") is None
        )
        layer = k._child_str(fp, "layer")
        valid = bool(ref and identity[ref] == 1 and len(at) >= 2 and layer in {"F.Cu", "B.Cu"})
        if valid:
            fitted.add(ref)
            if placement is not None:
                lock = k._child(fp, "locked")
                placement[ref] = dict(
                    anchor=(at[0], -at[1]),
                    angle=at[2] if len(at) > 2 else 0,
                    locked="locked" in k._atoms(fp)
                    or (lock is not None and k._child_str(fp, "locked") not in ("no", "0")),
                    shapes={},
                )
        for face in ("F", "B"):
            for kind, suffix in _KINDS.items():
                source = face + "." + suffix
                items = [
                    g
                    for g in fp[1:]
                    if k._child_str(g, "layer") == source
                    and (k._head(g) or "").startswith("fp_")
                    and k._head(g) not in {"fp_text", "fp_text_box"}
                ]
                if not items and face != ("B" if layer == "B.Cu" else "F"):
                    continue
                if valid and probe_only and kind == "fab" and not items:
                    nonphysical.append(
                        dict(ref=ref, face=face, reason="bare test contact; no mounted body")
                    )
                    continue
                record = dict(ref=ref, index=i, face=face, kind=kind, source=source)
                try:
                    if not valid:
                        raise ValueError("missing or duplicate reference, placement or side")
                    nominal, ink = _shape(items, kind == "courtyard")
                    body = _placed(nominal, at)
                    if body.is_empty or not body.area:
                        raise ValueError("empty after coordinate transform")
                except (ValueError, sh.errors.GEOSException) as exc:
                    unknown.append(dict(record, reason=str(exc)))
                    continue
                groups[face, kind].append((ref, body))
                if placement is not None:
                    placement[ref]["shapes"][face, kind] = body
                records.append(
                    dict(record, bounds_mm=list(body.bounds), area_mm2=round(body.area, 9))
                )
                if kind == "fab" and layer.startswith(face):
                    bodies[ref] = _placed(ink, at)
    findings, minima = _compare(groups, gaps)
    findings.extend(_penetrations(board, groups, fitted))
    coverage = {}
    for kind in _KINDS:
        checked = sum(r["kind"] == kind for r in records)
        expected = checked + sum(r["kind"] == kind for r in unknown)
        coverage[kind] = dict(
            checked=checked,
            expected=expected,
            fraction=round(checked / expected, 6) if expected else None,
        )
    if not fps:
        unknown.append(dict(reason="no footprint evidence"))
    status = (
        "blocked"
        if any(r["status"] == "blocked" for r in findings)
        else "unchecked"
        if unknown
        else "review"
        if findings
        else "pass"
    )
    return dict(
        status=status,
        footprints=len(fps),
        fitted=len(fitted),
        skipped=skipped,
        no_body=nonphysical,
        coverage=coverage,
        unknown=unknown,
        contours=records,
        findings=findings,
        minimum_gaps=minima,
        required_gaps_mm=gaps,
        arc_error_mm=_ARC_ERROR,
        scope="Nominal contour centre lines, same face, mm Y-up. Explicit reverse outlines "
        "and drill penetrations included. No 3D lead, height or tolerance model.",
    ), bodies
