"""Assemble `BoardGeometry` from ingested JLC EDA Pro records.

A record whose required fields are missing or unreadable is left out and reported in
`BoardGeometry.parse_warnings` with its file, line, type and id. One damaged or newer record
therefore never hides the rest of the board, and never disappears silently.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import replace
from typing import Any

from shapely import STRtree
from shapely.errors import ShapelyError
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import polygonize, snap, unary_union
from shapely.validation import make_valid

from eprjphys.adapters.copper_contours import (
    _arc_midpoint_and_length_mm,
    _bbox_contains,
    _classify_net,
    _parse_keyed_id,
    _parse_path_list,
    _ring_bbox,
    _rings_to_copper_polygons,
    _tessellate_arc_mm,
)
from eprjphys.adapters.device_fields import _device_attributes
from eprjphys.adapters.format_errors import describe_error
from eprjphys.adapters.jlc_board_state import _ParsedBoardState, _RawRecords
from eprjphys.adapters.jlc_footprints import (
    _decode_pad_shape,
    _first_present,
    _footprint_graphic_paths,
    _FootprintPlacement,
    _mm,
    _PadShape,
    _point_mm,
    _resolve_pad_layer_id,
)
from eprjphys.adapters.jlc_layers import (
    DEFAULT_SOLDER_MASK_EXPANSION_MM,
    DEFAULT_VIA_TENT_EXPANSION_MM,
    _build_layers_and_stackup,
    _parse_board_design_rules,
    _parse_mask_expansion_mm,
)
from eprjphys.adapters.jlc_records import record_place
from eprjphys.core.interface_profiles import parse_net_class
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    FootprintGraphic,
    KeepoutRegion,
    Pad,
    Point2D,
    PourRegion,
    SilkscreenText,
    TraceSegment,
    Via,
)
from eprjphys.core.net_classification import summarize_unassigned_copper
from eprjphys.core.units import EPCB2_POURED_UNIT_MIL, EPCB2_UNIT_MIL, MIL_TO_MM

# What reading a field of an unexpected shape can raise.
_UNREADABLE = (
    KeyError,
    TypeError,
    ValueError,
    ArithmeticError,
    AttributeError,
    IndexError,
    ShapelyError,
)
_BOARD_OUTLINE_LAYER = 11
_MULTI_LAYER = 12
# Top/bottom silkscreen and component body drawings of a footprint.
_FOOTPRINT_GRAPHIC_LAYERS = frozenset({3, 4, 48})
_SEGMENT_FIELDS = ("startX", "startY", "endX", "endY")
_VIA_MASK_FIELDS = (
    "topSolderExpansion",
    "bottomSolderExpansion",
    "solderMaskExpansion",
    "maskExpansion",
)
# POURED unit inference: below this fraction of the parent POUR span, a fill that fits
# both 1-mil and 10-mil interpretations is considered ambiguous.
_POURED_SPAN_CONFIDENCE: float = 0.25
# JLC `EAlign` text anchors, indexed by the numeric origin code.
_PCB_TEXT_ALIGN: tuple[str, ...] = (
    "LEFT_BOTTOM",
    "CENTER_BOTTOM",
    "RIGHT_BOTTOM",
    "LEFT_MIDDLE",
    "CENTER_MIDDLE",
    "RIGHT_MIDDLE",
    "LEFT_TOP",
    "CENTER_TOP",
    "RIGHT_TOP",
)


def _assemble_outline(paths: list[tuple[Point2D, ...]]) -> BoardOutline | None:
    """Recover closed board perimeters and cutouts from standalone line and arc paths."""
    raw_rings: list[tuple[Point2D, ...]] = []
    segments: list[LineString] = []
    for path in paths:
        is_closed = (
            len(path) >= 4
            and math.hypot(path[0][0] - path[-1][0], path[0][1] - path[-1][1]) <= 1e-4
        )
        if is_closed:
            closed = path if path[0] == path[-1] else (*path[:-1], path[0])
            raw_rings.append(closed)
        elif len(path) >= 2:
            segments.append(LineString(path))
    if segments:
        # Native exports can round shared endpoints independently and overlap adjacent edges.
        linework = unary_union(segments)
        joined = unary_union(snap(linework, linework, tolerance=0.0001))
        raw_rings.extend(
            tuple((float(x), float(y)) for x, y in poly.exterior.coords)
            for poly in polygonize(joined)
        )

    scored: list[tuple[float, Polygon, tuple[Point2D, ...]]] = []
    for ring in raw_rings:
        if len(ring) < 4:
            continue
        poly = Polygon(ring)
        if not poly.is_valid:
            poly = make_valid(poly)
        area = float(poly.area)
        if area > 1.0e-6:
            scored.append((area, poly, ring))
    if not scored:
        return None
    scored.sort(key=lambda item: item[0], reverse=True)
    ext_area, ext_poly, ext_ring = scored[0]
    ext_centroid = ext_poly.centroid
    cutouts: list[tuple[Point2D, ...]] = []
    seen_cutouts: list[tuple[float, Point2D]] = []
    for area, poly, ring in scored[1:]:
        c = poly.centroid
        # Deduplicate rings that coincide with the exterior or an already-recorded cutout.
        if (
            abs(area - ext_area) <= 1.0e-4 * max(1.0, ext_area)
            and math.hypot(c.x - ext_centroid.x, c.y - ext_centroid.y) <= 1.0e-3
        ):
            continue
        if any(
            abs(area - pa) <= 1.0e-4 * max(1.0, pa)
            and math.hypot(c.x - pc[0], c.y - pc[1]) <= 1.0e-3
            for pa, pc in seen_cutouts
        ):
            continue
        seen_cutouts.append((area, (float(c.x), float(c.y))))
        cutouts.append(ring)
    return BoardOutline(exterior_mm=ext_ring, cutouts_mm=tuple(cutouts))


def _infer_poured_unit_mil(
    pour_exterior_mm: tuple[Point2D, ...] | None,
    paths_at_default_scale: Iterable[tuple[Point2D, ...]],
) -> tuple[float, str | None]:
    """Detect whether POURED coordinates are 10-mil (JLC EDA 4.1) or 1-mil (synthetic).

    Returns `(unit_mil, reason)`; `reason` is `None` when inference was confident and a
    short deterministic explanation when the parser fell back to / guessed the default.
    """
    if not pour_exterior_mm:
        return EPCB2_POURED_UNIT_MIL, "parent POUR has no outline"

    pour_bbox = _ring_bbox(pour_exterior_mm)
    pour_span = max(pour_bbox[2] - pour_bbox[0], pour_bbox[3] - pour_bbox[1])
    if pour_span <= 1.0e-6:
        return EPCB2_POURED_UNIT_MIL, "parent POUR outline is degenerate"

    bounds = [_ring_bbox(path) for path in paths_at_default_scale if path]
    if not bounds:
        return EPCB2_POURED_UNIT_MIL, "fill paths contain no coordinates"

    tol = max(1.0, 0.15 * pour_span)
    b10 = (
        min(b[0] for b in bounds),
        min(b[1] for b in bounds),
        max(b[2] for b in bounds),
        max(b[3] for b in bounds),
    )
    legacy_scale = EPCB2_UNIT_MIL / EPCB2_POURED_UNIT_MIL
    b1 = (
        b10[0] * legacy_scale,
        b10[1] * legacy_scale,
        b10[2] * legacy_scale,
        b10[3] * legacy_scale,
    )
    fits_10 = _bbox_contains(pour_bbox, b10, tol=tol)
    fits_1 = _bbox_contains(pour_bbox, b1, tol=tol)
    if fits_1 and not fits_10:
        return EPCB2_UNIT_MIL, None
    if fits_10 and not fits_1:
        return EPCB2_POURED_UNIT_MIL, None
    if not fits_10:
        return EPCB2_POURED_UNIT_MIL, "fill extents fit neither 1-mil nor 10-mil scale"
    # Both fit: a 1-mil reading is always a 10x-smaller box, so only trust 10-mil when it
    # actually spans a meaningful fraction of the parent pour.
    span_10 = max(b10[2] - b10[0], b10[3] - b10[1])
    if span_10 >= _POURED_SPAN_CONFIDENCE * pour_span:
        return EPCB2_POURED_UNIT_MIL, None
    return EPCB2_POURED_UNIT_MIL, "fill extents fit both 1-mil and 10-mil scales"


class _SkippedRecords:
    """Collect unreadable records and report them as one warning per record type."""

    def __init__(self) -> None:
        self._first: dict[str, str] = {}
        self._count: dict[str, int] = {}

    def add(self, label: str, where: tuple[str, int, str, str], exc: BaseException) -> None:
        self._first.setdefault(label, f"{record_place(*where)}: {describe_error(exc)}")
        self._count[label] = self._count.get(label, 0) + 1

    def warnings(self) -> list[str]:
        return [
            f"Skipped {self._count[label]} unreadable {label} record(s); first at {first}"
            for label, first in self._first.items()
        ]


def _via_mask_mm(pl: dict[str, Any]) -> float | None:
    # `padcheck.js`: a null `topSolderExpansion` means the rule default (tented).
    mask_mm = _parse_mask_expansion_mm(_first_present((pl,), _VIA_MASK_FIELDS))
    if mask_mm is None:
        for flag_key in ("tented", "solderMaskTenting", "coverOil", "isTenting"):
            if isinstance(pl.get(flag_key), bool):
                mask_mm = (
                    DEFAULT_VIA_TENT_EXPANSION_MM
                    if pl[flag_key]
                    else DEFAULT_SOLDER_MASK_EXPANSION_MM
                )
                break
    return mask_mm


def _footprint_via_shape(pl: dict[str, Any]) -> _PadShape:
    """Decode a library through via or an unconnected drill without a copper ring."""
    span = (pl.get("startLayerId"), pl.get("endLayerId"))
    if (
        pl.get("viaType") != "NORMAL"
        or span not in ((None, None), (1, 2), (2, 1))
        or any(isinstance(layer, bool) for layer in span)
        or pl.get("layerId") not in (None, _MULTI_LAYER)
        or pl.get("unusedInnerLayers")
        or pl.get("plated", True) is not True
    ):
        raise ValueError("unsupported footprint via stack")
    if (
        "topSolderExpansion" in pl
        and "bottomSolderExpansion" in pl
        and _parse_mask_expansion_mm(pl["topSolderExpansion"])
        != _parse_mask_expansion_mm(pl["bottomSolderExpansion"])
    ):
        raise ValueError("asymmetric footprint via mask cannot be represented")
    for key in ("centerX", "centerY", "holeDiameter", "viaDiameter"):
        if isinstance(pl[key], bool):
            raise ValueError(f"invalid {key}")
    diameter = pl["viaDiameter"]
    drill = pl["holeDiameter"]
    # Some library mounting holes are VIA records with exactly zero annulus.
    # Preserve the drill outline without inventing a conducting barrel. The
    # placed PAD_NET must also be unassigned (checked in _add_pad_net).
    drill_mm, diameter_mm = _mm(drill), _mm(diameter)
    drill_only = drill_mm == diameter_mm
    if not 0 < drill_mm <= diameter_mm or diameter_mm < 0.001 or (drill_only and pl.get("netName")):
        raise ValueError("invalid footprint via diameters")
    shape = _decode_pad_shape(
        {
            "centerX": pl["centerX"],
            "centerY": pl["centerY"],
            "layerId": _MULTI_LAYER,
            "defaultPad": {"padType": "ELLIPSE", "width": diameter, "height": diameter},
            "hole": {"holeType": "ROUND", "width": drill, "height": drill},
            "plated": not drill_only,
        }
    )
    return replace(shape, paths=() if drill_only else shape.paths, solder_mask_mm=_via_mask_mm(pl))


class _Footprint:
    """One library footprint, decoded when the first component uses it."""

    def __init__(self, records: _RawRecords | None, skipped: _SkippedRecords, chord: float):
        self.name = ""
        self.origin_mm: Point2D = (0.0, 0.0)
        self.graphics: list[tuple[int, tuple[tuple[Point2D, ...], ...], float, bool]] = []
        self._pads: dict[str, _PadShape] = {}
        self._pads_by_number: dict[str, _PadShape | None] = {}
        self._unique_pad_ids: dict[str, str] = {}
        self.vias: dict[str, _PadShape | None] = {}
        pad_ids: set[str] = set()
        placeable = True
        for (rec_type, rid), pl, where in records.take() if records else ():
            try:
                if rec_type == "META":
                    self.name = str(pl.get("title") or "")
                elif rec_type == "CANVAS":
                    placeable = False
                    self.origin_mm = (_mm(pl.get("originX") or 0), _mm(pl.get("originY") or 0))
                    placeable = True
                elif rec_type == "VIA":
                    self.vias[rid] = None
                    self.vias[rid] = _footprint_via_shape(pl)
                elif rec_type == "PAD":
                    pad_ids.add(rid)
                    number = str(pl.get("num") or "")
                    if number:
                        self._pads_by_number.setdefault(number, None)
                        self._unique_pad_ids[number] = "" if number in self._unique_pad_ids else rid
                    shape = _decode_pad_shape(pl)
                    self._pads[rid] = shape
                    if number and self._pads_by_number[number] is None:
                        self._pads_by_number[number] = shape
                elif pl.get("layerId") in _FOOTPRINT_GRAPHIC_LAYERS:
                    paths = _footprint_graphic_paths(rec_type, pl, chord)
                    width = _mm(pl.get("width") or 0)
                    self.graphics.append((pl["layerId"], paths, width, rec_type == "FILL"))
            except _UNREADABLE as exc:
                skipped.add(f"footprint {rec_type}", where, exc)
        for rid in self.vias:
            if not placeable or rid in pad_ids or rid in self._pads_by_number:
                self.vias[rid] = None
        if not placeable:
            # Without its origin nothing can be placed; pads fall back to component centers.
            self.graphics.clear()
            self._pads.clear()
            self._pads_by_number.clear()
        self.has_silkscreen = any(lid == 3 and paths for lid, paths, _, _ in self.graphics)

    def pad(self, pad_id: str, number: str) -> _PadShape | None:
        return self._pads.get(pad_id) or self._pads_by_number.get(number)

    def unique_pad_id(self, number: str) -> str:
        """Return a usable current ID only for a one-to-one pad number."""
        pad_id = self._unique_pad_ids.get(number, "")
        return pad_id if pad_id in self._pads and pad_id not in self.vias else ""

    def has_pad_id(self, pad_id: str) -> bool:
        return pad_id in self._pads


class _BoardAssembler:
    def __init__(self, state: _ParsedBoardState, max_chord_error_mm: float) -> None:
        self.state = state
        self.chord = max_chord_error_mm
        self.skipped = _SkippedRecords()
        self.warnings: list[str] = []
        self.net_names: set[str] = set()
        self.traces: list[TraceSegment] = []
        self.polygons: list[CopperPolygon] = []
        self.vias: list[Via] = []
        self.pads: list[Pad] = []
        self.keepouts: list[KeepoutRegion] = []
        self.components: list[Component] = []
        self.pours: list[PourRegion] = []
        self.texts: list[SilkscreenText] = []
        self.outline_paths: list[tuple[Point2D, ...]] = []
        self.net_groups: dict[str, set[str]] = {}
        self._shared_names: dict[str, str] = {}
        self._next_arc_id = 1
        self._pour_by_id: dict[str, PourRegion] = {}
        self._attributes: dict[str, dict[str, str]] = {}
        self._footprints: dict[str, _Footprint] = {}
        self._placed: dict[str, tuple[Component, _FootprintPlacement, int, _Footprint]] = {}
        self._placeholder_pads = 0
        self._superseded_pad_nets = 0

    # -- Shared helpers ------------------------------------------------------

    def _all(self, rec_type: str) -> dict[str, dict[str, Any]]:
        return {rid: pl for rid, pl, _ in self.state.records[rec_type].take()}

    def _each(self, rec_type: str, add: Callable[[str, dict[str, Any]], None]) -> None:
        for rid, pl, where in self.state.records[rec_type].take():
            try:
                add(rid, pl)
            except _UNREADABLE as exc:
                self.skipped.add(rec_type, where, exc)

    def layer_name(self, lid: int) -> str:
        return self.layer_names.get(lid, f"Layer_{lid}")

    def _net_of(self, pl: dict[str, Any], key: str = "netName") -> str:
        # Decoded records repeat the same few net names; keep one string for each.
        name = str(pl.get(key) or "")
        return self._shared_names.setdefault(name, name)

    def _copper_net(self, pl: dict[str, Any], lid: int) -> str | None:
        """Net of a drawn copper primitive; None when it is not copper."""
        if lid not in self.copper_ids:
            return None
        net = self._net_of(pl)
        if net:
            self.net_names.add(net)
        elif lid in self.plane_ids:
            return None  # Native plane split boundary; the copper is in LAYER_FILL.
        return net

    def _path(self, pl: dict[str, Any], *, arc_angle_scale: float = 1.0) -> list:
        return _parse_path_list(
            pl.get("path"), EPCB2_UNIT_MIL, self.chord, arc_angle_scale=arc_angle_scale
        )

    # -- Layers and nets -----------------------------------------------------

    def read_layers(self) -> None:
        layers = self._all("LAYER")
        physical = self._all("LAYER_PHYS")
        try:
            built = _build_layers_and_stackup(layers, physical)
        except _UNREADABLE as exc:
            # Raises again if the layer table itself is the problem.
            built = _build_layers_and_stackup(layers, {})
            self.warnings.append(
                f"Physical stackup could not be read ({describe_error(exc)}); "
                "the default stackup is used. Check layer thickness and permittivity."
            )
        self.layer_names, self.copper_ids, self.stackup = built
        self.plane_ids: set[int] = set()
        for rid, layer in layers.items():
            if str(layer.get("layerType", "")).upper() in {"PLANE", "INNER_PLANE"}:
                key = _parse_keyed_id(rid)
                lid = layer.get("layerId", key[1] if len(key) >= 2 else None)
                if isinstance(lid, int) and not isinstance(lid, bool):
                    self.plane_ids.add(lid)
        copper = [layer.name for layer in self.stackup if layer.kind == "copper"]
        self.copper_order = tuple(copper)
        self.top_copper, self.bottom_copper = copper[0], copper[-1]
        self.multilayer = len(copper) >= 2

    def _add_net(self, rid: str, pl: dict[str, Any]) -> None:
        key = _parse_keyed_id(rid)
        if len(key) < 2 or not isinstance(key[1], str):
            return
        if key[1]:
            self.net_names.add(self._shared_names.setdefault(key[1], key[1]))
        group = pl.get("netClass") or pl.get("netClassName")
        if isinstance(group, str):
            self.net_groups.setdefault(group, set()).add(key[1])

    # -- Drawn copper --------------------------------------------------------

    def _add_line(self, _rid: str, pl: dict[str, Any]) -> None:
        lid = int(pl.get("layerId", 0))
        if lid == _BOARD_OUTLINE_LAYER:
            if any(pl.get(k) is None for k in _SEGMENT_FIELDS):
                return
            p1, p2 = _point_mm(pl, "startX", "startY"), _point_mm(pl, "endX", "endY")
            if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) > 1.0e-9:
                self.outline_paths.append((p1, p2))
            return
        net = self._copper_net(pl, lid)
        if net is None:
            return
        p1, p2 = _point_mm(pl, "startX", "startY"), _point_mm(pl, "endX", "endY")
        if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) <= 1.0e-9:
            return
        self.traces.append(
            TraceSegment(
                net=net,
                layer=self.layer_name(lid),
                start_mm=p1,
                end_mm=p2,
                width_mm=max(_mm(pl.get("width") or 0.0), 1.0e-4),
                editable=not (pl.get("locked") or pl.get("primitiveLock") or pl.get("lock")),
            )
        )

    def _add_arc(self, _rid: str, pl: dict[str, Any]) -> None:
        lid = int(pl.get("layerId", 0))
        is_outline = lid == _BOARD_OUTLINE_LAYER
        if is_outline and any(pl.get(k) is None for k in _SEGMENT_FIELDS):
            return
        net = "" if is_outline else self._copper_net(pl, lid)
        if net is None:
            return
        p1, p2 = _point_mm(pl, "startX", "startY"), _point_mm(pl, "endX", "endY")
        angle = float(pl.get("angle") or 0.0)
        pts = (p1, *_tessellate_arc_mm(p1, p2, angle, self.chord))
        if is_outline:
            self.outline_paths.append(pts)
            return
        width_mm = max(_mm(pl.get("width") or 0.0), 1.0e-4)
        chords = [
            (a, b)
            for a, b in zip(pts, pts[1:], strict=False)
            if math.hypot(b[0] - a[0], b[1] - a[1]) > 1.0e-9
        ]
        if not chords:
            return
        arc_mid, arc_len = _arc_midpoint_and_length_mm(p1, p2, angle)
        arc_id = self._next_arc_id
        self._next_arc_id += 1
        layer = self.layer_name(lid)
        self.traces.extend(
            TraceSegment(
                net=net,
                layer=layer,
                start_mm=a,
                end_mm=b,
                width_mm=width_mm,
                editable=False,
                is_arc=True,
                arc_id=arc_id,
                arc_mid_mm=arc_mid,
                arc_length_mm=arc_len / len(chords),
            )
            for a, b in chords
        )

    def _classify_via_hole_type(
        self, start_layer: str, end_layer: str, drill_mm: float, via_type: str
    ) -> str:
        vtype = via_type.strip().upper()
        if vtype in {"MICRO", "MICROVIA"}:
            return "microvia"
        cu = self.copper_order
        if len(cu) >= 2 and {start_layer, end_layer} != {self.top_copper, self.bottom_copper}:
            touches_outer = start_layer in (self.top_copper, self.bottom_copper) or end_layer in (
                self.top_copper,
                self.bottom_copper,
            )
            try:
                adjacent = abs(cu.index(end_layer) - cu.index(start_layer)) == 1
            except ValueError:
                adjacent = False
            if touches_outer and adjacent and drill_mm <= 0.15 + 1.0e-9:
                return "microvia"
            return "blind" if touches_outer else "buried"
        if vtype == "BURIED":
            return "buried"
        if vtype == "BLIND":
            return "blind"
        return "through"

    def _add_via(self, _rid: str, pl: dict[str, Any]) -> None:
        net = self._net_of(pl)
        if net:
            self.net_names.add(net)
        start, end = pl.get("startLayerId"), pl.get("endLayerId")
        drill_mm = max(_mm(pl.get("holeDiameter", 8.0)), 1.0e-3)
        mask_mm = _via_mask_mm(pl)
        x_mm, y_mm = _point_mm(pl, "centerX", "centerY")
        start_layer = self._via_end(start, self.top_copper)
        end_layer = self._via_end(end, self.bottom_copper)
        hole_type = self._classify_via_hole_type(
            start_layer, end_layer, drill_mm, str(pl.get("viaType") or "")
        )
        self.vias.append(
            Via(
                net=net,
                x_mm=x_mm,
                y_mm=y_mm,
                drill_mm=drill_mm,
                pad_mm=max(_mm(pl.get("viaDiameter", 14.0)), drill_mm),
                start_layer=start_layer,
                end_layer=end_layer,
                plating_m=12.0e-6 if hole_type == "microvia" else 20.0e-6,
                hole_type=hole_type,
                solder_mask_expansion_mm=mask_mm,
            )
        )

    def _via_end(self, lid: Any, default: str) -> str:
        if isinstance(lid, int) and not isinstance(lid, bool) and int(lid) in self.copper_ids:
            return self.layer_name(int(lid))
        return default

    def _add_poly(self, _rid: str, pl: dict[str, Any]) -> None:
        lid = int(pl.get("layerId", 0))
        kind = str(pl.get("polyType") or "").upper()
        if kind == "BOARD_OUTLINE" or lid == _BOARD_OUTLINE_LAYER:
            self.outline_paths.extend(self._path(pl))
            return
        net = self._copper_net(pl, lid)
        if net is not None:
            width_mm = max(_mm(pl.get("width") or 0.0), 1.0e-4)
            self._add_strokes(self._path(pl), net, self.layer_name(lid), width_mm)

    def _add_strokes(
        self, paths: Iterable[tuple[Point2D, ...]], net: str, layer: str, width_mm: float
    ) -> None:
        self.traces.extend(
            TraceSegment(
                net=net, layer=layer, start_mm=a, end_mm=b, width_mm=width_mm, editable=False
            )
            for pts in paths
            for a, b in zip(pts, pts[1:], strict=False)
            if math.hypot(b[0] - a[0], b[1] - a[1]) > 1.0e-9
        )

    # -- Copper areas --------------------------------------------------------

    def _add_pour(self, rid: str, pl: dict[str, Any]) -> None:
        lid = int(pl.get("layerId", 0))
        if lid not in self.copper_ids:
            return
        net = self._net_of(pl)
        if net:
            self.net_names.add(net)
        paths = self._path(pl)
        region = PourRegion(
            pour_id=rid,
            net=net,
            layer=self.layer_name(lid),
            exterior_mm=paths[0] if paths else (),
            name=str(pl.get("name") or ""),
            order=int(pl.get("order") or 0),
        )
        self.pours.append(region)
        self._pour_by_id[rid] = region

    def _add_poured(self, rid: str, pl: dict[str, Any]) -> None:
        """POURED -> filled copper (fill=True) and thermal-relief spokes (fill=False)."""
        key = _parse_keyed_id(rid)
        pour_id = str(key[1]) if len(key) >= 2 else ""
        parent = self._pour_by_id.get(pour_id)
        fills = pl.get("pourFill")
        if parent is None or not isinstance(fills, list) or not fills:
            return
        decoded = []
        for item in fills:
            if not isinstance(item, dict):
                continue
            stroke = None if item.get("fill", True) else float(item.get("strokeWidth") or 0.0)
            if stroke is None or stroke > 0.0:
                paths = _parse_path_list(item.get("path"), EPCB2_POURED_UNIT_MIL, self.chord)
                decoded.append((stroke, paths))
        unit_mil, unit_reason = _infer_poured_unit_mil(
            parent.exterior_mm, (path for _, paths in decoded for path in paths)
        )
        if unit_reason is not None:
            self.warnings.append(
                f"POURED {pour_id!r} (net={parent.net!r}, layer={parent.layer!r}): "
                f"poured-copper unit inference ambiguous ({unit_reason}); "
                f"assumed default {unit_mil:g}-mil units."
            )
        scale = unit_mil / EPCB2_POURED_UNIT_MIL
        for stroke, paths in decoded:
            if scale != 1.0:
                paths = [tuple((x * scale, y * scale) for x, y in path) for path in paths]
            if stroke is None:
                self.polygons.extend(
                    _rings_to_copper_polygons(paths, net=parent.net, layer=parent.layer)
                )
            else:
                width_mm = stroke * unit_mil * MIL_TO_MM
                self._add_strokes(paths, parent.net, parent.layer, width_mm)

    def _add_fill(self, pl: dict[str, Any], lid: int, *, arc_angle_scale: float = 1.0) -> None:
        if lid not in self.copper_ids:
            return
        net = self._net_of(pl)
        if net:
            self.net_names.add(net)
        rings = self._path(pl, arc_angle_scale=arc_angle_scale)
        self.polygons.extend(_rings_to_copper_polygons(rings, net=net, layer=self.layer_name(lid)))

    def _add_layer_fill(self, rid: str, pl: dict[str, Any]) -> None:
        # Generated negative-plane copper uses mil coordinates and tenths of a degree for ARC.
        key = _parse_keyed_id(rid)
        fills = pl.get("fill")
        if len(key) >= 2 and isinstance(key[1], int) and isinstance(fills, list):
            for fill in fills:
                if isinstance(fill, dict):
                    self._add_fill(fill, key[1], arc_angle_scale=0.1)

    def _add_region(self, _rid: str, pl: dict[str, Any]) -> None:
        kind = str(pl.get("regionType") or "").upper()
        prohibit = tuple(str(x).upper() for x in (pl.get("prohibitType") or ()) if x)
        if kind != "PROHIBIT" and not prohibit:
            return
        layer = self.layer_name(int(pl.get("layerId", _MULTI_LAYER)))
        reason = f"{kind.lower()}:{','.join(prohibit).lower()}" if prohibit else "prohibit"
        for ring in self._path(pl):
            if len(ring) >= 3:
                self.keepouts.append(
                    KeepoutRegion(
                        layer=layer,
                        exterior_mm=ring if ring[0] == ring[-1] else (*ring, ring[0]),
                        reason=reason,
                        prohibit_types=prohibit,
                    )
                )

    # -- Text ----------------------------------------------------------------

    def _add_string(self, _rid: str, pl: dict[str, Any]) -> None:
        lid = int(pl.get("layerId", 0))
        text = str(pl.get("text") or pl.get("content") or pl.get("string") or "").strip()
        if lid not in (3, 4) or not text:
            return
        raw_origin = pl.get("origin", pl.get("align"))
        if isinstance(raw_origin, int) and not isinstance(raw_origin, bool):
            known = 0 <= raw_origin < len(_PCB_TEXT_ALIGN)
            origin = _PCB_TEXT_ALIGN[raw_origin] if known else "CENTER_MIDDLE"
        else:
            origin = str(raw_origin or "CENTER_MIDDLE")
        self.texts.append(
            SilkscreenText(
                layer=self.layer_name(lid),
                text=text,
                x_mm=_mm(pl.get("x", pl.get("centerX", 0.0))),
                y_mm=_mm(pl.get("y", pl.get("centerY", 0.0))),
                font_size_mm=max(_mm(pl.get("fontSize") or pl.get("height") or 60.0), 0.1),
                angle_deg=float(pl.get("angle", pl.get("rotation", 0.0)) or 0.0),
                origin=origin,
            )
        )

    # -- Components and pads -------------------------------------------------

    def _add_attribute(self, _rid: str, pl: dict[str, Any]) -> None:
        parent_id = str(pl.get("parentId") or "")
        key = str(pl.get("key") or "")
        if parent_id and key:
            key = self._shared_names.setdefault(key, key)
            self._attributes.setdefault(parent_id, {})[key] = str(pl.get("value") or "")

    def _footprint(self, uid: str) -> _Footprint:
        found = self._footprints.get(uid)
        if found is None:
            found = _Footprint(self.state.footprints.pop(uid, None), self.skipped, self.chord)
            self._footprints[uid] = found
        return found

    def _add_component(self, rid: str, pl: dict[str, Any]) -> None:
        attrs = self._attributes.get(rid, {})
        inline = pl.get("attrs") if isinstance(pl.get("attrs"), dict) else {}
        lid = int(pl.get("layerId", 1))
        dev_uid = str(attrs.get("Device") or inline.get("Device") or "")
        fp_uid = (
            attrs.get("Footprint")
            or str(inline.get("Footprint") or "")
            or (self.state._device_attrs.get(dev_uid, {}).get("Footprint", "") if dev_uid else "")
        )
        footprint = self._footprint(fp_uid)
        placement = _FootprintPlacement(
            anchor_mm=(_mm(pl.get("x", 0)), _mm(pl.get("y", 0))),
            origin_mm=footprint.origin_mm,
            angle=float(pl.get("angle") or 0),
            bottom=(lid == 2),
        )
        drawings = []
        for g_lid, paths, width, filled in footprint.graphics:
            if not paths or (g_lid == 48 and footprint.has_silkscreen):
                continue
            on_other_side = g_lid == 4
            drawings.append(
                FootprintGraphic(
                    self.layer_name(2 if placement.bottom != on_other_side else 1),
                    tuple([placement.transform(path) for path in paths]),
                    width,
                    filled,
                )
            )
        merged = {**inline, **attrs}
        component = Component(
            attributes=_device_attributes(merged),
            dnp=str(merged.get("DNP", "")).lower() in {"true", "1", "yes"},
            refdes=attrs.get("Designator") or str(inline.get("Designator") or "") or rid,
            component_id=rid,
            layer=self.layer_name(lid),
            x_mm=placement.anchor_mm[0],
            y_mm=placement.anchor_mm[1],
            angle_deg=placement.angle,
            footprint=fp_uid,
            value=str(merged.get("Value") or merged.get("Name") or ""),
            part_class=str(inline.get("JLCPCB Part Class") or ""),
            footprint_name=footprint.name,
            footprint_graphics=tuple(drawings),
            model_3d=self.state.resolve_3d_binding(merged, fp_uid),
        )
        self.components.append(component)
        self._placed[rid] = (component, placement, lid, footprint)

    def _read_pad_nets(self) -> None:
        # Library replacements can leave PAD_NET records for retired pad IDs.
        # First inspect *all* live IDs. A current, unique primitive takes
        # precedence over a number-only fallback regardless of stream order.
        exact: set[tuple[str, str]] = set()
        for rid in self.state.records["PAD_NET"]:
            key = _parse_keyed_id(rid)
            if len(key) != 4:
                continue
            component_id, pin, pad_id = map(str, key[1:])
            placed = self._placed.get(component_id)
            if placed and pad_id and placed[3].unique_pad_id(pin) == pad_id:
                exact.add((component_id, pin))
        self._each("PAD_NET", lambda rid, pl: self._add_pad_net(rid, pl, exact))

    def _add_pad_net(self, rid: str, pl: dict[str, Any], exact: set[tuple[str, str]]) -> None:
        key = _parse_keyed_id(rid)
        if len(key) < 3:
            return
        pin = str(key[2])
        placed = self._placed.get(str(key[1]))
        if placed is None:
            return
        component, placement, component_lid, footprint = placed
        pad_id = str(key[3]) if len(key) >= 4 else ""
        # Native via bindings repeat the primitive ID in both PAD_NET slots.
        # Never fall back to a numbered pad for an unresolved or ambiguous via.
        is_via = pad_id in footprint.vias or pin in footprint.vias
        if (
            not is_via
            and (component.component_id, pin) in exact
            and not footprint.has_pad_id(pad_id)
        ):
            self._superseded_pad_nets += 1
            return
        net = self._net_of(pl, "padNet")
        if net:
            self.net_names.add(net)
        if is_via:
            shape = footprint.vias.get(pad_id) if pin == pad_id and len(key) == 4 else None
            if shape is not None and not shape.plated and net:
                self.warnings.append(
                    f"Unresolved footprint VIA {component.refdes}.{pin}: "
                    "assigned net on a drill without a copper ring."
                )
                shape = None
        else:
            shape = footprint.pad(pad_id, pin)
        if shape is None:
            size = _mm(20.0)
            self.pads.append(
                Pad(
                    component.refdes,
                    pin,
                    net,
                    component.layer,
                    component.x_mm,
                    component.y_mm,
                    size,
                    size,
                    is_placeholder=True,
                )
            )
            self._placeholder_pads += bool(net)
            return
        lid = _resolve_pad_layer_id(shape.layer_id, component_lid)
        self._place_pad(
            shape, placement, lid, ref=component.refdes, pin=pin, net=net, is_via=is_via
        )

    def _add_free_pad(self, rid: str, pl: dict[str, Any]) -> None:
        net = self._net_of(pl)
        if net:
            self.net_names.add(net)
        shape = _decode_pad_shape(pl)
        self._place_pad(
            shape,
            _FootprintPlacement(),
            shape.layer_id,
            ref=str(pl.get("refdes") or "PAD"),
            pin=str(pl.get("num") or rid),
            net=net,
        )

    def _place_pad(
        self,
        shape: _PadShape,
        placement: _FootprintPlacement,
        lid: int,
        *,
        ref: str,
        pin: str,
        net: str,
        is_via: bool = False,
    ) -> None:
        """Add the pad, and the barrel of a plated through-hole pad as a synthetic via."""
        pad = shape.place(placement, ref=ref, pin=pin, net=net, layer=self.layer_name(lid))
        if is_via:
            pad = replace(pad, is_footprint_via=True)
        self.pads.append(pad)
        is_through = pad.plated and (lid == _MULTI_LAYER or pad.drill_mm > 0.0)
        if is_through and (net or is_via) and self.multilayer:
            drill_mm = pad.drill_mm if is_via else max(pad.drill_mm, 0.2)
            min_land_mm = min(shape.width_mm, shape.height_mm, pad.width_mm, pad.height_mm)
            pad_mm = shape.width_mm if is_via else max(min_land_mm, drill_mm + 0.2)
            self.vias.append(
                Via(
                    net=net,
                    x_mm=pad.x_mm,
                    y_mm=pad.y_mm,
                    drill_mm=drill_mm,
                    pad_mm=pad_mm,
                    solder_mask_expansion_mm=shape.solder_mask_mm if is_via else None,
                    start_layer=self.top_copper,
                    end_layer=self.bottom_copper,
                    is_tht_pad=True,
                )
            )

    def _resolve_pad_aliases(self, declared: set[str], routed: set[str]) -> dict[str, str]:
        """Resolve stale PAD_NET casing only with registry and physical evidence.

        No case folding in the general netlist. Both independently named copper
        and multiple NET declarations veto the repair. Every affected pad must
        be a real SMD land on copper with the registered name and matching side.
        """
        candidates: dict[str, set[str]] = defaultdict(set)
        for name in declared | routed:
            if name.isascii():
                candidates[name.lower()].add(name)
        groups: dict[str, list[int]] = defaultdict(list)
        for i, pad in enumerate(self.pads):
            if pad.net and pad.net not in declared and pad.net not in routed and pad.net.isascii():
                groups[pad.net].append(i)
        aliases: dict[str, str] = {}
        for old, indices in groups.items():
            choices = candidates.get(old.lower(), set())
            if len(choices) != 1 or not choices <= declared:
                continue
            target = next(iter(choices))
            lands = [self.pads[i] for i in indices]
            if any(p.drill_mm or not p.is_conductive for p in lands):
                continue
            try:
                copper: dict[str, list[Polygon]] = defaultdict(list)
                for t in self.traces:
                    if t.net == target:
                        line = LineString((t.start_mm, t.end_mm))
                        copper[t.layer].append(line.buffer(t.width_mm / 2))
                for poly in self.polygons:
                    if poly.net == target:
                        shape = Polygon(poly.exterior_mm, poly.holes_mm)
                        if shape.is_valid:
                            copper[poly.layer].append(shape)
                trees = {layer: STRtree(shapes) for layer, shapes in copper.items()}
                if not all(
                    p.layer in trees
                    and trees[p.layer].query(Point(p.x_mm, p.y_mm), predicate="within").size
                    for p in lands
                ):
                    continue
            except _UNREADABLE:
                # Insufficient geometry cannot prove an alias. Retain the input.
                continue
            aliases[old] = target
            self.net_names.discard(old)
            for i, pad in zip(indices, lands, strict=True):
                self.pads[i] = replace(
                    pad,
                    net=target,
                    copper_polygons=tuple(replace(p, net=target) for p in pad.copper_polygons),
                )
        return aliases

    # -- Assembly ------------------------------------------------------------

    def build(self, default_name: str) -> BoardGeometry:
        meta = next(iter(self._all("META").values()), {})
        name = str(meta.get("title") or "").strip() or default_name
        if name.upper() == "PCB" and default_name:
            name = default_name
        preset = next(iter(self._all("PREFERENCE").values()), {}).get("preferenceConfig")

        self._report_other_pcbs()
        self.read_layers()
        self._each("NET", self._add_net)
        declared_nets = self.net_names.copy()
        self._each("LINE", self._add_line)
        self._each("ARC", self._add_arc)
        self._each("VIA", self._add_via)
        self._each("POUR", self._add_pour)
        self._each("POURED", self._add_poured)
        # FILL and TEARDROP are filled copper, with coordinates in mil and arcs in degrees.
        for rec_type in ("FILL", "TEARDROP"):
            self._each(rec_type, lambda _, pl: self._add_fill(pl, int(pl.get("layerId", 0))))
        self._each("LAYER_FILL", self._add_layer_fill)
        self._each("REGION", self._add_region)
        self._each("POLY", self._add_poly)
        self._each("STRING", self._add_string)
        self._each("ATTR", self._add_attribute)
        self._each("COMPONENT", self._add_component)
        routed_nets = self.net_names - declared_nets
        self._read_pad_nets()
        self._each("PAD", self._add_free_pad)
        pad_aliases = self._resolve_pad_aliases(declared_nets, routed_nets)
        if self._placeholder_pads:
            self.warnings.append(
                f"Footprint library missing for {self._placeholder_pads} pads; fell back to "
                "component centers. Export a full .epro2/.eprj3 archive for accurate pad "
                "coordinates."
            )

        rule_records = self._all("RULE")
        board = BoardGeometry(
            name=name,
            source_eda="jlc-eprj3",
            stackup=self.stackup,
            nets={net: _classify_net(net, self.net_names) for net in sorted(self.net_names)},
            polygons=self.polygons,
            traces=self.traces,
            vias=self.vias,
            pads=self.pads,
            keepouts=self.keepouts,
            components=self.components,
            outline=_assemble_outline(self.outline_paths),
            pours=self.pours,
            layer_id_to_name=self.layer_names,
            parse_warnings=[*self.warnings, *self.skipped.warnings()],
            stackup_preset=(preset.strip() or None) if isinstance(preset, str) else None,
            design_rules=_parse_board_design_rules(rule_records),
            silkscreen_texts=self.texts,
            net_aliases=pad_aliases,
            superseded_pad_net_count=self._superseded_pad_nets,
        )
        board.net_classes = self._net_classes(rule_records)
        summary = summarize_unassigned_copper(board)
        if summary.is_mostly_unassigned:
            board.parse_warnings.append(summary.warning)
        return board

    def _report_other_pcbs(self) -> None:
        if not self.state.skipped_pcb_docs:
            return
        total = self.state.skipped_pcb_docs + 1
        selected = self.state.selected_pcb_ordinal
        loaded = (
            f"skipped empty placeholder PCB(s) and loaded PCB {selected} of {total}"
            if selected > 1
            else f"loaded only the first of {total}"
        )
        self.warnings.append(
            f"Multiple PCB documents: {loaded}. "
            "Select a PCB explicitly to inspect another document."
        )

    def _net_classes(self, rule_records: dict[str, dict[str, Any]]) -> list:
        groups = self.net_groups
        values: dict[str, dict[str, Any]] = {}
        for records in (self._all("NET_CLASS"), self._all("NETCLASS"), rule_records):
            for pl in records.values():
                name = pl.get("netClass") or pl.get("name")
                if not isinstance(name, str):
                    continue
                members = pl.get("nets") or pl.get("netNames") or []
                if isinstance(members, list):
                    groups.setdefault(name, set()).update(n for n in members if isinstance(n, str))
                values.setdefault(name, {}).update(pl)
        return [
            parse_net_class(name, nets, values.get(name))
            for name, nets in sorted(groups.items())
            if nets
        ]


def _assemble_board(
    state: _ParsedBoardState, default_name: str, max_chord_error_mm: float
) -> BoardGeometry:
    """Build the board, consuming the records collected in `state`."""
    return _BoardAssembler(state, max_chord_error_mm).build(default_name)
