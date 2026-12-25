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

import base64
import contextlib
import io
import json
import math
import re
import zipfile
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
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


def _parse_json_record_line_ex(
    raw_line: bytes,
) -> tuple[dict[str, Any], dict[str, Any] | None, bool] | None:
    """Parse a JLC record line, including deletion tombstones (`header|||`)."""
    line = raw_line.strip()
    if not line:
        return None
    if b"||" in line:
        try:
            text = line.decode("utf-8", errors="replace")
            head_text, sep, body_raw = text.partition("||")
            if not sep:
                return None
            head = json.loads(head_text)
            if not isinstance(head, dict):
                return None
            body_clean = body_raw.strip()
            if body_clean in {"", "|"}:
                return head, None, True
            if body_clean.endswith("|"):
                body_clean = body_clean[:-1].strip()
            if not body_clean:
                return head, None, True
            body = json.loads(body_clean)
            if isinstance(body, dict):
                return head, body, False
        except json.JSONDecodeError:
            return None
        return None
    if not line.startswith(b"["):
        return None
    try:
        arr = json.loads(line.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return None
    if not isinstance(arr, list) or len(arr) < 2:
        return None
    head, body = arr[0], arr[1]
    if not isinstance(head, dict):
        return None
    if body is None:
        return head, None, True
    if not isinstance(body, dict):
        return None
    return head, body, False


def _parse_json_record_line(raw_line: bytes) -> tuple[dict[str, Any], dict[str, Any]] | None:
    parsed = _parse_json_record_line_ex(raw_line)
    if parsed is None or parsed[2] or parsed[1] is None:
        return None
    return parsed[0], parsed[1]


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

    def _emit_pts(pts: list[tuple[float, float]]) -> None:
        for idx in range(len(pts) - 1):
            x1, y1 = pts[idx]
            x2, y2 = pts[idx + 1]
            segments.append((x1, y1, x2, y2))

    first = raw[0]
    if isinstance(first, (int, float)):
        pts = _extract_dots_points(raw)
        _emit_pts(pts)
    elif isinstance(first, Mapping):
        _emit_pts(_extract_dots_points(raw))
    elif isinstance(first, list):
        if first and isinstance(first[0], (list, Mapping)):
            # Nested polylines: [[[x1, y1], [x2, y2], ...], ...]
            for poly in raw:
                if isinstance(poly, list):
                    _emit_pts(_extract_dots_points(poly))
        elif len(first) >= 4 and len(first) % 2 == 0 and all(
            isinstance(v, (int, float)) for v in first[:4]
        ):
            # List of flat segment/polyline arrays: [[x1, y1, x2, y2, ...], ...]
            for poly in raw:
                if isinstance(poly, list):
                    _emit_pts(_extract_dots_points(poly))
        else:
            # Single polyline of `[x, y]` coordinate pairs: [[x1, y1], [x2, y2], ...]
            _emit_pts(_extract_dots_points(raw))
    return segments


def parse_protel2_netlist_pins(
    netlist_text: str,
) -> tuple[list[PinRecord], dict[str, dict[str, str]]]:
    """Parse EasyEDA Pro / Altium `PROTEL NETLIST 2.0` text into PinRecords & device metadata."""
    lines = [ln.strip() for ln in netlist_text.splitlines()]
    comp_meta: dict[str, dict[str, str]] = {}
    pin_nets: dict[tuple[str, str], str] = {}
    pin_order: list[tuple[str, str]] = []

    i = 0
    n = len(lines)
    while i < n:
        tok = lines[i]
        if tok == "[":
            block: list[str] = []
            i += 1
            while i < n and lines[i] != "]":
                block.append(lines[i])
                i += 1
            if block:
                upper0 = block[0].upper()
                if upper0 in {"DESIGNATOR", " FOOTPRINT", "PARTTYPE", "DESCRIPTION"}:
                    kv: dict[str, str] = {}
                    for k_idx in range(0, len(block) - 1, 2):
                        kv[block[k_idx].strip().upper()] = block[k_idx + 1].strip()
                    des = kv.get("DESIGNATOR", "").strip()
                    fp = kv.get("FOOTPRINT", "").strip()
                    val = (kv.get("PARTTYPE") or kv.get("VALUE") or kv.get("COMMENT") or "").strip()
                else:
                    des = block[0].strip()
                    fp = block[1].strip() if len(block) > 1 else ""
                    val = block[2].strip() if len(block) > 2 else ""
                if des and not des.startswith("?"):
                    base_des, _ = _strip_multipart_suffix(des)
                    comp_meta[base_des] = {"footprint": fp, "value": val}
        elif tok == "(":
            net_block: list[str] = []
            i += 1
            while i < n and lines[i] != ")":
                if lines[i]:
                    net_block.append(lines[i])
                i += 1
            if len(net_block) >= 2:
                net_name = net_block[0].strip()
                for entry in net_block[1:]:
                    head_tok = entry.split()[0].strip()
                    if "-" not in head_tok:
                        continue
                    raw_ref, _, pin_num = head_tok.rpartition("-")
                    raw_ref = raw_ref.strip()
                    pin_num = pin_num.strip()
                    if not raw_ref or not pin_num:
                        continue
                    base_ref, _ = _strip_multipart_suffix(raw_ref)
                    key = (base_ref, pin_num)
                    if key not in pin_nets:
                        pin_order.append(key)
                    pin_nets[key] = net_name
        i += 1

    pins: list[PinRecord] = []
    for base_ref, pin_num in pin_order:
        meta = comp_meta.get(base_ref, {})
        pins.append(
            PinRecord(
                designator=base_ref,
                pin_number=pin_num,
                pin_name="",
                electrical_type="unspecified",
                net=pin_nets[(base_ref, pin_num)],
                page_title="",
                symbol="",
                footprint=meta.get("footprint", ""),
                value=meta.get("value", ""),
            )
        )
    clean_meta = {
        k: {mk: mv for mk, mv in v.items() if mv}
        for k, v in comp_meta.items()
        if any(v.values())
    }
    return pins, clean_meta


# ---------------------------------------------------------------------------
# Path A: Live JLC EDA Host Netlist JSON (eda.sch_ManufactureData.getNetlistFile)
# ---------------------------------------------------------------------------


def extract_pinout_from_eda_netlist(
    payload: Mapping[str, Any] | str,
    *,
    project_name: str = "project",
    source_kind: str = "jlc_eda_netlist",
) -> ProjectPinNetlist:
    """Parse JLCEDA Pro ``getNetlistFile()`` JSON, Protel2 text, archive, or primitive snapshot."""
    if isinstance(payload, str):
        stripped_text = payload.strip()
        if not stripped_text.startswith("{"):
            protel_pins, protel_devs = parse_protel2_netlist_pins(stripped_text)
            return build_project_pin_netlist(
                protel_pins,
                project_name=project_name,
                source_kind=source_kind,
                devices=protel_devs,
                pages=(),
                parse_warnings=(
                    []
                    if protel_pins
                    else ["No schematic component pins found in Protel2 netlist text."]
                ),
            )
        data: Any = json.loads(stripped_text)
    else:
        data = payload
    if not isinstance(data, Mapping):
        raise ValueError("EDA netlist payload must be a JSON object.")

    # Unwrap nested `eda_netlist` / `netlist` envelope if present
    if (
        "components" not in data
        and "primitive_pins" not in data
        and "archive_base64" not in data
        and "sheets_source" not in data
        and "netlist_text" not in data
    ):
        for nest_key in ("eda_netlist", "netlist", "result", "data"):
            inner = data.get(nest_key)
            if isinstance(inner, str) and inner.strip():
                return extract_pinout_from_eda_netlist(
                    inner, project_name=project_name, source_kind=source_kind
                )
            if isinstance(inner, Mapping):
                data = inner
                break

    # Format 0a: Full project/schematic archive base64 (e.g. from getProjectFile / getSchematicFile)
    arc_b64 = data.get("archive_base64")
    if isinstance(arc_b64, str) and arc_b64.strip():
        with contextlib.suppress(Exception):
            raw_bytes = base64.b64decode(arc_b64.strip())
            arc_nl = extract_project_pinout(
                raw_bytes,
                filename=str(data.get("archive_filename") or "project.epro2"),
                project_name=project_name,
                include_pcb_parity=False,
            )
            if arc_nl.source_kind == "jlc_epro2_schematic" and arc_nl.components:
                return arc_nl

    # Format 0b: Multi-sheet raw `.esch2` / `.epru` document sources
    sheets_src = data.get("sheets_source")
    if isinstance(sheets_src, list) and sheets_src:
        src_streams: list[tuple[str, Iterator[bytes]]] = []
        for idx_s, entry in enumerate(sheets_src, 1):
            if isinstance(entry, Mapping) and isinstance(entry.get("source"), str):
                sname = str(entry.get("name") or entry.get("title") or f"sheet_{idx_s}.esch2")
                if not sname.lower().endswith((".esch2", ".esch", ".epru", ".esym2")):
                    sname = f"{sname}.esch2"
                src_streams.append((sname, iter(entry["source"].encode("utf-8").splitlines())))
        if src_streams:
            s_devs: dict[str, dict[str, str]] = {}
            s_pins, s_pages, s_warns = _parse_jlc_schematic_documents(src_streams, s_devs)
            if s_pins:
                return build_project_pin_netlist(
                    s_pins,
                    project_name=project_name,
                    source_kind=source_kind,
                    devices=s_devs,
                    pages=s_pages,
                    parse_warnings=s_warns,
                )

    pins: list[PinRecord] = []
    pages: set[str] = set()
    warnings: list[str] = []

    devices: dict[str, dict[str, str]] = {}
    # Format 1: getNetlistFile() JSON -> { components: { uid: { props, pinInfoMap } } } or list
    comps = data.get("components")
    comp_iter: Iterable[Mapping[str, Any]] = ()
    if isinstance(comps, Mapping):
        comp_iter = (c for c in comps.values() if isinstance(c, Mapping))
    elif isinstance(comps, list):
        comp_iter = (c for c in comps if isinstance(c, Mapping))
    for comp in comp_iter:
        props = comp.get("props")
        if not isinstance(props, Mapping):
            props = {}
        raw_des = str(
            props.get("Designator")
            or props.get("designator")
            or comp.get("designator")
            or comp.get("Designator")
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
            and not comp.get("footprint")
        ):
            # Skip power/net flag pseudo-components if they carry no real designator
            continue
        designator, part_id = _strip_multipart_suffix(raw_des)
        if info := (_device_attributes(props) or _device_attributes(comp)):
            devices[designator] = info
        symbol = str(
            props.get("Symbol") or props.get("Name") or comp.get("symbol") or ""
        ).strip()
        footprint = str(
            props.get("Footprint") or props.get("Package") or comp.get("footprint") or ""
        ).strip()
        value = str(
            props.get("Value") or props.get("Manufacturer Part") or comp.get("value") or ""
        ).strip()
        page_title = str(
            props.get("Page")
            or props.get("Sheet")
            or comp.get("page")
            or comp.get("sheet")
            or ""
        ).strip()
        if page_title:
            pages.add(page_title)

        pin_map = comp.get("pinInfoMap") or comp.get("pins")
        if isinstance(pin_map, Mapping):
            for pid_key, pinfo in pin_map.items():
                if isinstance(pinfo, str):
                    pin_num = str(pid_key).strip()
                    if not pin_num:
                        continue
                    pins.append(
                        PinRecord(
                            designator=designator,
                            pin_number=pin_num,
                            pin_name="",
                            electrical_type="unspecified",
                            net=pinfo.strip(),
                            page_title=page_title,
                            symbol=symbol,
                            footprint=footprint,
                            value=value,
                            part_id=part_id,
                            no_connect=(pinfo.strip().upper() == "NC"),
                        )
                    )
                    continue
                if not isinstance(pinfo, Mapping):
                    continue
                pin_num = str(
                    pinfo.get("number") or pinfo.get("pin") or pinfo.get("num") or ""
                ).strip()
                if not pin_num:
                    continue
                pin_name = str(pinfo.get("name") or pinfo.get("pinName") or "").strip()
                net = str(pinfo.get("net") or pinfo.get("netName") or "").strip()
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
                        no_connect=bool(pinfo.get("no_connect") or pinfo.get("noConnect"))
                        or (elec == "not_connected"),
                    )
                )
        elif isinstance(pin_map, list):
            for pinfo in pin_map:
                if not isinstance(pinfo, Mapping):
                    continue
                pin_num = str(
                    pinfo.get("number") or pinfo.get("pin") or pinfo.get("pinNumber") or ""
                ).strip()
                if not pin_num:
                    continue
                elec = _normalize_electrical_type(
                    pinfo.get("electricalType") or pinfo.get("electric")
                )
                pins.append(
                    PinRecord(
                        designator=designator,
                        pin_number=pin_num,
                        pin_name=str(pinfo.get("name") or pinfo.get("pinName") or "").strip(),
                        electrical_type=elec,
                        net=str(pinfo.get("net") or pinfo.get("netName") or "").strip(),
                        page_title=page_title,
                        symbol=symbol,
                        footprint=footprint,
                        value=value,
                        part_id=part_id,
                        no_connect=bool(pinfo.get("no_connect") or pinfo.get("noConnect"))
                        or (elec == "not_connected"),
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

    # Format 3: Protel2 netlist text embedded in dict (`{ netlist_text: "PROTEL NETLIST 2.0..." }`)
    nl_text = data.get("netlist_text")
    if not pins and isinstance(nl_text, str) and nl_text.strip():
        protel_pins, protel_devs = parse_protel2_netlist_pins(nl_text)
        if protel_pins:
            pins.extend(protel_pins)
            for dk, dv in protel_devs.items():
                devices.setdefault(dk, dv)
            raw_sheets = data.get("sheet_names") or data.get("pages")
            if isinstance(raw_sheets, list):
                for sn in raw_sheets:
                    if isinstance(sn, str) and sn.strip():
                        pages.add(sn.strip())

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
    symbol_uuid: str = ""
    device_uuid: str = ""
    sub_part: str = ""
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
                        (
                            ".epru",
                            ".esch2",
                            ".esch",
                            ".esym2",
                            ".esym",
                            ".edev2",
                            ".edev",
                            ".einst2",
                            ".json",
                        )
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
            if child.is_file() and (
                child.suffix.lower()
                in {
                    ".epru",
                    ".esch2",
                    ".esch",
                    ".esym2",
                    ".esym",
                    ".edev2",
                    ".edev",
                    ".einst2",
                    ".ecfg",
                    ".eprj3",
                }
                or child.name.lower() == "project.json"
            ):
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
                    (
                        ".epru",
                        ".esch2",
                        ".esch",
                        ".esym2",
                        ".esym",
                        ".edev2",
                        ".edev",
                        ".einst2",
                        ".ecfg",
                        "project.json",
                    )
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
    symbol_parts: dict[str, list[str]] = {}
    device_symbols: dict[str, str] = {}
    device_footprints: dict[str, str] = {}
    sheet_title_overrides: dict[str, str] = {}
    library: dict[str, dict[str, str]] = {}
    pages_data: list[dict[str, Any]] = []
    pages_by_uuid: dict[str, dict[str, Any]] = {}
    schematic_owners: dict[str, str] = {}
    warnings: list[str] = []

    for member_name, lines in streams:
        if Path(member_name).name.lower() == "project.json":
            raw_proj = b"\n".join(lines).strip()
            if raw_proj.startswith(b"{"):
                with contextlib.suppress(UnicodeDecodeError, json.JSONDecodeError):
                    p_obj = json.loads(raw_proj.decode("utf-8-sig"))
                    if isinstance(p_obj, Mapping):
                        p_devs = p_obj.get("devices")
                        if isinstance(p_devs, Mapping):
                            for d_uid, d_entry in p_devs.items():
                                if not isinstance(d_entry, Mapping):
                                    continue
                                d_key = str(d_uid).strip()
                                d_attrs = d_entry.get("attributes")
                                if isinstance(d_attrs, Mapping):
                                    library.setdefault(d_key, {}).update(
                                        _device_attributes(d_attrs)
                                    )
                                    s_ref = str(
                                        d_attrs.get("Symbol") or d_entry.get("symbol") or ""
                                    ).strip()
                                    fp_ref = str(
                                        d_attrs.get("Footprint") or d_entry.get("footprint") or ""
                                    ).strip()
                                else:
                                    s_ref = str(
                                        d_entry.get("symbol") or d_entry.get("symbolUuid") or ""
                                    ).strip()
                                    fp_ref = str(
                                        d_entry.get("footprint")
                                        or d_entry.get("footprintUuid")
                                        or ""
                                    ).strip()
                                if s_ref:
                                    device_symbols[d_key] = s_ref
                                if fp_ref:
                                    device_footprints[d_key] = fp_ref
                        for container in (
                            p_obj,
                            p_obj.get("profile")
                            if isinstance(p_obj.get("profile"), Mapping)
                            else {},
                        ):
                            if not isinstance(container, Mapping):
                                continue
                            p_sheets = container.get("sheets")
                            if isinstance(p_sheets, Mapping):
                                for sh_uid, sh_val in p_sheets.items():
                                    if isinstance(sh_val, Mapping):
                                        sh_t = str(
                                            sh_val.get("title") or sh_val.get("name") or ""
                                        ).strip()
                                        if sh_t:
                                            sheet_title_overrides[str(sh_uid).strip()] = sh_t
                            p_devs = container.get("devices")
                            if isinstance(p_devs, Mapping):
                                for d_uid, d_val in p_devs.items():
                                    if not isinstance(d_val, Mapping):
                                        continue
                                    d_key = str(d_uid).strip()
                                    d_attrs = d_val.get("attributes")
                                    s_cand = str(
                                        d_val.get("symbol")
                                        or d_val.get("symbolUuid")
                                        or (
                                            d_attrs.get("Symbol")
                                            if isinstance(d_attrs, Mapping)
                                            else ""
                                        )
                                        or ""
                                    ).strip()
                                    fp_cand = str(
                                        d_val.get("footprint")
                                        or d_val.get("footprintUuid")
                                        or (
                                            d_attrs.get("Footprint")
                                            if isinstance(d_attrs, Mapping)
                                            else ""
                                        )
                                        or ""
                                    ).strip()
                                    if d_key and s_cand:
                                        device_symbols[d_key] = s_cand
                                    if d_key and fp_cand:
                                        device_footprints[d_key] = fp_cand
                            p_schs = container.get("schematics")
                            if isinstance(p_schs, Mapping):
                                for _sc_id, sc_val in p_schs.items():
                                    if not isinstance(sc_val, Mapping):
                                        continue
                                    sc_sheets = sc_val.get("sheets") or sc_val.get("pages")
                                    if isinstance(sc_sheets, list):
                                        for sh_item in sc_sheets:
                                            if isinstance(sh_item, Mapping):
                                                u_s = str(sh_item.get("uuid") or "").strip()
                                                t_s = str(
                                                    sh_item.get("title")
                                                    or sh_item.get("name")
                                                    or ""
                                                ).strip()
                                                if u_s and t_s:
                                                    sheet_title_overrides[u_s] = t_s
                                    elif isinstance(sc_sheets, Mapping):
                                        for sh_uid, sh_item in sc_sheets.items():
                                            if isinstance(sh_item, Mapping):
                                                t_s = str(
                                                    sh_item.get("title")
                                                    or sh_item.get("name")
                                                    or ""
                                                ).strip()
                                                if t_s:
                                                    sheet_title_overrides[str(sh_uid).strip()] = t_s
            continue

        doc_type: str = ""
        doc_uuid: str = ""
        cur_sym: _SymbolDef | None = None
        cur_page: dict[str, Any] | None = None

        for raw_line in lines:
            if doc_type in {"PCB", "FOOTPRINT"} and b'"DOCHEAD"' not in raw_line:
                continue
            parsed_ex = _parse_json_record_line_ex(raw_line)
            if parsed_ex is None:
                continue
            head, body, is_tombstone = parsed_ex
            rtype = str(head.get("type") or "").upper()
            rid = str(head.get("id") or "")

            if is_tombstone:
                if doc_type in {"SCH_PAGE", "SCHEMATIC"} and cur_page is not None and rid:
                    if rtype == "COMPONENT":
                        cur_page["components"].pop(rid, None)
                    elif rtype in {"WIRE", "LINE"}:
                        cur_page["wire_segments"] = [
                            seg for seg in cur_page["wire_segments"] if seg[0] != rid
                        ]
                        cur_page["wire_nets"].pop(rid, None)
                    elif rtype == "ATTR":
                        cur_page["deleted_attr_ids"].add(rid)
                elif doc_type == "SYMBOL" and cur_sym is not None and rid and rtype == "PIN":
                    cur_sym.pins.pop(rid, None)
                continue
            if body is None:
                continue

            if rtype == "DOCHEAD":
                doc_type = str(body.get("docType") or "").upper()
                raw_doc_uuid = str(body.get("uuid") or "").strip()
                doc_uuid = raw_doc_uuid or str(member_name)
                cur_sym = None
                cur_page = None
                if doc_type == "SYMBOL":
                    cur_sym = symbols.setdefault(doc_uuid, _SymbolDef(uuid=doc_uuid))
                    cur_sym.doc_uuid = doc_uuid
                    cur_sym.symbol_type = str(body.get("symbolType") or cur_sym.symbol_type or "")
                elif doc_type in {"SCH_PAGE", "SCHEMATIC"}:
                    if raw_doc_uuid and raw_doc_uuid in pages_by_uuid:
                        cur_page = pages_by_uuid[raw_doc_uuid]
                    else:
                        cur_page = {
                            "uuid": doc_uuid,
                            "title": sheet_title_overrides.get(doc_uuid) or Path(member_name).stem,
                            "components": {},
                            "wire_segments": [],  # (wire_id, x1, y1, x2, y2)
                            "wire_nets": {},  # wire_id -> net_name
                            "net_labels": [],  # (x, y, net_name)
                            "no_connects": [],  # (x, y)
                            "texts": [],  # (text, x, y, font_size)
                            "frames": [],  # (kind, title, bbox)
                            "pending_attrs": [],  # (attr_id, body)
                            "deleted_attr_ids": set(),
                        }
                        pages_data.append(cur_page)
                        if raw_doc_uuid:
                            pages_by_uuid[raw_doc_uuid] = cur_page
                continue

            if doc_type == "SCH" and rtype == "META":
                if body.get("board"):
                    schematic_owners[doc_uuid] = str(body.get("board") or "")
                continue
            if doc_type == "DEVICE" or rtype == "DEVICE":
                eff_dev_uuid = (
                    doc_uuid
                    if doc_type == "DEVICE" and doc_uuid
                    else str(body.get("uuid") or rid or Path(member_name).stem).strip()
                )
                if rtype in {"META", "DEVICE"} and eff_dev_uuid:
                    attrs = body.get("attributes")
                    info = _device_attributes(attrs) if isinstance(attrs, Mapping) else {}
                    title = str(body.get("title") or "").strip()
                    if title and not re.fullmatch(r"(?i)([a-f\d]{16}){1,2}", title):
                        info["title"] = title[:160]
                    library.setdefault(eff_dev_uuid, {}).update(info)
                    s_ref = str(
                        body.get("symbol")
                        or body.get("symbolUuid")
                        or (attrs.get("Symbol") if isinstance(attrs, Mapping) else "")
                        or ""
                    ).strip()
                    fp_ref = str(
                        body.get("footprint")
                        or body.get("footprintUuid")
                        or (attrs.get("Footprint") if isinstance(attrs, Mapping) else "")
                        or ""
                    ).strip()
                    if s_ref:
                        device_symbols[eff_dev_uuid] = s_ref
                    if fp_ref:
                        device_footprints[eff_dev_uuid] = fp_ref
                elif rtype == "ATTR" and eff_dev_uuid:
                    k_dev = str(body.get("key") or "").strip()
                    v_dev = str(body.get("value") or "").strip()
                    if k_dev.upper() == "SYMBOL" and v_dev:
                        device_symbols[eff_dev_uuid] = v_dev
                    elif k_dev.upper() in {"FOOTPRINT", "PACKAGE"} and v_dev:
                        device_footprints[eff_dev_uuid] = v_dev
                continue
            if doc_type == "SYMBOL" and cur_sym is not None:
                if rtype == "PART" and rid:
                    # Index symbol by partId (e.g. "USBLC6-2SC6.1") for SCH_PAGE COMPONENT lookup.
                    part_sym = symbols.setdefault(rid, _SymbolDef(uuid=rid))
                    part_sym.doc_uuid = doc_uuid
                    part_sym.title = str(body.get("title") or cur_sym.title or rid)
                    part_sym.symbol_type = cur_sym.symbol_type
                    raw_pbbox = body.get("BBOX") or body.get("bbox")
                    if isinstance(raw_pbbox, list) and len(raw_pbbox) >= 4:
                        part_sym.bbox = _norm_bbox(
                            _safe_float(raw_pbbox[0]),
                            _safe_float(raw_pbbox[1]),
                            _safe_float(raw_pbbox[2]),
                            _safe_float(raw_pbbox[3]),
                        )
                        if cur_sym.bbox is None:
                            cur_sym.bbox = part_sym.bbox
                    parts_list = symbol_parts.setdefault(doc_uuid, [])
                    if rid not in parts_list:
                        parts_list.append(rid)
                elif rtype == "META":
                    meta_title = str(body.get("title") or "")
                    if meta_title:
                        cur_sym.title = meta_title
                    sym_doc_type = body.get("docType") or body.get("symbolType")
                    if sym_doc_type in (17, 18, 19, 20, "NET_FLAG", "NET_PORT", "POWER", "GND"):
                        cur_sym.symbol_type = "NET_FLAG"
                    for p_rid in symbol_parts.get(doc_uuid, ()):
                        if p_rid in symbols:
                            if not symbols[p_rid].title or symbols[p_rid].title == p_rid:
                                symbols[p_rid].title = cur_sym.title
                            if cur_sym.symbol_type and not symbols[p_rid].symbol_type:
                                symbols[p_rid].symbol_type = cur_sym.symbol_type
                elif rtype == "PIN":
                    part_key = str(body.get("partId") or "")
                    target_sym = (
                        symbols.setdefault(part_key, _SymbolDef(uuid=part_key, doc_uuid=doc_uuid))
                        if part_key
                        else cur_sym
                    )
                    if part_key:
                        parts_list = symbol_parts.setdefault(doc_uuid, [])
                        if part_key not in parts_list:
                            parts_list.append(part_key)
                    pin_x = body.get("x")
                    pin_y = body.get("y")
                    if pin_x is None or pin_y is None:
                        p_pts = _extract_dots_points(body.get("dots") or body.get("line"))
                        if p_pts:
                            pin_x, pin_y = p_pts[0][0], p_pts[0][1]
                    raw_num = (
                        body.get("number")
                        if body.get("number") is not None
                        else (
                            body.get("num")
                            if body.get("num") is not None
                            else body.get("pinNumber")
                        )
                    )
                    direct_num = _extract_text_scalar(raw_num)
                    direct_name = _extract_text_scalar(
                        body.get("name") if body.get("name") is not None else body.get("pinName")
                    )
                    pdef = _SymbolPinDef(
                        pin_id=rid,
                        x=_safe_float(pin_x),
                        y=_safe_float(pin_y),
                        length=_safe_float(body.get("length")),
                        rotation_deg=_safe_float(body.get("rotation")),
                        electrical_type=_normalize_electrical_type(
                            body.get("electric")
                            or body.get("electricalType")
                            or body.get("pinType")
                        ),
                        number=direct_num,
                        name=direct_name,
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
                    if pin_target is None and parent_id:
                        for p_cand in target_sym.pins.values():
                            if parent_id.endswith((f"-{p_cand.pin_id}", f".{p_cand.pin_id}")):
                                pin_target = p_cand
                                break
                    if pin_target is not None:
                        if key_u in {"NUMBER", "PIN NUMBER", "PIN_NUMBER", "NUM"}:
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
                        rb = _rect_record_bbox(body)
                        if rb is not None:
                            sym_pts.extend([(rb[0], rb[1]), (rb[2], rb[3])])
                    elif rtype in {"LINE", "ARC"}:
                        if "startX" in body or "endX" in body:
                            sym_pts.extend(
                                [
                                    (
                                        _safe_float(body.get("startX")),
                                        _safe_float(body.get("startY")),
                                    ),
                                    (_safe_float(body.get("endX")), _safe_float(body.get("endY"))),
                                ]
                            )
                        else:
                            sym_pts.extend(
                                _extract_dots_points(body.get("line") or body.get("dots"))
                            )
                    elif rtype == "POLY":
                        sym_pts.extend(
                            _extract_dots_points(
                                body.get("dots") or body.get("points") or body.get("line")
                            )
                        )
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
                    if body.get("title") or body.get("name"):
                        cur_page["title"] = str(body.get("title") or body.get("name"))
                        cur_page["has_meta_title"] = True
                elif rtype == "COMPONENT":
                    sym_uuid = str(
                        body.get("symbol")
                        or body.get("symbolUuid")
                        or body.get("symbolId")
                        or ""
                    ).strip()
                    dev_uuid = str(
                        body.get("device") or body.get("deviceUuid") or ""
                    ).strip()
                    sub_part = str(
                        body.get("subPartName")
                        or body.get("partName")
                        or body.get("subPart")
                        or ""
                    ).strip()
                    part_id = str(
                        body.get("partId") or sym_uuid or body.get("uuid") or ""
                    ).strip()
                    comp = _PageComp(
                        comp_id=rid,
                        part_id=part_id,
                        x=_safe_float(body.get("x")),
                        y=_safe_float(body.get("y")),
                        rotation_deg=_safe_float(body.get("rotation") or body.get("angle")),
                        is_mirror=bool(body.get("isMirror") or body.get("mirror")),
                        comp_type=str(
                            body.get("componentType")
                            or body.get("symbolType")
                            or body.get("type")
                            or ""
                        ),
                        symbol_uuid=sym_uuid,
                        device_uuid=dev_uuid,
                        sub_part=sub_part,
                    )
                    raw_attrs = body.get("attrs")
                    if isinstance(raw_attrs, Mapping):
                        for ak, av in raw_attrs.items():
                            if av is not None:
                                comp.attrs[str(ak)] = (
                                    json.dumps(av) if isinstance(av, (Mapping, list)) else str(av)
                                )
                    for direct_k, attr_k in (
                        ("designator", "Designator"),
                        ("name", "Name"),
                        ("value", "Value"),
                        ("footprint", "Footprint"),
                        ("net", "Net"),
                        ("netName", "Net"),
                    ):
                        dv = body.get(direct_k)
                        if isinstance(dv, str) and dv.strip() and attr_k not in comp.attrs:
                            comp.attrs[attr_k] = dv.strip()
                    cur_page["components"][rid] = comp
                elif rtype == "WIRE":
                    for x1, y1, x2, y2 in _extract_wire_polylines(body):
                        cur_page["wire_segments"].append((rid, x1, y1, x2, y2))
                    w_net = str(body.get("net") or body.get("netName") or "").strip()
                    if w_net:
                        cur_page["wire_nets"][rid] = w_net
                elif rtype == "LINE":
                    wg = str(body.get("lineGroup") or rid)
                    if "startX" in body or "endX" in body:
                        cur_page["wire_segments"].append(
                            (
                                wg,
                                _safe_float(body.get("startX")),
                                _safe_float(body.get("startY")),
                                _safe_float(body.get("endX")),
                                _safe_float(body.get("endY")),
                            )
                        )
                    else:
                        for x1, y1, x2, y2 in _extract_wire_polylines(body):
                            cur_page["wire_segments"].append((wg, x1, y1, x2, y2))
                    l_net = str(body.get("net") or body.get("netName") or "").strip()
                    if l_net:
                        cur_page["wire_nets"][wg] = l_net
                elif rtype in {"NO_CONNECT", "NC", "NOT_CONNECT"}:
                    cur_page["no_connects"].append(
                        (_safe_float(body.get("x")), _safe_float(body.get("y")))
                    )
                elif rtype in {"NET_LABEL", "LABEL", "NET_PORT"}:
                    ltext = str(
                        body.get("net")
                        or body.get("netName")
                        or body.get("text")
                        or body.get("name")
                        or ""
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
                    rb = _rect_record_bbox(body)
                    if rb is not None and (rb[2] - rb[0]) > 1.0 and (rb[3] - rb[1]) > 1.0:
                        is_frame = rtype in {"FRAME", "BORDER"} or (rb[2] - rb[0]) >= 400.0
                        fkind = "frame" if is_frame else "block"
                        ftitle = str(body.get("title") or body.get("name") or "").strip()
                        cur_page["frames"].append((fkind, ftitle, rb))
                elif rtype == "ATTR":
                    # Some exports place every ATTR before its parent COMPONENT.
                    cur_page["pending_attrs"].append((rid, body))

    for pg in pages_data:
        if pg["uuid"] in sheet_title_overrides and not pg.get("has_meta_title"):
            pg["title"] = sheet_title_overrides[pg["uuid"]]

    # Resolve ownership after the stream: SCH metadata can follow SCH_PAGE.
    # Unlinked boards must not inherit arbitrary pins from reused designators,
    # while archives without SCH->board metadata keep all their schematic sheets.
    if schematic_board is not None and schematic_owners:
        pages_data = [
            page
            for page in pages_data
            if schematic_board and schematic_owners.get(page.get("schematic")) == schematic_board
        ]

    def _resolve_comp_symbol(comp: _PageComp) -> _SymbolDef | None:
        sub = comp.sub_part.strip()
        sub_tail = sub.rsplit(".", 1)[-1] if sub and "." in sub else sub

        sym_candidates: list[str] = []

        def _push_sym_keys(base_key: str) -> None:
            bk = base_key.strip()
            if not bk:
                return
            if sub:
                if sub not in sym_candidates:
                    sym_candidates.append(sub)
                comb = f"{bk}.{sub_tail}" if sub_tail else bk
                if comb not in sym_candidates:
                    sym_candidates.append(comb)
            if bk not in sym_candidates:
                sym_candidates.append(bk)
            dot1 = f"{bk}.1"
            if dot1 not in sym_candidates:
                sym_candidates.append(dot1)
            for child_part in symbol_parts.get(bk, ()):
                if child_part not in sym_candidates:
                    sym_candidates.append(child_part)

        _push_sym_keys(comp.part_id)
        _push_sym_keys(comp.symbol_uuid)
        _push_sym_keys(comp.attrs.get("Symbol", ""))
        _push_sym_keys(comp.attrs.get("SymbolUuid", ""))

        dev_uid = (
            comp.device_uuid
            or _extract_device_uuid_from_attrs(comp.attrs)
        )
        if dev_uid:
            if dev_uid in device_symbols:
                _push_sym_keys(device_symbols[dev_uid])
            _push_sym_keys(dev_uid)

        fallback_empty: _SymbolDef | None = None
        for cand in sym_candidates:
            hit = symbols.get(cand)
            if hit is not None:
                if hit.pins or hit.symbol_type:
                    return hit
                if fallback_empty is None:
                    fallback_empty = hit
        return fallback_empty

    # Resolve connectivity per page using spatial snapping + Union-Find
    all_pins: list[PinRecord] = []
    page_titles: list[str] = []

    titles = _page_labels(pages_data) if unique_labels else (str(p["title"]) for p in pages_data)
    for page, title in zip(pages_data, titles, strict=True):
        deleted_attrs: set[str] = page.pop("deleted_attr_ids", set())
        component_ids = sorted(page["components"], key=len, reverse=True)
        for attr_rid, body in page.pop("pending_attrs", ()):
            if attr_rid and attr_rid in deleted_attrs:
                continue
            parent_id = str(body.get("parentId") or "")
            key = str(body.get("key") or "")
            val = str(body.get("value") or "")
            if not key:
                continue
            key_norm = key.upper().replace(" ", "_")
            if parent_id in page["components"]:
                page["components"][parent_id].attrs[key] = val
            elif key_norm in {"NET", "NETNAME", "NET_NAME"} and parent_id:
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
                # Composite parent IDs can use a dot, hyphen, instance-path (`e100-ie12`), or none.
                for cid in component_ids:
                    if not parent_id.startswith(cid):
                        continue
                    suffix = parent_id[len(cid) :].lstrip(".-")
                    if not suffix:
                        continue
                    comp = page["components"][cid]
                    pin_keys = [suffix]
                    if suffix.startswith("i") and len(suffix) > 1:
                        pin_keys.append(suffix[1:])
                    if "-" in suffix:
                        tail = suffix.rsplit("-", 1)[-1]
                        pin_keys.append(tail)
                        if tail.startswith("i") and len(tail) > 1:
                            pin_keys.append(tail[1:])
                    if key_norm in {"NUMBER", "PIN_NUMBER", "NUM"}:
                        for pk in pin_keys:
                            comp.pin_num_overrides[pk] = val
                    elif key_norm in {"NAME", "PIN_NAME"}:
                        for pk in pin_keys:
                            comp.pin_name_overrides[pk] = val
                    elif key_norm in {"NO_CONNECT", "NOCONNECT"}:
                        is_true = val.strip().lower() in {"1", "true", "yes"}
                        for pk in pin_keys:
                            if is_true:
                                comp.no_connect_pins.add(pk)
                            else:
                                comp.no_connect_pins.discard(pk)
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
            sym = _resolve_comp_symbol(comp)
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
                or (
                    bool(net_attr)
                    and len(sym.pins) == 1
                    and not merged_attrs.get("Footprint")
                    and not comp.device_uuid
                    and not _extract_device_uuid_from_attrs(merged_attrs)
                )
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
            dev_lookup_uid = (
                comp.device_uuid or _extract_device_uuid_from_attrs(merged_attrs)
            )
            # Resolve after reading every member. DEVICE documents can follow the page.
            info = {
                **library.get(dev_lookup_uid, {}),
                **_device_attributes(merged_attrs),
            }
            if info:
                devices[designator] = info
            footprint = (
                merged_attrs.get("Footprint", "").strip()
                or device_footprints.get(dev_lookup_uid, "")
            )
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


def diagnose_archive_schematic_absence(path: Path | str | None) -> dict[str, Any]:
    """Inspect a board archive read-only to explain why schematic sheets were not found."""
    if path is None:
        return {
            "ok": False,
            "reason_code": "no_board_archive",
            "reason_zh": "未提供包含原理图的工程文件或宿主实时原理图数据。",
            "archive_doc_types": [],
            "sheet_count": 0,
            "sheet_names": [],
        }
    target = Path(path)
    if not target.exists():
        return {
            "ok": False,
            "reason_code": "board_path_missing",
            "reason_zh": f"工程路径不存在：{target.name}",
            "archive_doc_types": [],
            "sheet_count": 0,
            "sheet_names": [],
        }
    suffix = target.suffix.lower()
    if suffix in {".kicad_pcb", ".kicad_pro"}:
        return {
            "ok": False,
            "reason_code": "kicad_pcb_only",
            "reason_zh": "当前输入为 KiCad PCB 文件，不包含嘉立创多页原理图数据。",
            "archive_doc_types": ["KICAD_PCB"],
            "sheet_count": 0,
            "sheet_names": [],
        }
    doc_types: list[str] = []
    seen_types: set[str] = set()
    sheet_count = 0
    with contextlib.suppress(Exception):
        if zipfile.is_zipfile(target):
            with zipfile.ZipFile(target, "r") as zf:
                for member_name in zf.namelist():
                    low_m = member_name.lower()
                    if low_m.endswith((".epcb2", ".epcb")) and "PCB" not in seen_types:
                        seen_types.add("PCB")
                        doc_types.append("PCB")
                    elif low_m.endswith((".efoo2", ".efoo")) and "FOOTPRINT" not in seen_types:
                        seen_types.add("FOOTPRINT")
                        doc_types.append("FOOTPRINT")
                    elif low_m.endswith((".esym2", ".esym")) and "SYMBOL" not in seen_types:
                        seen_types.add("SYMBOL")
                        doc_types.append("SYMBOL")
                    elif low_m.endswith((".edev2", ".edev")) and "DEVICE" not in seen_types:
                        seen_types.add("DEVICE")
                        doc_types.append("DEVICE")
        for _member, lines in _iter_archive_record_streams(target):
            for raw_line in lines:
                parsed = _parse_json_record_line_ex(raw_line)
                if parsed is None or parsed[2] or parsed[1] is None:
                    continue
                head, body, _ = parsed
                if str(head.get("type") or "").upper() == "DOCHEAD":
                    dt = str(body.get("docType") or "").strip().upper()
                    if dt and dt not in seen_types:
                        seen_types.add(dt)
                        doc_types.append(dt)
                    if dt in {"SCH_PAGE", "SCHEMATIC"}:
                        sheet_count += 1
    if sheet_count == 0:
        if "PCB" in seen_types:
            return {
                "ok": False,
                "reason_code": "pcb_only_export_without_schematics",
                "reason_zh": (
                    "当前归档仅包含 PCB 版图文档（未包含 SCH_PAGE 原理图图页）。"
                    "在嘉立创 EDA 中处于 PCB 标签页单独导出文档时可能仅含 PCB；"
                    "请确保当前工程内包含关联原理图并在插件连接的工程上下文中运行签核。"
                ),
                "archive_doc_types": doc_types,
                "sheet_count": 0,
                "sheet_names": [],
            }
        return {
            "ok": False,
            "reason_code": "archive_has_no_schematic_sheets",
            "reason_zh": "工程归档中未检测到任何原理图图页（SCH_PAGE）。",
            "archive_doc_types": doc_types,
            "sheet_count": 0,
            "sheet_names": [],
        }
    return {
        "ok": False,
        "reason_code": "schematic_sheets_contain_zero_pins",
        "reason_zh": (
            f"检测到 {sheet_count} 张原理图图页，但未解析出任何有效器件引脚"
            "（可能为空图页或未放置器件符号）。"
        ),
        "archive_doc_types": doc_types,
        "sheet_count": sheet_count,
        "sheet_names": [],
    }


def _netlist_to_layout_snapshot(
    netlist: ProjectPinNetlist,
    *,
    fallback_pages: Sequence[str] = (),
) -> SchematicLayoutSnapshot:
    """Build a multi-sheet `SchematicLayoutSnapshot` from a `ProjectPinNetlist` for S6 netcheck."""
    pages_ordered: list[str] = []
    seen_pages: set[str] = set()
    for pg in (*netlist.pages, *fallback_pages):
        clean_pg = str(pg or "").strip()
        if clean_pg and clean_pg not in seen_pages:
            seen_pages.add(clean_pg)
            pages_ordered.append(clean_pg)

    default_page = pages_ordered[0] if pages_ordered else "Sheet1"
    symbols: list[SheetSymbolBox] = []
    pins: list[SheetPinTip] = []

    for c_idx, comp in enumerate(netlist.components):
        comp_pages: list[str] = []
        for p in comp.pins:
            pg_name = (p.page_title or "").strip() or default_page
            if pg_name not in seen_pages:
                seen_pages.add(pg_name)
                pages_ordered.append(pg_name)
            if pg_name not in comp_pages:
                comp_pages.append(pg_name)
            pins.append(
                SheetPinTip(
                    refdes=comp.designator,
                    pin_number=p.pin_number,
                    x_sheet=float(c_idx * 20),
                    y_sheet=0.0,
                    pin_name=p.pin_name,
                    electrical_type=p.electrical_type,
                    no_connect=bool(p.no_connect),
                    net=p.net,
                    page_name=pg_name,
                )
            )
        for pg_name in (comp_pages or [default_page]):
            ox = float(c_idx * 20)
            symbols.append(
                SheetSymbolBox(
                    refdes=comp.designator,
                    page_name=pg_name,
                    origin_x=ox,
                    origin_y=0.0,
                    bbox_sheet=(ox - 5.0, -5.0, ox + 5.0, 5.0),
                    device_title=comp.symbol,
                    value=comp.value,
                )
            )

    if not pages_ordered and pins:
        pages_ordered.append(default_page)

    return SchematicLayoutSnapshot(
        name=netlist.project_name or "project",
        pages=pages_ordered,
        symbols=symbols,
        pins=pins,
        parse_warnings=list(netlist.parse_warnings),
    )


def extract_schematic_snapshot_from_host_payload(
    host_payload: Mapping[str, Any] | None,
    *,
    fallback_path: Path | str | None = None,
    project_name: str | None = None,
    host_diag: Mapping[str, Any] | None = None,
) -> tuple[SchematicLayoutSnapshot | None, dict[str, Any]]:
    """Resolve multi-sheet schematic pins from live EasyEDA host harvest or board archive.

    Returns `(snapshot_or_none, schematic_fetch_diag)` with structured diagnostics covering
    every attempted source (`archive_base64`, `sheets_source`, `eda_netlist`, `board_archive`).
    """
    diag: dict[str, Any] = {}
    if isinstance(host_diag, Mapping):
        diag.update(dict(host_diag))
    if isinstance(host_payload, Mapping) and isinstance(host_payload.get("diag"), Mapping):
        for k, v in host_payload["diag"].items():
            diag.setdefault(k, v)

    attempts: list[dict[str, Any]] = list(diag.get("attempts") or [])
    resolved_proj = (
        project_name
        or (str(host_payload.get("projectName") or "") if isinstance(host_payload, Mapping) else "")
        or "project"
    ).strip() or "project"

    def _finalize_success(
        snap: SchematicLayoutSnapshot, source_tag: str
    ) -> tuple[SchematicLayoutSnapshot, dict[str, Any]]:
        comp_refs = sorted({p.refdes for p in snap.pins if p.refdes}, key=natural_sort_key)
        sheet_names = list(snap.pages) or sorted({p.page_name for p in snap.pins if p.page_name})
        for hint_name in (diag.get("sheet_names") or ()):
            if (
                isinstance(hint_name, str)
                and hint_name.strip()
                and hint_name.strip() not in sheet_names
            ):
                # Preserve discovered multi-sheet inventory in diag while reporting active pages
                pass
        diag.update(
            {
                "ok": True,
                "source": source_tag,
                "sheet_count": max(len(sheet_names), int(diag.get("sheet_count") or 0)),
                "parsed_sheet_names": sheet_names,
                "sheet_names": sheet_names or list(diag.get("sheet_names") or []),
                "pin_count": len(snap.pins),
                "component_count": len(comp_refs),
                "reason_code": "ok",
                "reason_zh": (
                    f"已成功读取 {len(sheet_names) or 1} 张原理图图页"
                    f"（{', '.join(sheet_names[:6]) or resolved_proj}），"
                    f"共 {len(comp_refs)} 个器件、{len(snap.pins)} 个引脚。"
                ),
                "attempts": attempts,
            }
        )
        return snap, diag

    # 1. Host full project/schematic archive base64 (`getProjectFile` / `getSchematicFile`)
    if isinstance(host_payload, Mapping):
        arc_b64 = host_payload.get("archive_base64")
        if isinstance(arc_b64, str) and arc_b64.strip():
            try:
                raw_bytes = base64.b64decode(arc_b64.strip())
                snap_arc = extract_schematic_layout_snapshot(
                    raw_bytes,
                    filename=str(host_payload.get("archive_filename") or "project.epro2"),
                    project_name=resolved_proj,
                )
                attempts.append(
                    {
                        "method": str(host_payload.get("source") or "host_project_archive"),
                        "ok": bool(snap_arc.pins),
                        "sheets": list(snap_arc.pages),
                        "pins": len(snap_arc.pins),
                    }
                )
                if snap_arc.pins:
                    return _finalize_success(
                        snap_arc, str(host_payload.get("source") or "host_project_archive")
                    )
            except Exception as exc:
                attempts.append(
                    {"method": "host_project_archive", "ok": False, "error": str(exc)[:160]}
                )

        # 2. Host multi-sheet raw `.esch2` / `.epru` sources (`sheets_source`)
        sheets_src = host_payload.get("sheets_source")
        if isinstance(sheets_src, list) and sheets_src:
            try:
                src_streams: list[tuple[str, Iterator[bytes]]] = []
                for idx_s, entry in enumerate(sheets_src, 1):
                    if isinstance(entry, Mapping) and isinstance(entry.get("source"), str):
                        raw_sname = str(
                            entry.get("name") or entry.get("title") or f"sheet_{idx_s}"
                        ).strip()
                        sname = (
                            raw_sname
                            if raw_sname.lower().endswith((".esch2", ".esch", ".epru", ".json"))
                            else f"{raw_sname}.esch2"
                        )
                        src_streams.append(
                            (sname, iter(entry["source"].encode("utf-8").splitlines()))
                        )
                if src_streams:
                    snap_sheets = SchematicLayoutSnapshot(name=resolved_proj)
                    _parse_jlc_schematic_documents(src_streams, {}, layout_out=snap_sheets)
                    attempts.append(
                        {
                            "method": "host_sheets_source",
                            "ok": bool(snap_sheets.pins),
                            "sheets": list(snap_sheets.pages),
                            "pins": len(snap_sheets.pins),
                        }
                    )
                    if snap_sheets.pins:
                        return _finalize_success(
                            snap_sheets, str(host_payload.get("source") or "host_sheets_source")
                        )
            except Exception as exc:
                attempts.append(
                    {"method": "host_sheets_source", "ok": False, "error": str(exc)[:160]}
                )

        # 3. Host `eda_netlist` (JSON components, multi-sheet `primitive_pins`, or Protel2 text)
        nl_candidate: Any = host_payload.get("eda_netlist")
        if nl_candidate is None and any(
            k in host_payload for k in ("components", "primitive_pins", "netlist_text")
        ):
            nl_candidate = host_payload
        if nl_candidate is not None:
            try:
                pin_nl = extract_pinout_from_eda_netlist(
                    nl_candidate,
                    project_name=resolved_proj,
                    source_kind=str(host_payload.get("source") or "jlc_eda_netlist"),
                )
                hint_sheets = [
                    str(s).strip()
                    for s in (
                        host_payload.get("sheet_names")
                        or diag.get("sheet_names")
                        or ()
                    )
                    if isinstance(s, str) and str(s).strip()
                ]
                snap_nl = _netlist_to_layout_snapshot(pin_nl, fallback_pages=hint_sheets)
                attempts.append(
                    {
                        "method": str(host_payload.get("source") or "host_eda_netlist"),
                        "ok": bool(snap_nl.pins),
                        "sheets": list(snap_nl.pages),
                        "pins": len(snap_nl.pins),
                    }
                )
                if snap_nl.pins:
                    return _finalize_success(
                        snap_nl, str(host_payload.get("source") or "host_eda_netlist")
                    )
            except Exception as exc:
                attempts.append(
                    {"method": "host_eda_netlist", "ok": False, "error": str(exc)[:160]}
                )

    # 4. Fallback to board archive on disk (`board_p`)
    if fallback_path is not None:
        fb_p = Path(fallback_path)
        if fb_p.exists():
            try:
                snap_fb = extract_schematic_layout_snapshot(fb_p, project_name=resolved_proj)
                attempts.append(
                    {
                        "method": "board_archive",
                        "ok": bool(snap_fb.pins),
                        "sheets": list(snap_fb.pages),
                        "pins": len(snap_fb.pins),
                    }
                )
                if snap_fb.pins:
                    return _finalize_success(snap_fb, "board_archive")
            except Exception as exc:
                attempts.append({"method": "board_archive", "ok": False, "error": str(exc)[:160]})

    arc_diag = diagnose_archive_schematic_absence(fallback_path)
    reason_code = str(diag.get("reason_code") or arc_diag.get("reason_code") or "no_schematic_pins")
    reason_zh = str(diag.get("reason_zh") or arc_diag.get("reason_zh") or "未读取到原理图引脚。")
    diag.update(
        {
            "ok": False,
            "source": None,
            "pin_count": 0,
            "component_count": 0,
            "archive_doc_types": arc_diag.get("archive_doc_types", []),
            "sheet_count": int(diag.get("sheet_count") or arc_diag.get("sheet_count") or 0),
            "sheet_names": list(diag.get("sheet_names") or arc_diag.get("sheet_names") or []),
            "reason_code": reason_code,
            "reason_zh": reason_zh,
            "attempts": attempts,
        }
    )
    return None, diag


__all__ = [
    "diagnose_archive_schematic_absence",
    "extract_pinout_from_eda_netlist",
    "extract_project_pinout",
    "extract_schematic_layout_snapshot",
    "extract_schematic_snapshot_from_host_payload",
    "parse_protel2_netlist_pins",
]
