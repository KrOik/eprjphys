"""Read-only KiCad 6/7/8 `.kicad_pcb` adapter (pure-Python S-expression parser).

KiCad stores board coordinates in millimeters with a Y-down screen convention. All
primitives are normalized here to EprjPhys canonical right-handed Y-up millimeters via
`y_ir = -y_kicad`. Visual counter-clockwise rotation is preserved by that flip, so KiCad
angles carry over unchanged.

Footprint pad positions are stored in footprint-local coordinates (already mirrored for
bottom-side footprints) and are transformed by the footprint position and rotation.
Pad `(at ...)` angles in the file are absolute board orientations.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from shapely import affinity
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import polygonize, unary_union

from eprjphys.adapters.base import DrcReport
from eprjphys.adapters.jlc_eprj3 import (
    _classify_net,
    _rings_to_copper_polygons,
    _tessellate_arc_mm,
    _tessellate_circle_mm,
)
from eprjphys.core.ir import (
    BoardDesignRules,
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    KeepoutRegion,
    Pad,
    Point2D,
    PourRegion,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.net_classification import summarize_unassigned_copper
from eprjphys.core.units import mm_to_m, oz_to_m

if TYPE_CHECKING:
    from eprjphys.patching.models import AdditivePatch

SExpr = str | list["SExpr"]
NetRecorder = Callable[[str], str]

DEFAULT_BOARD_THICKNESS_MM = 1.6
DEFAULT_COPPER_THICKNESS_M = oz_to_m(1.0)
DEFAULT_DIELECTRIC_MATERIAL = "FR4"
DEFAULT_DIELECTRIC_EPS_R = 4.5
_MIN_DIELECTRIC_MM = 0.05
_ARC_CHORD_ERROR_MM = 0.05

_TOKEN_RE = re.compile(r'\s+|\(|\)|"(?:[^"\\]|\\.)*"?|[^\s()"]+')
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}
_INNER_CU_RE = re.compile(r"^In(\d+)\.Cu$")
_DIELECTRIC_TYPES = ("core", "prepreg", "dielectric")


# --------------------------------------------------------------------------------------
# S-expression tokenizer / parser
# --------------------------------------------------------------------------------------


def _unescape(quoted: str) -> str:
    body = quoted[1:-1]
    if "\\" not in body:
        return body
    out: list[str] = []
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            out.append(_ESCAPES.get(nxt, nxt))
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def parse_sexpr(text: str) -> list[SExpr]:
    """Parse S-expression `text` into nested lists of strings (iterative, no recursion).

    Quoted and bare atoms are both returned as `str`; numbers are converted lazily.
    Raises `ValueError` on unbalanced parentheses or unterminated strings.
    """
    stack: list[list[SExpr]] = [[]]
    for match in _TOKEN_RE.finditer(text):
        tok = match.group(0)
        first = tok[0]
        if first.isspace():
            continue
        if tok == "(":
            child: list[SExpr] = []
            stack[-1].append(child)
            stack.append(child)
        elif tok == ")":
            if len(stack) == 1:
                raise ValueError(f"Unbalanced ')' at offset {match.start()}")
            stack.pop()
        elif first == '"':
            if len(tok) < 2 or not tok.endswith('"') or _odd_trailing(tok):
                raise ValueError(f"Unterminated string at offset {match.start()}")
            stack[-1].append(_unescape(tok))
        else:
            stack[-1].append(tok)
    if len(stack) != 1:
        raise ValueError("Unbalanced '(' : S-expression ended before closing all lists")
    return stack[0]


def _odd_trailing(tok: str) -> bool:
    """True if the closing quote of `tok` is itself escaped (odd run of backslashes)."""
    run = 0
    for ch in reversed(tok[:-1]):
        if ch != "\\":
            break
        run += 1
    return run % 2 == 1


def _head(node: SExpr) -> str | None:
    if isinstance(node, list) and node and isinstance(node[0], str):
        return node[0]
    return None


def _children(node: SExpr, name: str) -> list[list[SExpr]]:
    if not isinstance(node, list):
        return []
    return [c for c in node[1:] if isinstance(c, list) and c and c[0] == name]


def _child(node: SExpr, name: str) -> list[SExpr] | None:
    if not isinstance(node, list):
        return None
    for c in node[1:]:
        if isinstance(c, list) and c and c[0] == name:
            return c
    return None


def _atoms(node: SExpr | None) -> list[str]:
    if not isinstance(node, list):
        return []
    return [a for a in node[1:] if isinstance(a, str)]


def _to_float(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        out = float(value)
    except ValueError:
        return None
    return out if math.isfinite(out) else None


def _numbers(node: SExpr | None) -> list[float]:
    return [v for v in (_to_float(a) for a in _atoms(node)) if v is not None]


def _first_number(node: SExpr | None, default: float | None = None) -> float | None:
    nums = _numbers(node)
    return nums[0] if nums else default


def _child_str(node: SExpr, name: str) -> str | None:
    atoms = _atoms(_child(node, name))
    return atoms[0] if atoms else None


# --------------------------------------------------------------------------------------
# Coordinate helpers (KiCad Y-down -> canonical Y-up)
# --------------------------------------------------------------------------------------


def _flip_y(y_kicad: float) -> float:
    return 0.0 - y_kicad  # `0.0 - y` avoids emitting -0.0 for y == 0


def _xy(node: SExpr | None) -> Point2D | None:
    nums = _numbers(node)
    if len(nums) < 2:
        return None
    return (nums[0], _flip_y(nums[1]))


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


def _custom_land(node):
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


# --------------------------------------------------------------------------------------
# Layers & stackup
# --------------------------------------------------------------------------------------


def _copper_sort_key(name: str) -> tuple[int, int]:
    if name == "F.Cu":
        return (0, 0)
    if name == "B.Cu":
        return (2, 0)
    match = _INNER_CU_RE.match(name)
    return (1, int(match.group(1)) if match else 0)


def _parse_layer_table(root: list[SExpr]) -> tuple[dict[int, str], list[str]]:
    layer_id_to_name: dict[int, str] = {}
    copper: list[str] = []
    for entry in (_child(root, "layers") or [])[1:]:
        if not isinstance(entry, list) or len(entry) < 2:
            continue
        lid = _to_float(entry[0]) if isinstance(entry[0], str) else None
        name = entry[1] if isinstance(entry[1], str) else None
        if lid is None or not name:
            continue
        layer_id_to_name[int(lid)] = name
        if name.endswith(".Cu"):
            copper.append(name)
    copper.sort(key=_copper_sort_key)
    return layer_id_to_name, copper


def _expand_layers(names: Iterable[str], copper: Sequence[str]) -> list[str]:
    """Expand KiCad layer wildcards (`*.Cu`, `F&B.Cu`) into ordered unique copper names."""
    out: list[str] = []
    for name in names:
        if name == "*.Cu":
            out.extend(copper)
        elif name == "F&B.Cu":
            out.extend(list(copper[:1]) + list(copper[-1:]))
        elif name in copper:
            out.append(name)
    return list(dict.fromkeys(out))


def _default_stackup(
    copper: Sequence[str],
    layer_ids: dict[str, int],
    board_thickness_mm: float,
) -> list[StackupLayer]:
    n = len(copper)
    cu_mm = DEFAULT_COPPER_THICKNESS_M * 1.0e3
    diel_mm = max((board_thickness_mm - n * cu_mm) / (n - 1), _MIN_DIELECTRIC_MM) if n > 1 else 0.0
    stackup: list[StackupLayer] = []
    index = 1
    for i, name in enumerate(copper):
        stackup.append(
            StackupLayer(
                name=name,
                index=index,
                kind="copper",
                thickness_m=DEFAULT_COPPER_THICKNESS_M,
                assumed=("thickness_m",),
                layer_id=layer_ids.get(name),
            )
        )
        index += 1
        if i + 1 < n:
            stackup.append(
                StackupLayer(
                    name=f"{DEFAULT_DIELECTRIC_MATERIAL}_{i + 1}",
                    index=index,
                    kind="dielectric",
                    assumed=("thickness_m", "permittivity"),
                    thickness_m=mm_to_m(diel_mm),
                    material=DEFAULT_DIELECTRIC_MATERIAL,
                    permittivity=DEFAULT_DIELECTRIC_EPS_R,
                )
            )
            index += 1
    return stackup


def _build_stackup(
    root: list[SExpr],
    copper: Sequence[str],
    layer_ids: dict[str, int],
    board_thickness_mm: float,
    warnings: list[str],
) -> list[StackupLayer]:
    stack_node = _child(_child(root, "setup") or [], "stackup")
    entries = _children(stack_node, "layer") if stack_node is not None else []
    if not entries:
        return _default_stackup(copper, layer_ids, board_thickness_mm)

    stack_cu = [e[1] for e in entries if isinstance(e[1], str) and e[1] in copper]
    if sorted(stack_cu) != sorted(copper):
        warnings.append(
            "KiCad stackup copper layers do not match the board layer table; "
            "using default 1 oz copper / FR4 stackup."
        )
        return _default_stackup(copper, layer_ids, board_thickness_mm)

    n = len(copper)
    n_diel = sum(
        1 for e in entries if (_child_str(e, "type") or "").lower().startswith(_DIELECTRIC_TYPES)
    )
    cu_mm = DEFAULT_COPPER_THICKNESS_M * 1.0e3
    default_diel_mm = max((board_thickness_mm - n * cu_mm) / max(n_diel, 1), _MIN_DIELECTRIC_MM)

    stackup: list[StackupLayer] = []
    index = 1
    seen_cu = 0
    diel_count = 0
    for entry in entries:
        name = entry[1] if isinstance(entry[1], str) else ""
        ltype = (_child_str(entry, "type") or "").lower()
        thick_mm = sum(_first_number(t, 0.0) or 0.0 for t in _children(entry, "thickness"))
        if name in copper:
            seen_cu += 1
            stackup.append(
                StackupLayer(
                    name=name,
                    index=index,
                    kind="copper",
                    thickness_m=mm_to_m(thick_mm) if thick_mm > 0.0 else DEFAULT_COPPER_THICKNESS_M,
                    assumed=() if thick_mm > 0.0 else ("thickness_m",),
                    layer_id=layer_ids.get(name),
                )
            )
            index += 1
        elif ltype.startswith(_DIELECTRIC_TYPES) and 0 < seen_cu < n:
            diel_count += 1
            material = _child_str(entry, "material") or DEFAULT_DIELECTRIC_MATERIAL
            eps = _first_number(_child(entry, "epsilon_r"))
            if not eps:
                warnings.append("Using default permittivity for KiCad dielectric")
            if not thick_mm:
                warnings.append("Using default thickness_m for KiCad dielectric")
            stackup.append(
                StackupLayer(
                    name=f"{material}_{diel_count}",
                    index=index,
                    kind="dielectric",
                    thickness_m=mm_to_m(thick_mm if thick_mm > 0.0 else default_diel_mm),
                    material=material,
                    permittivity=eps if eps and eps > 0.0 else DEFAULT_DIELECTRIC_EPS_R,
                    loss_tangent=_first_number(_child(entry, "loss_tangent")),
                )
            )
            index += 1
    return stackup


# --------------------------------------------------------------------------------------
# Nets
# --------------------------------------------------------------------------------------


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


# --------------------------------------------------------------------------------------
# Outline
# --------------------------------------------------------------------------------------


def _edge_cut_lines(root: list[SExpr], warnings: list[str]) -> list[list[Point2D]]:
    lines: list[list[Point2D]] = []
    for item in root[1:]:
        head = _head(item)
        if head not in ("gr_line", "gr_rect", "gr_poly", "gr_arc", "gr_circle"):
            continue
        layer = _child_str(item, "layer")
        if layer != "Edge.Cuts":
            continue
        start = _xy(_child(item, "start"))
        end = _xy(_child(item, "end"))
        if head == "gr_line" and start and end:
            lines.append([start, end])
        elif head == "gr_rect" and start and end:
            (x0, y0), (x1, y1) = start, end
            lines.append([(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)])
        elif head == "gr_poly":
            ring = _pts_ring(item)
            if len(ring) >= 3:
                lines.append(list(_close(ring)))
        elif head == "gr_arc":
            mid = _xy(_child(item, "mid"))
            if start and mid and end:
                lines.append(_arc_points(start, mid, end))
            else:
                warnings.append("Skipped legacy (pre-KiCad 6) Edge.Cuts gr_arc without 'mid'.")
        elif head == "gr_circle":
            center = _xy(_child(item, "center"))
            if center and end:
                ring = _tessellate_circle_mm(
                    center[0], center[1], math.dist(center, end), _ARC_CHORD_ERROR_MM
                )
                if ring:
                    lines.append(list(ring))
    return lines


def _round_pt(pt: Point2D) -> Point2D:
    return (round(pt[0], 6), round(pt[1], 6))


def _build_outline(root: list[SExpr], warnings: list[str]) -> BoardOutline | None:
    lines = _edge_cut_lines(root, warnings)
    if not lines:
        return None
    strings = [LineString([_round_pt(p) for p in ln]) for ln in lines if len(ln) >= 2]
    faces = list(polygonize(unary_union(strings)))
    if not faces:
        warnings.append("Edge.Cuts graphics do not form a closed board outline.")
        return None
    outer = max(faces, key=lambda f: f.area)
    exterior = tuple((float(x), float(y)) for x, y in outer.exterior.coords)
    cutouts = tuple(tuple((float(x), float(y)) for x, y in ring.coords) for ring in outer.interiors)
    return BoardOutline(exterior_mm=exterior, cutouts_mm=cutouts)


# --------------------------------------------------------------------------------------
# Board assembly
# --------------------------------------------------------------------------------------


def _resolve_source_path(path: Path) -> Path:
    if path.is_dir():
        candidates = sorted(path.glob("*.kicad_pcb"))
        if not candidates:
            raise FileNotFoundError(f"No .kicad_pcb board file found inside directory: {path}")
        return max(candidates, key=lambda p: (p.stat().st_size, p.name))
    if path.suffix.lower() == ".kicad_pro":
        sibling = path.with_suffix(".kicad_pcb")
        if not sibling.is_file():
            raise FileNotFoundError(f"No board file {sibling.name} next to project {path.name}")
        return sibling
    return path


def _pos_rule_mm(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if math.isfinite(val) and val > 0.0 else None


def _project_data(board, root, path):
    import json
    from fnmatch import fnmatchcase

    from eprjphys.core.interface_profiles import parse_net_class
    from eprjphys.core.ir import AssemblyVariantSpec

    project_data: dict = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                project_data = loaded
        except (ValueError, OSError) as exc:
            board.parse_warnings.append(f"Invalid KiCad net settings: {exc}")
    raw_settings = project_data.get("net_settings")
    settings = raw_settings if isinstance(raw_settings, dict) else {}
    classes = {
        c["name"]: c
        for c in (settings.get("classes") or [])
        if isinstance(c, dict) and c.get("name")
    }
    assigned = settings.get("netclass_assignments") or {}
    patterns = settings.get("netclass_patterns") or []
    members = {n: set(c.get("nets") or []) for n, c in classes.items()}
    for net in board.nets:
        names = assigned.get(net) or []
        if isinstance(names, str):
            names = [names]
        if not names:
            names = [
                p["netclass"]
                for p in patterns
                if isinstance(p, dict)
                and p.get("netclass")
                and fnmatchcase(net, p.get("pattern", ""))
            ]
        for n in names:
            members.setdefault(n, set()).add(net)
    for n, ns in sorted(members.items(), key=lambda x: (x[0] == "Default", x[0])):
        if n == "Default":
            ns.update(set(board.nets) - set().union(*members.values()))
        board.net_classes.append(parse_net_class(n, ns, classes.get(n)))

    board_cfg = project_data.get("board")
    design_cfg = board_cfg.get("design_settings") if isinstance(board_cfg, dict) else None
    rules_cfg = design_cfg.get("rules") if isinstance(design_cfg, dict) else None
    if not isinstance(rules_cfg, dict):
        rules_cfg = {}
    default_cls = classes.get("Default") if isinstance(classes.get("Default"), dict) else {}
    default_clearance_mm = _pos_rule_mm(default_cls.get("clearance"))
    default_trace_width_mm = _pos_rule_mm(default_cls.get("track_width"))
    default_via_pad_mm = _pos_rule_mm(default_cls.get("via_diameter"))
    default_via_drill_mm = _pos_rule_mm(default_cls.get("via_drill"))
    min_clearance_mm = _pos_rule_mm(rules_cfg.get("min_clearance"))
    if min_clearance_mm is None:
        min_clearance_mm = default_clearance_mm
    min_trace_width_mm = _pos_rule_mm(rules_cfg.get("min_track_width"))
    if min_trace_width_mm is None:
        min_trace_width_mm = default_trace_width_mm
    min_via_pad_mm = _pos_rule_mm(rules_cfg.get("min_via_diameter"))
    if min_via_pad_mm is None:
        min_via_pad_mm = default_via_pad_mm
    min_via_drill_mm = _pos_rule_mm(rules_cfg.get("min_through_hole_diameter"))
    if min_via_drill_mm is None:
        min_via_drill_mm = default_via_drill_mm
    edge_clearance_mm = _pos_rule_mm(rules_cfg.get("min_copper_edge_clearance"))
    hole_clearance_mm = _pos_rule_mm(rules_cfg.get("min_hole_clearance"))
    min_annular_ring_mm = _pos_rule_mm(rules_cfg.get("min_via_annular_width"))
    if any(
        val is not None
        for val in (
            min_via_drill_mm,
            default_via_drill_mm,
            min_via_pad_mm,
            default_via_pad_mm,
            min_clearance_mm,
            hole_clearance_mm,
            min_trace_width_mm,
            default_trace_width_mm,
            edge_clearance_mm,
            min_annular_ring_mm,
        )
    ):
        board.design_rules = BoardDesignRules(
            min_via_drill_mm=min_via_drill_mm,
            default_via_drill_mm=default_via_drill_mm,
            min_via_pad_mm=min_via_pad_mm,
            default_via_pad_mm=default_via_pad_mm,
            min_clearance_mm=min_clearance_mm,
            hole_clearance_mm=hole_clearance_mm,
            min_trace_width_mm=min_trace_width_mm,
            default_trace_width_mm=default_trace_width_mm,
            source="kicad_pro",
            edge_clearance_mm=edge_clearance_mm,
            min_annular_ring_mm=min_annular_ring_mm,
        )
    variants = {}
    for node in [root, *_children(root, "footprint")]:
        ref = _footprint_text(node, "reference")
        for v in [
            *_children(node, "variant"),
            *_children(_child(node, "variants") or [], "variant"),
        ]:
            name = _child_str(v, "name") or next(iter(_atoms(v)), "")
            if not name:
                continue
            dnp, fitted, fields = variants.setdefault(name, ([], [], {}))
            if not ref:
                continue
            if _child(v, "dnp"):
                (dnp if _child_str(v, "dnp") != "no" else fitted).append(ref)
            fields[ref] = {
                _child_str(f, "name"): _child_str(f, "value") or ""
                for f in _children(v, "field")
                if _child_str(f, "name")
            }
    board.variants = [
        AssemblyVariantSpec(name, tuple(a), tuple(b), fields)
        for name, (a, b, fields) in sorted(variants.items())
    ]


def _schematic_fields(board: BoardGeometry, path: Path) -> None:
    """Read only the matched local sheet; never follow embedded paths or infer PCB nets."""
    from dataclasses import replace

    from .device_fields import _device_attributes

    if not path.is_file():
        return
    try:
        parsed = parse_sexpr(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        board.parse_warnings.append("Cannot read optional KiCad schematic; using PCB properties.")
        return
    root = next((n for n in parsed if _head(n) == "kicad_sch"), [])
    libs = {
        s[1]: s
        for s in _children(_child(root, "lib_symbols") or [], "symbol")
        if len(s) > 1 and isinstance(s[1], str)
    }
    parts = {c.refdes: c for c in board.components}
    for symbol in _children(root, "symbol"):
        props = {a[0]: a[1] for p in _children(symbol, "property") if len(a := _atoms(p)) >= 2}
        ref = props.get("Reference")
        comp = parts.get(ref)
        if not comp:
            continue
        # A stale schematic must not overwrite a changed PCB part.
        attrs = _device_attributes(props)
        pcb = _device_attributes(comp.attributes)
        if any(
            pcb.get(k) and attrs.get(k) and pcb[k] != attrs[k]
            for k in ("model", "supplier_part", "value")
        ):
            continue
        key = _child_str(symbol, "lib_id") or ""
        lib = libs.get(key, [])
        unit = _child_str(symbol, "unit") or "1"
        names, types = {}, {}
        for sub in [lib, *_children(lib, "symbol")]:
            tag = next(iter(_atoms(sub)), "")
            match = re.search(r"_(\d+)_\d+$", tag)
            if match and match[1] not in {"0", unit}:
                continue
            for pin in _children(sub, "pin"):
                number = _child_str(pin, "number")
                if number:
                    names[number] = _child_str(pin, "name") or ""
                    types[number] = next(iter(_atoms(pin)), "unspecified")
        parts[ref] = replace(
            comp,
            value=comp.value or attrs.get("value", ""),
            attributes={**attrs, **pcb, **comp.attributes},
            pin_functions=names | comp.pin_functions,
            pin_types=types | comp.pin_types,
            dnp=comp.dnp or _child_str(symbol, "dnp") == "yes",
        )
    board.components = [parts[comp.refdes] for comp in board.components]


def load_kicad_board(path: Path | str, *, variant: str | None = None) -> BoardGeometry:
    """Load a KiCad 6/7/8 `.kicad_pcb` (or `.kicad_pro` / project dir) as `BoardGeometry`."""
    target = Path(path)
    if not target.exists():
        raise FileNotFoundError(f"KiCad board path does not exist: {target}")
    source = _resolve_source_path(target)
    from eprjphys.core.vault_crypto import open_board_stream

    with open_board_stream(source) as stream:
        text = stream.read().decode("utf-8", errors="replace")
    parsed = parse_sexpr(text)
    root = next((n for n in parsed if _head(n) == "kicad_pcb"), None)
    if not isinstance(root, list):
        raise ValueError(f"{source.name} is not a KiCad board: missing (kicad_pcb ...) root")
    board = _assemble_kicad_board(root, name=source.stem)
    _schematic_fields(board, source.with_suffix(".kicad_sch"))
    _project_data(board, root, source.with_suffix(".kicad_pro"))
    return board.assembly(variant) if variant else board


def _assemble_kicad_board(root: list[SExpr], *, name: str) -> BoardGeometry:
    warnings: list[str] = []
    layer_id_to_name, copper = _parse_layer_table(root)
    if not copper:
        copper = ["F.Cu", "B.Cu"]
        warnings.append("KiCad layer table missing copper layers; assuming F.Cu/B.Cu.")
    layer_ids = {n: lid for lid, n in layer_id_to_name.items()}
    copper_set = set(copper)
    top_cu, bot_cu = copper[0], copper[-1]

    thickness = _first_number(_child(_child(root, "general") or [], "thickness"))
    board_thickness_mm = thickness if thickness and thickness > 0.0 else DEFAULT_BOARD_THICKNESS_MM
    stackup = _build_stackup(root, copper, layer_ids, board_thickness_mm, warnings)

    net_table: dict[str, str] = {}
    net_names: set[str] = set()
    for net_node in _children(root, "net"):
        atoms = _atoms(net_node)
        if len(atoms) >= 2:
            net_table[atoms[0]] = atoms[1]
            if atoms[1]:
                net_names.add(atoms[1])

    def note_net(n: str) -> str:
        if n:
            net_names.add(n)
        return n

    traces: list[TraceSegment] = []
    vias: list[Via] = []
    pads: list[Pad] = []
    components: list[Component] = []
    polygons: list[CopperPolygon] = []
    pours: list[PourRegion] = []
    keepouts: list[KeepoutRegion] = []
    next_arc_id = 1

    for item in root[1:]:
        if not isinstance(item, list):
            continue
        head = _head(item)
        if head in ("segment", "arc"):
            layer = _child_str(item, "layer")
            if layer is None or layer not in copper_set:
                continue
            width = _first_number(_child(item, "width"), 0.0) or 0.0
            net = note_net(_net_name(_child(item, "net"), net_table))
            start = _xy(_child(item, "start"))
            end = _xy(_child(item, "end"))
            if start is None or end is None:
                continue
            seg_width = max(width, 1.0e-4)
            if head == "arc":
                mid = _xy(_child(item, "mid"))
                if mid is None:
                    warnings.append(
                        f"KiCad arc on layer {layer!r} (net {net!r}) missing 'mid'; "
                        "falling back to straight chord."
                    )
                    pts = [start, end]
                    arc_len: float | None = None
                else:
                    pts, arc_len = _arc_geometry(start, mid, end, error_mm=0.001)
                chords = [
                    (a, b) for a, b in zip(pts, pts[1:], strict=False) if math.dist(a, b) > 1.0e-9
                ]
                if chords:
                    aid = next_arc_id
                    next_arc_id += 1
                    per_chord_len = (arc_len / len(chords)) if arc_len is not None else None
                    for a, b in chords:
                        traces.append(
                            TraceSegment(
                                net=net,
                                layer=layer,
                                start_mm=a,
                                end_mm=b,
                                width_mm=seg_width,
                                editable=False,
                                is_arc=True,
                                arc_id=aid,
                                arc_mid_mm=mid,
                                arc_length_mm=per_chord_len,
                            )
                        )
            else:
                if math.dist(start, end) > 1.0e-9:
                    traces.append(
                        TraceSegment(
                            net=net,
                            layer=layer,
                            start_mm=start,
                            end_mm=end,
                            width_mm=seg_width,
                        )
                    )
        elif head == "via":
            at = _xy(_child(item, "at"))
            if at is None:
                continue
            pad_mm = _first_number(_child(item, "size"), 0.6) or 0.6
            drill_mm = _first_number(_child(item, "drill"), 0.3) or 0.3
            via_layers = [n for n in _atoms(_child(item, "layers")) if n in copper_set]
            start_layer = via_layers[0] if via_layers else top_cu
            end_layer = via_layers[-1] if len(via_layers) >= 2 else bot_cu
            vias.append(
                Via(
                    net=note_net(_net_name(_child(item, "net"), net_table)),
                    x_mm=at[0],
                    y_mm=at[1],
                    drill_mm=max(drill_mm, 1.0e-3),
                    pad_mm=max(pad_mm, drill_mm),
                    start_layer=start_layer,
                    end_layer=end_layer,
                )
            )
        elif head in ("footprint", "module"):
            _parse_footprint(
                item,
                copper=copper,
                net_table=net_table,
                note_net=note_net,
                components=components,
                pads=pads,
                vias=vias,
                index=len(components),
            )
        elif head == "zone":
            _parse_zone(
                item,
                copper=copper,
                net_table=net_table,
                note_net=note_net,
                polygons=polygons,
                pours=pours,
                keepouts=keepouts,
                index=len(pours) + len(keepouts),
                warnings=warnings,
            )

    outline = _build_outline(root, warnings)
    nets = {n: _classify_net(n, net_names) for n in sorted(net_names)}

    board = BoardGeometry(
        name=name,
        source_eda="kicad",
        stackup=stackup,
        nets=nets,
        polygons=polygons,
        traces=traces,
        vias=vias,
        pads=pads,
        keepouts=keepouts,
        components=components,
        outline=outline,
        pours=pours,
        layer_id_to_name=layer_id_to_name,
        parse_warnings=warnings,
    )
    summary = summarize_unassigned_copper(board)
    if summary.is_mostly_unassigned:
        board.parse_warnings.append(summary.warning)
    return board


def _footprint_text(fp: list[SExpr], kind: str) -> str:
    """Return the Reference/Value from KiCad 8 `property` or KiCad 6/7 `fp_text`."""
    prop_key = "Reference" if kind == "reference" else "Value"
    for prop in _children(fp, "property"):
        atoms = _atoms(prop)
        if len(atoms) >= 2 and atoms[0] == prop_key:
            return atoms[1]
    for text in _children(fp, "fp_text"):
        atoms = _atoms(text)
        if len(atoms) >= 2 and atoms[0] == kind:
            return atoms[1]
    return ""


def _land_outline(x, y, w, h, angle, radius):
    """A rounded rectangle, including the limiting capsule and circle cases."""
    a, b = max(0.0, w / 2 - radius), max(0.0, h / 2 - radius)
    if not a and not b:
        core = Point(0, 0)
    elif not a or not b:
        core = LineString([(-a, -b), (a, b)])
    else:
        core = box(-a, -b, a, b)
    shape = core.buffer(radius, quad_segs=32) if radius else core
    shape = affinity.rotate(shape, angle, origin=(0, 0))
    return tuple(affinity.translate(shape, x, y).exterior.coords)


def _parse_footprint(
    fp: list[SExpr],
    *,
    copper: Sequence[str],
    net_table: dict[str, str],
    note_net: NetRecorder,
    components: list[Component],
    pads: list[Pad],
    vias: list[Via],
    index: int,
) -> None:
    at_nums = _numbers(_child(fp, "at"))
    fx = at_nums[0] if len(at_nums) >= 1 else 0.0
    fy_kicad = at_nums[1] if len(at_nums) >= 2 else 0.0
    f_rot = at_nums[2] if len(at_nums) >= 3 else 0.0
    fp_layer = _child_str(fp, "layer") or copper[0]
    on_bottom = fp_layer.startswith("B.")
    side_cu = copper[-1] if on_bottom else copper[0]

    lib_id = fp[1] if len(fp) > 1 and isinstance(fp[1], str) else ""
    refdes = _footprint_text(fp, "reference") or f"FP{index + 1}"
    uuid = _child_str(fp, "uuid") or _child_str(fp, "tstamp") or f"fp_{index}"

    def pin_metadata(key):
        return {
            a[0]: value
            for pad in _children(fp, "pad")
            if (a := _atoms(pad)) and (value := _child_str(pad, key))
        }

    components.append(
        Component(
            pin_functions=pin_metadata("pinfunction"),
            pin_types=pin_metadata("pintype"),
            refdes=refdes,
            component_id=uuid,
            layer=side_cu,
            x_mm=fx,
            y_mm=_flip_y(fy_kicad),
            angle_deg=f_rot,
            footprint=lib_id,
            value=_footprint_text(fp, "value"),
            attributes={a[0]: a[1] for p in _children(fp, "property") if len(a := _atoms(p)) >= 2},
            dnp="dnp" in _atoms(_child(fp, "attr")) or _child_str(fp, "dnp") == "yes",
        )
    )

    for pad_node in _children(fp, "pad"):
        atoms = _atoms(pad_node)
        pin = atoms[0] if atoms else ""
        pad_type = atoms[1] if len(atoms) >= 2 else "smd"
        p_at = _numbers(_child(pad_node, "at"))
        px = p_at[0] if len(p_at) >= 1 else 0.0
        py = p_at[1] if len(p_at) >= 2 else 0.0
        # KiCad 6-8 write the pad's *absolute* board orientation (footprint rotation
        # included) and omit it when zero.
        p_rot = p_at[2] if len(p_at) >= 3 else 0.0
        dx, dy = _rotate_local(px, py, f_rot)
        x_mm = fx + dx
        y_mm = _flip_y(fy_kicad + dy)

        size = _numbers(_child(pad_node, "size"))
        w = size[0] if size else 0.0
        h = size[1] if len(size) >= 2 else w
        rad = math.radians(p_rot)
        bw = abs(w * math.cos(rad)) + abs(h * math.sin(rad))
        bh = abs(w * math.sin(rad)) + abs(h * math.cos(rad))

        drill = _child(pad_node, "drill")
        drill_nums = _numbers(drill)
        drill_mm = min(drill_nums[:2]) if drill_nums else 0.0
        pad_cu = _expand_layers(_atoms(_child(pad_node, "layers")), copper)
        plated = pad_type != "np_thru_hole"
        if pad_type == "thru_hole" or len(pad_cu) > 1:
            layer = side_cu
        elif pad_cu:
            layer = pad_cu[0]
        else:
            layer = side_cu
        net = note_net(_net_name(_child(pad_node, "net"), net_table))

        # Keep the historical AABB fields for indexing. Geometry consumers use
        # the actual absolute pad angle and outline, never a rotated AABB.
        shape = atoms[2] if len(atoms) >= 3 else ""
        land = ()
        slot = ()
        if w > 0 and h > 0 and shape in {"rect", "circle", "oval", "roundrect"}:
            ratio = _first_number(_child(pad_node, "roundrect_rratio"), 0) or 0
            if shape in {"circle", "oval"}:
                ratio = 0.5
            if shape == "rect":
                ratio = 0
            offset = _numbers(_child(drill or [], "offset"))
            ox, oy = _rotate_local(*offset[:2], p_rot) if len(offset) >= 2 else (0, 0)
            radius = min(w, h) * max(0, min(0.5, ratio))
            if radius or ox or oy or p_rot % 90:
                ring = _land_outline(x_mm + ox, y_mm - oy, w, h, p_rot, radius)
                land = (CopperPolygon(net, layer, ring),)
        if shape == "custom" and (local := _custom_land(pad_node)) is not None:
            world = affinity.translate(affinity.rotate(local, p_rot, origin=(0, 0)), x_mm, y_mm)
            land = (
                CopperPolygon(
                    net,
                    layer,
                    tuple(world.exterior.coords),
                    tuple(tuple(r.coords) for r in world.interiors),
                ),
            )
            x0, y0, x1, y1 = world.bounds
            bw, bh = x1 - x0, y1 - y0
        if len(drill_nums) >= 2 and drill_mm > 0:
            slot = _land_outline(x_mm, y_mm, *drill_nums[:2], p_rot, drill_mm / 2)
        pads.append(
            Pad(
                refdes=refdes,
                pin=pin,
                net=net,
                layer=layer,
                x_mm=x_mm,
                y_mm=y_mm,
                width_mm=max(bw, 1.0e-3),
                height_mm=max(bh, 1.0e-3),
                drill_mm=drill_mm,
                plated=plated,
                copper_polygons=land,
                drill_outline_mm=slot,
            )
        )
        if pad_type == "thru_hole" and plated and net and len(copper) >= 2:
            eff_drill = max(drill_mm, 0.2)
            vias.append(
                Via(
                    net=net,
                    x_mm=x_mm,
                    y_mm=y_mm,
                    drill_mm=eff_drill,
                    pad_mm=max(bw, bh, eff_drill + 0.2),
                    start_layer=copper[0],
                    end_layer=copper[-1],
                    is_tht_pad=True,
                )
            )


def _zone_layers(zone: list[SExpr], copper: Sequence[str]) -> list[str]:
    names = _atoms(_child(zone, "layers")) or _atoms(_child(zone, "layer"))
    return _expand_layers(names, copper)


def _parse_zone(
    zone: list[SExpr],
    *,
    copper: Sequence[str],
    net_table: dict[str, str],
    note_net: NetRecorder,
    polygons: list[CopperPolygon],
    pours: list[PourRegion],
    keepouts: list[KeepoutRegion],
    index: int,
    warnings: list[str],
) -> None:
    layers = _zone_layers(zone, copper)
    outline = _pts_ring(_child(zone, "polygon"))
    zone_name = _child_str(zone, "name") or ""
    keepout = _child(zone, "keepout")

    if keepout is not None:
        prohibit = tuple(
            str(rule[0]).upper()
            for rule in keepout[1:]
            if isinstance(rule, list) and len(rule) >= 2 and rule[1] == "not_allowed"
        )
        if len(outline) >= 3:
            for layer in layers:
                keepouts.append(
                    KeepoutRegion(
                        layer=layer,
                        exterior_mm=_close(outline),
                        reason=f"keepout:{zone_name}" if zone_name else "keepout",
                        prohibit_types=prohibit,
                    )
                )
        return

    net = _child_str(zone, "net_name") or _net_name(_child(zone, "net"), net_table)
    note_net(net)
    zone_id = _child_str(zone, "uuid") or _child_str(zone, "tstamp") or f"zone_{index}"
    priority = int(_first_number(_child(zone, "priority"), 0.0) or 0)
    if len(outline) >= 3:
        for layer in layers:
            pours.append(
                PourRegion(
                    pour_id=zone_id if len(layers) == 1 else f"{zone_id}:{layer}",
                    net=net,
                    layer=layer,
                    exterior_mm=_close(outline),
                    name=zone_name,
                    order=priority,
                )
            )

    fills = _children(zone, "filled_polygon")
    if not fills and layers:
        warnings.append(
            f"Zone {zone_id!r} (net={net!r}) has no filled_polygon; treated as unfilled "
            "(re-run zone fill in KiCad for copper-accurate results)."
        )
    for fill in fills:
        fill_layer = _child_str(fill, "layer") or (layers[0] if layers else "")
        if fill_layer not in copper:
            continue
        ring = _pts_ring(fill)
        if len(ring) >= 3:
            polygons.extend(_rings_to_copper_polygons([_close(ring)], net=net, layer=fill_layer))


class KicadBoardAdapter:
    """Read-only `BoardAdapter` for KiCad `.kicad_pcb` boards."""

    def load_board(self, project_path: Path) -> BoardGeometry:
        return load_kicad_board(project_path)

    def apply_patch(self, patch: AdditivePatch) -> None:
        raise NotImplementedError("KicadBoardAdapter is read-only")

    def rollback_patch(self, patch: AdditivePatch) -> None:
        raise NotImplementedError("KicadBoardAdapter is read-only")

    def run_drc(self) -> DrcReport:
        raise NotImplementedError("KicadBoardAdapter is read-only")
