"""Dual-path JLC EDA Pro schematic pinout & universal netlist extractor.

Supports three extraction paths (mirroring JLCEDA-MCP reliability):
1. Authoritative EDA host netlist JSON (``eda.sch_ManufactureData.getNetlistFile()``)
   and optional live ``sch_PrimitiveComponent`` + ``sch_PrimitiveWire`` fallback.
2. Offline project archive / directory parsing (``.epro2`` / ``.epru`` / ``.zip`` /
   ``.eprj3`` / ``.esch2``): parses ``SYMBOL``, ``DEVICE``, ``SCH_PAGE``, and
   ``INSTANCE`` JSON-lines records, applies component rotation/mirror transforms to
   symbol pin tips, and runs spatial coordinate clustering + Union-Find connectivity
   across wires, junctions, net labels, power flags, and cross-page ports.
3. PCB pad-net fallback (``.epcb2`` / ``.kicad_pcb`` / PCB-only ``.epro2``) and
   optional schematic-vs-PCB pin parity check when both schematic and PCB exist.
"""

from __future__ import annotations

import contextlib
import io
import json
import math
import re
import zipfile
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from eprjphys.adapters.jlc_eprj3 import (
    _check_zip_archive_metadata,
    _iter_guarded_zip_lines,
    _validate_zip_member,
    _ZipByteBudget,
    load_jlc_board,
)
from eprjphys.adapters.kicad_pcb import load_kicad_board
from eprjphys.core.device_fields import display_field
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.pinout import (
    PinRecord,
    ProjectPinNetlist,
    build_project_pin_netlist,
    natural_sort_key,
)
from eprjphys.core.schematic_ir import (
    BBox,
    SchematicLayoutSnapshot,
    SheetFrameBox,
    SheetLabelBox,
    SheetPinTip,
    SheetSymbolBox,
    SheetTextBox,
    SheetWireSegment,
)

from .device_fields import _device_attributes

# Coordinate bucket resolution for schematic wire/pin tip snapping (JLC schematic units).
_SNAP_TOLERANCE: float = 1.5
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
    except (TypeError, ValueError):
        return default


def _strip_multipart_suffix(designator: str) -> tuple[str, str]:
    """Split ``U1.2`` or ``U1A``? Only split explicit dot multipart ``U1.1`` -> (``U1``, ``1``)."""
    clean = designator.strip()
    if "." in clean:
        head, tail = clean.rsplit(".", 1)
        if head and tail:
            return head, tail
    return clean, ""


def _parse_json_record_line(raw_line: bytes) -> tuple[dict[str, Any], dict[str, Any]] | None:
    line = raw_line.strip()
    if not line:
        return None
    # Format 1: JLC EDA Pro `.epru` / `.epcb2` / `.esch2` `header_json||body_json|`
    # The head never contains `||`; string values in the body may, so split once.
    if b"||" in line:
        try:
            text = line.decode("utf-8", errors="replace").rstrip("|")
            head_text, sep, body_text = text.partition("||")
            if not sep or not body_text:
                return None
            head = json.loads(head_text)
            body = json.loads(body_text)
            if isinstance(head, dict) and isinstance(body, dict):
                return head, body
        except json.JSONDecodeError:
            return None
        return None
    # Format 2: `[header_json, body_json]` array line
    if not line.startswith(b"["):
        return None
    try:
        arr = json.loads(line.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return None
    if not isinstance(arr, list) or len(arr) < 2:
        return None
    head, body = arr[0], arr[1]
    if not isinstance(head, dict) or not isinstance(body, dict):
        return None
    return head, body


# ---------------------------------------------------------------------------
# Path A: Live JLC EDA Host Netlist JSON (eda.sch_ManufactureData.getNetlistFile)
# ---------------------------------------------------------------------------


def extract_pinout_from_eda_netlist(
    payload: Mapping[str, Any] | str,
    *,
    project_name: str = "project",
    source_kind: str = "jlc_eda_netlist",
) -> ProjectPinNetlist:
    """Parse JLCEDA Pro ``getNetlistFile()`` JSON or primitive snapshot into a pin netlist."""
    data: Any = json.loads(payload) if isinstance(payload, str) else payload
    if not isinstance(data, Mapping):
        raise ValueError("EDA netlist payload must be a JSON object.")

    pins: list[PinRecord] = []
    pages: set[str] = set()
    warnings: list[str] = []

    devices: dict[str, dict[str, str]] = {}
    # Format 1: getNetlistFile() JSON -> { components: { uid: { props, pinInfoMap } } }
    comps = data.get("components")
    if isinstance(comps, Mapping):
        for _uid, comp in comps.items():
            if not isinstance(comp, Mapping):
                continue
            props = comp.get("props")
            if not isinstance(props, Mapping):
                props = {}
            raw_des = str(
                props.get("Designator")
                or props.get("designator")
                or comp.get("designator")
                or ""
            ).strip()
            if (
                (
                    not raw_des
                    or raw_des.startswith("?")
                    or raw_des.upper().startswith(("GND", "VCC", "+"))
                )
                and not props.get("Footprint")
                and not props.get("Device")
            ):
                # Skip power/net flag pseudo-components if they carry no real designator
                continue
            designator, part_id = _strip_multipart_suffix(raw_des)
            if info := _device_attributes(props):
                devices[designator] = info
            symbol = str(props.get("Symbol") or props.get("Name") or "").strip()
            footprint = str(props.get("Footprint") or props.get("Package") or "").strip()
            value = str(props.get("Value") or props.get("Manufacturer Part") or "").strip()
            page_title = str(
                props.get("Page") or props.get("Sheet") or comp.get("page") or ""
            ).strip()
            if page_title:
                pages.add(page_title)

            pin_map = comp.get("pinInfoMap")
            if isinstance(pin_map, Mapping):
                for _pid, pinfo in pin_map.items():
                    if not isinstance(pinfo, Mapping):
                        continue
                    pin_num = str(pinfo.get("number") or pinfo.get("pin") or "").strip()
                    if not pin_num:
                        continue
                    pin_name = str(pinfo.get("name") or "").strip()
                    net = str(pinfo.get("net") or "").strip()
                    elec = _normalize_electrical_type(
                        pinfo.get("electricalType") or pinfo.get("electric")
                    )
                    pins.append(
                        PinRecord(
                            designator=designator,
                            pin_number=pin_num,
                            pin_name=pin_name,
                            electrical_type=elec,
                            net=net,
                            page_title=page_title,
                            symbol=symbol,
                            footprint=footprint,
                            value=value,
                            part_id=part_id,
                            no_connect=(elec == "not_connected"),
                        )
                    )

    # Format 2: Live primitive list fallback -> { primitive_pins: [ { designator, pin, ... } ] }
    prim_pins = data.get("primitive_pins")
    if not pins and isinstance(prim_pins, list):
        for item in prim_pins:
            if not isinstance(item, Mapping):
                continue
            raw_des = str(item.get("designator") or "").strip()
            pin_num = str(item.get("pin") or item.get("number") or "").strip()
            if not raw_des or not pin_num:
                continue
            designator, part_id = _strip_multipart_suffix(raw_des)
            if designator not in devices and (info := _device_attributes(item)):
                devices[designator] = info
            page_title = str(item.get("page") or "").strip()
            if page_title:
                pages.add(page_title)
            elec = _normalize_electrical_type(item.get("electrical_type") or item.get("electric"))
            pins.append(
                PinRecord(
                    designator=designator,
                    pin_number=pin_num,
                    pin_name=str(item.get("pin_name") or item.get("name") or "").strip(),
                    electrical_type=elec,
                    net=str(item.get("net") or "").strip(),
                    page_title=page_title,
                    symbol=str(item.get("symbol") or "").strip(),
                    footprint=str(item.get("footprint") or "").strip(),
                    value=str(item.get("value") or "").strip(),
                    part_id=part_id,
                    no_connect=bool(item.get("no_connect")) or (elec == "not_connected"),
                )
            )

    if not pins:
        warnings.append("No schematic component pins found in EDA netlist payload.")

    return build_project_pin_netlist(
        pins,
        project_name=project_name,
        source_kind=source_kind,
        devices=devices,
        pages=pages,
        parse_warnings=warnings,
    )


# ---------------------------------------------------------------------------
# Path B: Offline .epro2 / .epru / .eprj3 / .esch2 Archive Parser
# ---------------------------------------------------------------------------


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


@dataclass(slots=True)
class _PageComp:
    comp_id: str
    part_id: str
    x: float
    y: float
    rotation_deg: float
    is_mirror: bool
    comp_type: str = ""
    attrs: dict[str, str] = field(default_factory=dict)
    pin_num_overrides: dict[str, str] = field(default_factory=dict)
    pin_name_overrides: dict[str, str] = field(default_factory=dict)
    no_connect_pins: set[str] = field(default_factory=set)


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
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[x] != root:
            nxt = self.parent[x]
            self.parent[x] = root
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
    if comp.is_mirror:
        lx = -lx
    # Positive JLC component angles rotate clockwise in schematic coordinates.
    rad = math.radians(-comp.rotation_deg)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)
    rx = lx * cos_a - ly * sin_a
    ry = lx * sin_a + ly * cos_a
    return (comp.x + rx, comp.y + ry)


def _transform_pin_tip(
    pin: _SymbolPinDef,
    comp: _PageComp,
) -> tuple[float, float]:
    """Transform symbol pin connection point ``(pin.x, pin.y)`` into schematic page coordinates."""
    return _transform_local_point(pin.x, pin.y, comp)


def _compute_symbol_bbox(sym: _SymbolDef, comp: _PageComp) -> BBox:
    """Compute a sheet-coordinate AABB for ``comp`` from symbol graphics and pin stubs.

    Mirrors the reference ``partExtent``: the four ``PART.BBOX`` corners (or the
    graphic primitives when no BBOX is stored), every pin tip and every pin base,
    all transformed by the placement rotation/mirror.
    """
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


def _extract_dots_points(raw: Any) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    if not isinstance(raw, list) or not raw:
        return pts
    if isinstance(raw[0], (int, float)):
        for idx in range(0, len(raw) - 1, 2):
            pts.append((_safe_float(raw[idx]), _safe_float(raw[idx + 1])))
    else:
        for pair in raw:
            if isinstance(pair, list) and len(pair) >= 2:
                pts.append((_safe_float(pair[0]), _safe_float(pair[1])))
            elif isinstance(pair, Mapping) and "x" in pair and "y" in pair:
                pts.append((_safe_float(pair.get("x")), _safe_float(pair.get("y"))))
    return pts


def _norm_bbox(x1: float, y1: float, x2: float, y2: float) -> BBox:
    return (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))


def _rect_record_bbox(body: Mapping[str, Any]) -> BBox | None:
    """AABB of a ``RECT`` body: V4 ``dotX1/dotY1/dotX2/dotY2`` or legacy ``x/y/width/height``.

    A non-zero ``rotation`` pivots around corner 1, as the V4 format documents.
    """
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


def _iter_archive_record_streams(
    source: Path | bytes,
    *,
    filename: str | None = None,
) -> Iterator[tuple[str, Iterator[bytes]]]:
    """Yield ``(member_name, line_iter)`` for ``.epro2``/``.zip`` archives, dirs, or files."""
    if isinstance(source, bytes):
        if zipfile.is_zipfile(io.BytesIO(source)):
            with zipfile.ZipFile(io.BytesIO(source), "r") as zf:
                infos = [i for i in zf.infolist() if not i.is_dir()]
                for info in infos:
                    _validate_zip_member(info.filename)
                selected = [
                    i
                    for i in infos
                    if i.filename.lower().endswith(
                        (".epru", ".esch2", ".esch", ".esym2", ".esym", ".einst2", ".json")
                    )
                    or "/" in i.filename
                ]
                _check_zip_archive_metadata(selected)
                budget = _ZipByteBudget()
                for info in selected:
                    yield info.filename, _iter_guarded_zip_lines(zf, info, budget)
        else:
            yield (filename or "schematic.esch2"), iter(source.splitlines())
        return

    path = Path(source)
    if path.is_dir():
        for child in sorted(path.rglob("*")):
            if child.is_file() and child.suffix.lower() in {
                ".epru",
                ".esch2",
                ".esch",
                ".esym2",
                ".esym",
                ".einst2",
            }:
                yield str(child.relative_to(path)), iter(child.read_bytes().splitlines())
        return

    if zipfile.is_zipfile(path):
        from eprjphys.core.vault_crypto import board_zip_source

        with zipfile.ZipFile(board_zip_source(path), "r") as zf:
            infos = [i for i in zf.infolist() if not i.is_dir()]
            for info in infos:
                _validate_zip_member(info.filename)
            selected = [
                i
                for i in infos
                if i.filename.lower().endswith(
                    (".epru", ".esch2", ".esch", ".esym2", ".esym", ".einst2")
                )
                or i.filename.lower().startswith(("sheet/", "symbol/", "device/", "instance/"))
            ]
            if not selected:
                selected = infos
            _check_zip_archive_metadata(selected)
            budget = _ZipByteBudget()
            for info in selected:
                yield info.filename, _iter_guarded_zip_lines(zf, info, budget)
    else:
        from eprjphys.core.vault_crypto import open_board_stream

        with open_board_stream(path) as stream:
            yield path.name, iter(stream.read().splitlines())


def _page_labels(pages):
    """Readable, case-insensitively unique selectors in stable source order."""
    titles = [
        display_field(str(p["title"]).strip()) or f"Page {i}"
        for i, p in enumerate(pages, 1)
    ]
    reserved = Counter(name.casefold() for name in titles)
    sequence = Counter()
    for name in titles:
        key = name.casefold()
        if reserved[key] == 1:
            yield name
            continue
        while True:
            sequence[key] += 1
            label = f"{name} [{sequence[key]}]"
            if label.casefold() not in reserved:
                reserved[label.casefold()] = 1
                yield label
                break


def _parse_jlc_schematic_documents(
    streams: Iterable[tuple[str, Iterator[bytes]]],
    devices: dict[str, dict[str, str]],
    *,
    layout_out: SchematicLayoutSnapshot | None = None,
    unique_labels: bool = False,
    schematic_board: str | None = None,
) -> tuple[list[PinRecord], list[str], list[str]]:
    """Parse JLCEDA Pro SYMBOL + SCH_PAGE + INSTANCE records into pin records."""
    symbols: dict[str, _SymbolDef] = {}
    library: dict[str, dict[str, str]] = {}
    pages_data: list[dict[str, Any]] = []
    schematic_owners: dict[str, str] = {}
    warnings: list[str] = []

    for member_name, lines in streams:
        doc_type: str = ""
        doc_uuid: str = ""
        cur_sym: _SymbolDef | None = None
        cur_page: dict[str, Any] | None = None

        for raw_line in lines:
            parsed = _parse_json_record_line(raw_line)
            if parsed is None:
                continue
            head, body = parsed
            rtype = str(head.get("type") or "").upper()
            rid = str(head.get("id") or "")

            if rtype == "DOCHEAD":
                doc_type = str(body.get("docType") or "").upper()
                doc_uuid = str(body.get("uuid") or member_name)
                cur_sym = None
                cur_page = None
                if doc_type == "SYMBOL":
                    cur_sym = symbols.setdefault(doc_uuid, _SymbolDef(uuid=doc_uuid))
                    cur_sym.symbol_type = str(body.get("symbolType") or "")
                elif doc_type in {"SCH_PAGE", "SCHEMATIC"}:
                    cur_page = {
                        "uuid": doc_uuid,
                        "title": Path(member_name).stem,
                        "components": {},
                        "wire_segments": [],  # (wire_id, x1, y1, x2, y2)
                        "wire_nets": {},  # wire_id -> net_name
                        "net_labels": [],  # (x, y, net_name)
                        "no_connects": [],  # (x, y)
                        "texts": [],  # (text, x, y, font_size)
                        "frames": [],  # (kind, title, bbox)
                    }
                    pages_data.append(cur_page)
                continue

            if doc_type == "SCH" and rtype == "META":
                schematic_owners[doc_uuid] = str(body.get("board") or "")
                continue
            if doc_type == "DEVICE" and rtype == "META":
                attrs = body.get("attributes")
                info = _device_attributes(attrs) if isinstance(attrs, Mapping) else {}
                title = str(body.get("title") or "").strip()
                if title and not re.fullmatch(r"(?i)([a-f\d]{16}){1,2}", title):
                    info["title"] = title[:160]
                library[doc_uuid] = info
                continue
            if doc_type == "SYMBOL" and cur_sym is not None:
                if rtype == "PART" and rid:
                    # Index symbol by partId (e.g. "USBLC6-2SC6.1") for SCH_PAGE COMPONENT lookup.
                    part_sym = symbols.setdefault(rid, _SymbolDef(uuid=rid))
                    part_sym.title = str(body.get("title") or cur_sym.title or rid)
                    part_sym.symbol_type = cur_sym.symbol_type
                elif rtype == "META":
                    meta_title = str(body.get("title") or "")
                    if meta_title:
                        cur_sym.title = meta_title
                    sym_doc_type = body.get("docType")
                    if sym_doc_type in (17, 18, "NET_FLAG", "NET_PORT"):
                        cur_sym.symbol_type = "NET_FLAG"
                elif rtype == "PIN":
                    part_key = str(body.get("partId") or "")
                    target_sym = (
                        symbols.setdefault(part_key, _SymbolDef(uuid=part_key))
                        if part_key
                        else cur_sym
                    )
                    pdef = _SymbolPinDef(
                        pin_id=rid,
                        x=_safe_float(body.get("x")),
                        y=_safe_float(body.get("y")),
                        length=_safe_float(body.get("length")),
                        rotation_deg=_safe_float(body.get("rotation")),
                        electrical_type=_normalize_electrical_type(
                            body.get("electric") or body.get("electricalType")
                        ),
                    )
                    target_sym.pins[rid] = pdef
                    if target_sym is not cur_sym:
                        cur_sym.pins[rid] = pdef
                elif rtype == "ATTR":
                    part_key = str(body.get("partId") or "")
                    target_sym = symbols.get(part_key) if part_key else cur_sym
                    if target_sym is None:
                        target_sym = cur_sym
                    parent_id = str(body.get("parentId") or "")
                    key = str(body.get("key") or "")
                    val = str(body.get("value") or "")
                    key_u = key.upper()
                    pin_target = target_sym.pins.get(parent_id) or cur_sym.pins.get(parent_id)
                    if pin_target is not None:
                        if key_u in {"NUMBER", "PIN NUMBER", "PIN_NUMBER"}:
                            pin_target.number = val
                        elif key_u in {"NAME", "PIN NAME", "PIN_NAME"}:
                            pin_target.name = val
                        elif key_u in {"PIN TYPE", "PIN_TYPE", "ELECTRIC", "ELECTRICAL TYPE"}:
                            pin_target.electrical_type = _normalize_electrical_type(val)
                    elif key:
                        target_sym.default_attrs[key] = val
                        if target_sym is not cur_sym:
                            cur_sym.default_attrs[key] = val
                elif rtype in {"RECT", "LINE", "POLY", "CIRCLE", "ARC"}:
                    part_key = str(body.get("partId") or "")
                    target_sym = symbols.get(part_key) if part_key else cur_sym
                    if target_sym is None:
                        target_sym = cur_sym
                    sym_pts: list[tuple[float, float]] = []
                    if rtype == "RECT":
                        rx = _safe_float(body.get("x"))
                        ry = _safe_float(body.get("y"))
                        rw = _safe_float(body.get("width"))
                        rh = _safe_float(body.get("height"))
                        sym_pts.extend([(rx, ry), (rx + rw, ry - rh), (rx + rw, ry + rh)])
                    elif rtype in {"LINE", "ARC"}:
                        sym_pts.extend(
                            [
                                (_safe_float(body.get("startX")), _safe_float(body.get("startY"))),
                                (_safe_float(body.get("endX")), _safe_float(body.get("endY"))),
                            ]
                        )
                    elif rtype == "POLY":
                        sym_pts.extend(_extract_dots_points(body.get("dots") or body.get("points")))
                    elif rtype == "CIRCLE":
                        cx = _safe_float(body.get("cx", body.get("x")))
                        cy = _safe_float(body.get("cy", body.get("y")))
                        cr = abs(_safe_float(body.get("r", body.get("radius"))))
                        sym_pts.extend([(cx - cr, cy - cr), (cx + cr, cy + cr)])
                    if sym_pts:
                        target_sym.local_points.extend(sym_pts)
                        if target_sym is not cur_sym:
                            cur_sym.local_points.extend(sym_pts)
                continue

            if doc_type in {"SCH_PAGE", "SCHEMATIC"} and cur_page is not None:
                if rtype == "META":
                    cur_page["schematic"] = str(body.get("schematic") or "")
                    if body.get("title"):
                        cur_page["title"] = str(body["title"])
                elif rtype == "COMPONENT":
                    part_id = str(
                        body.get("partId") or body.get("symbolId") or body.get("uuid") or ""
                    )
                    comp = _PageComp(
                        comp_id=rid,
                        part_id=part_id,
                        x=_safe_float(body.get("x")),
                        y=_safe_float(body.get("y")),
                        rotation_deg=_safe_float(body.get("rotation") or body.get("angle")),
                        is_mirror=bool(body.get("isMirror") or body.get("mirror")),
                        comp_type=str(body.get("componentType") or body.get("type") or ""),
                    )
                    raw_attrs = body.get("attrs")
                    if isinstance(raw_attrs, Mapping):
                        for ak, av in raw_attrs.items():
                            if av is not None:
                                comp.attrs[str(ak)] = str(av)
                    cur_page["components"][rid] = comp
                elif rtype == "WIRE":
                    # Some versions store polyline dots directly on WIRE
                    dots = body.get("dots")
                    if isinstance(dots, list):
                        pts: list[tuple[float, float]] = []
                        if dots and isinstance(dots[0], (int, float)):
                            for idx in range(0, len(dots) - 1, 2):
                                pts.append((_safe_float(dots[idx]), _safe_float(dots[idx + 1])))
                        elif dots and isinstance(dots[0], list):
                            for pair in dots:
                                if isinstance(pair, list) and len(pair) >= 2:
                                    pts.append((_safe_float(pair[0]), _safe_float(pair[1])))
                        for idx in range(len(pts) - 1):
                            cur_page["wire_segments"].append(
                                (rid, pts[idx][0], pts[idx][1], pts[idx + 1][0], pts[idx + 1][1])
                            )
                    if body.get("net"):
                        cur_page["wire_nets"][rid] = str(body["net"]).strip()
                elif rtype == "LINE":
                    wg = str(body.get("lineGroup") or rid)
                    cur_page["wire_segments"].append(
                        (
                            wg,
                            _safe_float(body.get("startX")),
                            _safe_float(body.get("startY")),
                            _safe_float(body.get("endX")),
                            _safe_float(body.get("endY")),
                        )
                    )
                elif rtype in {"NO_CONNECT", "NC", "NOT_CONNECT"}:
                    cur_page["no_connects"].append(
                        (_safe_float(body.get("x")), _safe_float(body.get("y")))
                    )
                elif rtype in {"NET_LABEL", "LABEL"}:
                    ltext = str(
                        body.get("net") or body.get("text") or body.get("name") or ""
                    ).strip()
                    if ltext:
                        cur_page["net_labels"].append(
                            (_safe_float(body.get("x")), _safe_float(body.get("y")), ltext)
                        )
                elif rtype in {"TEXT", "STRING"}:
                    tval = str(
                        body.get("text") or body.get("content") or body.get("value") or ""
                    ).strip()
                    if tval:
                        cur_page["texts"].append(
                            (
                                tval,
                                _safe_float(body.get("x")),
                                _safe_float(body.get("y")),
                                _safe_float(body.get("fontSize", body.get("size", 10.0)), 10.0),
                            )
                        )
                elif rtype in {"RECT", "FRAME", "BORDER"}:
                    rx = _safe_float(body.get("x"))
                    ry = _safe_float(body.get("y"))
                    rw = _safe_float(body.get("width"))
                    rh = _safe_float(body.get("height"))
                    if abs(rw) > 1.0 and abs(rh) > 1.0:
                        min_x, max_x = min(rx, rx + rw), max(rx, rx + rw)
                        min_y, max_y = min(ry, ry + rh), max(ry, ry + rh)
                        is_frame = rtype in {"FRAME", "BORDER"} or (max_x - min_x) >= 400.0
                        fkind = "frame" if is_frame else "block"
                        ftitle = str(body.get("title") or body.get("name") or "").strip()
                        cur_page["frames"].append((fkind, ftitle, (min_x, min_y, max_x, max_y)))
                elif rtype == "ATTR":
                    # Some exports place every ATTR before its parent COMPONENT.
                    cur_page.setdefault("pending_attrs", []).append(body)

    # Resolve ownership after the stream: SCH metadata can follow SCH_PAGE.
    # Unlinked boards must not inherit arbitrary pins from reused designators.
    if schematic_board is not None:
        pages_data = [
            page for page in pages_data
            if schematic_board and schematic_owners.get(page.get("schematic")) == schematic_board
        ]

    # Resolve connectivity per page using spatial snapping + Union-Find
    all_pins: list[PinRecord] = []
    page_titles: list[str] = []

    titles = _page_labels(pages_data) if unique_labels else (str(p["title"]) for p in pages_data)
    for page, title in zip(pages_data, titles, strict=True):
        component_ids = sorted(page["components"], key=len, reverse=True)
        for body in page.pop("pending_attrs", ()):
            parent_id = str(body.get("parentId") or "")
            key = str(body.get("key") or "")
            val = str(body.get("value") or "")
            if not key:
                continue
            if parent_id in page["components"]:
                page["components"][parent_id].attrs[key] = val
            elif key.upper() == "NET" and parent_id:
                page["wire_nets"][parent_id] = val.strip()
                if "x" in body and "y" in body:
                    page["net_labels"].append(
                        (
                            _safe_float(body.get("x")),
                            _safe_float(body.get("y")),
                            val.strip(),
                        )
                    )
            else:
                # Composite parent IDs can use a dot, a hyphen or no delimiter.
                for cid in component_ids:
                    if not parent_id.startswith(cid):
                        continue
                    suffix = parent_id[len(cid) :].lstrip(".-")
                    if not suffix:
                        continue
                    comp = page["components"][cid]
                    if key.upper() in {"NUMBER", "PIN NUMBER", "PIN_NUMBER"}:
                        comp.pin_num_overrides[suffix] = val
                    elif key.upper() in {"NAME", "PIN NAME", "PIN_NAME"}:
                        comp.pin_name_overrides[suffix] = val
                    elif key.upper() == "NO_CONNECT":
                        if val.strip().lower() in {"1", "true", "yes"}:
                            comp.no_connect_pins.add(suffix)
                        else:
                            comp.no_connect_pins.discard(suffix)
                    break
        page_titles.append(title)
        uf = _UnionFind()
        # Spatial hash bucket -> representative node id
        buckets: dict[tuple[int, int], int] = {}
        node_to_net: dict[int, str] = {}
        next_node = 1

        def _point_node(
            x: float,
            y: float,
            *,
            _buckets: dict[tuple[int, int], int] = buckets,
            _uf: _UnionFind = uf,
        ) -> int:
            nonlocal next_node
            bx = round(x / _SNAP_TOLERANCE)
            by = round(y / _SNAP_TOLERANCE)
            # Check 3x3 neighborhood for snapped match
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    existing = _buckets.get((bx + dx, by + dy))
                    if existing is not None:
                        return existing
            nid = next_node
            next_node += 1
            _uf.add(nid)
            _buckets[(bx, by)] = nid
            return nid

        def _attach_net(
            nid: int,
            net_name: str,
            *,
            _uf: _UnionFind = uf,
            _node_to_net: dict[int, str] = node_to_net,
        ) -> None:
            clean = net_name.strip()
            if not clean:
                return
            root = _uf.find(nid)
            prev = _node_to_net.get(root)
            if not prev or (prev.startswith("$") and not clean.startswith("$")):
                _node_to_net[root] = clean

        # 1. Wire segments
        wire_rep: dict[str, int] = {}
        for wid, x1, y1, x2, y2 in page["wire_segments"]:
            n1 = _point_node(x1, y1)
            n2 = _point_node(x2, y2)
            uf.union(n1, n2)
            prev_w = wire_rep.get(wid)
            if prev_w is not None:
                uf.union(prev_w, n1)
            else:
                wire_rep[wid] = n1

        # 2. Wire net labels & floating net labels
        for wid, net_name in page["wire_nets"].items():
            rep = wire_rep.get(wid)
            if rep is not None:
                _attach_net(rep, net_name)
        for lx, ly, net_name in page["net_labels"]:
            _attach_net(_point_node(lx, ly), net_name)

        # 3. No-connect markers
        nc_nodes: set[int] = set()
        for nx, ny in page["no_connects"]:
            nc_nodes.add(_point_node(nx, ny))

        # 4. Component pins (separate power/net-port flags from real components)
        page_pin_entries: list[tuple[int, float, float, PinRecord]] = []
        for comp in page["components"].values():
            sym = symbols.get(comp.part_id)
            if sym is None:
                continue
            merged_attrs = {**sym.default_attrs, **comp.attrs}
            raw_des = (
                merged_attrs.get("Designator")
                or merged_attrs.get("Name")
                or ""
            ).strip()
            net_attr = (merged_attrs.get("Net") or merged_attrs.get("NET") or "").strip()
            sym_type_u = (sym.symbol_type or comp.comp_type).upper()
            is_net_flag = (
                sym_type_u in {"NET_FLAG", "NET_PORT", "POWER", "GND", "FLAG"}
                or (bool(net_attr) and len(sym.pins) == 1 and not merged_attrs.get("Footprint"))
            )

            if is_net_flag:
                flag_net = net_attr or raw_des or sym.title
                for pdef in sym.pins.values():
                    px, py = _transform_pin_tip(pdef, comp)
                    _attach_net(_point_node(px, py), flag_net)
                if layout_out is not None:
                    bbox = _compute_symbol_bbox(sym, comp)
                    is_port = sym_type_u in {"NET_PORT", "PORT"}
                    is_power = not is_port
                    layout_out.symbols.append(
                        SheetSymbolBox(
                            refdes=raw_des or flag_net or comp.comp_id,
                            page_name=title,
                            origin_x=comp.x,
                            origin_y=comp.y,
                            bbox_sheet=bbox,
                            rotation_deg=comp.rotation_deg,
                            is_power_flag=is_power,
                            is_net_port=is_port,
                            device_title=sym.title,
                            value=flag_net,
                        )
                    )
                    if flag_net:
                        layout_out.labels.append(
                            SheetLabelBox(
                                page_name=title,
                                text=flag_net,
                                x_sheet=comp.x,
                                y_sheet=comp.y,
                                bbox_sheet=bbox,
                                kind="port" if is_port else "power",
                                net=flag_net,
                            )
                        )
                continue

            if not raw_des:
                continue
            designator, part_id = _strip_multipart_suffix(raw_des)
            # Resolve after reading every member. DEVICE documents can follow the page.
            info = {**library.get(merged_attrs.get("Device", ""), {}),
                    **_device_attributes(merged_attrs)}
            if info:
                devices[designator] = info
            footprint = merged_attrs.get("Footprint", "").strip()
            value = (merged_attrs.get("Value") or merged_attrs.get("Device") or "").strip()
            symbol_name = (merged_attrs.get("Symbol") or sym.title or "").strip()

            if layout_out is not None:
                layout_out.symbols.append(
                    SheetSymbolBox(
                        refdes=designator,
                        page_name=title,
                        origin_x=comp.x,
                        origin_y=comp.y,
                        bbox_sheet=_compute_symbol_bbox(sym, comp),
                        rotation_deg=comp.rotation_deg,
                        is_power_flag=False,
                        is_net_port=False,
                        device_title=info.get("title") or symbol_name,
                        value=value,
                    )
                )

            for pid, pdef in sym.pins.items():
                pin_num = (comp.pin_num_overrides.get(pid) or pdef.number or pid).strip()
                pin_name = (comp.pin_name_overrides.get(pid) or pdef.name or "").strip()
                px, py = _transform_pin_tip(pdef, comp)
                pnode = _point_node(px, py)
                page_pin_entries.append(
                    (
                        pnode,
                        px,
                        py,
                        PinRecord(
                            designator=designator,
                            pin_number=pin_num,
                            pin_name=pin_name,
                            electrical_type=pdef.electrical_type,
                            net="",
                            page_title=title,
                            symbol=symbol_name,
                            footprint=footprint,
                            value=value,
                            part_id=part_id,
                            no_connect=(
                                pdef.electrical_type == "not_connected"
                                or pid in comp.no_connect_pins
                            ),
                        ),
                    )
                )

        # Propagate net names to final Union-Find roots
        final_root_net: dict[int, str] = {}
        for nid, net_name in node_to_net.items():
            root = uf.find(nid)
            prev = final_root_net.get(root)
            if not prev or (prev.startswith("$") and not net_name.startswith("$")):
                final_root_net[root] = net_name

        nc_roots = {uf.find(n) for n in nc_nodes}

        # Group unnamed connected islands that link >= 2 pins into deterministic auto-nets
        island_pins: dict[int, list[PinRecord]] = {}
        for pnode, _px, _py, prec in page_pin_entries:
            root = uf.find(pnode)
            if root not in final_root_net:
                island_pins.setdefault(root, []).append(prec)

        for root, members in island_pins.items():
            if len(members) >= 2:
                anchor = min(
                    members,
                    key=lambda m: (natural_sort_key(m.designator), natural_sort_key(m.pin_number)),
                )
                final_root_net[root] = f"NET_AUTO_{anchor.designator}_{anchor.pin_number}"

        for pnode, px, py, prec in page_pin_entries:
            root = uf.find(pnode)
            resolved_net = final_root_net.get(root, "")
            is_nc = prec.no_connect or (root in nc_roots)
            all_pins.append(
                PinRecord(
                    designator=prec.designator,
                    pin_number=prec.pin_number,
                    pin_name=prec.pin_name,
                    electrical_type=prec.electrical_type,
                    net=resolved_net,
                    page_title=prec.page_title,
                    symbol=prec.symbol,
                    footprint=prec.footprint,
                    value=prec.value,
                    part_id=prec.part_id,
                    no_connect=is_nc,
                )
            )
            if layout_out is not None:
                layout_out.pins.append(
                    SheetPinTip(
                        refdes=prec.designator,
                        pin_number=prec.pin_number,
                        x_sheet=px,
                        y_sheet=py,
                        pin_name=prec.pin_name,
                        electrical_type=prec.electrical_type,
                        no_connect=is_nc,
                        net=resolved_net,
                        page_name=title,
                    )
                )

        if layout_out is not None:
            layout_out.pages.append(title)
            for wid, x1, y1, x2, y2 in page["wire_segments"]:
                w_root = uf.find(_point_node(x1, y1))
                w_net = final_root_net.get(w_root) or page["wire_nets"].get(wid, "")
                layout_out.wires.append(
                    SheetWireSegment(
                        page_name=title,
                        start=(x1, y1),
                        end=(x2, y2),
                        net=w_net,
                        wire_id=wid,
                    )
                )
            for lx, ly, net_name in page["net_labels"]:
                layout_out.labels.append(
                    SheetLabelBox(
                        page_name=title,
                        text=net_name,
                        x_sheet=lx,
                        y_sheet=ly,
                        bbox_sheet=_estimate_text_bbox(lx, ly, net_name),
                        kind="label",
                        net=net_name,
                    )
                )
            for tval, tx, ty, fsize in page["texts"]:
                layout_out.texts.append(
                    SheetTextBox(
                        page_name=title,
                        text=tval,
                        bbox_sheet=_estimate_text_bbox(tx, ty, tval, fsize),
                    )
                )
            for fkind, ftitle, fbbox in page["frames"]:
                layout_out.frames.append(
                    SheetFrameBox(
                        page_name=title,
                        bbox_sheet=fbbox,
                        kind=fkind,
                        title=ftitle,
                    )
                )

    if layout_out is not None and warnings:
        layout_out.parse_warnings.extend(warnings)
    return all_pins, page_titles, warnings


def _extract_pcb_fallback_pins(
    source: Path | bytes,
    *,
    filename: str | None = None,
) -> list[PinRecord]:
    """Fallback: extract pad-level pinout from PCB geometry when no schematic pages exist."""
    import tempfile

    tmp_path: Path | None = None
    try:
        if isinstance(source, bytes):
            suffix = Path(filename or "board.epro2").suffix or ".epro2"
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tf:
                tf.write(source)
                tmp_path = Path(tf.name)
        path = tmp_path if tmp_path else Path(source)
        if path.suffix.lower() in {".kicad_pro", ".kicad_pcb"}:
            board = load_kicad_board(path)
        else:
            board = load_jlc_board(path)
    except Exception:
        return []
    finally:
        if tmp_path is not None and tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()

    return _board_pins(board)


def _board_pins(board: BoardGeometry) -> list[PinRecord]:
    comp_lookup = {c.refdes: c for c in board.components}
    pins: list[PinRecord] = []
    for pad in board.pads:
        if not pad.refdes or not pad.pin:
            continue
        comp = comp_lookup.get(pad.refdes)
        pins.append(
            PinRecord(
                designator=pad.refdes,
                pin_number=pad.pin,
                net=pad.net or "",
                pin_name=comp.pin_functions.get(pad.pin, "") if comp else "",
                electrical_type=comp.pin_types.get(pad.pin, "unspecified")
                if comp
                else "unspecified",
                footprint=comp.footprint if comp else "",
                value=comp.value if comp else "",
            )
        )
    return pins


def _compute_pcb_parity(
    sch_pins: list[PinRecord],
    pcb_pins: list[PinRecord],
) -> dict[str, Any]:
    """Compare schematic pin nets against PCB pad nets when both exist in the archive."""
    sch_map = {
        (p.designator, p.pin_number): p.net for p in sch_pins if p.designator and p.pin_number
    }
    pcb_map = {
        (p.designator, p.pin_number): p.net for p in pcb_pins if p.designator and p.pin_number
    }
    sch_refs = {d for d, _ in sch_map}
    pcb_refs = {d for d, _ in pcb_map}

    net_mismatches: list[dict[str, str]] = []
    common_keys = sorted(
        set(sch_map) & set(pcb_map),
        key=lambda k: (natural_sort_key(k[0]), natural_sort_key(k[1])),
    )
    for key in common_keys:
        s_net, p_net = sch_map[key], pcb_map[key]
        if s_net and p_net and s_net != p_net:
            net_mismatches.append(
                {"designator": key[0], "pin": key[1], "schematic_net": s_net, "pcb_net": p_net}
            )

    return {
        "pcb_checked": True,
        "schematic_only_components": sorted(sch_refs - pcb_refs, key=natural_sort_key),
        "pcb_only_components": sorted(pcb_refs - sch_refs, key=natural_sort_key),
        "net_mismatch_count": len(net_mismatches),
        "net_mismatches": net_mismatches[:50],
    }


def enrich_component_fields(board, source):
    """Join sanitized schematic fields by designator while retaining PCB overrides."""
    devices = {}
    pins, _, _ = _parse_jlc_schematic_documents(_iter_archive_record_streams(source), devices)
    names: dict[str, dict[str, str]] = {}
    types: dict[str, dict[str, str]] = {}
    for pin in pins:
        if pin.no_connect:
            continue
        if pin.pin_name:
            names.setdefault(pin.designator, {})[pin.pin_number] = pin.pin_name
        if pin.electrical_type != "unspecified":
            types.setdefault(pin.designator, {})[pin.pin_number] = pin.electrical_type
    if devices or names or types:
        board.components = [
            replace(
                part,
                attributes=devices.get(part.refdes, {}) | part.attributes,
                pin_functions=names.get(part.refdes, {}) | part.pin_functions,
                pin_types=types.get(part.refdes, {}) | part.pin_types,
                value=part.value or devices.get(part.refdes, {}).get("value", ""),
            )
            for part in board.components
        ]


def with_pcb_parity(netlist: ProjectPinNetlist, board: BoardGeometry) -> ProjectPinNetlist:
    """Compare cached schematic pins to an already parsed board, without opening the archive."""
    if netlist.source_kind == "jlc_epro2_schematic" and (pins := _board_pins(board)):
        return replace(netlist, pcb_parity=_compute_pcb_parity(netlist.iter_pins(), pins))
    return netlist


def extract_project_pinout(
    source: Path | str | bytes,
    *,
    filename: str | None = None,
    project_name: str | None = None,
    include_pcb_parity: bool = True,
    board: BoardGeometry | None = None,
    board_loader: Callable[[], BoardGeometry | None] | None = None,
    page_pins: list[PinRecord] | None = None,
    schematic_board: str | None = None,
) -> ProjectPinNetlist:
    """Extract universal pinout & netlist from ``.epro2``/``.eprj3``/``.esch2`` or EDA netlist."""
    src_obj: Path | bytes = Path(source) if isinstance(source, str) else source
    resolved_name = (
        project_name
        or (Path(filename).stem if filename else None)
        or (src_obj.stem if isinstance(src_obj, Path) else "project")
    )

    # 1. If input is a JSON file/bytes containing EDA getNetlistFile() export, parse directly.
    raw_json_obj: dict[str, Any] | None = None
    if isinstance(src_obj, bytes) and not zipfile.is_zipfile(io.BytesIO(src_obj)):
        stripped = src_obj.lstrip()
        if stripped.startswith(b"{"):
            try:
                parsed = json.loads(stripped.decode("utf-8"))
                if isinstance(parsed, dict) and (
                    "components" in parsed or "primitive_pins" in parsed
                ):
                    raw_json_obj = parsed
            except json.JSONDecodeError:
                pass
    elif isinstance(src_obj, Path) and src_obj.is_file() and src_obj.suffix.lower() == ".json":
        parsed = json.loads(src_obj.read_text(encoding="utf-8"))
        if isinstance(parsed, dict) and ("components" in parsed or "primitive_pins" in parsed):
            raw_json_obj = parsed

    if raw_json_obj is not None:
        return extract_pinout_from_eda_netlist(
            raw_json_obj,
            project_name=resolved_name,
            source_kind="jlc_eda_netlist",
        )

    # 2. Parse JLC schematic archive / directory / .esch2
    streams = _iter_archive_record_streams(src_obj, filename=filename)
    devices: dict[str, dict[str, str]] = {}
    sch_pins, page_titles, warnings = _parse_jlc_schematic_documents(
        streams, devices, unique_labels=page_pins is not None, schematic_board=schematic_board
    )
    if page_pins is not None and len(page_titles) > 1:
        # A directory may need more rows than a canonical electrical netlist.
        # Hand off the already parsed records without scanning the archive again.
        page_pins.extend(sch_pins)

    def fallback() -> list[PinRecord]:
        if board is not None:
            return _board_pins(board)
        if board_loader is not None:
            loaded = board_loader()
            return _board_pins(loaded) if loaded is not None else []
        return _extract_pcb_fallback_pins(src_obj, filename=filename)

    if sch_pins:
        netlist = build_project_pin_netlist(
            sch_pins,
            project_name=resolved_name,
            source_kind="jlc_epro2_schematic",
            pages=page_titles,
            parse_warnings=warnings,
            devices=devices,
        )
        if include_pcb_parity and (pcb_pins := fallback()):
            # Compare the canonical endpoints the caller can actually inspect, rather than
            # the last raw occurrence of a repeated pin in the input stream.
            return replace(
                netlist, pcb_parity=_compute_pcb_parity(netlist.iter_pins(), pcb_pins)
            )
        return netlist

    # 3. PCB-only fallback when archive contains no schematic sheets
    pcb_pins = fallback()
    if pcb_pins:
        warnings.append(
            "No linked schematic sheets; using only the selected PCB pads."
            if schematic_board is not None
            else "Archive contains no schematic sheets; extracted pad-level pinout from PCB layout."
        )
        return build_project_pin_netlist(
            pcb_pins,
            project_name=resolved_name,
            source_kind="pcb_pad_fallback",
            pages=(),
            parse_warnings=warnings,
        )

    warnings.append("No schematic or PCB component pins found in input.")
    return build_project_pin_netlist(
        (),
        project_name=resolved_name,
        source_kind="empty",
        pages=page_titles,
        parse_warnings=warnings,
    )


def extract_schematic_layout_snapshot(
    path: Path | str | bytes,
    *,
    filename: str | None = None,
    project_name: str | None = None,
) -> SchematicLayoutSnapshot:
    """Extract per-page schematic layout geometry and pin connectivity into a snapshot.

    Preserves symbol bounding boxes, exact sheet pin tip coordinates, ``NO_CONNECT``
    markers, wire segments, net labels/ports/power flags, free text boxes, and
    drawing frames/blocks for ``gate electrical`` (ERC ``E001-E008`` and layout lint
    ``L001-L010``).
    """
    src_obj: Path | bytes
    if isinstance(path, bytes):
        src_obj = path
        resolved_name = project_name or (Path(filename).stem if filename else "schematic")
    else:
        target = Path(path)
        if not target.exists():
            raise FileNotFoundError(f"Schematic source path does not exist: {target}")
        if (
            target.is_file()
            and target.suffix.lower() == ".eprj3"
            and not zipfile.is_zipfile(target)
        ):
            target = target.parent
        src_obj = target
        resolved_name = project_name or target.stem

    snapshot = SchematicLayoutSnapshot(name=resolved_name)
    streams = _iter_archive_record_streams(src_obj, filename=filename)
    devices: dict[str, dict[str, str]] = {}
    _parse_jlc_schematic_documents(streams, devices, layout_out=snapshot)
    return snapshot


__all__ = [
    "extract_pinout_from_eda_netlist",
    "extract_project_pinout",
    "extract_schematic_layout_snapshot",
]
