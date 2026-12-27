"""Shared schematic data structures, coordinate transforms, and geometry helpers."""

from __future__ import annotations

import contextlib
import json
import math
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from eprjphys.core.schematic_ir import BBox

# Coordinate bucket resolution for schematic wire/pin tip snapping (JLC schematic units).
_SNAP_TOLERANCE: float = 1.5
_PAGE_RECORDS = frozenset(
    {
        "META",
        "COMPONENT",
        "WIRE",
        "LINE",
        "ATTR",
        "NO_CONNECT",
        "NC",
        "NOT_CONNECT",
        "NET_LABEL",
        "LABEL",
        "NET_PORT",
    }
)
_PAGE_LAYOUT_RECORDS = frozenset({"TEXT", "STRING", "RECT", "FRAME", "BORDER"})
_RECORDS_BY_DOCUMENT: dict[str, frozenset[str]] = {
    "SCH": frozenset({"META"}),
    "SCH_PAGE": _PAGE_RECORDS,
    "SCHEMATIC": _PAGE_RECORDS,
    "SYMBOL": frozenset({"CANVAS", "PART", "META", "PIN", "ATTR"}),
    "DEVICE": frozenset({"META", "ATTR"}),
    "INSTANCE": frozenset({"INSTANCE_ATTR"}),
}
# Drawing primitives matter only when the sheet layout is requested.
_LAYOUT_RECORDS_BY_DOCUMENT: dict[str, frozenset[str]] = {
    "SCH_PAGE": _PAGE_LAYOUT_RECORDS,
    "SCHEMATIC": _PAGE_LAYOUT_RECORDS,
    "SYMBOL": frozenset({"RECT", "LINE", "POLY", "CIRCLE", "ARC"}),
}
_ELECTRICAL_TYPE_MAP: dict[str, str] = {
    "0": "unspecified",
    "1": "input",
    "2": "output",
    "3": "bidirectional",
    "4": "power",
    "5": "passive",
    "6": "open_collector",
    "7": "open_emitter",
    "8": "not_connected",
    "IN": "input",
    "INPUT": "input",
    "OUT": "output",
    "OUTPUT": "output",
    "BI": "bidirectional",
    "BIDIRECTIONAL": "bidirectional",
    "IO": "bidirectional",
    "PWR": "power",
    "POWER": "power",
    "PASSIVE": "passive",
    "NC": "not_connected",
    "UNSPECIFIED": "unspecified",
}


def _normalize_electrical_type(raw: Any) -> str:
    if raw is None:
        return "unspecified"
    key = str(raw).strip().upper()
    return _ELECTRICAL_TYPE_MAP.get(key, key.lower() if key else "unspecified")


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        out = float(val)
        return out if math.isfinite(out) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _strip_multipart_suffix(designator: str) -> tuple[str, str]:
    """Only split explicit dot multipart ``U1.1`` -> (``U1``, ``1``)."""
    clean = designator.strip()
    if "." in clean:
        head, tail = clean.rsplit(".", 1)
        if head and tail:
            return head, tail
    return clean, ""


def _extract_text_scalar(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, Mapping):
        for k in ("text", "value", "name", "number", "num"):
            v = raw.get(k)
            if v is not None and str(v).strip():
                return str(v).strip()
        return ""
    return str(raw).strip()


def _extract_device_uuid_from_attrs(attrs: Mapping[str, Any]) -> str:
    for k in ("Device", "device", "deviceUuid"):
        v = attrs.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    dn = attrs.get("DeviceName")
    if isinstance(dn, Mapping):
        uid = dn.get("uuid")
        if isinstance(uid, str) and uid.strip():
            return uid.strip()
    elif isinstance(dn, str) and dn.strip():
        dn_s = dn.strip()
        if dn_s.startswith("{"):
            with contextlib.suppress(json.JSONDecodeError):
                parsed = json.loads(dn_s)
                if isinstance(parsed, Mapping) and isinstance(parsed.get("uuid"), str):
                    return parsed["uuid"].strip()
            return ""
        return dn_s
    return ""


def _point_pairs(raw: Any) -> Iterator[tuple[Any, Any] | None]:
    if not isinstance(raw, list) or not raw:
        return
    if isinstance(raw[0], (int, float)):
        for idx in range(0, len(raw) - 1, 2):
            yield raw[idx], raw[idx + 1]
    else:
        for pair in raw:
            if isinstance(pair, list) and len(pair) >= 2:
                yield pair[0], pair[1]
            elif isinstance(pair, Mapping) and "x" in pair and "y" in pair:
                yield pair["x"], pair["y"]
            else:
                yield None


def _extract_dots_points(raw: Any) -> list[tuple[float, float]]:
    return [(_safe_float(p[0]), _safe_float(p[1])) for p in _point_pairs(raw) if p is not None]


def _extract_wire_polylines(body: Mapping[str, Any]) -> list[tuple[float, float, float, float]]:
    """Extract `(x1, y1, x2, y2)` segments from V2/V3/V4 WIRE `line` / `dots` / `points`."""
    raw = None
    for key in ("line", "dots", "points", "path"):
        cand = body.get(key)
        if isinstance(cand, list) and cand:
            raw = cand
            break
    if not raw:
        return []

    segments: list[tuple[float, float, float, float]] = []

    def _emit_pts(poly: list[Any]) -> None:
        # A malformed vertex breaks connectivity; do not invent (0, 0) or bridge the gap.
        prev = None
        for p in _point_pairs(poly):
            if p is None or any(isinstance(v, bool) for v in p):
                prev = None
                continue
            point = (_safe_float(p[0], math.nan), _safe_float(p[1], math.nan))
            if not all(map(math.isfinite, point)):
                prev = None
                continue
            if prev is not None:
                segments.append((*prev, *point))
            prev = point

    first = raw[0]
    if isinstance(first, (int, float, Mapping)):
        _emit_pts(raw)
    elif isinstance(first, list):
        is_multi_poly = bool(first and isinstance(first[0], (list, Mapping))) or (
            len(first) >= 4
            and len(first) % 2 == 0
            and all(isinstance(v, (int, float)) for v in first[:4])
        )
        if is_multi_poly:
            for poly in raw:
                if isinstance(poly, list):
                    _emit_pts(poly)
        else:
            _emit_pts(raw)
    return segments


@dataclass(slots=True)
class _SymbolPinDef:
    pin_id: str
    x: float
    y: float
    length: float
    rotation_deg: float
    electrical_type: str = "unspecified"
    number: str = ""
    name: str = ""


@dataclass(slots=True)
class _SymbolDef:
    uuid: str
    title: str = ""
    symbol_type: str = ""
    pins: dict[str, _SymbolPinDef] = field(default_factory=dict)
    default_attrs: dict[str, str] = field(default_factory=dict)
    local_points: list[tuple[float, float]] = field(default_factory=list)
    bbox: BBox | None = None  # V4 ``PART.BBOX`` in symbol-local units (normalised)
    doc_uuid: str = ""
    origin: tuple[float, float] = (0.0, 0.0)


@dataclass(slots=True)
class _PageComp:
    comp_id: str
    part_id: str
    x: float
    y: float
    rotation_deg: float
    is_mirror: bool
    comp_type: str = ""
    symbol_uuid: str = ""
    device_uuid: str = ""
    sub_part: str = ""
    attrs: dict[str, str] = field(default_factory=dict)
    pin_num_overrides: dict[str, str] = field(default_factory=dict)
    pin_name_overrides: dict[str, str] = field(default_factory=dict)
    no_connect_pins: set[str] = field(default_factory=set)
    symbol_origin: tuple[float, float] = (0.0, 0.0)


class _UnionFind:
    __slots__ = ("parent",)

    def __init__(self) -> None:
        self.parent: dict[int, int] = {}

    def add(self, x: int) -> int:
        if x not in self.parent:
            self.parent[x] = x
        return x

    def find(self, x: int) -> int:
        root = x
        parent = self.parent
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:
            nxt = parent[x]
            parent[x] = root
            x = nxt
        return root

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            if ra < rb:
                self.parent[rb] = ra
            else:
                self.parent[ra] = rb


def _transform_local_point(
    lx: float,
    ly: float,
    comp: _PageComp,
) -> tuple[float, float]:
    """Transform a symbol-local point ``(lx, ly)`` into schematic page coordinates."""
    # The sheet placement is the SYMBOL canvas origin, not coordinate (0, 0).
    lx -= comp.symbol_origin[0]
    ly -= comp.symbol_origin[1]
    # Positive JLC component angles rotate clockwise in schematic coordinates.
    rad = math.radians(-comp.rotation_deg)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)
    rx = lx * cos_a - ly * sin_a
    ry = lx * sin_a + ly * cos_a
    # isMirror reflects the rotated offset in the sheet's vertical axis
    # through the component origin. Reflecting local X first reverses the
    # effective rotation of quarter-turned symbols.
    if comp.is_mirror:
        rx = -rx
    return (comp.x + rx, comp.y + ry)


def _transform_pin_tip(
    pin: _SymbolPinDef,
    comp: _PageComp,
) -> tuple[float, float]:
    """Transform symbol pin connection point ``(pin.x, pin.y)`` into schematic page coordinates."""
    return _transform_local_point(pin.x, pin.y, comp)


def _compute_symbol_bbox(sym: _SymbolDef, comp: _PageComp) -> BBox:
    """Compute a sheet-coordinate AABB for ``comp`` from symbol graphics and pin stubs."""
    local: list[tuple[float, float]]
    if sym.bbox is not None:
        x1, y1, x2, y2 = sym.bbox
        local = [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]
    else:
        local = sym.local_points
    pts: list[tuple[float, float]] = [_transform_local_point(lx, ly, comp) for lx, ly in local]
    for pdef in sym.pins.values():
        pts.append(_transform_local_point(pdef.x, pdef.y, comp))
        if pdef.length > 0.0:
            rad = math.radians(pdef.rotation_deg)
            pts.append(
                _transform_local_point(
                    pdef.x + pdef.length * math.cos(rad),
                    pdef.y + pdef.length * math.sin(rad),
                    comp,
                )
            )
    if not pts:
        return (comp.x - 10.0, comp.y - 10.0, comp.x + 10.0, comp.y + 10.0)
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    if max_x - min_x < 1.0:
        min_x -= 5.0
        max_x += 5.0
    if max_y - min_y < 1.0:
        min_y -= 5.0
        max_y += 5.0
    return (min_x, min_y, max_x, max_y)


def _estimate_text_bbox(x: float, y: float, text: str, font_size: float = 10.0) -> BBox:
    """Estimate a sheet-coordinate AABB for a schematic label or free text string."""
    fs = max(float(font_size), 6.0)
    width = max(fs, len(text) * fs * 0.6)
    half_h = 0.5 * fs
    return (x, y - half_h, x + width, y + half_h)


def _norm_bbox(x1: float, y1: float, x2: float, y2: float) -> BBox:
    return (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))


def _rect_record_bbox(body: Mapping[str, Any]) -> BBox | None:
    """AABB of a ``RECT`` body: V4 ``dotX1/dotY1/dotX2/dotY2`` or legacy ``x/y/width/height``."""
    if "dotX1" in body or "dotX2" in body:
        x1 = _safe_float(body.get("dotX1"))
        y1 = _safe_float(body.get("dotY1"))
        x2 = _safe_float(body.get("dotX2"))
        y2 = _safe_float(body.get("dotY2"))
    elif "width" in body or "height" in body:
        x1 = _safe_float(body.get("x"))
        y1 = _safe_float(body.get("y"))
        x2 = x1 + _safe_float(body.get("width"))
        y2 = y1 + _safe_float(body.get("height"))
    else:
        return None
    rot = _safe_float(body.get("rotation")) % 360.0
    if rot:
        rad = math.radians(rot)
        c, s = math.cos(rad), math.sin(rad)
        corners = [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]
        moved = [
            (x1 + (px - x1) * c - (py - y1) * s, y1 + (px - x1) * s + (py - y1) * c)
            for px, py in corners
        ]
        xs = [p[0] for p in moved]
        ys = [p[1] for p in moved]
        return (min(xs), min(ys), max(xs), max(ys))
    return _norm_bbox(x1, y1, x2, y2)


__all__ = [
    "_ELECTRICAL_TYPE_MAP",
    "_LAYOUT_RECORDS_BY_DOCUMENT",
    "_PAGE_LAYOUT_RECORDS",
    "_PAGE_RECORDS",
    "_RECORDS_BY_DOCUMENT",
    "_SNAP_TOLERANCE",
    "_PageComp",
    "_SymbolDef",
    "_SymbolPinDef",
    "_UnionFind",
    "_compute_symbol_bbox",
    "_estimate_text_bbox",
    "_extract_device_uuid_from_attrs",
    "_extract_dots_points",
    "_extract_text_scalar",
    "_extract_wire_polylines",
    "_norm_bbox",
    "_normalize_electrical_type",
    "_rect_record_bbox",
    "_safe_float",
    "_strip_multipart_suffix",
    "_transform_local_point",
    "_transform_pin_tip",
]
