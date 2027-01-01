"""Deterministic semantic schematic diff engine and PCB cross-probe matcher.

Compares base and head `SchematicLayoutSnapshot` (or canonical serialized dicts) across:
- Symbols (`refdes`, `part_unit`, `value`, `device_title`, `rotation_deg`, power flags)
- Pin-to-net reassignments (`SheetPinTip`)
- Net labels and ports (`SheetLabelBox`)
- No-connect markers

Layering: imports ONLY `eprjphys.core` and sibling `eprjphys.vcs.semantic_diff_*` modules.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any

from eprjphys.core.schematic_ir import SchematicLayoutSnapshot
from eprjphys.vcs.semantic_diff_geometry import (
    _angle_delta_deg,
    _is_critical_net,
    _is_ic_or_connector,
    _norm_net,
    _norm_str,
    _q,
    _union_bbox,
)
from eprjphys.vcs.semantic_diff_snapshot import schematic_to_snapshot_dict

_CHANGE_TYPE_RANK: dict[str, int] = {
    "pin_net_reassigned": 0,
    "symbol_removed": 1,
    "symbol_added": 2,
    "value_modified": 3,
    "symbol_modified": 4,
    "power_flag_removed": 5,
    "power_flag_added": 6,
    "port_removed": 7,
    "port_added": 8,
    "label_removed": 9,
    "label_added": 10,
    "no_connect_added": 11,
    "no_connect_removed": 12,
}


def _short_layer_name(layer: str | None) -> str:
    if not layer:
        return ""
    low = layer.strip().lower()
    if low in {"toplayer", "top", "f.cu", "front", "gtl"}:
        return "Top"
    if low in {"bottomlayer", "bottom", "b.cu", "back", "gbl"}:
        return "Bottom"
    return layer.strip()


def _format_symbol_entity(refdes: str, part_unit: str) -> str:
    if part_unit:
        return f"{refdes}.{part_unit}"
    return refdes


def _empty_schematic_diff(
    *,
    status: str = "unavailable",
    reason: str = "No schematic (.esch2) sheets found in either revision.",
    base_available: bool = False,
    head_available: bool = False,
) -> dict[str, Any]:
    return {
        "available": False,
        "status": status,
        "status_reason": reason,
        "base_available": base_available,
        "head_available": head_available,
        "sheets": [],
        "items": [],
        "summary": {
            "total_changes": 0,
            "added": 0,
            "removed": 0,
            "modified": 0,
            "symbols_added": 0,
            "symbols_removed": 0,
            "symbols_modified": 0,
            "pin_net_changes": 0,
            "label_changes": 0,
            "no_connect_changes": 0,
            "sheet_count": 0,
        },
    }


def _normalize_symbol_row(raw: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "page_name": _norm_str(raw.get("page_name")) or "Sheet1",
        "refdes": _norm_str(raw.get("refdes")),
        "part_unit": _norm_str(raw.get("part_unit")),
        "value": _norm_str(raw.get("value")),
        "device_title": _norm_str(raw.get("device_title")),
        "rotation_deg": _q(float(raw.get("rotation_deg", 0.0) or 0.0), 2) % 360.0,
        "is_power_flag": bool(raw.get("is_power_flag", False)),
        "is_net_port": bool(raw.get("is_net_port", False)),
    }


def _normalize_pin_row(raw: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "page_name": _norm_str(raw.get("page_name")) or "Sheet1",
        "refdes": _norm_str(raw.get("refdes")),
        "pin_number": _norm_str(raw.get("pin_number")),
        "pin_name": _norm_str(raw.get("pin_name")),
        "net": _norm_net(raw.get("net")),
        "no_connect": bool(raw.get("no_connect", False)),
        "electrical_type": _norm_str(raw.get("electrical_type")) or "unspecified",
    }


def _normalize_label_row(raw: Mapping[str, Any]) -> dict[str, Any]:
    kind = _norm_str(raw.get("kind")).lower() or "label"
    if kind not in {"label", "port", "power"}:
        kind = "label"
    text = _norm_str(raw.get("text"))
    net = _norm_net(raw.get("net")) or text
    return {
        "page_name": _norm_str(raw.get("page_name")) or "Sheet1",
        "kind": kind,
        "text": text or net,
        "net": net,
    }


def _resolve_pcb_match(
    *,
    refdes: str | None,
    pin_number: str | None,
    nets: tuple[str, ...],
    is_power_flag: bool,
    head_bom_by_ref: Mapping[str, Mapping[str, Any]],
    base_bom_by_ref: Mapping[str, Mapping[str, Any]],
    head_ref_bbox: Mapping[str, list[float]],
    base_ref_bbox: Mapping[str, list[float]],
    pad_bbox_by_pin: Mapping[str, list[float]],
    pad_bbox_by_pin_net: Mapping[tuple[str, str], list[float]],
    net_bboxes: Mapping[str, list[list[float]]],
) -> dict[str, Any]:
    if refdes and not is_power_flag:
        bom_rec = head_bom_by_ref.get(refdes) or base_bom_by_ref.get(refdes)
        layer = str(bom_rec.get("layer") or "") if bom_rec else ""
        short_layer = _short_layer_name(layer)
        bbox: list[float] | None = None
        if pin_number:
            pin_key = f"{refdes}.{pin_number}"
            for candidate_net in nets:
                if candidate_net and (pin_key, candidate_net) in pad_bbox_by_pin_net:
                    bbox = pad_bbox_by_pin_net[(pin_key, candidate_net)]
                    break
            if bbox is None:
                bbox = pad_bbox_by_pin.get(pin_key)
        if bbox is None:
            bbox = head_ref_bbox.get(refdes) or base_ref_bbox.get(refdes)
        if bbox is not None:
            primary_net = next((n for n in nets if n), None)
            label = f"Matched ({refdes}, {short_layer})" if short_layer else f"Matched ({refdes})"
            return {
                "matched": True,
                "target_kind": "component",
                "refdes": refdes,
                "net": primary_net,
                "layer": layer or None,
                "bbox_mm": list(bbox),
                "label": label,
            }

    for candidate_net in nets:
        if not candidate_net:
            continue
        boxes = net_bboxes.get(candidate_net)
        if boxes:
            bbox = _union_bbox(boxes)
            if bbox is not None:
                return {
                    "matched": True,
                    "target_kind": "net",
                    "refdes": None,
                    "net": candidate_net,
                    "layer": None,
                    "bbox_mm": list(bbox),
                    "label": f"Matched ({candidate_net})",
                }

    return {
        "matched": False,
        "target_kind": None,
        "refdes": refdes if (refdes and not is_power_flag) else None,
        "net": next((n for n in nets if n), None),
        "layer": None,
        "bbox_mm": None,
        "label": "Unplaced",
    }


def _symbol_exact_sig(sym: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        sym["value"],
        sym["device_title"],
        _q(sym["rotation_deg"], 2),
        sym["is_power_flag"],
    )


def _symbol_display_value(sym: Mapping[str, Any]) -> str:
    parts = [p for p in (sym["value"], sym["device_title"]) if p]
    if not parts:
        return sym["refdes"] or "--"
    if len(parts) == 2 and parts[0].lower() == parts[1].lower():
        return parts[0]
    return " ".join(parts)


def compute_schematic_diff(
    base_schematic: SchematicLayoutSnapshot | Mapping[str, Any] | None,
    head_schematic: SchematicLayoutSnapshot | Mapping[str, Any] | None,
    *,
    base_bom_by_ref: Mapping[str, Mapping[str, Any]] | None = None,
    head_bom_by_ref: Mapping[str, Mapping[str, Any]] | None = None,
    base_ref_bbox: Mapping[str, list[float]] | None = None,
    head_ref_bbox: Mapping[str, list[float]] | None = None,
    pad_bbox_by_pin: Mapping[str, list[float]] | None = None,
    pad_bbox_by_pin_net: Mapping[tuple[str, str], list[float]] | None = None,
    net_bboxes: Mapping[str, list[list[float]]] | None = None,
) -> dict[str, Any]:
    """Compute per-sheet semantic schematic deltas with deterministic matching and PCB cross-probe."""
    base_dict = schematic_to_snapshot_dict(base_schematic)
    head_dict = schematic_to_snapshot_dict(head_schematic)
    base_avail = base_dict is not None
    head_avail = head_dict is not None
    if not base_avail and not head_avail:
        return _empty_schematic_diff()

    b_bom = base_bom_by_ref or {}
    h_bom = head_bom_by_ref or {}
    b_ref_bb = base_ref_bbox or {}
    h_ref_bb = head_ref_bbox or {}
    pad_bb = pad_bbox_by_pin or {}
    pad_net_bb = pad_bbox_by_pin_net or {}
    net_bb = net_bboxes or {}

    base_symbols = [
        _normalize_symbol_row(s)
        for s in (base_dict.get("symbols") if base_dict else ()) or ()
        if not bool(s.get("is_net_port", False))
    ]
    head_symbols = [
        _normalize_symbol_row(s)
        for s in (head_dict.get("symbols") if head_dict else ()) or ()
        if not bool(s.get("is_net_port", False))
    ]
    base_pins = [_normalize_pin_row(p) for p in (base_dict.get("pins") if base_dict else ()) or ()]
    head_pins = [_normalize_pin_row(p) for p in (head_dict.get("pins") if head_dict else ()) or ()]
    base_labels = [
        _normalize_label_row(lb)
        for lb in (base_dict.get("labels") if base_dict else ()) or ()
        if (_norm_str(lb.get("kind")).lower() or "label") != "power"
    ]
    head_labels = [
        _normalize_label_row(lb)
        for lb in (head_dict.get("labels") if head_dict else ()) or ()
        if (_norm_str(lb.get("kind")).lower() or "label") != "power"
    ]

    all_pages: set[str] = set()
    if base_dict:
        all_pages.update(str(p) for p in (base_dict.get("pages") or ()) if str(p))
    if head_dict:
        all_pages.update(str(p) for p in (head_dict.get("pages") or ()) if str(p))
    for s in (*base_symbols, *head_symbols):
        all_pages.add(s["page_name"])
    for p in (*base_pins, *head_pins):
        all_pages.add(p["page_name"])
    for lb in (*base_labels, *head_labels):
        all_pages.add(lb["page_name"])

    items: list[dict[str, Any]] = []
    symbols_added = 0
    symbols_removed = 0
    symbols_modified = 0
    pin_net_changes = 0
    label_changes = 0
    no_connect_changes = 0

    def _match_pcb(
        *,
        refdes: str | None = None,
        pin_number: str | None = None,
        nets: tuple[str, ...] = (),
        is_power_flag: bool = False,
    ) -> dict[str, Any]:
        return _resolve_pcb_match(
            refdes=refdes,
            pin_number=pin_number,
            nets=nets,
            is_power_flag=is_power_flag,
            head_bom_by_ref=h_bom,
            base_bom_by_ref=b_bom,
            head_ref_bbox=h_ref_bb,
            base_ref_bbox=b_ref_bb,
            pad_bbox_by_pin=pad_bb,
            pad_bbox_by_pin_net=pad_net_bb,
            net_bboxes=net_bb,
        )

    # 1. Diff symbols deterministically by (page_name, refdes, part_unit)
    base_sym_groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    head_sym_groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for sym in base_symbols:
        base_sym_groups.setdefault((sym["page_name"], sym["refdes"], sym["part_unit"]), []).append(
            sym
        )
    for sym in head_symbols:
        head_sym_groups.setdefault((sym["page_name"], sym["refdes"], sym["part_unit"]), []).append(
            sym
        )

    base_component_pages: set[tuple[str, str]] = {
        (s["page_name"], s["refdes"]) for s in base_symbols if not s["is_power_flag"] and s["refdes"]
    }
    head_component_pages: set[tuple[str, str]] = {
        (s["page_name"], s["refdes"]) for s in head_symbols if not s["is_power_flag"] and s["refdes"]
    }

    for key in sorted(set(base_sym_groups) | set(head_sym_groups)):
        page_name, refdes, part_unit = key
        b_list = list(base_sym_groups.get(key, ()))
        h_list = list(head_sym_groups.get(key, ()))

        # Cancel exact signature matches first (multiset subtraction) so reordered records have 0 diff.
        b_counts = Counter(_symbol_exact_sig(s) for s in b_list)
        h_counts = Counter(_symbol_exact_sig(s) for s in h_list)
        common = b_counts & h_counts

        rem_b: list[dict[str, Any]] = []
        used_b = Counter(common)
        for s in sorted(b_list, key=_symbol_exact_sig):
            sig = _symbol_exact_sig(s)
            if used_b[sig] > 0:
                used_b[sig] -= 1
            else:
                rem_b.append(s)

        rem_h: list[dict[str, Any]] = []
        used_h = Counter(common)
        for s in sorted(h_list, key=_symbol_exact_sig):
            sig = _symbol_exact_sig(s)
            if used_h[sig] > 0:
                used_h[sig] -= 1
            else:
                rem_h.append(s)

        # Pair remaining non-power symbols deterministically for modification detection
        entity_label = _format_symbol_entity(refdes, part_unit)
        is_power_only = all(s["is_power_flag"] for s in (*rem_b, *rem_h)) if (rem_b or rem_h) else False
        paired_count = 0 if is_power_only else min(len(rem_b), len(rem_h))

        for idx in range(paired_count):
            bs = rem_b[idx]
            hs = rem_h[idx]
            fields: dict[str, dict[str, Any]] = {}
            if bs["value"] != hs["value"]:
                fields["value"] = {"base": bs["value"], "head": hs["value"]}
            if bs["device_title"] != hs["device_title"]:
                fields["device_title"] = {"base": bs["device_title"], "head": hs["device_title"]}
            if _angle_delta_deg(bs["rotation_deg"], hs["rotation_deg"]) > 1e-2:
                fields["rotation_deg"] = {"base": bs["rotation_deg"], "head": hs["rotation_deg"]}
            if not fields:
                continue

            symbols_modified += 1
            if list(fields.keys()) == ["value"]:
                change_type = "value_modified"
                base_val = bs["value"] or "--"
                head_val = hs["value"] or "--"
                detail = f"Symbol '{entity_label}' on sheet '{page_name}' value changed: {base_val} -> {head_val}."
                severity = "high" if _is_ic_or_connector(refdes, hs["device_title"], hs["value"]) else "medium"
            else:
                change_type = "symbol_modified"
                parts = []
                for fk in sorted(fields):
                    fv = fields[fk]
                    parts.append(f"{fk}: {fv['base']} -> {fv['head']}")
                base_val = ", ".join(f"{fk}={fields[fk]['base']}" for fk in sorted(fields))
                head_val = ", ".join(f"{fk}={fields[fk]['head']}" for fk in sorted(fields))
                detail = f"Symbol '{entity_label}' on sheet '{page_name}' modified: {', '.join(parts)}."
                severity = (
                    "high"
                    if ("value" in fields or "device_title" in fields)
                    and _is_ic_or_connector(refdes, hs["device_title"], hs["value"])
                    else ("medium" if ("value" in fields or "device_title" in fields) else "low")
                )

            pcb_match = _match_pcb(refdes=refdes, is_power_flag=False)
            items.append(
                {
                    "id": "",
                    "ecn_id": None,
                    "sheet_name": page_name,
                    "entity": entity_label,
                    "entity_kind": "symbol",
                    "change_kind": "modified",
                    "change_type": change_type,
                    "refdes": refdes or None,
                    "part_unit": part_unit or None,
                    "pin_number": None,
                    "net": None,
                    "base_value": base_val,
                    "head_value": head_val,
                    "fields": fields,
                    "detail": detail,
                    "severity": severity,
                    "pcb_match": pcb_match,
                }
            )

        for bs in rem_b[paired_count:]:
            is_pf = bs["is_power_flag"]
            symbols_removed += 1
            disp = _symbol_display_value(bs)
            pf_net = bs["value"] if is_pf else ""
            pcb_match = _match_pcb(
                refdes=None if is_pf else refdes,
                nets=(pf_net,) if pf_net else (),
                is_power_flag=is_pf,
            )
            items.append(
                {
                    "id": "",
                    "ecn_id": None,
                    "sheet_name": page_name,
                    "entity": f"POWER:{pf_net or entity_label}" if is_pf else entity_label,
                    "entity_kind": "power_flag" if is_pf else "symbol",
                    "change_kind": "removed",
                    "change_type": "power_flag_removed" if is_pf else "symbol_removed",
                    "refdes": None if is_pf else (refdes or None),
                    "part_unit": part_unit or None,
                    "pin_number": None,
                    "net": pf_net or None,
                    "base_value": disp,
                    "head_value": None,
                    "detail": (
                        f"Power flag '{pf_net or entity_label}' removed from sheet '{page_name}'."
                        if is_pf
                        else f"Symbol '{entity_label}' ({disp}) removed from sheet '{page_name}'."
                    ),
                    "severity": (
                        "medium"
                        if is_pf
                        else ("high" if _is_ic_or_connector(refdes, bs["device_title"], bs["value"]) else "medium")
                    ),
                    "pcb_match": pcb_match,
                }
            )

        for hs in rem_h[paired_count:]:
            is_pf = hs["is_power_flag"]
            symbols_added += 1
            disp = _symbol_display_value(hs)
            pf_net = hs["value"] if is_pf else ""
            pcb_match = _match_pcb(
                refdes=None if is_pf else refdes,
                nets=(pf_net,) if pf_net else (),
                is_power_flag=is_pf,
            )
            items.append(
                {
                    "id": "",
                    "ecn_id": None,
                    "sheet_name": page_name,
                    "entity": f"POWER:{pf_net or entity_label}" if is_pf else entity_label,
                    "entity_kind": "power_flag" if is_pf else "symbol",
                    "change_kind": "added",
                    "change_type": "power_flag_added" if is_pf else "symbol_added",
                    "refdes": None if is_pf else (refdes or None),
                    "part_unit": part_unit or None,
                    "pin_number": None,
                    "net": pf_net or None,
                    "base_value": None,
                    "head_value": disp,
                    "detail": (
                        f"Power flag '{pf_net or entity_label}' added on sheet '{page_name}'."
                        if is_pf
                        else f"Symbol '{entity_label}' ({disp}) added on sheet '{page_name}'."
                    ),
                    "severity": (
                        "low"
                        if is_pf
                        else ("high" if _is_ic_or_connector(refdes, hs["device_title"], hs["value"]) else "medium")
                    ),
                    "pcb_match": pcb_match,
                }
            )

    # 2. Diff pin-to-net assignments & no-connect markers on symbols present in both revisions
    base_pin_map: dict[tuple[str, str, str], dict[str, Any]] = {}
    head_pin_map: dict[tuple[str, str, str], dict[str, Any]] = {}
    base_pin_refs: set[tuple[str, str]] = set()
    head_pin_refs: set[tuple[str, str]] = set()
    for p in sorted(base_pins, key=lambda x: (x["page_name"], x["refdes"], x["pin_number"], x["net"])):
        if not p["refdes"] or not p["pin_number"]:
            continue
        base_pin_refs.add((p["page_name"], p["refdes"]))
        base_pin_map[(p["page_name"], p["refdes"], p["pin_number"])] = p
    for p in sorted(head_pins, key=lambda x: (x["page_name"], x["refdes"], x["pin_number"], x["net"])):
        if not p["refdes"] or not p["pin_number"]:
            continue
        head_pin_refs.add((p["page_name"], p["refdes"]))
        head_pin_map[(p["page_name"], p["refdes"], p["pin_number"])] = p

    shared_pin_owners = (base_component_pages & head_component_pages) | (base_pin_refs & head_pin_refs)

    for pkey in sorted(set(base_pin_map) | set(head_pin_map)):
        page_name, refdes, pin_number = pkey
        if (page_name, refdes) not in shared_pin_owners:
            continue
        bp = base_pin_map.get(pkey)
        hp = head_pin_map.get(pkey)
        b_net = bp["net"] if bp else ""
        h_net = hp["net"] if hp else ""
        b_nc = bool(bp["no_connect"]) if bp else False
        h_nc = bool(hp["no_connect"]) if hp else False
        pin_entity = f"{refdes}.Pin{pin_number}"

        if b_net != h_net:
            pin_net_changes += 1
            if not b_net:
                change_kind = "added"
                detail = f"Pin '{pin_entity}' on sheet '{page_name}' connected to net '{h_net}'."
            elif not h_net:
                change_kind = "removed"
                detail = f"Pin '{pin_entity}' on sheet '{page_name}' disconnected from net '{b_net}'."
            else:
                change_kind = "modified"
                detail = f"Pin '{pin_entity}' on sheet '{page_name}' net reassigned: {b_net} -> {h_net}."
            severity = (
                "critical"
                if (_is_critical_net(b_net) or _is_critical_net(h_net))
                else "high"
            )
            pcb_match = _match_pcb(
                refdes=refdes,
                pin_number=pin_number,
                nets=(h_net, b_net),
                is_power_flag=False,
            )
            items.append(
                {
                    "id": "",
                    "ecn_id": None,
                    "sheet_name": page_name,
                    "entity": pin_entity,
                    "entity_kind": "pin",
                    "change_kind": change_kind,
                    "change_type": "pin_net_reassigned",
                    "refdes": refdes,
                    "part_unit": None,
                    "pin_number": pin_number,
                    "net": h_net or b_net or None,
                    "base_value": b_net or None,
                    "head_value": h_net or None,
                    "detail": detail,
                    "severity": severity,
                    "pcb_match": pcb_match,
                }
            )

        if b_nc != h_nc:
            no_connect_changes += 1
            pcb_match = _match_pcb(
                refdes=refdes,
                pin_number=pin_number,
                nets=(h_net, b_net),
                is_power_flag=False,
            )
            if h_nc:
                items.append(
                    {
                        "id": "",
                        "ecn_id": None,
                        "sheet_name": page_name,
                        "entity": pin_entity,
                        "entity_kind": "no_connect",
                        "change_kind": "added",
                        "change_type": "no_connect_added",
                        "refdes": refdes,
                        "part_unit": None,
                        "pin_number": pin_number,
                        "net": h_net or b_net or None,
                        "base_value": None,
                        "head_value": "NC",
                        "detail": f"No-connect marker added on '{pin_entity}' (sheet '{page_name}').",
                        "severity": "low",
                        "pcb_match": pcb_match,
                    }
                )
            else:
                items.append(
                    {
                        "id": "",
                        "ecn_id": None,
                        "sheet_name": page_name,
                        "entity": pin_entity,
                        "entity_kind": "no_connect",
                        "change_kind": "removed",
                        "change_type": "no_connect_removed",
                        "refdes": refdes,
                        "part_unit": None,
                        "pin_number": pin_number,
                        "net": h_net or b_net or None,
                        "base_value": "NC",
                        "head_value": None,
                        "detail": f"No-connect marker removed from '{pin_entity}' (sheet '{page_name}').",
                        "severity": "low",
                        "pcb_match": pcb_match,
                    }
                )

    # 3. Diff net labels & ports deterministically as multisets
    base_label_counts = Counter(
        (lb["page_name"], lb["kind"], lb["text"], lb["net"]) for lb in base_labels
    )
    head_label_counts = Counter(
        (lb["page_name"], lb["kind"], lb["text"], lb["net"]) for lb in head_labels
    )

    for lkey in sorted(set(base_label_counts) | set(head_label_counts)):
        page_name, kind, text, net = lkey
        delta = head_label_counts[lkey] - base_label_counts[lkey]
        if delta == 0:
            continue
        is_port = kind == "port"
        entity = "NET_PORT" if is_port else "NET_LABEL"
        net_name = net or text
        pcb_match = _match_pcb(nets=(net_name,), is_power_flag=False)
        for _ in range(abs(delta)):
            label_changes += 1
            if delta > 0:
                items.append(
                    {
                        "id": "",
                        "ecn_id": None,
                        "sheet_name": page_name,
                        "entity": entity,
                        "entity_kind": "port" if is_port else "label",
                        "change_kind": "added",
                        "change_type": "port_added" if is_port else "label_added",
                        "refdes": None,
                        "part_unit": None,
                        "pin_number": None,
                        "net": net_name or None,
                        "base_value": None,
                        "head_value": text or net_name,
                        "detail": (
                            f"Net port '{text or net_name}' added on sheet '{page_name}'."
                            if is_port
                            else f"Net label '{text or net_name}' added on sheet '{page_name}'."
                        ),
                        "severity": "medium" if _is_critical_net(net_name) else "low",
                        "pcb_match": pcb_match,
                    }
                )
            else:
                items.append(
                    {
                        "id": "",
                        "ecn_id": None,
                        "sheet_name": page_name,
                        "entity": entity,
                        "entity_kind": "port" if is_port else "label",
                        "change_kind": "removed",
                        "change_type": "port_removed" if is_port else "label_removed",
                        "refdes": None,
                        "part_unit": None,
                        "pin_number": None,
                        "net": net_name or None,
                        "base_value": text or net_name,
                        "head_value": None,
                        "detail": (
                            f"Net port '{text or net_name}' removed from sheet '{page_name}'."
                            if is_port
                            else f"Net label '{text or net_name}' removed from sheet '{page_name}'."
                        ),
                        "severity": "high" if _is_critical_net(net_name) else "medium",
                        "pcb_match": pcb_match,
                    }
                )

    # Sort deterministically and assign stable IDs
    items.sort(
        key=lambda item: (
            item["sheet_name"],
            _CHANGE_TYPE_RANK.get(item["change_type"], 99),
            item["entity"],
            item["base_value"] or "",
            item["head_value"] or "",
            item["detail"],
        )
    )
    for idx, item in enumerate(items, start=1):
        item["id"] = f"SCH-{idx:03d}"

    # Group per sheet
    by_sheet: dict[str, list[dict[str, Any]]] = {page: [] for page in sorted(all_pages)}
    for item in items:
        by_sheet.setdefault(item["sheet_name"], []).append(item)

    sheets_out: list[dict[str, Any]] = []
    for page in sorted(by_sheet):
        sheet_items = by_sheet[page]
        sheets_out.append(
            {
                "sheet_name": page,
                "total_changes": len(sheet_items),
                "added": sum(1 for i in sheet_items if i["change_kind"] == "added"),
                "removed": sum(1 for i in sheet_items if i["change_kind"] == "removed"),
                "modified": sum(1 for i in sheet_items if i["change_kind"] == "modified"),
                "items": sheet_items,
            }
        )

    status = "available" if (base_avail and head_avail) else "partial"
    status_reason = (
        ""
        if status == "available"
        else (
            "Only the head revision contains schematic (.esch2) sheets."
            if head_avail
            else "Only the base revision contains schematic (.esch2) sheets."
        )
    )

    return {
        "available": True,
        "status": status,
        "status_reason": status_reason,
        "base_available": base_avail,
        "head_available": head_avail,
        "sheets": sheets_out,
        "items": items,
        "summary": {
            "total_changes": len(items),
            "added": sum(1 for i in items if i["change_kind"] == "added"),
            "removed": sum(1 for i in items if i["change_kind"] == "removed"),
            "modified": sum(1 for i in items if i["change_kind"] == "modified"),
            "symbols_added": symbols_added,
            "symbols_removed": symbols_removed,
            "symbols_modified": symbols_modified,
            "pin_net_changes": pin_net_changes,
            "label_changes": label_changes,
            "no_connect_changes": no_connect_changes,
            "sheet_count": len(sheets_out),
        },
    }


__all__ = ["compute_schematic_diff"]
