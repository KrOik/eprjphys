"""Nominal KiCad footprint envelopes, independent of native DRC preferences."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from pathlib import Path

import shapely as sh
from shapely import affinity

from eprjphys.formats import kicad_geometry as k

# KiCad stores integer nanometres. Do not close gaps with a fabrication tolerance.
_GRID = 1e-6
_ARC_ERROR = 0.0001
_KINDS = {"fab": "Fab", "courtyard": "CrtYd"}
_FALLBACK_REASONS = frozenset(
    {
        "missing contour",
        "unclosed contour fragments",
        "open or self-intersecting contour",
    }
)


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


def _pad_union(fp, at, face):
    """Exact same-face physical pad union (including THT/NPTH). None if empty or unsupported."""
    fx = at[0]
    fy_kicad = at[1]
    f_rot = at[2] if len(at) >= 3 else 0.0
    shapes = []
    for pad_node in k._children(fp, "pad"):
        atoms = k._atoms(pad_node)
        pad_type = atoms[1] if len(atoms) >= 2 else "smd"
        shape = atoms[2] if len(atoms) >= 3 else ""
        pad_layers = set(k._atoms(k._child(pad_node, "layers")))
        is_tht = pad_type in {"thru_hole", "np_thru_hole"}
        if not is_tht and not (pad_layers & {f"{face}.Cu", "*.Cu", "F&B.Cu"}):
            continue
        p_at = k._numbers(k._child(pad_node, "at"))
        px = p_at[0] if len(p_at) >= 1 else 0.0
        py = p_at[1] if len(p_at) >= 2 else 0.0
        p_rot = p_at[2] if len(p_at) >= 3 else 0.0
        dx, dy = k._rotate_local(px, py, f_rot)
        x_mm = fx + dx
        y_mm = k._flip_y(fy_kicad + dy)
        size = k._numbers(k._child(pad_node, "size"))
        w = size[0] if size else 0.0
        h = size[1] if len(size) >= 2 else w
        drill = k._child(pad_node, "drill")
        drill_nums = k._numbers(drill)
        drill_mm = min(drill_nums[:2]) if drill_nums else 0.0
        if shape in {"rect", "circle", "oval", "roundrect"} and w > 0 and h > 0:
            ratio = k._first_number(k._child(pad_node, "roundrect_rratio"), 0) or 0
            if shape in {"circle", "oval"}:
                ratio = 0.5
            elif shape == "rect":
                ratio = 0.0
            offset = k._numbers(k._child(drill or [], "offset"))
            ox, oy = k._rotate_local(*offset[:2], p_rot) if len(offset) >= 2 else (0.0, 0.0)
            radius = min(w, h) * max(0.0, min(0.5, ratio))
            poly = sh.Polygon(k._land_outline(x_mm + ox, y_mm - oy, w, h, p_rot, radius))
        elif shape == "trapezoid" and w > 0 and h > 0:
            delta = k._numbers(k._child(pad_node, "rect_delta"))
            ddx = delta[0] if len(delta) >= 1 else 0.0
            ddy = delta[1] if len(delta) >= 2 else 0.0
            local = sh.Polygon(
                [
                    (-w / 2 - ddy / 2, h / 2 + ddx / 2),
                    (w / 2 + ddy / 2, h / 2 - ddx / 2),
                    (w / 2 - ddy / 2, -h / 2 + ddx / 2),
                    (-w / 2 + ddy / 2, -h / 2 - ddx / 2),
                ]
            )
            if not local.is_valid or local.area <= 0:
                return None
            poly = affinity.translate(affinity.rotate(local, p_rot, origin=(0, 0)), x_mm, y_mm)
        elif shape == "custom":
            local = k._custom_land(pad_node)
            if local is None:
                return None
            poly = affinity.translate(affinity.rotate(local, p_rot, origin=(0, 0)), x_mm, y_mm)
        elif pad_type == "np_thru_hole" and drill_mm > 0:
            if len(drill_nums) >= 2:
                poly = sh.Polygon(
                    k._land_outline(x_mm, y_mm, drill_nums[0], drill_nums[1], p_rot, drill_mm / 2)
                )
            else:
                poly = sh.Point(x_mm, y_mm).buffer(drill_mm / 2, quad_segs=32)
        else:
            return None
        if not poly.is_valid or poly.is_empty or poly.area <= 0:
            return None
        shapes.append(sh.set_precision(poly, _GRID))
    if not shapes:
        return None
    union = sh.set_precision(sh.union_all(shapes), _GRID)
    return union if (not union.is_empty and union.area > 0) else None


def _layer_strokes(fp, at, layer_name):
    strokes = []
    for g in fp[1:]:
        if (
            k._child_str(g, "layer") != layer_name
            or not (k._head(g) or "").startswith("fp_")
            or k._head(g) in {"fp_text", "fp_text_box"}
        ):
            continue
        try:
            line = _outline(g)
            if not line.is_empty and line.is_simple:
                strokes.append(_placed(line, at))
        except (ValueError, sh.errors.GEOSException):
            continue
    return strokes


def _ordered_sources(ref, src_ref, other, src_other):
    return [src_ref, src_other] if ref <= other else [src_other, src_ref]


def _screen_fallbacks(valid_fps, groups, unknown, gaps):
    """Conservative two-level screening for missing/unclosed legacy contours."""
    nominal_by_ref = {key: dict(rows) for key, rows in groups.items()}
    pad_unions = {"F": {}, "B": {}}
    for ref, info in valid_fps.items():
        for face in ("F", "B"):
            pu = _pad_union(info["fp"], info["at"], face)
            if pu is not None:
                pad_unions[face][ref] = pu

    candidates = defaultdict(list)
    for row in unknown:
        ref = row.get("ref")
        face = row.get("face")
        if (
            ref in valid_fps
            and face in ("F", "B")
            and row.get("reason") in _FALLBACK_REASONS
            and ref in pad_unions[face]
        ):
            candidates[face, ref].append(row)

    proxy_info = {"F": {}, "B": {}}
    for (face, ref), u_rows in sorted(candidates.items()):
        info = valid_fps[ref]
        pu = pad_unions[face][ref]
        parts = [pu]
        tags = ["pads"]
        missing_kinds = {r["kind"] for r in u_rows}
        if "fab" not in missing_kinds and ref in nominal_by_ref.get((face, "fab"), {}):
            parts.append(nominal_by_ref[face, "fab"][ref])
            tags.append(f"{face}.Fab")
        if "courtyard" not in missing_kinds and ref in nominal_by_ref.get((face, "courtyard"), {}):
            parts.append(nominal_by_ref[face, "courtyard"][ref])
            tags.append(f"{face}.CrtYd")
        for r in sorted(u_rows, key=lambda x: x["kind"]):
            if r["reason"] != "missing contour":
                strokes = _layer_strokes(info["fp"], info["at"], r["source"])
                if strokes:
                    parts.extend(strokes)
                    tags.append(f"{r['source']}_strokes")
        silk_layer = f"{face}.SilkS"
        silk = _layer_strokes(info["fp"], info["at"], silk_layer)
        if silk:
            parts.extend(silk)
            tags.append(silk_layer)
        hull = sh.set_precision(sh.convex_hull(sh.GeometryCollection(parts)), _GRID)
        if hull.is_empty or hull.area <= 0:
            continue
        proxy_info[face][ref] = dict(
            pad_union=pu,
            proxy_hull=hull,
            proxy_source="+".join(tags),
            bare_non_pnp=info["bare_non_pnp"],
            rows=u_rows,
        )

    findings = []
    seen = set()
    rank_rel = {"overlap": 0, "touch": 1, "insufficient_clearance": 2}
    for face in ("F", "B"):
        if not proxy_info[face]:
            continue
        fab_map = nominal_by_ref.get((face, "fab"), {})
        crt_map = nominal_by_ref.get((face, "courtyard"), {})
        pad_map = pad_unions[face]
        all_refs = sorted(set(fab_map) | set(crt_map) | set(pad_map) | set(proxy_info[face]))
        for ref, entry in sorted(proxy_info[face].items()):
            pu = entry["pad_union"]
            hull = entry["proxy_hull"]
            psrc = entry["proxy_source"]
            pad_blocked = False
            nearest_ref = None
            nearest_gap = None
            for other in all_refs:
                if other == ref:
                    continue
                pair = sorted([ref, other])
                # Level 1: physical pad_union vs other nominal Fab or pad_union -> blocked
                best_hard = None
                for t_src, t_geom in (
                    (f"{face}.Fab", fab_map.get(other)),
                    (f"{face}.pads", pad_map.get(other)),
                ):
                    if t_geom is None:
                        continue
                    shared = sh.intersection(pu, t_geom, grid_size=_GRID)
                    if shared.area > 0:
                        cand = (shared.area, t_src == f"{face}.Fab", t_src, shared)
                        if best_hard is None or cand[:2] > best_hard[:2]:
                            best_hard = cand
                if best_hard is not None:
                    pad_blocked = True
                    key = (tuple(pair), face, "fallback_fab")
                    if key not in seen:
                        seen.add(key)
                        _, _, t_src, shared = best_hard
                        findings.append(
                            dict(
                                refs=pair,
                                face=face,
                                kind="fallback_fab",
                                sources=_ordered_sources(ref, f"{face}.pads", other, t_src),
                                relation="overlap",
                                area_mm2=round(shared.area, 12),
                                distance_mm=0.0,
                                required_mm=gaps["fab"],
                                region=_region(shared),
                                status="blocked",
                            )
                        )
                # Level 2: proxy_hull vs other Fab / CrtYd / proxy_hull -> review
                targets = []
                if other in crt_map:
                    targets.append((f"{face}.CrtYd", crt_map[other], gaps["courtyard"]))
                if other in fab_map:
                    targets.append((f"{face}.Fab", fab_map[other], gaps["fab"]))
                if other in proxy_info[face]:
                    targets.append(
                        (
                            proxy_info[face][other]["proxy_source"],
                            proxy_info[face][other]["proxy_hull"],
                            max(gaps["fab"], gaps["courtyard"]),
                        )
                    )
                if not targets and other in pad_map:
                    targets.append((f"{face}.pads", pad_map[other], gaps["fab"]))
                best_env = None
                for t_src, t_geom, req_gap in targets:
                    d = hull.distance(t_geom)
                    if nearest_gap is None or d < nearest_gap:
                        nearest_gap, nearest_ref = d, other
                    row = _pair(
                        pair,
                        face,
                        "fallback_courtyard",
                        hull,
                        t_geom,
                        req_gap,
                        _ordered_sources(ref, psrc, other, t_src),
                    )
                    if row is not None:
                        row["status"] = "review"
                        score = (
                            rank_rel.get(row["relation"], 9),
                            -row["area_mm2"],
                            row["distance_mm"],
                        )
                        if best_env is None or score < best_env[0]:
                            best_env = (score, row)
                if best_env is not None:
                    key = (tuple(pair), face, "fallback_courtyard")
                    if key not in seen:
                        seen.add(key)
                        findings.append(best_env[1])
            fb = dict(
                status="blocked" if pad_blocked else "review",
                proxy_source=psrc,
                bounds_mm=list(hull.bounds),
                nearest_ref=nearest_ref,
                nearest_gap_mm=round(nearest_gap, 9) if nearest_gap is not None else None,
                bare_non_pnp=entry["bare_non_pnp"],
            )
            for u in entry["rows"]:
                u["fallback"] = dict(fb)
    return findings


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
    valid_fps = {}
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
        bare_non_pnp = (
            "exclude_from_pos_files" in attrs
            and len(lands) == 1
            and "smd" in k._atoms(lands[0])
            and k._child(fp, "model") is None
        )
        layer = k._child_str(fp, "layer")
        valid = bool(ref and identity[ref] == 1 and len(at) >= 2 and layer in {"F.Cu", "B.Cu"})
        if valid:
            fitted.add(ref)
            valid_fps[ref] = dict(fp=fp, at=at, layer=layer, bare_non_pnp=bare_non_pnp)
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
    findings.extend(_screen_fallbacks(valid_fps, groups, unknown, gaps))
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
    has_blocked = any(r["status"] == "blocked" for r in findings) or any(
        isinstance(u, dict) and (u.get("fallback") or {}).get("status") == "blocked"
        for u in unknown
    )
    has_unchecked = any(
        not (isinstance(u, dict) and (u.get("fallback") or {}).get("status") == "review")
        for u in unknown
    )
    has_review = any(r["status"] == "review" for r in findings) or any(
        isinstance(u, dict) and (u.get("fallback") or {}).get("status") == "review"
        for u in unknown
    )
    status = (
        "blocked"
        if has_blocked
        else "unchecked"
        if has_unchecked
        else "review"
        if has_review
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
