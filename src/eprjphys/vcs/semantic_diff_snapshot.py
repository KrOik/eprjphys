"""Canonical `eprjphys/vcs-snapshot/v1` builder from `BoardGeometry` and board files."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from eprjphys.core.envelope import canonical_json_fingerprint
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.schematic_ir import SchematicLayoutSnapshot
from eprjphys.core.units import OZ_TO_METERS
from eprjphys.vcs.semantic_diff_geometry import (
    SCHEMA_SNAPSHOT_V1,
    _bbox_from_points,
    _q,
    _q_opt,
    _q_pt,
    normalize_via_layers,
)

_SCHEMATIC_SKIP_SUFFIXES: frozenset[str] = frozenset(
    {".kicad_pcb", ".kicad_pro", ".epcb2"}
)


def schematic_to_snapshot_dict(
    schematic: SchematicLayoutSnapshot | Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Serialize a `SchematicLayoutSnapshot` (or compatible mapping) into a deterministic dict.

    Returns ``None`` when no schematic pages, symbols, pins, or labels are present.
    """
    if schematic is None:
        return None
    if isinstance(schematic, Mapping):
        if schematic.get("available") is False:
            return None
        pages = sorted({str(p).strip() for p in (schematic.get("pages") or ()) if str(p).strip()})
        symbols = list(schematic.get("symbols") or ())
        pins = list(schematic.get("pins") or ())
        labels = list(schematic.get("labels") or ())
        if not (pages or symbols or pins or labels):
            return None
        return {
            "available": True,
            "name": str(schematic.get("name") or ""),
            "pages": pages,
            "symbols": symbols,
            "pins": pins,
            "labels": labels,
            "parse_warnings": sorted(
                {str(w) for w in (schematic.get("parse_warnings") or ()) if str(w)}
            ),
        }

    if not (schematic.pages or schematic.symbols or schematic.pins or schematic.labels):
        return None

    pages = sorted({str(p).strip() for p in schematic.pages if str(p).strip()})
    if not pages:
        page_set = (
            {s.page_name for s in schematic.symbols if s.page_name}
            | {p.page_name for p in schematic.pins if p.page_name}
            | {lb.page_name for lb in schematic.labels if lb.page_name}
        )
        pages = sorted(page_set)

    symbols_out: list[dict[str, Any]] = []
    for sym in schematic.symbols:
        symbols_out.append(
            {
                "page_name": str(sym.page_name or ""),
                "refdes": str(sym.refdes or ""),
                "part_unit": str(getattr(sym, "part_unit", "") or ""),
                "value": str(sym.value or ""),
                "device_title": str(sym.device_title or ""),
                "rotation_deg": _q(sym.rotation_deg, 2),
                "is_power_flag": bool(sym.is_power_flag),
                "is_net_port": bool(sym.is_net_port),
                "origin_x": _q(sym.origin_x, 2),
                "origin_y": _q(sym.origin_y, 2),
            }
        )
    symbols_out.sort(
        key=lambda s: (
            s["page_name"],
            s["refdes"],
            s["part_unit"],
            s["is_power_flag"],
            s["is_net_port"],
            s["value"],
            s["device_title"],
            s["rotation_deg"],
            s["origin_x"],
            s["origin_y"],
        )
    )

    pins_out: list[dict[str, Any]] = []
    for pin in schematic.pins:
        pins_out.append(
            {
                "page_name": str(pin.page_name or ""),
                "refdes": str(pin.refdes or ""),
                "pin_number": str(pin.pin_number or ""),
                "pin_name": str(pin.pin_name or ""),
                "net": str(pin.net or ""),
                "no_connect": bool(pin.no_connect),
                "electrical_type": str(pin.electrical_type or "unspecified"),
            }
        )
    pins_out.sort(
        key=lambda p: (
            p["page_name"],
            p["refdes"],
            p["pin_number"],
            p["net"],
            p["no_connect"],
            p["pin_name"],
        )
    )

    labels_out: list[dict[str, Any]] = []
    for lb in schematic.labels:
        labels_out.append(
            {
                "page_name": str(lb.page_name or ""),
                "kind": str(lb.kind or "label"),
                "text": str(lb.text or ""),
                "net": str(lb.net or ""),
            }
        )
    labels_out.sort(key=lambda item: (item["page_name"], item["kind"], item["text"], item["net"]))

    return {
        "available": True,
        "name": str(schematic.name or ""),
        "pages": pages,
        "symbols": symbols_out,
        "pins": pins_out,
        "labels": labels_out,
        "parse_warnings": sorted({str(w) for w in schematic.parse_warnings if str(w)}),
    }


def load_optional_schematic_snapshot(
    path: str | Path,
    *,
    board: BoardGeometry | None = None,
) -> dict[str, Any] | None:
    """Extract an optional serialized schematic snapshot from *path*, or ``None`` if unavailable."""
    target = Path(path)
    if not target.exists():
        return None
    if target.is_file() and target.suffix.lower() in _SCHEMATIC_SKIP_SUFFIXES:
        return None
    try:
        from eprjphys.adapters.jlc_eprj3 import lookup_loaded_board_id
        from eprjphys.adapters.jlc_schematic import extract_schematic_layout_snapshot

        owner = lookup_loaded_board_id(target, board) if board is not None else None
        sch_snap = extract_schematic_layout_snapshot(target, schematic_board=owner)
    except Exception:
        return None
    return schematic_to_snapshot_dict(sch_snap)


def snapshot_from_board_geometry(
    board: BoardGeometry,
    source_path: str = "",
    *,
    schematic: SchematicLayoutSnapshot | Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Convert a `BoardGeometry` IR object into canonical `eprjphys/vcs-snapshot/v1`."""
    source_basename = Path(source_path).name if source_path else ""

    stackup_rows: list[dict[str, Any]] = []
    for layer in board.ordered_stackup():
        thickness_mm = _q(layer.thickness_m * 1000.0, 4)
        copper_oz = _q(layer.thickness_m / OZ_TO_METERS, 3) if layer.kind == "copper" else None
        stackup_rows.append(
            {
                "name": layer.name,
                "kind": layer.kind,
                "thickness_mm": thickness_mm,
                "copper_oz": copper_oz,
                "er": _q_opt(layer.permittivity, 3),
            }
        )

    bom_rows: list[dict[str, Any]] = []
    for comp in sorted(board.components, key=lambda c: (c.refdes, c.component_id)):
        bom_rows.append(
            {
                "refdes": comp.refdes,
                "value": comp.value,
                "footprint": comp.footprint,
                "part_class": comp.part_class,
                "lcsc_part": "",
                "manufacturer": "",
                "mpn": "",
                "dnp": bool(comp.dnp),
                "x_mm": _q(comp.x_mm),
                "y_mm": _q(comp.y_mm),
                "rotation_deg": _q(comp.angle_deg, 2),
                "layer": comp.layer,
            }
        )

    # Pre-quantize pads once before sorting to avoid redundant quantization inside sort keys.
    net_pins: dict[str, set[str]] = {net: set() for net in board.nets if net}
    pad_items: list[tuple[Any, ...]] = []
    for p in board.pads:
        cp_list: list[dict[str, Any]] = []
        poly_pts_flat: list[list[float]] = []
        for cp in getattr(p, "copper_polygons", ()) or ():
            ext = [_q_pt(pt) for pt in cp.exterior_mm]
            if not ext:
                continue
            poly_pts_flat.extend(ext)
            holes = sorted(
                [[_q_pt(pt) for pt in h] for h in (cp.holes_mm or ()) if len(h) >= 3]
            )
            entry_cp: dict[str, Any] = {"points": ext}
            if holes:
                entry_cp["holes"] = holes
            cp_list.append(entry_cp)
        cp_list.sort(key=lambda item: (item["points"], item.get("holes", [])))
        eff_w = _q(p.width_mm)
        eff_h = _q(p.height_mm)
        if poly_pts_flat:
            bb = _bbox_from_points(poly_pts_flat)
            if bb is not None:
                eff_w = max(eff_w, _q(bb[2] - bb[0]))
                eff_h = max(eff_h, _q(bb[3] - bb[1]))
        pad_items.append(
            (
                p.refdes,
                p.pin,
                p.layer,
                _q(p.x_mm),
                _q(p.y_mm),
                p.net,
                eff_w,
                eff_h,
                _q(p.drill_mm),
                bool(p.plated),
                cp_list,
            )
        )
    pad_items.sort(key=lambda item: (item[0], item[1], item[2], item[3], item[4], item[5]))
    pads_out: list[dict[str, Any]] = []
    for idx, (
        refdes,
        pin,
        layer,
        px,
        py,
        net,
        pw,
        ph,
        pdrill,
        pplated,
        cp_list,
    ) in enumerate(pad_items, start=1):
        pad_id = f"{refdes}.{pin}" if refdes and pin else f"PAD-{idx:04d}"
        pad_out: dict[str, Any] = {
            "id": pad_id,
            "refdes": refdes,
            "pin": pin,
            "net": net,
            "layer": layer,
            "x_mm": px,
            "y_mm": py,
            "w_mm": pw,
            "h_mm": ph,
            "drill_mm": pdrill,
            "plated": pplated,
        }
        if cp_list:
            pad_out["copper_polygons"] = cp_list
        pads_out.append(pad_out)
        if net:
            net_pins.setdefault(net, set()).add(pad_id)

    netlist = {net: sorted(pins) for net, pins in sorted(net_pins.items())}

    outline_rings: list[list[list[float]]] = []
    if board.outline and board.outline.exterior_mm:
        outline_rings.append([_q_pt(pt) for pt in board.outline.exterior_mm])
        for hole in board.outline.cutouts_mm:
            if hole:
                outline_rings.append([_q_pt(pt) for pt in hole])

    trace_items = []
    for tr in board.traces:
        p0 = _q_pt(tr.start_mm)
        p1 = _q_pt(tr.end_mm)
        if p1 < p0:
            p0, p1 = p1, p0
        trace_items.append((tr.layer, tr.net, _q(tr.width_mm), p0, p1))
    trace_items.sort()
    traces_out: list[dict[str, Any]] = [
        {
            "id": f"T{idx:05d}",
            "net": net,
            "layer": layer,
            "width_mm": width,
            "points": [p0, p1],
        }
        for idx, (layer, net, width, p0, p1) in enumerate(trace_items, start=1)
    ]

    copper_order = [layer.name for layer in board.copper_layers()]
    via_items = [
        (
            v.net,
            _q(v.x_mm),
            _q(v.y_mm),
            _q(v.drill_mm),
            _q(v.pad_mm),
            tuple(
                normalize_via_layers(
                    start_layer=v.start_layer,
                    end_layer=v.end_layer,
                    copper_order=copper_order,
                )
            ),
        )
        for v in board.vias
    ]
    via_items.sort()
    vias_out: list[dict[str, Any]] = []
    for idx, (net, vx, vy, drill, outer, layers) in enumerate(via_items, start=1):
        vias_out.append(
            {
                "id": f"V{idx:05d}",
                "net": net,
                "x_mm": vx,
                "y_mm": vy,
                "drill_mm": drill,
                "outer_mm": outer,
                "layers": list(layers),
            }
        )

    pours_out: list[dict[str, Any]] = []
    seen_pours: set[
        tuple[str, str, tuple[tuple[float, float], ...], tuple[tuple[tuple[float, float], ...], ...]]
    ] = set()
    raw_pours: list[
        tuple[
            str,
            str,
            str,
            tuple[tuple[float, float], ...],
            tuple[tuple[tuple[float, float], ...], ...],
        ]
    ] = []
    for poly in board.polygons:
        pts = tuple((_q(p[0]), _q(p[1])) for p in poly.exterior_mm)
        holes = tuple(
            sorted(
                tuple((_q(hp[0]), _q(hp[1])) for hp in h)
                for h in (poly.holes_mm or ())
                if len(h) >= 3
            )
        )
        raw_pours.append(("", poly.net, poly.layer, pts, holes))
    for pr in board.pours:
        pts = tuple((_q(p[0]), _q(p[1])) for p in pr.exterior_mm)
        raw_pours.append((pr.pour_id or "", pr.net, pr.layer, pts, ()))
    raw_pours.sort(key=lambda item: (item[2], item[1], item[3], item[4]))
    for idx, (pid, net, layer, pts, holes) in enumerate(raw_pours, start=1):
        sig = (layer, net, pts, holes)
        if not pts or sig in seen_pours:
            continue
        seen_pours.add(sig)
        pts_list = [[p[0], p[1]] for p in pts]
        pour_dict: dict[str, Any] = {
            "id": pid or f"P{idx:05d}",
            "net": net,
            "layer": layer,
            "bbox_mm": _bbox_from_points(pts_list) or [0.0, 0.0, 0.0, 0.0],
            "points": pts_list,
        }
        if holes:
            pour_dict["holes"] = [[[hp[0], hp[1]] for hp in h] for h in holes]
        pours_out.append(pour_dict)

    # Emit each interior pour cutout as an internal void ring on its layer so canonical
    # semantic diff detects split/slotted ground planes even when the outer ring is unchanged.
    for _p_idx, pour_dict in enumerate(list(pours_out), start=1):
        for h_idx, hole_pts in enumerate(pour_dict.get("holes") or (), start=1):
            pours_out.append(
                {
                    "id": f"{pour_dict['id']}:hole{h_idx}",
                    "net": f"{pour_dict['net']}#cutout" if pour_dict["net"] else "#cutout",
                    "layer": pour_dict["layer"],
                    "bbox_mm": _bbox_from_points(hole_pts) or [0.0, 0.0, 0.0, 0.0],
                    "points": hole_pts,
                }
            )

    keepout_items = [
        (k.layer, tuple((_q(p[0]), _q(p[1])) for p in k.exterior_mm)) for k in board.keepouts
    ]
    keepout_items.sort()
    keepouts_out: list[dict[str, Any]] = []
    for idx, (layer, pts) in enumerate(keepout_items, start=1):
        if not pts:
            continue
        keepouts_out.append(
            {
                "id": f"K{idx:05d}",
                "layer": layer,
                "points": [[p[0], p[1]] for p in pts],
            }
        )

    raw_bbox = board.bounding_box_mm()
    if raw_bbox is not None:
        bbox = [_q(raw_bbox[0]), _q(raw_bbox[1]), _q(raw_bbox[2]), _q(raw_bbox[3])]
        width_mm = _q(bbox[2] - bbox[0])
        height_mm = _q(bbox[3] - bbox[1])
    else:
        bbox = [0.0, 0.0, 0.0, 0.0]
        width_mm = 0.0
        height_mm = 0.0

    all_nets = set(netlist.keys()) | {n for n in board.nets if n}
    copper_layers = [lyr for lyr in board.stackup if lyr.kind == "copper"]
    board_meta = {
        "name": board.name,
        "layer_count": len(copper_layers),
        "bbox_mm": bbox,
        "width_mm": width_mm,
        "height_mm": height_mm,
        "track_count": len(traces_out),
        "via_count": len(vias_out),
        "pad_count": len(pads_out),
        "pour_count": len(pours_out),
        "component_count": len(bom_rows),
        "net_count": len(all_nets),
        "section_inventory": {},
        "parse_warnings": list(board.parse_warnings),
    }

    geometry = {
        "outline": outline_rings,
        "traces": traces_out,
        "vias": vias_out,
        "pads": pads_out,
        "pours": pours_out,
        "keepouts": keepouts_out,
    }

    canonical_payload = {
        "schema_version": SCHEMA_SNAPSHOT_V1,
        "board_meta": {
            "name": board_meta["name"],
            "layer_count": board_meta["layer_count"],
            "bbox_mm": board_meta["bbox_mm"],
        },
        "stackup": stackup_rows,
        "bom": bom_rows,
        "netlist": netlist,
        "geometry": geometry,
    }

    snap: dict[str, Any] = {
        "schema_version": SCHEMA_SNAPSHOT_V1,
        "source_path": source_basename,
        "source_format": board.source_eda or "board_geometry",
        "source_sha256": "",
        "canonical_sha256": canonical_json_fingerprint(canonical_payload),
        "board_meta": board_meta,
        "stackup": stackup_rows,
        "bom": bom_rows,
        "netlist": netlist,
        "geometry": geometry,
    }
    sch_dict = schematic_to_snapshot_dict(schematic)
    if sch_dict is not None:
        snap["schematic"] = sch_dict
    return snap


def _load_snapshot_from_path(path: str | Path) -> dict[str, Any]:
    target = Path(path)
    try:
        from eprjphys.vcs.archive import extract_board_snapshot  # type: ignore[import-not-found]

        return extract_board_snapshot(target)
    except ImportError:
        from eprjphys.adapters import load_board

        board = load_board(target)
        sch_dict = load_optional_schematic_snapshot(target, board=board)
        return snapshot_from_board_geometry(board, source_path=str(target), schematic=sch_dict)


__all__ = [
    "_load_snapshot_from_path",
    "load_optional_schematic_snapshot",
    "schematic_to_snapshot_dict",
    "snapshot_from_board_geometry",
]
