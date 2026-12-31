"""Live EDA host netlist, Protel2 text netlist, and PCB parity helpers for JLC schematics."""

from __future__ import annotations

import base64
import contextlib
import json
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Any

from eprjphys.adapters.jlc_schematic_geom import (
    _extract_text_scalar,
    _normalize_electrical_type,
    _strip_multipart_suffix,
)
from eprjphys.adapters.jlc_schematic_parser import (
    _iter_archive_record_streams,
    _parse_jlc_schematic_documents,
)
from eprjphys.core.device_fields import device_attributes
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.net_parity import PinNetIndex, pcb_terminals
from eprjphys.core.pinout import (
    PinRecord,
    ProjectPinNetlist,
    build_project_pin_netlist,
    natural_sort_key,
)
from eprjphys.core.schematic_ir import (
    SchematicLayoutSnapshot,
    SheetPinTip,
    SheetSymbolBox,
)


def _host_pin_number(item: Mapping[str, Any]) -> str:
    """Use the actual pin number, including zero and BGA ball names, never a primitive ID."""
    for key in ("number", "pinNumber", "num", "pin"):
        if value := _extract_text_scalar(item.get(key)):
            return value
    return ""


def parse_protel2_netlist_pins(
    netlist_text: str,
) -> tuple[list[PinRecord], dict[str, dict[str, str]]]:
    """Parse EasyEDA Pro / standard `PROTEL NETLIST 2.0` text into PinRecords & device metadata."""
    lines = [ln.strip() for ln in netlist_text.splitlines()]
    comp_meta: dict[str, dict[str, str]] = {}
    pin_nets: dict[tuple[str, str, str], None] = {}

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
                if upper0 in {"DESIGNATOR", "FOOTPRINT", "PARTTYPE", "DESCRIPTION"}:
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
                    pin_nets[base_ref, pin_num, net_name] = None
        i += 1

    pins: list[PinRecord] = []
    for base_ref, pin_num, net_name in pin_nets:
        meta = comp_meta.get(base_ref, {})
        pins.append(
            PinRecord(
                designator=base_ref,
                pin_number=pin_num,
                pin_name="",
                electrical_type="unspecified",
                net=net_name,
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


def extract_pinout_from_eda_netlist(
    payload: Mapping[str, Any] | str,
    *,
    project_name: str = "project",
    source_kind: str = "jlc_eda_netlist",
) -> ProjectPinNetlist:
    """Parse JLCEDA Pro ``getNetlistFile()`` JSON, Protel2 text, archive, or primitive snapshot."""
    if isinstance(payload, str):
        stripped_text = payload.lstrip("\ufeff").strip()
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
            arc_devs: dict[str, dict[str, str]] = {}
            arc_aliases: dict[str, str] = {}
            arc_pins, arc_pages, arc_warns = _parse_jlc_schematic_documents(
                _iter_archive_record_streams(
                    raw_bytes, filename=str(data.get("archive_filename") or "project.epro2")
                ),
                arc_devs,
                net_aliases=arc_aliases,
                infer_single_board=True,
            )
            if arc_pins:
                arc_nl = build_project_pin_netlist(
                    arc_pins,
                    project_name=project_name,
                    source_kind="jlc_epro2_schematic",
                    pages=arc_pages,
                    parse_warnings=arc_warns,
                    devices=arc_devs,
                    net_aliases=arc_aliases,
                )
                if arc_nl.components:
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
            s_aliases: dict[str, str] = {}
            s_pins, s_pages, s_warns = _parse_jlc_schematic_documents(
                src_streams, s_devs, net_aliases=s_aliases, infer_single_board=True
            )
            if s_pins:
                return build_project_pin_netlist(
                    s_pins,
                    project_name=project_name,
                    source_kind=source_kind,
                    devices=s_devs,
                    net_aliases=s_aliases,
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
            continue
        designator, part_id = _strip_multipart_suffix(raw_des)
        if info := (device_attributes(props) or device_attributes(comp)):
            devices[designator] = info
        symbol = str(props.get("Symbol") or props.get("Name") or comp.get("symbol") or "").strip()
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
                pin_num = _host_pin_number(pinfo)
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
                pin_num = _host_pin_number(pinfo)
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
            pin_num = _host_pin_number(item)
            if not raw_des or not pin_num:
                continue
            designator, part_id = _strip_multipart_suffix(raw_des)
            if designator not in devices and (info := device_attributes(item)):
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


def board_pins(board: BoardGeometry) -> list[PinRecord]:
    comp_lookup = {c.refdes: c for c in board.components}
    pins: list[PinRecord] = []
    for ref, pin, net in pcb_terminals(board):
        if not pin:
            continue
        comp = comp_lookup.get(ref)
        pins.append(
            PinRecord(
                designator=ref,
                pin_number=pin,
                net=net,
                pin_name=comp.pin_functions.get(pin, "") if comp else "",
                electrical_type=comp.pin_types.get(pin, "unspecified")
                if comp
                else "unspecified",
                footprint=comp.footprint if comp else "",
                value=comp.value if comp else "",
            )
        )
    return pins


def classify_pcb_net_mismatches(
    sch_pins: list[PinRecord],
    pcb_pins: list[PinRecord],
    *,
    net_aliases: Mapping[str, str] | None = None,
    pcb_aliases: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Retain raw differences and identify proven renames and explicit shorts.

    Compare entire endpoint sets before projecting to shared pins. Duplicate
    keys, split/merged nets and unrelated explicit labels require review.
    """
    sch = PinNetIndex((p.designator, p.pin_number, p.net) for p in sch_pins)
    pcb = PinNetIndex((p.designator, p.pin_number, p.net) for p in pcb_pins)
    equivalent = sch.proven_renames(pcb, net_aliases, pcb_aliases)
    alias_names = {
        s for s, p in equivalent.items()
        if (net_aliases and net_aliases.get(p) == s) or (pcb_aliases and pcb_aliases.get(s) == p)
    }
    auto_names = equivalent.keys() - alias_names

    net_mismatches: list[dict[str, str]] = []
    review: list[dict[str, str]] = []
    common_keys = sorted(
        sch.names.keys() & pcb.names.keys(),
        key=lambda k: (natural_sort_key(k[0]), natural_sort_key(k[1])),
    )
    for key in common_keys:
        s_net, p_net = sch.names[key], pcb.names[key]
        if key in sch.conflicts:
            s_net = " / ".join(sorted(sch.conflicts[key]))
        if key in pcb.conflicts:
            p_net = " / ".join(sorted(pcb.conflicts[key]))
        if (s_net != p_net) or key in sch.conflicts or key in pcb.conflicts:
            row = {"designator": key[0], "pin": key[1], "schematic_net": s_net, "pcb_net": p_net}
            net_mismatches.append(row)
            if key in sch.conflicts or key in pcb.conflicts or equivalent.get(s_net) != p_net:
                review.append(row)

    return {
        "net_mismatch_count": len(net_mismatches),
        "net_mismatches": net_mismatches[:50],
        "auto_rename_pin_count": sum(len(sch.groups[n]) for n in auto_names),
        "auto_rename_net_count": len(auto_names),
        "alias_pin_count": sum(len(sch.groups[n]) for n in alias_names),
        "alias_net_count": len(alias_names),
        "review_pin_count": len(review),
        "review_pins": review[:50],
    }


def compute_pcb_parity(
    sch_pins: list[PinRecord],
    pcb_pins: list[PinRecord],
    *,
    net_aliases: Mapping[str, str] | None = None,
    pcb_aliases: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Compare schematic pin nets against PCB pad nets when both exist in the archive."""
    sch_refs = {p.designator for p in sch_pins if p.designator and p.pin_number}
    pcb_refs = {p.designator for p in pcb_pins if p.designator and p.pin_number}
    return {
        "pcb_checked": True,
        "schematic_only_components": sorted(sch_refs - pcb_refs, key=natural_sort_key),
        "pcb_only_components": sorted(pcb_refs - sch_refs, key=natural_sort_key),
        **classify_pcb_net_mismatches(
            sch_pins, pcb_pins, net_aliases=net_aliases, pcb_aliases=pcb_aliases
        ),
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
    duplicates: dict[str, list[PinRecord]] = {}
    for extra in netlist.duplicate_pins:
        duplicates.setdefault(extra.designator, []).append(extra)

    for c_idx, comp in enumerate(netlist.components):
        comp_pages: list[str] = []
        for p in (*comp.pins, *duplicates.get(comp.designator, ())):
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
        for pg_name in comp_pages or [default_page]:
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
        net_aliases=dict(netlist.net_aliases),
    )


_board_pins = board_pins
_compute_pcb_parity = compute_pcb_parity


__all__ = [
    "_board_pins",
    "_compute_pcb_parity",
    "_netlist_to_layout_snapshot",
    "board_pins",
    "classify_pcb_net_mismatches",
    "compute_pcb_parity",
    "extract_pinout_from_eda_netlist",
    "parse_protel2_netlist_pins",
]
