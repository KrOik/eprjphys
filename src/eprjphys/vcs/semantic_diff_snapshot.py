"""Canonical `eprjphys/vcs-snapshot/v1` builder from `BoardGeometry` and board files."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from eprjphys.core.envelope import canonical_json_fingerprint
from eprjphys.core.ir import BoardGeometry
from eprjphys.vcs.semantic_diff_geometry import (
    SCHEMA_SNAPSHOT_V1,
    _bbox_from_points,
    _q,
    _q_opt,
    _q_pt,
)


def snapshot_from_board_geometry(
    board: BoardGeometry,
    source_path: str = "",
) -> dict[str, Any]:
    """Convert a `BoardGeometry` IR object into canonical `eprjphys/vcs-snapshot/v1`."""
    source_basename = Path(source_path).name if source_path else ""

    stackup_rows: list[dict[str, Any]] = []
    for layer in board.ordered_stackup():
        thickness_mm = _q(layer.thickness_m * 1000.0, 4)
        copper_oz = _q(layer.thickness_m / 34.798e-6, 3) if layer.kind == "copper" else None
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
                "dnp": False,
                "x_mm": _q(comp.x_mm),
                "y_mm": _q(comp.y_mm),
                "rotation_deg": _q(comp.angle_deg, 2),
                "layer": comp.layer,
            }
        )

    # Pre-quantize pads once before sorting to avoid redundant quantization inside sort keys.
    net_pins: dict[str, set[str]] = {}
    pad_items = [
        (p.refdes, p.pin, p.layer, _q(p.x_mm), _q(p.y_mm), p.net, _q(p.width_mm), _q(p.height_mm))
        for p in board.pads
    ]
    pad_items.sort(key=lambda item: (item[0], item[1], item[2], item[3], item[4], item[5]))
    pads_out: list[dict[str, Any]] = []
    for idx, (refdes, pin, layer, px, py, net, pw, ph) in enumerate(pad_items, start=1):
        pad_id = f"{refdes}.{pin}" if refdes and pin else f"PAD-{idx:04d}"
        pads_out.append(
            {
                "id": pad_id,
                "refdes": refdes,
                "pin": pin,
                "net": net,
                "layer": layer,
                "x_mm": px,
                "y_mm": py,
                "w_mm": pw,
                "h_mm": ph,
            }
        )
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

    via_items = [
        (
            v.net,
            _q(v.x_mm),
            _q(v.y_mm),
            _q(v.drill_mm),
            _q(v.pad_mm),
            v.start_layer,
            v.end_layer,
        )
        for v in board.vias
    ]
    via_items.sort()
    vias_out: list[dict[str, Any]] = []
    for idx, (net, vx, vy, drill, outer, start_layer, end_layer) in enumerate(via_items, start=1):
        layers = [start_layer, end_layer] if start_layer != end_layer else [start_layer]
        vias_out.append(
            {
                "id": f"V{idx:05d}",
                "net": net,
                "x_mm": vx,
                "y_mm": vy,
                "drill_mm": drill,
                "outer_mm": outer,
                "layers": [lyr for lyr in layers if lyr],
            }
        )

    pours_out: list[dict[str, Any]] = []
    seen_pours: set[tuple[str, str, tuple[tuple[float, float], ...]]] = set()
    raw_pours: list[tuple[str, str, str, tuple[tuple[float, float], ...]]] = []
    for pr in board.pours:
        pts = tuple((_q(p[0]), _q(p[1])) for p in pr.exterior_mm)
        raw_pours.append((pr.pour_id or "", pr.net, pr.layer, pts))
    for poly in board.polygons:
        pts = tuple((_q(p[0]), _q(p[1])) for p in poly.exterior_mm)
        raw_pours.append(("", poly.net, poly.layer, pts))
    raw_pours.sort(key=lambda item: (item[2], item[1], item[3]))
    for idx, (pid, net, layer, pts) in enumerate(raw_pours, start=1):
        sig = (layer, net, pts)
        if not pts or sig in seen_pours:
            continue
        seen_pours.add(sig)
        pts_list = [[p[0], p[1]] for p in pts]
        pours_out.append(
            {
                "id": pid or f"P{idx:05d}",
                "net": net,
                "layer": layer,
                "bbox_mm": _bbox_from_points(pts_list) or [0.0, 0.0, 0.0, 0.0],
                "points": pts_list,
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

    return {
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


def _load_snapshot_from_path(path: str | Path) -> dict[str, Any]:
    target = Path(path)
    try:
        from eprjphys.vcs.archive import extract_board_snapshot  # type: ignore[import-not-found]

        return extract_board_snapshot(target)
    except ImportError:
        from eprjphys.adapters import load_board

        board = load_board(target)
        return snapshot_from_board_geometry(board, source_path=str(target))


__all__ = ["_load_snapshot_from_path", "snapshot_from_board_geometry"]
