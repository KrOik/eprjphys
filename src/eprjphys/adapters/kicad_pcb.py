"""Read-only KiCad 6/7/8/9+ `.kicad_pcb` adapter (pure-Python S-expression parser).

KiCad stores board coordinates in millimeters with a Y-down screen convention. All
primitives are normalized here to EprjPhys canonical right-handed Y-up millimeters via
`y_ir = -y_kicad`. Visual counter-clockwise rotation is preserved by that flip, so KiCad
angles carry over unchanged.

Footprint pad positions are stored in footprint-local coordinates (already mirrored for
bottom-side footprints) and are transformed by the footprint position and rotation.
Pad `(at ...)` angles in the file are absolute board orientations.

S-expression parsing lives in `eprjphys.formats.kicad_sexpr` and `.kicad_pro`/`.kicad_sch` sidecar
loading lives in `kicad_project.py`; all historical helpers remain importable here.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from shapely import affinity
from shapely.errors import ShapelyError
from shapely.geometry import LineString
from shapely.ops import polygonize, unary_union

from eprjphys.adapters.base import DrcReport
from eprjphys.adapters.copper_contours import (
    _classify_net,
    _rings_to_copper_polygons,
    _tessellate_circle_mm,
)
from eprjphys.adapters.format_errors import describe_error
from eprjphys.adapters.kicad_project import (
    _footprint_text,
    _pos_rule_mm,
    _project_data,
    _resolve_source_path,
    _schematic_fields,
)
from eprjphys.core.arc_geometry import tessellate_arc_mm as _tessellate_arc_mm  # noqa: F401
from eprjphys.core.ir import (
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
from eprjphys.core.stackup_presets import ALUMINUM_BASE_K_W_PER_MK, infer_substrate_thermal_k
from eprjphys.core.units import mm_to_m, oz_to_m
from eprjphys.formats.kicad_geometry import (
    ARC_CHORD_ERROR_MM as _ARC_CHORD_ERROR_MM,
)
from eprjphys.formats.kicad_geometry import (  # noqa: F401
    LAND_QUAD_SEGS as _LAND_QUAD_SEGS,
)
from eprjphys.formats.kicad_geometry import (
    arc_geometry as _arc_geometry,
)
from eprjphys.formats.kicad_geometry import (
    arc_points as _arc_points,
)
from eprjphys.formats.kicad_geometry import (
    close_ring as _close,
)
from eprjphys.formats.kicad_geometry import (
    custom_land as _custom_land,
)
from eprjphys.formats.kicad_geometry import (
    flip_y as _flip_y,
)
from eprjphys.formats.kicad_geometry import (
    land_outline as _land_outline,
)
from eprjphys.formats.kicad_geometry import (
    net_name as _net_name,
)
from eprjphys.formats.kicad_geometry import (
    pts_ring as _pts_ring,
)
from eprjphys.formats.kicad_geometry import (
    rotate_local as _rotate_local,
)
from eprjphys.formats.kicad_geometry import (
    xy as _xy,
)
from eprjphys.formats.kicad_sexpr import (  # noqa: F401
    ESCAPES as _ESCAPES,
)
from eprjphys.formats.kicad_sexpr import (  # noqa: F401
    TOKEN_RE as _TOKEN_RE,
)
from eprjphys.formats.kicad_sexpr import (  # noqa: F401
    SExpr,
    parse_sexpr,
)
from eprjphys.formats.kicad_sexpr import (  # noqa: F401
    atoms as _atoms,
)
from eprjphys.formats.kicad_sexpr import (  # noqa: F401
    child as _child,
)
from eprjphys.formats.kicad_sexpr import (  # noqa: F401
    child_str as _child_str,
)
from eprjphys.formats.kicad_sexpr import (  # noqa: F401
    children as _children,
)
from eprjphys.formats.kicad_sexpr import (  # noqa: F401
    first_indexed as _first_indexed,
)
from eprjphys.formats.kicad_sexpr import (  # noqa: F401
    first_number as _first_number,
)
from eprjphys.formats.kicad_sexpr import (  # noqa: F401
    head as _head,
)
from eprjphys.formats.kicad_sexpr import (  # noqa: F401
    index_children as _index_children,
)
from eprjphys.formats.kicad_sexpr import (  # noqa: F401
    indexed_str as _indexed_str,
)
from eprjphys.formats.kicad_sexpr import (  # noqa: F401
    numbers as _numbers,
)
from eprjphys.formats.kicad_sexpr import (  # noqa: F401
    odd_trailing as _odd_trailing,
)
from eprjphys.formats.kicad_sexpr import (  # noqa: F401
    to_float as _to_float,
)
from eprjphys.formats.kicad_sexpr import (  # noqa: F401
    unescape as _unescape,
)

if TYPE_CHECKING:
    from eprjphys.patching.models import AdditivePatch

NetRecorder = Callable[[str], str]

DEFAULT_BOARD_THICKNESS_MM = 1.6
DEFAULT_COPPER_THICKNESS_M = oz_to_m(1.0)
DEFAULT_DIELECTRIC_MATERIAL = "FR4"
DEFAULT_DIELECTRIC_EPS_R = 4.5
_MIN_DIELECTRIC_MM = 0.05

_INNER_CU_RE = re.compile(r"^In(\d+)\.Cu$")
_DIELECTRIC_TYPES = ("core", "prepreg", "dielectric")
_UNREADABLE_EXC = (
    KeyError,
    TypeError,
    ValueError,
    ArithmeticError,
    AttributeError,
    IndexError,
    ShapelyError,
)


class _SkippedPrimitives:
    """Aggregate unreadable KiCad primitives into one bounded warning per kind."""

    __slots__ = ("_counts", "_first")

    def __init__(self) -> None:
        self._first: dict[str, str] = {}
        self._counts: dict[str, int] = {}

    def add(self, kind: str, context: str, exc: BaseException) -> None:
        self._first.setdefault(kind, f"{context}: {describe_error(exc)}")
        self._counts[kind] = self._counts.get(kind, 0) + 1

    def extend_warnings(self, warnings: list[str]) -> None:
        for kind, first in self._first.items():
            warnings.append(
                f"Skipped {self._counts[kind]} unreadable KiCad {kind} primitive(s); "
                f"first at {first}"
            )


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


def _expand_layers(
    names: Iterable[str], copper: Sequence[str], copper_set: frozenset[str] | set[str] | None = None
) -> list[str]:
    """Expand KiCad layer wildcards (`*.Cu`, `F&B.Cu`) into ordered unique copper names."""
    valid = copper_set if copper_set is not None else set(copper)
    out: list[str] = []
    for name in names:
        if name == "*.Cu":
            out.extend(copper)
        elif name == "F&B.Cu":
            out.extend(list(copper[:1]) + list(copper[-1:]))
        elif name in valid:
            out.append(name)
    return list(dict.fromkeys(out))


def _effective_dielectric_props(
    entry: list[SExpr],
) -> tuple[float, float | None, float | None]:
    """Combine multi-sublayer KiCad dielectric thickness, series Er, and effective Df."""
    thicks = [_first_number(t, 0.0) or 0.0 for t in _children(entry, "thickness")]
    thick_mm = sum(thicks)
    eps_vals = [_first_number(e) for e in _children(entry, "epsilon_r")]
    lt_vals = [_first_number(lt) for lt in _children(entry, "loss_tangent")]

    if (
        len(thicks) >= 2
        and len(eps_vals) == len(thicks)
        and all(t > 0.0 for t in thicks)
        and all(e is not None and e > 0.0 for e in eps_vals)
    ):
        inv_c = [t / float(e) for t, e in zip(thicks, eps_vals, strict=True) if e is not None]
        sum_inv_c = sum(inv_c)
        eps = thick_mm / sum_inv_c if sum_inv_c > 0.0 else eps_vals[0]
        if (
            sum_inv_c > 0.0
            and len(lt_vals) == len(thicks)
            and all(lt is not None for lt in lt_vals)
        ):
            loss_tan = (
                sum(w * float(lt) for w, lt in zip(inv_c, lt_vals, strict=True) if lt is not None)
                / sum_inv_c
            )
        else:
            loss_tan = next((lt for lt in lt_vals if lt is not None), None)
        return thick_mm, eps, loss_tan

    eps = next((e for e in eps_vals if e is not None and e > 0.0), None)
    if (
        thick_mm > 0.0
        and len(thicks) >= 2
        and len(lt_vals) == len(thicks)
        and all(t > 0.0 for t in thicks)
        and all(lt is not None for lt in lt_vals)
    ):
        loss_tan = (
            sum(t * float(lt) for t, lt in zip(thicks, lt_vals, strict=True) if lt is not None)
            / thick_mm
        )
    else:
        loss_tan = next((lt for lt in lt_vals if lt is not None), None)
    return thick_mm, eps, loss_tan


def _classify_via_hole_type(
    start_layer: str,
    end_layer: str,
    drill_mm: float,
    copper: Sequence[str],
    *,
    flags: set[str] | frozenset[str] = frozenset(),
) -> str:
    """Determine canonical Via.hole_type ('through' | 'blind' | 'buried' | 'microvia')."""
    if "micro" in flags or "microvia" in flags:
        return "microvia"
    if len(copper) < 2:
        return "through"
    top_cu, bot_cu = copper[0], copper[-1]
    if {start_layer, end_layer} == {top_cu, bot_cu}:
        return "through"
    touches_outer = start_layer in (top_cu, bot_cu) or end_layer in (top_cu, bot_cu)
    try:
        idx_a = copper.index(start_layer)
        idx_b = copper.index(end_layer)
        adjacent = abs(idx_b - idx_a) == 1
    except ValueError:
        adjacent = False
    if touches_outer and adjacent and drill_mm <= 0.15 + 1.0e-9:
        return "microvia"
    if touches_outer:
        return "blind"
    return "buried"


def _default_stackup(
    copper: Sequence[str],
    layer_ids: dict[str, int],
    board_thickness_mm: float,
) -> list[StackupLayer]:
    n = len(copper)
    cu_mm = DEFAULT_COPPER_THICKNESS_M * 1.0e3
    if n > 1:
        diel_mm = max((board_thickness_mm - n * cu_mm) / (n - 1), _MIN_DIELECTRIC_MM)
    elif n == 1:
        diel_mm = max(board_thickness_mm - cu_mm, _MIN_DIELECTRIC_MM)
    else:
        diel_mm = 0.0
    stackup: list[StackupLayer] = []
    index = 1
    if n == 1 and copper[0] == "B.Cu":
        stackup.append(
            StackupLayer(
                name=f"{DEFAULT_DIELECTRIC_MATERIAL}_1",
                index=index,
                kind="dielectric",
                assumed=("thickness_m", "permittivity"),
                thickness_m=mm_to_m(diel_mm),
                material=DEFAULT_DIELECTRIC_MATERIAL,
                permittivity=DEFAULT_DIELECTRIC_EPS_R,
            )
        )
        index += 1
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
        if i + 1 < n or (n == 1 and copper[0] != "B.Cu"):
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

    copper_set = set(copper)
    stack_cu = [
        e[1] for e in entries if len(e) > 1 and isinstance(e[1], str) and e[1] in copper_set
    ]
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
        name = entry[1] if len(entry) > 1 and isinstance(entry[1], str) else ""
        ltype = (_child_str(entry, "type") or "").lower()
        thick_mm, eps, loss_tan = _effective_dielectric_props(entry)
        if name in copper_set:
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
        elif ltype.startswith(_DIELECTRIC_TYPES) and (n == 1 or 0 < seen_cu < n):
            diel_count += 1
            material = _child_str(entry, "material") or DEFAULT_DIELECTRIC_MATERIAL
            k_xy, k_z = infer_substrate_thermal_k(material)
            if not eps and k_xy != ALUMINUM_BASE_K_W_PER_MK:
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
                    thermal_k_xy_w_per_mk=k_xy,
                    thermal_k_z_w_per_mk=k_z,
                    loss_tangent=loss_tan,
                )
            )
            index += 1
    return stackup


# --------------------------------------------------------------------------------------
# Nets & outline
# --------------------------------------------------------------------------------------


def _edge_cut_lines(
    root: list[SExpr],
    warnings: list[str],
    skipped: _SkippedPrimitives | None = None,
) -> list[list[Point2D]]:
    lines: list[list[Point2D]] = []
    for item in root[1:]:
        head = _head(item)
        if head not in ("gr_line", "gr_rect", "gr_poly", "gr_arc", "gr_circle"):
            continue
        assert isinstance(item, list)
        by_tag = _index_children(item)
        if _indexed_str(by_tag, "layer") != "Edge.Cuts":
            continue
        try:
            start = _xy(_first_indexed(by_tag, "start"))
            end = _xy(_first_indexed(by_tag, "end"))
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
                mid = _xy(_first_indexed(by_tag, "mid"))
                if start and mid and end:
                    lines.append(_arc_points(start, mid, end))
                else:
                    warnings.append("Skipped legacy (pre-KiCad 6) Edge.Cuts gr_arc without 'mid'.")
            elif head == "gr_circle":
                center = _xy(_first_indexed(by_tag, "center"))
                if center and end:
                    ring = _tessellate_circle_mm(
                        center[0], center[1], math.dist(center, end), _ARC_CHORD_ERROR_MM
                    )
                    if ring:
                        lines.append(list(ring))
        except _UNREADABLE_EXC as exc:
            if skipped is not None:
                skipped.add("Edge.Cuts", f"layer 'Edge.Cuts' {head}", exc)
            else:
                warnings.append(f"Skipped unreadable Edge.Cuts {head}: {describe_error(exc)}")
    return lines


def _round_pt(pt: Point2D) -> Point2D:
    return (round(pt[0], 6), round(pt[1], 6))


def _build_outline(
    root: list[SExpr],
    warnings: list[str],
    skipped: _SkippedPrimitives | None = None,
) -> BoardOutline | None:
    lines = _edge_cut_lines(root, warnings, skipped)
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


def load_kicad_board(path: Path | str, *, variant: str | None = None) -> BoardGeometry:
    """Load a KiCad 6/7/8/9+ `.kicad_pcb` (or `.kicad_pro` / project dir) as `BoardGeometry`."""
    target = Path(path)
    if not target.exists():
        raise FileNotFoundError(f"KiCad board path does not exist: {target}")
    source = _resolve_source_path(target)
    from eprjphys.core.vault_crypto import open_board_stream

    with open_board_stream(source) as stream:
        text = stream.read().decode("utf-8-sig", errors="replace")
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
    skipped = _SkippedPrimitives()
    layer_id_to_name, copper = _parse_layer_table(root)
    if not copper:
        copper = ["F.Cu", "B.Cu"]
        warnings.append("KiCad layer table missing copper layers; assuming F.Cu/B.Cu.")
    layer_ids = {n: lid for lid, n in layer_id_to_name.items()}
    copper_set = frozenset(copper)
    top_cu, bot_cu = copper[0], copper[-1]

    thickness = _first_number(_child(_child(root, "general") or [], "thickness"))
    board_thickness_mm = thickness if thickness and thickness > 0.0 else DEFAULT_BOARD_THICKNESS_MM
    stackup = _build_stackup(root, copper, layer_ids, board_thickness_mm, warnings)

    net_table: dict[str, str] = {}
    net_names: set[str] = set()
    shared_nets: dict[str, str] = {}
    for net_node in _children(root, "net"):
        atoms = _atoms(net_node)
        if len(atoms) >= 2:
            interned = shared_nets.setdefault(atoms[1], atoms[1])
            net_table[atoms[0]] = interned
            if interned:
                net_names.add(interned)

    def note_net(n: str) -> str:
        if n:
            n = shared_nets.setdefault(n, n)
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
        if not isinstance(item, list) or not item or not isinstance(item[0], str):
            continue
        head = item[0]
        if head in ("segment", "arc"):
            by_tag = _index_children(item)
            layer = _indexed_str(by_tag, "layer")
            if layer is None or layer not in copper_set:
                continue
            try:
                width = _first_number(_first_indexed(by_tag, "width"), 0.0) or 0.0
                net = note_net(_net_name(_first_indexed(by_tag, "net"), net_table))
                start = _xy(_first_indexed(by_tag, "start"))
                end = _xy(_first_indexed(by_tag, "end"))
                if start is None or end is None:
                    skipped.add(
                        head,
                        f"layer {layer!r} (net {net!r})",
                        ValueError("missing or non-numeric start/end coordinates"),
                    )
                    continue
                seg_width = max(width, 1.0e-4)
                if head == "arc":
                    mid = _xy(_first_indexed(by_tag, "mid"))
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
                        (a, b)
                        for a, b in zip(pts, pts[1:], strict=False)
                        if math.dist(a, b) > 1.0e-9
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
                elif math.dist(start, end) > 1.0e-9:
                    traces.append(
                        TraceSegment(
                            net=net,
                            layer=layer,
                            start_mm=start,
                            end_mm=end,
                            width_mm=seg_width,
                        )
                    )
            except _UNREADABLE_EXC as exc:
                skipped.add(head, f"layer {layer!r}", exc)
        elif head == "via":
            by_tag = _index_children(item)
            try:
                at = _xy(_first_indexed(by_tag, "at"))
                if at is None:
                    net_label = _net_name(_first_indexed(by_tag, "net"), net_table)
                    skipped.add(
                        "via",
                        f"net {net_label!r}",
                        ValueError("missing or non-numeric 'at' coordinates"),
                    )
                    continue
                pad_mm = _first_number(_first_indexed(by_tag, "size"), 0.6) or 0.6
                drill_mm = max(_first_number(_first_indexed(by_tag, "drill"), 0.3) or 0.3, 1.0e-3)
                via_layers = [
                    n for n in _atoms(_first_indexed(by_tag, "layers")) if n in copper_set
                ]
                start_layer = via_layers[0] if via_layers else top_cu
                end_layer = via_layers[-1] if len(via_layers) >= 2 else (
                    via_layers[0] if len(via_layers) == 1 else bot_cu
                )
                via_flags = {a.lower() for a in _atoms(item)[1:]}
                hole_type = _classify_via_hole_type(
                    start_layer, end_layer, drill_mm, copper, flags=via_flags
                )
                vias.append(
                    Via(
                        net=note_net(_net_name(_first_indexed(by_tag, "net"), net_table)),
                        x_mm=at[0],
                        y_mm=at[1],
                        drill_mm=drill_mm,
                        pad_mm=max(pad_mm, drill_mm),
                        start_layer=start_layer,
                        end_layer=end_layer,
                        plating_m=12.0e-6 if hole_type == "microvia" else 20.0e-6,
                        hole_type=hole_type,
                    )
                )
            except _UNREADABLE_EXC as exc:
                skipped.add("via", "via record", exc)
        elif head in ("footprint", "module"):
            try:
                _parse_footprint(
                    item,
                    copper=copper,
                    copper_set=copper_set,
                    net_table=net_table,
                    note_net=note_net,
                    components=components,
                    pads=pads,
                    vias=vias,
                    index=len(components),
                    skipped=skipped,
                    warnings=warnings,
                )
            except _UNREADABLE_EXC as exc:
                ref = _footprint_text(item, "reference") or f"FP{len(components) + 1}"
                skipped.add("footprint", f"component {ref!r}", exc)
        elif head == "zone":
            try:
                _parse_zone(
                    item,
                    copper=copper,
                    copper_set=copper_set,
                    net_table=net_table,
                    note_net=note_net,
                    polygons=polygons,
                    pours=pours,
                    keepouts=keepouts,
                    index=len(pours) + len(keepouts),
                    warnings=warnings,
                )
            except _UNREADABLE_EXC as exc:
                zid = _child_str(item, "uuid") or _child_str(item, "tstamp") or f"zone_{len(pours)}"
                skipped.add("zone", f"zone {zid!r}", exc)

    outline = _build_outline(root, warnings, skipped)
    skipped.extend_warnings(warnings)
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
    copper_set: frozenset[str] | set[str] | None = None,
    skipped: _SkippedPrimitives | None = None,
    warnings: list[str] | None = None,
) -> None:
    fp_tags = _index_children(fp)
    at_nums = _numbers(_first_indexed(fp_tags, "at"))
    fx = at_nums[0] if len(at_nums) >= 1 else 0.0
    fy_kicad = at_nums[1] if len(at_nums) >= 2 else 0.0
    f_rot = at_nums[2] if len(at_nums) >= 3 else 0.0
    fp_layer = _indexed_str(fp_tags, "layer") or copper[0]
    on_bottom = fp_layer.startswith("B.")
    side_cu = copper[-1] if on_bottom else copper[0]

    lib_id = fp[1] if len(fp) > 1 and isinstance(fp[1], str) else ""
    props = fp_tags.get("property", ())
    fp_texts = fp_tags.get("fp_text", ())
    attrs: dict[str, str] = {}
    refdes = ""
    value_text = ""
    for prop in props:
        pa = _atoms(prop)
        if len(pa) >= 2:
            attrs[pa[0]] = pa[1]
            if pa[0] == "Reference" and not refdes:
                refdes = pa[1]
            elif pa[0] == "Value" and not value_text:
                value_text = pa[1]
    if not refdes or not value_text:
        for text in fp_texts:
            ta = _atoms(text)
            if len(ta) >= 2:
                if ta[0] == "reference" and not refdes:
                    refdes = ta[1]
                elif ta[0] == "value" and not value_text:
                    value_text = ta[1]
    refdes = refdes or f"FP{index + 1}"
    uuid = _indexed_str(fp_tags, "uuid") or _indexed_str(fp_tags, "tstamp") or f"fp_{index}"

    pad_nodes = fp_tags.get("pad", ())
    pin_functions: dict[str, str] = {}
    pin_types: dict[str, str] = {}
    pad_indices: list[tuple[list[SExpr], dict[str, list[list[SExpr]]], list[str]]] = []
    for pad_node in pad_nodes:
        p_tags = _index_children(pad_node)
        p_atoms = _atoms(pad_node)
        pad_indices.append((pad_node, p_tags, p_atoms))
        if p_atoms:
            pfn = _indexed_str(p_tags, "pinfunction")
            if pfn:
                pin_functions[p_atoms[0]] = pfn
            pty = _indexed_str(p_tags, "pintype")
            if pty:
                pin_types[p_atoms[0]] = pty

    components.append(
        Component(
            pin_functions=pin_functions,
            pin_types=pin_types,
            refdes=refdes,
            component_id=uuid,
            layer=side_cu,
            x_mm=fx,
            y_mm=_flip_y(fy_kicad),
            angle_deg=f_rot,
            footprint=lib_id,
            value=value_text,
            attributes=attrs,
            dnp="dnp" in _atoms(_first_indexed(fp_tags, "attr"))
            or _indexed_str(fp_tags, "dnp") == "yes",
        )
    )

    valid_cu = copper_set if copper_set is not None else frozenset(copper)
    for pad_node, p_tags, atoms in pad_indices:
        pin = atoms[0] if atoms else ""
        try:
            pad_type = atoms[1] if len(atoms) >= 2 else "smd"
            at_node = _first_indexed(p_tags, "at")
            p_at = _numbers(at_node)
            if at_node is not None and len(p_at) < 2:
                if skipped is not None:
                    skipped.add(
                        "pad",
                        f"component {refdes!r} pin {pin!r} on {side_cu!r}",
                        ValueError("missing or non-numeric 'at' coordinates"),
                    )
                continue
            px = p_at[0] if len(p_at) >= 1 else 0.0
            py = p_at[1] if len(p_at) >= 2 else 0.0
            # KiCad 6-8 write the pad's *absolute* board orientation (footprint rotation
            # included) and omit it when zero.
            p_rot = p_at[2] if len(p_at) >= 3 else 0.0
            dx, dy = _rotate_local(px, py, f_rot)
            x_mm = fx + dx
            y_mm = _flip_y(fy_kicad + dy)

            size = _numbers(_first_indexed(p_tags, "size"))
            w = size[0] if size else 0.0
            h = size[1] if len(size) >= 2 else w
            rad = math.radians(p_rot)
            bw = abs(w * math.cos(rad)) + abs(h * math.sin(rad))
            bh = abs(w * math.sin(rad)) + abs(h * math.cos(rad))

            drill = _first_indexed(p_tags, "drill")
            drill_nums = _numbers(drill)
            drill_mm = min(drill_nums[:2]) if drill_nums else 0.0
            pad_cu = _expand_layers(_atoms(_first_indexed(p_tags, "layers")), copper, valid_cu)
            plated = pad_type != "np_thru_hole"
            is_multi = pad_type == "thru_hole" or len(pad_cu) > 1
            if is_multi:
                layer = "Multi-Layer"
                if pad_cu:
                    land_layers = tuple(pad_cu)
                elif copper:
                    land_layers = tuple(dict.fromkeys((copper[0], copper[-1])))
                else:
                    land_layers = (side_cu,)
            elif pad_cu:
                layer = pad_cu[0]
                land_layers = (layer,)
            else:
                layer = side_cu
                land_layers = (layer,)
            net = note_net(_net_name(_first_indexed(p_tags, "net"), net_table))

            # Keep the historical AABB fields for indexing. Geometry consumers use
            # the actual absolute pad angle and outline, never a rotated AABB.
            # In KiCad, `(at px py)` is the drill center and `(drill ... (offset dx dy))`
            # shifts the copper land center relative to the drill hole.
            offset = _numbers(_child(drill or [], "offset"))
            ox, oy = _rotate_local(*offset[:2], p_rot) if len(offset) >= 2 else (0.0, 0.0)
            has_drill_offset = bool(ox or oy)
            pad_x_mm = x_mm + ox
            pad_y_mm = y_mm - oy

            shape = atoms[2] if len(atoms) >= 3 else ""
            land: tuple[CopperPolygon, ...] = ()
            slot: tuple[Point2D, ...] = ()
            if plated and w > 0 and h > 0 and shape in {"rect", "circle", "oval", "roundrect"}:
                ratio = _first_number(_first_indexed(p_tags, "roundrect_rratio"), 0) or 0
                if shape in {"circle", "oval"}:
                    ratio = 0.5
                if shape == "rect":
                    ratio = 0
                radius = min(w, h) * max(0.0, min(0.5, ratio))
                if radius or has_drill_offset or p_rot % 90 or is_multi:
                    ring = _land_outline(pad_x_mm, pad_y_mm, w, h, p_rot, radius)
                    land = tuple(CopperPolygon(net, lyr, ring) for lyr in land_layers)
            if shape == "custom":
                local = _custom_land(pad_node)
                if local is not None:
                    world = affinity.translate(
                        affinity.rotate(local, p_rot, origin=(0, 0)), pad_x_mm, pad_y_mm
                    )
                    if plated:
                        ext = tuple(world.exterior.coords)
                        holes = tuple(tuple(r.coords) for r in world.interiors)
                        land = tuple(CopperPolygon(net, lyr, ext, holes) for lyr in land_layers)
                    x0, y0, x1, y1 = world.bounds
                    bw, bh = x1 - x0, y1 - y0
                elif warnings is not None:
                    warnings.append(
                        f"Custom pad {refdes}.{pin} on {layer!r} has unsupported primitives; "
                        "falling back to anchor dimensions."
                    )
            if drill_mm > 0 and (len(drill_nums) >= 2 or has_drill_offset):
                dw = drill_nums[0]
                dh = drill_nums[1] if len(drill_nums) >= 2 else drill_nums[0]
                slot = _land_outline(x_mm, y_mm, dw, dh, p_rot, drill_mm / 2)
            pads.append(
                Pad(
                    refdes=refdes,
                    pin=pin,
                    net=net,
                    layer=layer,
                    x_mm=pad_x_mm,
                    y_mm=pad_y_mm,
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
                min_land_mm = min(w, h) if (w > 0 and h > 0) else min(bw, bh)
                vias.append(
                    Via(
                        net=net,
                        x_mm=x_mm,
                        y_mm=y_mm,
                        drill_mm=eff_drill,
                        pad_mm=max(min_land_mm, eff_drill + 0.2),
                        start_layer=copper[0],
                        end_layer=copper[-1],
                        is_tht_pad=True,
                    )
                )
        except _UNREADABLE_EXC as exc:
            if skipped is not None:
                skipped.add("pad", f"component {refdes!r} pin {pin!r}", exc)
            else:
                raise


def _zone_layers(
    zone: list[SExpr],
    copper: Sequence[str],
    copper_set: frozenset[str] | set[str] | None = None,
) -> list[str]:
    names = _atoms(_child(zone, "layers")) or _atoms(_child(zone, "layer"))
    return _expand_layers(names, copper, copper_set)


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
    copper_set: frozenset[str] | set[str] | None = None,
) -> None:
    valid_cu = copper_set if copper_set is not None else frozenset(copper)
    z_tags = _index_children(zone)
    layer_atoms = _atoms(_first_indexed(z_tags, "layers")) or _atoms(
        _first_indexed(z_tags, "layer")
    )
    layers = _expand_layers(layer_atoms, copper, valid_cu)
    outline = _pts_ring(_first_indexed(z_tags, "polygon"))
    zone_name = _indexed_str(z_tags, "name") or ""
    keepout = _first_indexed(z_tags, "keepout")

    if keepout is not None:
        prohibit = tuple(
            str(rule[0]).upper()
            for rule in keepout[1:]
            if isinstance(rule, list) and len(rule) >= 2 and rule[1] == "not_allowed"
        )
        if len(outline) >= 3:
            closed = _close(outline)
            for layer in layers:
                keepouts.append(
                    KeepoutRegion(
                        layer=layer,
                        exterior_mm=closed,
                        reason=f"keepout:{zone_name}" if zone_name else "keepout",
                        prohibit_types=prohibit,
                    )
                )
        return

    net = _indexed_str(z_tags, "net_name") or _net_name(_first_indexed(z_tags, "net"), net_table)
    note_net(net)
    zone_id = _indexed_str(z_tags, "uuid") or _indexed_str(z_tags, "tstamp") or f"zone_{index}"
    priority = int(_first_number(_first_indexed(z_tags, "priority"), 0.0) or 0)
    if len(outline) >= 3:
        closed = _close(outline)
        for layer in layers:
            pours.append(
                PourRegion(
                    pour_id=zone_id if len(layers) == 1 else f"{zone_id}:{layer}",
                    net=net,
                    layer=layer,
                    exterior_mm=closed,
                    name=zone_name,
                    order=priority,
                )
            )

    fills = z_tags.get("filled_polygon", ())
    if not fills and layers:
        warnings.append(
            f"Zone {zone_id!r} (net={net!r}) has no filled_polygon; treated as unfilled "
            "(re-run zone fill in KiCad for copper-accurate results)."
        )
    for fill in fills:
        fill_layer = _child_str(fill, "layer") or (layers[0] if layers else "")
        if fill_layer not in valid_cu:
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


__all__ = [
    "DEFAULT_BOARD_THICKNESS_MM",
    "DEFAULT_COPPER_THICKNESS_M",
    "DEFAULT_DIELECTRIC_EPS_R",
    "DEFAULT_DIELECTRIC_MATERIAL",
    "KicadBoardAdapter",
    "NetRecorder",
    "SExpr",
    "_arc_geometry",
    "_arc_points",
    "_assemble_kicad_board",
    "_atoms",
    "_build_outline",
    "_build_stackup",
    "_child",
    "_child_str",
    "_children",
    "_close",
    "_copper_sort_key",
    "_custom_land",
    "_default_stackup",
    "_edge_cut_lines",
    "_expand_layers",
    "_first_number",
    "_flip_y",
    "_footprint_text",
    "_head",
    "_land_outline",
    "_net_name",
    "_numbers",
    "_odd_trailing",
    "_parse_footprint",
    "_parse_layer_table",
    "_parse_zone",
    "_pos_rule_mm",
    "_project_data",
    "_pts_ring",
    "_resolve_source_path",
    "_rotate_local",
    "_round_pt",
    "_schematic_fields",
    "_to_float",
    "_unescape",
    "_xy",
    "_zone_layers",
    "load_kicad_board",
    "parse_sexpr",
]
