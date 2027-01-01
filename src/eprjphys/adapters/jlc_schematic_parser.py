"""Streaming JLC EDA Pro schematic record parser and per-page Union-Find connectivity solver."""

from __future__ import annotations

import io
import json
import math
import re
import zipfile
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from eprjphys.adapters.format_errors import describe_error
from eprjphys.adapters.jlc_eprj3 import (
    _check_zip_archive_metadata,
    _is_jlc_zip_file,
    _iter_guarded_zip_lines,
    _validate_zip_member,
    _ZipByteBudget,
)
from eprjphys.adapters.jlc_records import parse_record, parse_record_checked, record_place
from eprjphys.adapters.jlc_schematic_geom import (
    _LAYOUT_RECORDS_BY_DOCUMENT,
    _RECORDS_BY_DOCUMENT,
    _SNAP_TOLERANCE,
    _compute_symbol_bbox,
    _estimate_text_bbox,
    _extract_device_uuid_from_attrs,
    _extract_dots_points,
    _extract_text_scalar,
    _extract_wire_polylines,
    _norm_bbox,
    _normalize_electrical_type,
    _PageComp,
    _rect_record_bbox,
    _safe_float,
    _strip_multipart_suffix,
    _SymbolDef,
    _SymbolPinDef,
    _transform_pin_tip,
    _UnionFind,
)
from eprjphys.core.device_fields import device_attributes, display_field
from eprjphys.core.pinout import PinRecord, natural_sort_key
from eprjphys.core.schematic_ir import (
    SchematicLayoutSnapshot,
    SheetFrameBox,
    SheetLabelBox,
    SheetPinTip,
    SheetSymbolBox,
    SheetTextBox,
    SheetWireSegment,
)

_SKIP_ARCHIVE_SUFFIXES: tuple[str, ...] = (
    ".epcb2",
    ".epcb",
    ".efoo2",
    ".efoo",
    ".obj",
    ".mtl",
    ".step",
    ".stp",
    ".wrl",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".svg",
    ".pdf",
    ".bin",
)
_SCHEMATIC_ARCHIVE_SUFFIXES: tuple[str, ...] = (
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
_SCHEMATIC_DIR_PREFIXES: tuple[str, ...] = ("sheet/", "symbol/", "device/", "instance/")
_HEX_UUID_RE = re.compile(r"(?i)([a-f\d]{16}){1,2}")
_SKIP_DOC_TYPES: frozenset[str] = frozenset({"PCB", "FOOTPRINT", "3DMODEL", "MODEL3D"})


def _select_schematic_zip_members(
    infos: list[zipfile.ZipInfo], *, from_bytes: bool = False
) -> list[zipfile.ZipInfo]:
    """Select only schematic/library/project members; skip heavy PCB/footprint/3D payloads."""
    selected: list[zipfile.ZipInfo] = []
    for info in infos:
        low = info.filename.lower()
        if low.endswith(_SKIP_ARCHIVE_SUFFIXES):
            continue
        if (
            low.endswith(_SCHEMATIC_ARCHIVE_SUFFIXES)
            or low.startswith(_SCHEMATIC_DIR_PREFIXES)
            or (from_bytes and (low.endswith(".json") or "/" in low))
        ):
            selected.append(info)
    if not selected and not from_bytes:
        selected = [i for i in infos if not i.filename.lower().endswith(_SKIP_ARCHIVE_SUFFIXES)]
    return selected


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
                selected = _select_schematic_zip_members(infos, from_bytes=True)
                _check_zip_archive_metadata(selected)
                budget = _ZipByteBudget()
                for info in selected:
                    yield info.filename, _iter_guarded_zip_lines(zf, info, budget)
        else:
            yield (filename or "schematic.esch2"), io.BytesIO(source)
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
                with child.open("rb") as stream:
                    yield str(child.relative_to(path)), stream
        return

    if _is_jlc_zip_file(path):
        from eprjphys.core.vault_crypto import board_zip_source

        with zipfile.ZipFile(board_zip_source(path), "r") as zf:
            infos = [i for i in zf.infolist() if not i.is_dir()]
            for info in infos:
                _validate_zip_member(info.filename)
            selected = _select_schematic_zip_members(infos, from_bytes=False)
            _check_zip_archive_metadata(selected)
            budget = _ZipByteBudget()
            for info in selected:
                yield info.filename, _iter_guarded_zip_lines(zf, info, budget)
    else:
        from eprjphys.core.vault_crypto import open_board_stream

        with open_board_stream(path) as stream:
            yield path.name, stream


def _page_labels(pages: list[dict[str, Any]]) -> Iterator[str]:
    """Readable, case-insensitively unique selectors in stable source order."""
    titles = [display_field(str(p["title"]).strip()) or f"Page {i}" for i, p in enumerate(pages, 1)]
    reserved = Counter(name.casefold() for name in titles)
    sequence: Counter[str] = Counter()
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


def _text_of(source: Any, *keys: str) -> str:
    """First non-empty value of `keys` as stripped text."""
    if isinstance(source, Mapping):
        for key in keys:
            if source.get(key):
                return str(source[key]).strip()
    return ""


def _read_project_index(
    raw: bytes,
    *,
    library: dict[str, dict[str, str]],
    device_symbols: dict[str, str],
    device_footprints: dict[str, str],
    sheet_titles: dict[str, str],
    device_flag_nets: dict[str, str] | None = None,
    warnings: list[str] | None = None,
) -> None:
    """Collect device bindings and sheet titles from `project.json`, if it is readable."""
    try:
        project = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError) as exc:
        if warnings is not None:
            warnings.append(f"Skipped unreadable project.json index: {describe_error(exc)}")
        return
    if not isinstance(project, Mapping):
        return

    def bind(uid: str, symbol: str, footprint: str) -> None:
        if symbol:
            device_symbols[uid] = symbol
        if footprint:
            device_footprints[uid] = footprint

    def entries(container: Mapping[str, Any], key: str) -> Iterator[tuple[str, Mapping[str, Any]]]:
        group = container.get(key)
        if isinstance(group, Mapping):
            for uid, entry in group.items():
                if isinstance(entry, Mapping):
                    yield str(uid).strip(), entry

    for uid, entry in entries(project, "devices"):
        attrs = entry.get("attributes")
        if isinstance(attrs, Mapping):
            library.setdefault(uid, {}).update(device_attributes(attrs))
            bind(
                uid,
                _text_of(attrs, "Symbol") or _text_of(entry, "symbol"),
                _text_of(attrs, "Footprint") or _text_of(entry, "footprint"),
            )
    for container in (project, project.get("profile")):
        if not isinstance(container, Mapping):
            continue
        for uid, entry in entries(container, "sheets"):
            if title := _text_of(entry, "title", "name"):
                sheet_titles[uid] = title
        for uid, entry in entries(container, "devices"):
            if uid:
                attrs = entry.get("attributes")
                if device_flag_nets is not None and (
                    flag_net := _text_of(attrs, "Global Net Name")
                ):
                    device_flag_nets[uid] = flag_net
                bind(
                    uid,
                    _text_of(entry, "symbol", "symbolUuid") or _text_of(attrs, "Symbol"),
                    _text_of(entry, "footprint", "footprintUuid") or _text_of(attrs, "Footprint"),
                )
        for _, schematic in entries(container, "schematics"):
            sheets = schematic.get("sheets") or schematic.get("pages")
            if isinstance(sheets, Mapping):
                pages = [(str(uid).strip(), sheet) for uid, sheet in sheets.items()]
            elif isinstance(sheets, list):
                pages = [(_text_of(sheet, "uuid"), sheet) for sheet in sheets]
            else:
                continue
            for uid, sheet in pages:
                title = _text_of(sheet, "title", "name")
                if title and (uid or isinstance(sheets, Mapping)):
                    sheet_titles[uid] = title


def _wanted_records(doc_type: str, *, with_layout: bool) -> frozenset[str]:
    """Record types worth decoding in one sub-document; the rest is skipped unread."""
    wanted = _RECORDS_BY_DOCUMENT.get(doc_type, frozenset())
    if with_layout:
        wanted |= _LAYOUT_RECORDS_BY_DOCUMENT.get(doc_type, frozenset())
    # DEVICE records are accepted in any document.
    return wanted | {"DOCHEAD", "DEVICE"}


def _lookup_symbol_pin(
    parent_id: str,
    target_sym: _SymbolDef,
    cur_sym: _SymbolDef,
) -> _SymbolPinDef | None:
    """Resolve pin target for a symbol ATTR in O(1) via exact/suffix keys before linear scan."""
    pin = target_sym.pins.get(parent_id) or cur_sym.pins.get(parent_id)
    if pin is not None or not parent_id:
        return pin
    for sep in ("-", "."):
        if sep in parent_id:
            tail = parent_id.rsplit(sep, 1)[-1]
            pin = target_sym.pins.get(tail) or cur_sym.pins.get(tail)
            if pin is not None:
                return pin
    for p_cand in target_sym.pins.values():
        if parent_id.endswith((f"-{p_cand.pin_id}", f".{p_cand.pin_id}")):
            return p_cand
    return None


def _scoped_part_key(doc_uuid: str, part_key: str) -> str:
    """Scope local PART/partId identifiers by symbol document UUID.

    Prevents cross-symbol pin collisions when multiple symbol documents share local
    part IDs (including long pid... strings) while preserving '<uuid>.1' keys.
    """
    if not part_key:
        return ""
    if doc_uuid and part_key != doc_uuid and not part_key.startswith(f"{doc_uuid}."):
        return f"{doc_uuid}.{part_key}"
    return part_key


def _ingest_symbol_record(
    rtype: str,
    rid: str,
    body: dict[str, Any],
    *,
    doc_uuid: str,
    cur_sym: _SymbolDef,
    symbols: dict[str, _SymbolDef],
    symbol_parts: dict[str, list[str]],
) -> None:
    if rtype == "CANVAS":
        cur_sym.origin = (_safe_float(body.get("originX")), _safe_float(body.get("originY")))
    elif rtype == "PART" and rid:
        scoped_rid = _scoped_part_key(doc_uuid, rid)
        part_sym = symbols.setdefault(scoped_rid, _SymbolDef(uuid=scoped_rid))
        part_sym.doc_uuid = doc_uuid
        part_sym.title = str(body.get("title") or cur_sym.title or scoped_rid)
        part_sym.symbol_type = cur_sym.symbol_type
        raw_pbbox = body.get("BBOX") or body.get("bbox")
        if isinstance(raw_pbbox, list) and len(raw_pbbox) >= 4:
            # Native PART.BBOX uses screen Y, opposite to PIN and CANVAS Y.
            y_sign = -1 if body.get("BBOX") else 1
            part_sym.bbox = _norm_bbox(
                _safe_float(raw_pbbox[0]),
                y_sign * _safe_float(raw_pbbox[1]),
                _safe_float(raw_pbbox[2]),
                y_sign * _safe_float(raw_pbbox[3]),
            )
            if cur_sym.bbox is None:
                cur_sym.bbox = part_sym.bbox
        parts_list = symbol_parts.setdefault(doc_uuid, [])
        if scoped_rid not in parts_list:
            parts_list.append(scoped_rid)
    elif rtype == "META":
        meta_title = str(body.get("title") or "")
        if meta_title:
            cur_sym.title = meta_title
        sym_doc_type = body.get("docType") or body.get("symbolType")
        if sym_doc_type == 19:
            cur_sym.symbol_type = "NET_PORT"
        elif sym_doc_type in (17, 18, 20, "NET_FLAG", "NET_PORT", "POWER", "GND"):
            cur_sym.symbol_type = "NET_FLAG"
        elif sym_doc_type == 22 and meta_title == "Short-Symbol":
            cur_sym.symbol_type = "SHORT"
        for p_rid in symbol_parts.get(doc_uuid, ()):
            if p_rid in symbols:
                if not symbols[p_rid].title or symbols[p_rid].title == p_rid:
                    symbols[p_rid].title = cur_sym.title
                if cur_sym.symbol_type and not symbols[p_rid].symbol_type:
                    symbols[p_rid].symbol_type = cur_sym.symbol_type
    elif rtype == "PIN":
        part_key = _scoped_part_key(doc_uuid, str(body.get("partId") or ""))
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
            else (body.get("num") if body.get("num") is not None else body.get("pinNumber"))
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
                body.get("electric") or body.get("electricalType") or body.get("pinType")
            ),
            number=direct_num,
            name=direct_name,
        )
        target_sym.pins[rid] = pdef
        if target_sym is not cur_sym:
            cur_sym.pins[rid] = pdef
    elif rtype == "ATTR":
        part_key = _scoped_part_key(doc_uuid, str(body.get("partId") or ""))
        target_sym = symbols.get(part_key) if part_key else cur_sym
        if target_sym is None:
            target_sym = cur_sym
        parent_id = str(body.get("parentId") or "")
        key = str(body.get("key") or "")
        val = str(body.get("value") or "")
        key_u = key.upper()
        pin_target = _lookup_symbol_pin(parent_id, target_sym, cur_sym)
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
        part_key = _scoped_part_key(doc_uuid, str(body.get("partId") or ""))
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
                        (_safe_float(body.get("startX")), _safe_float(body.get("startY"))),
                        (_safe_float(body.get("endX")), _safe_float(body.get("endY"))),
                    ]
                )
            else:
                sym_pts.extend(_extract_dots_points(body.get("line") or body.get("dots")))
        elif rtype == "POLY":
            sym_pts.extend(
                _extract_dots_points(body.get("dots") or body.get("points") or body.get("line"))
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


def _page_record_key(cur_page: dict[str, Any], prefix: str, rid: str) -> str:
    """Return `rid` when present, or a unique per-page key for legacy ID-less records."""
    if rid:
        return rid
    seq = cur_page["_anon_seq"]
    cur_page["_anon_seq"] = seq + 1
    return f"__anon_{prefix}_{seq}"


def _ingest_page_record(
    rtype: str,
    rid: str,
    body: dict[str, Any],
    cur_page: dict[str, Any],
) -> None:
    if rtype == "META":
        cur_page["schematic"] = str(body.get("schematic") or "")
        if body.get("title") or body.get("name"):
            cur_page["title"] = str(body.get("title") or body.get("name"))
            cur_page["has_meta_title"] = True
    elif rtype == "COMPONENT":
        sym_uuid = str(
            body.get("symbol") or body.get("symbolUuid") or body.get("symbolId") or ""
        ).strip()
        dev_uuid = str(body.get("device") or body.get("deviceUuid") or "").strip()
        sub_part = str(
            body.get("subPartName") or body.get("partName") or body.get("subPart") or ""
        ).strip()
        part_id = str(body.get("partId") or sym_uuid or body.get("uuid") or "").strip()
        comp = _PageComp(
            comp_id=rid,
            part_id=part_id,
            x=_safe_float(body.get("x")),
            y=_safe_float(body.get("y")),
            rotation_deg=_safe_float(body.get("rotation") or body.get("angle")),
            is_mirror=bool(body.get("isMirror") or body.get("mirror")),
            comp_type=str(
                body.get("componentType") or body.get("symbolType") or body.get("type") or ""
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
        wkey = _page_record_key(cur_page, "wire", rid)
        seen_wire = wkey in cur_page["wire_ids"]
        cur_page["wire_ids"].add(wkey)
        segs = _extract_wire_polylines(body)
        if segs:
            cur_page["wire_segments_by_id"].setdefault(wkey, {})[f"w:{wkey}"] = segs
        elif any(k in body for k in ("dots", "line", "points", "path", "lines")):
            bucket = cur_page["wire_segments_by_id"].get(wkey)
            if bucket is not None:
                bucket.pop(f"w:{wkey}", None)
                if not bucket:
                    cur_page["wire_segments_by_id"].pop(wkey, None)
        w_net = str(body.get("net") or body.get("netName") or "").strip()
        if w_net:
            cur_page["wire_nets"][wkey] = w_net
        elif "net" in body or "netName" in body or seen_wire:
            cur_page["wire_nets"].pop(wkey, None)
    elif rtype == "LINE":
        lkey = _page_record_key(cur_page, "line", rid)
        raw_group = str(body.get("lineGroup") or "").strip()
        wg = raw_group or lkey
        if raw_group:
            cur_page["line_groups"].add(wg)
        old_wg = cur_page["line_to_group"].get(lkey)
        if old_wg and old_wg != wg:
            old_bucket = cur_page["wire_segments_by_id"].get(old_wg)
            if old_bucket is not None:
                old_bucket.pop(f"l:{lkey}", None)
                if not old_bucket:
                    cur_page["wire_segments_by_id"].pop(old_wg, None)
        cur_page["line_to_group"][lkey] = wg
        if "startX" in body or "endX" in body:
            line_segs = [
                (
                    _safe_float(body.get("startX")),
                    _safe_float(body.get("startY")),
                    _safe_float(body.get("endX")),
                    _safe_float(body.get("endY")),
                )
            ]
        else:
            line_segs = _extract_wire_polylines(body)
        if line_segs:
            cur_page["wire_segments_by_id"].setdefault(wg, {})[f"l:{lkey}"] = line_segs
        else:
            bucket = cur_page["wire_segments_by_id"].get(wg)
            if bucket is not None:
                bucket.pop(f"l:{lkey}", None)
                if not bucket:
                    cur_page["wire_segments_by_id"].pop(wg, None)
        l_net = str(body.get("net") or body.get("netName") or "").strip()
        if l_net:
            cur_page["wire_nets"][wg] = l_net
        elif not raw_group and ("net" in body or "netName" in body or old_wg == wg):
            cur_page["wire_nets"].pop(wg, None)
    elif rtype in {"NO_CONNECT", "NC", "NOT_CONNECT"}:
        nc_key = _page_record_key(cur_page, "nc", rid)
        cur_page["no_connects"][nc_key] = (_safe_float(body.get("x")), _safe_float(body.get("y")))
    elif rtype in {"NET_LABEL", "LABEL", "NET_PORT"}:
        ltext = str(
            body.get("net") or body.get("netName") or body.get("text") or body.get("name") or ""
        ).strip()
        if ltext:
            label_key = _page_record_key(cur_page, "label", rid)
            cur_page["net_labels"][label_key] = (
                _safe_float(body.get("x")),
                _safe_float(body.get("y")),
                ltext,
            )
        elif rid:
            cur_page["net_labels"].pop(rid, None)
    elif rtype in {"TEXT", "STRING"}:
        tval = str(body.get("text") or body.get("content") or body.get("value") or "").strip()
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
        attr_key = _page_record_key(cur_page, "attr", rid)
        cur_page["pending_attrs"].pop(attr_key, None)
        cur_page["pending_attrs"][attr_key] = body


def _resolve_comp_symbol(
    comp: _PageComp,
    symbols: dict[str, _SymbolDef],
    symbol_parts: dict[str, list[str]],
    device_symbols: dict[str, str],
    unique_parts: dict[str, str],
) -> _SymbolDef | None:
    sub = comp.sub_part.strip()
    sub_tail = sub.rsplit(".", 1)[-1] if sub and "." in sub else sub
    dev_uid = comp.device_uuid or _extract_device_uuid_from_attrs(comp.attrs)
    # A document-level symbol contains the union of all its units' pins. Match
    # the requested unit first, even if the owner comes from a late DEVICE.
    for owner in (
        comp.symbol_uuid,
        comp.attrs.get("Symbol", ""),
        comp.attrs.get("SymbolUuid", ""),
        device_symbols.get(dev_uid, ""),
        comp.part_id,
    ):
        if owner not in symbol_parts:
            continue
        for local in (sub, comp.part_id):
            key = _scoped_part_key(owner, local)
            if key in symbol_parts[owner] and symbols[key].pins:
                return symbols[key]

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
    # Some standalone sheets only supply a local partId, with no symbol UUID.
    return symbols.get(unique_parts.get(comp.part_id, ""), fallback_empty)


def _apply_page_attrs(page: dict[str, Any]) -> None:
    components: dict[str, _PageComp] = page["components"]
    max_comp_len = max((len(cid) for cid in components), default=0)
    for attr_key, body in page.pop("pending_attrs", {}).items():
        parent_id = str(body.get("parentId") or "")
        key = str(body.get("key") or "")
        val = str(body.get("value") or "")
        if not key:
            continue
        key_norm = key.upper().replace(" ", "_")
        if parent_id in components:
            components[parent_id].attrs[key] = val
        elif key_norm in {"NET", "NETNAME", "NET_NAME"} and parent_id:
            net_val = val.strip()
            if net_val:
                page["wire_nets"][parent_id] = net_val
                if "x" in body and "y" in body:
                    page["net_labels"][f"attr:{attr_key}"] = (
                        _safe_float(body.get("x")),
                        _safe_float(body.get("y")),
                        net_val,
                    )
            else:
                page["wire_nets"].pop(parent_id, None)
                page["net_labels"].pop(f"attr:{attr_key}", None)
        elif max_comp_len > 0 and parent_id:
            # Composite parent IDs can use a dot, hyphen, instance-path (`e100-ie12`), or none.
            # The longest component id that starts the parent id owns the pin.
            for size in range(min(len(parent_id), max_comp_len), 0, -1):
                comp = components.get(parent_id[:size])
                if comp is None:
                    continue
                suffix = parent_id[size:].lstrip(".-")
                if not suffix:
                    continue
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


def _module_pages(
    pages: dict[str, dict[str, Any]],
    instances: dict[str, dict[str, dict[str, Any]]],
    symbols: dict[str, _SymbolDef],
    owners: dict[str, str],
    warnings: list[str],
) -> dict[str, dict[str, dict[str, Any]]]:
    """Bind repeated, single-sheet CBBs only through explicit INSTANCE paths."""
    expanded: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    if not instances:
        return expanded
    groups: dict[tuple[str, str], dict[str, list[str]]] = {}
    for path in instances:
        # Root schematic _$ parent page ~ block component _$ child page.
        parts = path.split("_$")
        if len(parts) != 3 or parts[1].count("~") != 1:
            warnings.append(f"Unsupported INSTANCE path: {path}")
            continue
        parent_id, cid = parts[1].split("~")
        parent = pages.get(parent_id)
        if not parent or parent.get("schematic") != parts[0]:
            warnings.append(f"Unmatched INSTANCE parent: {path}")
            continue
        block = parent["components"].get(cid)
        uid = (block.attrs.get("Symbol") or block.symbol_uuid) if block else ""
        sym = symbols.get(uid)
        if (
            not sym
            or sym.symbol_type != "NET_FLAG"
            or sym.default_attrs.get("Designator") != "CBB?"
        ):
            warnings.append(f"Unmatched INSTANCE symbol: {path}")
            continue
        groups.setdefault((parent_id, uid), {}).setdefault(cid, []).append(path)

    for (parent_id, uid), explicit in groups.items():
        parent = pages[parent_id]
        child_ids = {path.split("_$")[-1] for paths in explicit.values() for path in paths}
        if len(child_ids) != 1 or any(len(paths) != 1 for paths in explicit.values()):
            warnings.append(f"Ambiguous child pages for module {uid} on {parent_id}")
            continue
        child = pages.get(next(iter(child_ids)))
        if (
            not child
            or not child.get("schematic")
            or child["schematic"] == parent.get("schematic")
            or child["schematic"] in owners
        ):
            warnings.append(f"Missing or independently owned module page for {uid}")
            continue
        blocks = [
            cid
            for cid, comp in parent["components"].items()
            if (comp.attrs.get("Symbol") or comp.symbol_uuid) == uid
        ]
        pins = [pin.name.strip().casefold() for pin in symbols[uid].pins.values()]
        ports = [
            comp.attrs.get("Name", "").strip().casefold()
            for comp in child["components"].values()
            if (sym := symbols.get(comp.attrs.get("Symbol") or comp.symbol_uuid))
            and sym.symbol_type == "NET_PORT"
        ]
        if (
            len(pins) < 2
            or "" in pins
            or len(set(pins)) != len(pins)
            or sorted(pins) != sorted(ports)
        ):
            warnings.append(f"Ambiguous or missing module ports for {uid}")
            continue
        defaults = set(blocks) - explicit.keys()
        components = child["components"]
        expected = {k for k, c in components.items() if c.attrs.get("Designator")}
        for cid in blocks:
            # Only a unique unoverridden placement can use the base designators.
            if cid in defaults and len(defaults) != 1:
                continue
            overrides = instances[explicit[cid][0]] if cid in explicit else {}
            if cid in explicit and (
                not overrides.keys() <= components.keys()
                or any(not overrides.get(k, {}).get("Designator") for k in expected)
            ):
                warnings.append(f"Incomplete INSTANCE designators for {parent_id}~{cid}")
                continue
            copies = {
                k: replace(c, attrs=c.attrs | {a: str(v) for a, v in overrides.get(k, {}).items()})
                for k, c in components.items()
            }
            expanded[parent_id][cid] = dict(child, components=copies)
    # The canonical netlist deduplicates endpoints. Avoid allowing duplicate
    # overrides to collapse two different physical instances into one.
    for parent_id, placements in expanded.items():
        refs = {
            cid: [
                comp.attrs["Designator"].strip()
                for comp in instance["components"].values()
                if comp.attrs.get("Designator")
            ]
            for cid, instance in placements.items()
        }
        counts = Counter(c.attrs.get("Designator") for c in pages[parent_id]["components"].values())
        for names in refs.values():
            counts.update(names)
        for cid, names in refs.items():
            if any(not name or counts[name] > 1 for name in names):
                warnings.append(f"Ambiguous INSTANCE designators for {parent_id}~{cid}")
                del placements[cid]
    return expanded


def _merge_wire_t_junctions(
    uf: _UnionFind,
    wire_segs: list[tuple[float, float, float, float, int]],
    points: list[tuple[float, float, int]],
) -> None:
    """Connect registered nodes that lie on the interior of any wire segment (T-junctions)."""
    if not wire_segs or not points:
        return
    tol = _SNAP_TOLERANCE
    tol_sq = tol * tol
    cell_size = 50.0
    max_cells_per_seg = 256

    seg_grid: dict[
        tuple[int, int], list[tuple[float, float, float, float, float, float, float, float, int]]
    ] = {}
    large_segs: list[tuple[float, float, float, float, float, float, float, float, int]] = []

    for x1, y1, x2, y2, wire_node in wire_segs:
        dx = x2 - x1
        dy = y2 - y1
        if dx * dx + dy * dy <= 0.0:
            continue
        min_x = (x1 if x1 < x2 else x2) - tol
        max_x = (x2 if x1 < x2 else x1) + tol
        min_y = (y1 if y1 < y2 else y2) - tol
        max_y = (y2 if y1 < y2 else y1) + tol
        entry = (x1, y1, x2, y2, min_x, max_x, min_y, max_y, wire_node)

        cx0 = math.floor(min_x / cell_size)
        cx1 = math.floor(max_x / cell_size)
        cy0 = math.floor(min_y / cell_size)
        cy1 = math.floor(max_y / cell_size)
        if (cx1 - cx0 + 1) * (cy1 - cy0 + 1) <= max_cells_per_seg:
            for cx in range(cx0, cx1 + 1):
                for cy in range(cy0, cy1 + 1):
                    seg_grid.setdefault((cx, cy), []).append(entry)
        else:
            large_segs.append(entry)

    def _check_candidates(
        px: float,
        py: float,
        pnid: int,
        candidates: list[tuple[float, float, float, float, float, float, float, float, int]],
    ) -> None:
        for x1, y1, x2, y2, min_x, max_x, min_y, max_y, wire_node in candidates:
            if px < min_x or px > max_x or py < min_y or py > max_y:
                continue
            if uf.find(pnid) == uf.find(wire_node):
                continue
            dx = x2 - x1
            dy = y2 - y1
            len_sq = dx * dx + dy * dy
            if len_sq <= 0.0:
                continue
            t = ((px - x1) * dx + (py - y1) * dy) / len_sq
            if t < 0.0:
                t = 0.0
            elif t > 1.0:
                t = 1.0
            proj_x = x1 + t * dx
            proj_y = y1 + t * dy
            if (px - proj_x) ** 2 + (py - proj_y) ** 2 <= tol_sq:
                uf.union(pnid, wire_node)

    for px, py, pnid in points:
        cell_segs = seg_grid.get((math.floor(px / cell_size), math.floor(py / cell_size)))
        if cell_segs:
            _check_candidates(px, py, pnid, cell_segs)
        if large_segs:
            _check_candidates(px, py, pnid, large_segs)


def _solve_page_connectivity(
    page: dict[str, Any],
    title: str,
    *,
    symbols: dict[str, _SymbolDef],
    symbol_parts: dict[str, list[str]],
    unique_parts: dict[str, str],
    warnings: list[str],
    device_symbols: dict[str, str],
    device_footprints: dict[str, str],
    device_flag_nets: dict[str, str],
    short_groups: list[list[str]],
    library: dict[str, dict[str, str]],
    devices: dict[str, dict[str, str]],
    all_pins: list[PinRecord],
    layout_out: SchematicLayoutSnapshot | None,
    module_ports: dict[str, dict[str, str]] | None = None,
    bindings: dict[str, str] | None = None,
) -> None:
    uf = _UnionFind()
    buckets: dict[tuple[int, int], list[tuple[float, float, int]]] = {}
    registered_points: list[tuple[float, float, int]] = []
    node_to_net: dict[int, str] = {}
    next_node = 1
    tol_sq = _SNAP_TOLERANCE * _SNAP_TOLERANCE

    def _point_node(x: float, y: float) -> int:
        nonlocal next_node
        bx = math.floor(x / _SNAP_TOLERANCE)
        by = math.floor(y / _SNAP_TOLERANCE)
        best_nid: int | None = None
        best_d2 = tol_sq
        matched: list[int] = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for nx, ny, nid in buckets.get((bx + dx, by + dy), ()):
                    d2 = (x - nx) ** 2 + (y - ny) ** 2
                    if d2 <= tol_sq:
                        matched.append(nid)
                        if best_nid is None or d2 < best_d2:
                            best_d2 = d2
                            best_nid = nid
        if best_nid is not None:
            for nid in matched:
                if nid != best_nid:
                    uf.union(best_nid, nid)
            if best_d2 > 0.0:
                registered_points.append((x, y, best_nid))
            return best_nid
        nid = next_node
        next_node += 1
        uf.add(nid)
        buckets.setdefault((bx, by), []).append((x, y, nid))
        registered_points.append((x, y, nid))
        return nid

    def _attach_net(nid: int, net_name: str, *, is_global: bool = False) -> None:
        clean = net_name.strip()
        if bindings is not None and clean:
            default_net = clean if is_global else f"{title}/{clean}"
            clean = bindings.get(clean.casefold(), default_net)
        if not clean:
            return
        root = uf.find(nid)
        prev = node_to_net.get(root)
        if (
            not prev
            or (prev.startswith("$") and not clean.startswith("$"))
            or (is_global and prev.casefold() == f"{title}/{clean}".casefold())
        ):
            node_to_net[root] = clean

    # 1. Wire segments (stored per wire_id / lineGroup for O(1) overwrite & tombstone removal)
    wire_rep: dict[str, int] = {}
    wire_segments_by_id: dict[str, dict[str, list[tuple[float, float, float, float]]]] = page[
        "wire_segments_by_id"
    ]
    # In grouped exports a LINE is geometry owned by a WIRE. A stale
    # lineGroup with neither an owner nor a NET attribute can bridge live
    # wires. Preserve standalone LINE exports without any grouped WIREs.
    if page["line_groups"] & page["wire_ids"]:
        orphaned = (
            (page["line_groups"] & wire_segments_by_id.keys())
            - page["wire_ids"]
            - page["wire_nets"].keys()
        )
        if orphaned:
            warnings.append(
                f"{title}: ignored {len(orphaned)} orphan LINE group(s) without WIRE or NET: "
                + ", ".join(sorted(orphaned)[:10])
            )
            for wid in orphaned:
                wire_segments_by_id.pop(wid, None)
    wire_segs: list[tuple[float, float, float, float, int]] = []
    for wid, seg_groups in wire_segments_by_id.items():
        prev_w = wire_rep.get(wid)
        for segs in seg_groups.values():
            for x1, y1, x2, y2 in segs:
                n1 = _point_node(x1, y1)
                n2 = _point_node(x2, y2)
                uf.union(n1, n2)
                if prev_w is not None:
                    uf.union(prev_w, n1)
                else:
                    prev_w = n1
                    wire_rep[wid] = n1
                if x1 != x2 or y1 != y2:
                    wire_segs.append((x1, y1, x2, y2, n1))

    # 2. Wire net labels & floating net labels
    for wid, net_name in page["wire_nets"].items():
        rep = wire_rep.get(wid)
        if rep is not None:
            _attach_net(rep, net_name)
    for lx, ly, net_name in page["net_labels"].values():
        _attach_net(_point_node(lx, ly), net_name)

    # 3. No-connect markers
    nc_nodes: set[int] = {_point_node(nx, ny) for nx, ny in page["no_connects"].values()}

    # 4. Component pins (separate power/net-port flags from real components)
    page_pin_entries: list[tuple[int, float, float, PinRecord]] = []
    shorts: list[tuple[str, int, int]] = []
    port_nodes: dict[tuple[str, str], int] = {}
    for comp in page["components"].values():
        sym = _resolve_comp_symbol(comp, symbols, symbol_parts, device_symbols, unique_parts)
        if sym is None:
            continue
        # PARTs share their containing symbol's CANVAS even if it follows PIN.
        comp.symbol_origin = symbols.get(sym.doc_uuid, sym).origin
        merged_attrs = {**sym.default_attrs, **comp.attrs}
        raw_des = (merged_attrs.get("Designator") or merged_attrs.get("Name") or "").strip()
        net_attr = (merged_attrs.get("Net") or merged_attrs.get("NET") or "").strip()
        sym_type_u = (sym.symbol_type or comp.comp_type).upper()
        if (
            sym_type_u == "NET_FLAG"
            and sym.default_attrs.get("Designator") == "CBB?"
            and len(sym.pins) > 1
        ):
            # A hierarchical block is not a power flag: every terminal
            # connects to its own parent island, never to a common CBB? net.
            if module_ports is not None and comp.comp_id in module_ports:
                for pin in sym.pins.values():
                    key = (comp.comp_id, pin.name.strip().casefold())
                    port_nodes[key] = _point_node(*_transform_pin_tip(pin, comp))
            else:
                warnings.append(f"{title}: unresolved module {comp.comp_id}")
            continue
        if sym.symbol_type == "SHORT" and not raw_des and len(sym.pins) == 2:
            a, b = (_point_node(*_transform_pin_tip(pin, comp)) for pin in sym.pins.values())
            shorts.append((comp.comp_id, a, b))
            continue
        is_net_flag = sym_type_u in {"NET_FLAG", "NET_PORT", "POWER", "GND", "FLAG"} or (
            bool(net_attr)
            and len(sym.pins) == 1
            and not merged_attrs.get("Footprint")
            and not comp.device_uuid
            and not _extract_device_uuid_from_attrs(merged_attrs)
        )

        if is_net_flag:
            # A library title (e.g. Ground-GND) is not the electrical label.
            # Overrides on this instance win over device and symbol defaults.
            flag_net = (
                _text_of(comp.attrs, "Net", "NET", "Global Net Name", "Name")
                or device_flag_nets.get(
                    comp.device_uuid or _extract_device_uuid_from_attrs(merged_attrs), ""
                )
                or _text_of(sym.default_attrs, "Global Net Name")
                or net_attr
                or raw_des
                or sym.title
            )
            is_port = sym_type_u in {"NET_PORT", "PORT"}
            is_power = not is_port
            for pdef in sym.pins.values():
                px, py = _transform_pin_tip(pdef, comp)
                _attach_net(_point_node(px, py), flag_net, is_global=is_power)
            if layout_out is not None:
                bbox = _compute_symbol_bbox(sym, comp)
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
        dev_lookup_uid = comp.device_uuid or _extract_device_uuid_from_attrs(merged_attrs)
        # Resolve after reading every member. DEVICE documents can follow the page.
        info = {**library.get(dev_lookup_uid, {}), **device_attributes(merged_attrs)}
        if info:
            devices[designator] = info
        footprint = merged_attrs.get("Footprint", "").strip() or device_footprints.get(
            dev_lookup_uid, ""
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
                    part_unit=part_id,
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
                            pdef.electrical_type == "not_connected" or pid in comp.no_connect_pins
                        ),
                    ),
                )
            )

    # 5. Merge mid-segment T-junctions (pins, labels, power flags, branch wire tips on wires)
    _merge_wire_t_junctions(uf, wire_segs, registered_points)

    # Explicit short symbols join two labels, including their remote uses
    # on this sheet. Preserve both original names in the diagnostic.
    if shorts:
        short_roots = {uf.find(n) for _, a, b in shorts for n in (a, b)}
        short_names = {name for nid, name in node_to_net.items() if uf.find(nid) in short_roots}
        by_name: dict[str, int] = {}
        for nid, net_name in node_to_net.items():
            if net_name in short_names:
                uf.union(nid, by_name.setdefault(net_name, nid))
        for _, a, b in shorts:
            uf.union(a, b)
        aliases: dict[int, list[str]] = {}
        for name, nid in by_name.items():
            aliases.setdefault(uf.find(nid), []).append(name)
        for cid, a, _ in shorts:
            names = aliases.get(uf.find(a), [])
            if len(names) > 1:
                short_groups.append(names)
                warnings.append(f"{title}: Short-Symbol {cid} joins " + " / ".join(names))

    # Propagate net names to final Union-Find roots
    final_root_net: dict[int, str] = {}
    for nid, net_name in node_to_net.items():
        root = uf.find(nid)
        prev = final_root_net.get(root)
        if not prev or (prev.startswith("$") and not net_name.startswith("$")):
            final_root_net[root] = net_name

    nc_roots = {uf.find(n) for n in nc_nodes}

    # Group unnamed connected islands that link >= 2 endpoints into deterministic auto-nets
    island_pins: dict[int, list[PinRecord]] = {}
    for pnode, _px, _py, prec in page_pin_entries:
        root = uf.find(pnode)
        if root not in final_root_net:
            island_pins.setdefault(root, []).append(prec)

    island_ports: dict[int, list[tuple[str, str]]] = {}
    for (cid, port), node in port_nodes.items():
        root = uf.find(node)
        if root not in final_root_net:
            island_ports.setdefault(root, []).append((cid, port))

    for root, members in island_pins.items():
        if len(members) >= 2 or root in island_ports:
            anchor = min(
                members,
                key=lambda m: (natural_sort_key(m.designator), natural_sort_key(m.pin_number)),
            )
            final_root_net[root] = f"NET_AUTO_{anchor.designator}_{anchor.pin_number}"

    for root, ports in island_ports.items():
        if root not in final_root_net and len(ports) >= 2:
            anchor_cid, anchor_port = min(
                ports,
                key=lambda item: (natural_sort_key(item[0]), natural_sort_key(item[1])),
            )
            final_root_net[root] = f"NET_AUTO_{anchor_cid}_{anchor_port}"

    if module_ports is not None:
        for (cid, port), node in port_nodes.items():
            root = uf.find(node)
            module_ports[cid][port] = final_root_net.get(root, "")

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
        for wid, seg_groups in wire_segments_by_id.items():
            for segs in seg_groups.values():
                for x1, y1, x2, y2 in segs:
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
        for lx, ly, net_name in page["net_labels"].values():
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


def _short_aliases(groups: list[list[str]]) -> dict[str, str]:
    """Transitive closure of explicit Short-Symbol labels, in source order."""
    labels = list(dict.fromkeys(name for group in groups for name in group))
    uf = _UnionFind()
    ids = {name: uf.add(i) for i, name in enumerate(labels)}
    for group in groups:
        for name in group[1:]:
            uf.union(ids[group[0]], ids[name])
    return {name: labels[uf.find(i)] for name, i in ids.items() if uf.find(i) != i}


def _parse_jlc_schematic_documents(
    streams: Iterable[tuple[str, Iterator[bytes]]],
    devices: dict[str, dict[str, str]],
    *,
    layout_out: SchematicLayoutSnapshot | None = None,
    unique_labels: bool = False,
    schematic_board: str | None = None,
    infer_single_board: bool = False,
    net_aliases: dict[str, str] | None = None,
) -> tuple[list[PinRecord], list[str], list[str]]:
    """Parse JLCEDA Pro SYMBOL + SCH_PAGE + INSTANCE records into pin records."""
    symbols: dict[str, _SymbolDef] = {}
    symbol_parts: dict[str, list[str]] = {}
    device_symbols: dict[str, str] = {}
    device_footprints: dict[str, str] = {}
    device_flag_nets: dict[str, str] = {}
    sheet_title_overrides: dict[str, str] = {}
    library: dict[str, dict[str, str]] = {}
    pages_data: list[dict[str, Any]] = []
    pages_by_uuid: dict[str, dict[str, Any]] = {}
    schematic_owners: dict[str, str] = {}
    instances: dict[str, dict[str, dict[str, Any]]] = {}
    pcb_owners: dict[str, str] = {}
    populated_pcbs: set[str] = set()
    warnings: list[str] = []
    with_layout = layout_out is not None
    skipped_first: dict[str, str] = {}
    skipped_counts: dict[str, int] = {}

    for member_name, lines in streams:
        if Path(member_name).name.lower() == "project.json":
            _read_project_index(
                b"\n".join(lines),
                library=library,
                device_symbols=device_symbols,
                device_footprints=device_footprints,
                device_flag_nets=device_flag_nets,
                sheet_titles=sheet_title_overrides,
                warnings=warnings,
            )
            continue

        doc_type: str = ""
        doc_uuid: str = ""
        cur_sym: _SymbolDef | None = None
        cur_page: dict[str, Any] | None = None
        wanted = _wanted_records(doc_type, with_layout=with_layout)

        for line_no, raw_line in enumerate(lines, 1):
            if doc_type in _SKIP_DOC_TYPES and b'"DOCHEAD"' not in raw_line:
                if infer_single_board and doc_type == "PCB":
                    if b'"META"' in raw_line:
                        meta = parse_record(raw_line, frozenset({"META"}))
                        if meta and meta[2] and meta[2].get("board"):
                            pcb_owners[doc_uuid] = str(meta[2]["board"])
                    elif (
                        layout_out is not None and doc_uuid not in populated_pcbs
                        and b'"COMPONENT"' in raw_line
                    ):
                        part = parse_record(raw_line, frozenset({"COMPONENT"}))
                        if part and part[2]:
                            populated_pcbs.add(doc_uuid)
                continue
            record, parse_err = parse_record_checked(raw_line, wanted)
            if parse_err is not None:
                is_dochead = parse_err.rec_type == "DOCHEAD" or (
                    not parse_err.rec_type and b"DOCHEAD" in raw_line
                )
                err_rtype = "DOCHEAD" if is_dochead else parse_err.rec_type
                if is_dochead:
                    label = f"DOCHEAD ({parse_err.code})"
                elif err_rtype:
                    label = f"{doc_type or 'SCH'} {err_rtype} ({parse_err.code})"
                else:
                    label = f"{doc_type or 'SCH'} {parse_err.code}"
                place = record_place(member_name, line_no, err_rtype, parse_err.rec_id)
                skipped_first.setdefault(label, f"{place}: {parse_err.reason}")
                skipped_counts[label] = skipped_counts.get(label, 0) + 1
                if is_dochead:
                    doc_type = ""
                    doc_uuid = ""
                    cur_sym = None
                    cur_page = None
                    wanted = _wanted_records(doc_type, with_layout=with_layout)
                continue
            if record is None:
                continue
            rtype, rid, body = record

            if body is None:
                if doc_type == "INSTANCE" and rtype == "INSTANCE_ATTR":
                    instances[doc_uuid].pop(rid, None)
                if doc_type in {"SCH_PAGE", "SCHEMATIC"} and cur_page is not None and rid:
                    if rtype == "COMPONENT":
                        cur_page["components"].pop(rid, None)
                    elif rtype == "WIRE":
                        cur_page["wire_ids"].discard(rid)
                        cur_page["wire_segments_by_id"].pop(rid, None)
                        cur_page["wire_nets"].pop(rid, None)
                    elif rtype == "LINE":
                        wg = cur_page["line_to_group"].pop(rid, rid)
                        bucket = cur_page["wire_segments_by_id"].get(wg)
                        if bucket is not None:
                            bucket.pop(f"l:{rid}", None)
                            if not bucket:
                                cur_page["wire_segments_by_id"].pop(wg, None)
                        if wg == rid:
                            cur_page["wire_nets"].pop(rid, None)
                    elif rtype in {"NET_LABEL", "LABEL", "NET_PORT"}:
                        cur_page["net_labels"].pop(rid, None)
                    elif rtype in {"NO_CONNECT", "NC", "NOT_CONNECT"}:
                        cur_page["no_connects"].pop(rid, None)
                    elif rtype == "ATTR":
                        cur_page["pending_attrs"].pop(rid, None)
                elif doc_type == "SYMBOL" and cur_sym is not None and rid and rtype == "PIN":
                    cur_sym.pins.pop(rid, None)
                continue

            if rtype == "DOCHEAD":
                doc_type = str(body.get("docType") or "").upper()
                wanted = _wanted_records(doc_type, with_layout=with_layout)
                raw_doc_uuid = str(body.get("uuid") or "").strip()
                doc_uuid = raw_doc_uuid or str(member_name)
                cur_sym = None
                cur_page = None
                if doc_type == "INSTANCE":
                    instances.setdefault(doc_uuid, {})
                elif doc_type == "PCB" and infer_single_board:
                    pcb_owners.setdefault(doc_uuid, "")
                elif doc_type == "SYMBOL":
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
                            "wire_segments_by_id": {},
                            "wire_ids": set(),
                            "line_groups": set(),
                            "line_to_group": {},
                            "wire_nets": {},
                            "net_labels": {},
                            "no_connects": {},
                            "texts": [],
                            "frames": [],
                            "pending_attrs": {},
                            "_anon_seq": 0,
                        }
                        pages_data.append(cur_page)
                        if raw_doc_uuid:
                            pages_by_uuid[raw_doc_uuid] = cur_page
                continue

            try:
                if doc_type == "INSTANCE" and rtype == "INSTANCE_ATTR":
                    instances[doc_uuid][rid] = body
                elif doc_type == "SCH" and rtype == "META":
                    if body.get("board"):
                        schematic_owners[doc_uuid] = str(body.get("board") or "")
                elif doc_type == "DEVICE" or rtype == "DEVICE":
                    eff_dev_uuid = (
                        doc_uuid
                        if doc_type == "DEVICE" and doc_uuid
                        else str(body.get("uuid") or rid or Path(member_name).stem).strip()
                    )
                    if rtype in {"META", "DEVICE"} and eff_dev_uuid:
                        attrs = body.get("attributes")
                        info = device_attributes(attrs) if isinstance(attrs, Mapping) else {}
                        if flag_net := _text_of(attrs, "Global Net Name"):
                            device_flag_nets[eff_dev_uuid] = flag_net
                        title = str(body.get("title") or "").strip()
                        if title and not _HEX_UUID_RE.fullmatch(title):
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
                        elif k_dev.upper() == "GLOBAL NET NAME" and v_dev:
                            device_flag_nets[eff_dev_uuid] = v_dev
                        elif k_dev.upper() in {"FOOTPRINT", "PACKAGE"} and v_dev:
                            device_footprints[eff_dev_uuid] = v_dev
                elif doc_type == "SYMBOL" and cur_sym is not None:
                    _ingest_symbol_record(
                        rtype,
                        rid,
                        body,
                        doc_uuid=doc_uuid,
                        cur_sym=cur_sym,
                        symbols=symbols,
                        symbol_parts=symbol_parts,
                    )
                elif doc_type in {"SCH_PAGE", "SCHEMATIC"} and cur_page is not None:
                    _ingest_page_record(rtype, rid, body, cur_page)
            except (KeyError, TypeError, ValueError, AttributeError, IndexError) as exc:
                label = f"{doc_type or 'SCH'} {rtype}"
                skipped_first.setdefault(
                    label, f"{member_name} line {line_no} ({rtype} {rid!r}): {describe_error(exc)}"
                )
                skipped_counts[label] = skipped_counts.get(label, 0) + 1

    for label, first in skipped_first.items():
        warnings.append(
            f"Skipped {skipped_counts[label]} unreadable schematic {label} record(s); "
            f"first at {first}"
        )

    for pg in pages_data:
        if pg["uuid"] in sheet_title_overrides and not pg.get("has_meta_title"):
            pg["title"] = sheet_title_overrides[pg["uuid"]]
        if instances:
            _apply_page_attrs(pg)

    modules = _module_pages(pages_by_uuid, instances, symbols, schematic_owners, warnings)
    if modules:
        templates = {c["uuid"] for blocks in modules.values() for c in blocks.values()}
        pages_data = [pg for pg in pages_data if pg["uuid"] not in templates]

    # Resolve ownership after the stream: SCH metadata can follow SCH_PAGE.
    if schematic_board is None and len(pcb_owners) == 1:
        owner = next(iter(pcb_owners.values()))
        if owner and owner in schematic_owners.values():
            schematic_board = owner
    if schematic_board is None and layout_out is not None and len(pcb_owners) > 1:
        # Follow the board loader's default choice, including an empty mechanical
        # faceplate preceding populated boards. Unscoped project pinout queries
        # still retain all variants. Never join unrelated sheets for signoff.
        selected = next(iter(pcb_owners))
        if selected not in populated_pcbs and populated_pcbs:
            choices = [uid for uid in pcb_owners if uid in populated_pcbs]
            selected = next((uid for uid in choices if pcb_owners[uid]), choices[0])
        schematic_board = pcb_owners[selected]
        if not schematic_board or schematic_board not in schematic_owners.values():
            warnings.append("No unique schematic owner for the selected PCB.")
            pages_data = []
    if schematic_board is not None and schematic_owners:
        pages_data = [
            page
            for page in pages_data
            if schematic_board and schematic_owners.get(page.get("schematic")) == schematic_board
        ]

    unique_parts: dict[str, str] = {}
    for owner, children in symbol_parts.items():
        for key in children:
            local = key.removeprefix(f"{owner}.")
            # Empty marks ambiguity, including a third or later occurrence.
            unique_parts[local] = "" if local in unique_parts else key

    all_pins: list[PinRecord] = []
    page_titles: list[str] = []
    short_groups: list[list[str]] = []
    titles = _page_labels(pages_data) if unique_labels else (str(p["title"]) for p in pages_data)

    def solve(page: dict[str, Any], title: str, **kwargs: Any) -> None:
        page_titles.append(title)
        _solve_page_connectivity(
            page,
            title,
            symbols=symbols,
            symbol_parts=symbol_parts,
            unique_parts=unique_parts,
            warnings=warnings,
            device_symbols=device_symbols,
            device_footprints=device_footprints,
            device_flag_nets=device_flag_nets,
            short_groups=short_groups,
            library=library,
            devices=devices,
            all_pins=all_pins,
            layout_out=layout_out,
            **kwargs,
        )

    for page, title in zip(pages_data, titles, strict=True):
        if not instances:
            _apply_page_attrs(page)
        children = modules.get(page["uuid"], {})
        module_ports: dict[str, dict[str, str]] = {cid: {} for cid in children}
        solve(page, title, module_ports=module_ports)
        for cid, child in children.items():
            if module_ports[cid]:
                solve(child, f"{title}/{cid}/{child['title']}", bindings=module_ports[cid])

    # A short on one page can join two remote labels on other pages. Never
    # propagate that relationship into an unrelated board or schematic.
    owners = {
        schematic_owners.get(p.get("schematic"), p.get("schematic", "")) for p in pages_data
    }
    if short_groups and len(owners) == 1:
        aliases = _short_aliases(short_groups)
        if net_aliases is not None:
            net_aliases.update(aliases)

        def resolve(rows: list[Any]) -> None:
            for index, row in enumerate(rows):
                if row.net in aliases:
                    rows[index] = replace(row, net=aliases[row.net])

        resolve(all_pins)
        if layout_out is not None:
            layout_out.net_aliases.update(aliases)
            resolve(layout_out.pins)
            resolve(layout_out.wires)
            resolve(layout_out.labels)

    if layout_out is not None and warnings:
        layout_out.parse_warnings.extend(warnings)
    return all_pins, page_titles, warnings


__all__ = [
    "_iter_archive_record_streams",
    "_page_labels",
    "_parse_jlc_schematic_documents",
    "_read_project_index",
    "_text_of",
    "_wanted_records",
]
