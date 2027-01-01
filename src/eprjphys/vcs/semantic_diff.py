"""Semantic hardware PCB diff engine, 4-tier ECN risk classifier, and physics attribution.

Consumes canonical `eprjphys/vcs-snapshot/v1` snapshots (or `BoardGeometry` objects / board
files via lazy fallback) and produces deterministic, low-noise structural diffs across:
- BOM & component attributes (value, footprint, LCSC/MPN/manufacturer, DNP)
- Placement & side flips (dx, dy, distance, rotation delta)
- Netlist & pin-to-net reassignments
- Stackup & board outline area deltas
- Per-layer copper geometry (traces, vias, pads, pours, keepouts) with bounding boxes
- 4-tier ECN risk classification (`critical`, `high`, `medium`, `low`)
- Physics-attributed regression cause-and-effect joins with `report.board_diff`

Helper domains live in sibling `semantic_diff_*` modules (`geometry`, `match`, `snapshot`,
`physics`, `render`); all historical symbols stay importable from this module.
Layering: imports ONLY `eprjphys.core`, `eprjphys.adapters` (lazy), `eprjphys.report` (optional).
Never imports `server`, `mcp`, or `cli`.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from eprjphys.vcs.semantic_diff_geometry import (  # noqa: F401
    _BOM_TRACKED_FIELDS,
    _CRITICAL_SIGNAL_NET_RE,
    _GROUND_NET_RE,
    _IC_CONN_KEYWORD_RE,
    _IC_CONN_PREFIX_RE,
    _POWER_NET_RE,
    _SEVERITY_RANK,
    SCHEMA_DIFF_V1,
    SCHEMA_SNAPSHOT_V1,
    _angle_delta_deg,
    _bbox_center,
    _bbox_distance,
    _bbox_from_points,
    _bbox_iou,
    _component_bboxes,
    _component_instance_bboxes,
    _extract_meta,
    _is_critical_net,
    _is_ic_or_connector,
    _is_power_or_gnd_net,
    _is_side_flip,
    _norm_net,
    _norm_str,
    _normalize_bom_item,
    _normalize_geometry,
    _normalize_keepout,
    _normalize_outline,
    _normalize_pad,
    _normalize_pour,
    _normalize_stackup,
    _normalize_trace,
    _normalize_via,
    _polygon_area,
    _q,
    _q_opt,
    _q_pt,
    _stackup_copper_order,
    _union_bbox,
    _via_layer_bucket,
    normalize_via_layers,
)
from eprjphys.vcs.semantic_diff_match import (  # noqa: F401
    _canonical_ring_key,
    _diff_stackup_and_outline,
    _keepout_exact_key,
    _match_geometry_category,
    _pad_exact_key,
    _pair_similarity,
    _pour_exact_key,
    _trace_exact_key,
    _via_exact_key,
)
from eprjphys.vcs.semantic_diff_physics import (  # noqa: F401
    _build_refdes_to_nets,
    _find_causes_for_target,
    _normalize_physics_payload,
    attach_physics_diff,
)
from eprjphys.vcs.semantic_diff_render import (  # noqa: F401
    _build_ecn_watermark_payload,
    _md_esc,
    render_ecn_csv,
    render_ecn_markdown,
    to_ai_summary,
)
from eprjphys.vcs.semantic_diff_schematic import compute_schematic_diff  # noqa: F401
from eprjphys.vcs.semantic_diff_snapshot import (
    load_optional_schematic_snapshot,
    snapshot_from_board_geometry,
)

__all__ = [
    "SCHEMA_DIFF_V1",
    "SCHEMA_SNAPSHOT_V1",
    "attach_physics_diff",
    "compute_semantic_diff",
    "compute_semantic_diff_from_files",
    "normalize_via_layers",
    "render_ecn_csv",
    "render_ecn_markdown",
    "snapshot_from_board_geometry",
    "to_ai_summary",
]

_GEOM_KINDS: tuple[str, ...] = ("traces", "vias", "pads", "pours", "keepouts")



def _load_snapshot_from_path(path: str | Path) -> dict[str, Any]:
    target = Path(path)
    try:
        from eprjphys.vcs.archive import extract_board_snapshot

        return extract_board_snapshot(target)
    except ImportError:
        from eprjphys.adapters import load_board

        board = load_board(target)
        sch_dict = load_optional_schematic_snapshot(target, board=board)
        return snapshot_from_board_geometry(board, source_path=str(target), schematic=sch_dict)

def compute_semantic_diff_from_files(
    base_path: str | Path,
    head_path: str | Path,
    *,
    move_tolerance_mm: float = 0.05,
) -> dict[str, Any]:
    """Load two board files/archives and compute their canonical semantic diff."""
    base_snapshot = _load_snapshot_from_path(base_path)
    head_snapshot = _load_snapshot_from_path(head_path)
    return compute_semantic_diff(
        base_snapshot,
        head_snapshot,
        move_tolerance_mm=move_tolerance_mm,
    )


def _group_geometry_by_layer(
    geom: Mapping[str, Any],
) -> tuple[set[str], dict[tuple[str, str], list[dict[str, Any]]]]:
    """Bucket geometry primitives by `(layer, kind)` in a single O(N) pass."""
    layers: set[str] = set()
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for kind in _GEOM_KINDS:
        for item in geom[kind]:
            layer = item["layer"]
            layers.add(layer)
            grouped.setdefault((layer, kind), []).append(item)
    return layers, grouped


def _instance_location_label(comp: Mapping[str, Any]) -> str:
    layer = comp.get("layer") or "unknown"
    return f"{layer}@({comp['x_mm']},{comp['y_mm']})"


def _bom_instance_exact_key(comp: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        comp["value"],
        comp["footprint"],
        comp["part_class"],
        comp["lcsc_part"],
        comp["manufacturer"],
        comp["mpn"],
        comp["dnp"],
        comp["layer"],
        comp["x_mm"],
        comp["y_mm"],
        comp["rotation_deg"],
    )


def _match_duplicate_bom_instances(
    base_instances: list[tuple[dict[str, Any], list[float] | None]],
    head_instances: list[tuple[dict[str, Any], list[float] | None]],
) -> tuple[
    list[tuple[tuple[dict[str, Any], list[float] | None], tuple[dict[str, Any], list[float] | None]]],
    list[tuple[dict[str, Any], list[float] | None]],
    list[tuple[dict[str, Any], list[float] | None]],
]:
    """Match multi-instance components sharing the same `refdes`.

    Step 1 cancels exact identical instances via O(K) multiset buckets.
    Step 2 performs deterministic 1-to-1 matching on remaining instances using
    spatial distance, layer, footprint, value, rotation, and tracked BOM fields.
    """
    head_buckets: dict[tuple[Any, ...], deque[int]] = {}
    for hi, (hc, _hbox) in enumerate(head_instances):
        head_buckets.setdefault(_bom_instance_exact_key(hc), deque()).append(hi)

    matched_head_idx: set[int] = set()
    rem_base: list[tuple[dict[str, Any], list[float] | None]] = []
    for item in base_instances:
        bucket = head_buckets.get(_bom_instance_exact_key(item[0]))
        if bucket:
            matched_head_idx.add(bucket.popleft())
        else:
            rem_base.append(item)

    rem_head = [item for hi, item in enumerate(head_instances) if hi not in matched_head_idx]
    if not rem_base or not rem_head:
        return [], rem_base, rem_head

    scored_pairs: list[tuple[float, float, int, int]] = []
    for bi, (bc, _bbox) in enumerate(rem_base):
        for hi, (hc, _hbox) in enumerate(rem_head):
            dist = math.hypot(hc["x_mm"] - bc["x_mm"], hc["y_mm"] - bc["y_mm"])
            layer_pen = 0.0 if bc["layer"] == hc["layer"] else 2.0
            fp_pen = 0.0 if bc["footprint"] == hc["footprint"] else 1.5
            val_pen = 0.0 if bc["value"] == hc["value"] else 0.5
            drot = abs(_angle_delta_deg(bc["rotation_deg"], hc["rotation_deg"]))
            rot_pen = (drot / 360.0) * 0.1
            other_pen = sum(
                0.25
                for fld in ("part_class", "lcsc_part", "manufacturer", "mpn", "dnp")
                if bc[fld] != hc[fld]
            )
            cost = dist + layer_pen + fp_pen + val_pen + rot_pen + other_pen
            scored_pairs.append((cost, dist, bi, hi))

    scored_pairs.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    used_b: set[int] = set()
    used_h: set[int] = set()
    matched_pairs: list[
        tuple[tuple[dict[str, Any], list[float] | None], tuple[dict[str, Any], list[float] | None]]
    ] = []
    for _cost, _dist, bi, hi in scored_pairs:
        if bi in used_b or hi in used_h:
            continue
        used_b.add(bi)
        used_h.add(hi)
        matched_pairs.append((rem_base[bi], rem_head[hi]))

    unmatched_base = [item for bi, item in enumerate(rem_base) if bi not in used_b]
    unmatched_head = [item for hi, item in enumerate(rem_head) if hi not in used_h]
    return matched_pairs, unmatched_base, unmatched_head


def compute_semantic_diff(
    base_snapshot: Mapping[str, Any],
    head_snapshot: Mapping[str, Any],
    *,
    move_tolerance_mm: float = 0.05,
) -> dict[str, Any]:
    """Compute a complete semantic, geometric, and 4-tier ECN risk diff between two snapshots."""
    tol = max(0.0, float(move_tolerance_mm))

    base_bom_list = [
        _normalize_bom_item(c)
        for c in (base_snapshot.get("bom") or [])
        if isinstance(c, Mapping) and _norm_str(c.get("refdes"))
    ]
    head_bom_list = [
        _normalize_bom_item(c)
        for c in (head_snapshot.get("bom") or [])
        if isinstance(c, Mapping) and _norm_str(c.get("refdes"))
    ]

    base_geom = _normalize_geometry(base_snapshot, base_bom_list)
    head_geom = _normalize_geometry(head_snapshot, head_bom_list)
    base_meta = _extract_meta(base_snapshot, base_geom)
    head_meta = _extract_meta(head_snapshot, head_geom)

    # 1. BOM & Placement diff (single-instance fast path + multi-instance duplicate refdes matching)
    base_by_ref: dict[str, list[tuple[dict[str, Any], list[float] | None]]] = {}
    for comp, comp_geom in zip(base_bom_list, base_geom["components"], strict=True):
        base_by_ref.setdefault(comp["refdes"], []).append((comp, comp_geom["bbox_mm"]))

    head_by_ref: dict[str, list[tuple[dict[str, Any], list[float] | None]]] = {}
    for comp, comp_geom in zip(head_bom_list, head_geom["components"], strict=True):
        head_by_ref.setdefault(comp["refdes"], []).append((comp, comp_geom["bbox_mm"]))

    base_ref_bbox: dict[str, list[float] | None] = {
        ref: (items[0][1] if len(items) == 1 else _union_bbox([b for _, b in items]))
        for ref, items in base_by_ref.items()
    }
    head_ref_bbox: dict[str, list[float] | None] = {
        ref: (items[0][1] if len(items) == 1 else _union_bbox([b for _, b in items]))
        for ref, items in head_by_ref.items()
    }

    added_refs = sorted(set(head_by_ref) - set(base_by_ref))
    removed_refs = sorted(set(base_by_ref) - set(head_by_ref))
    common_refs = sorted(set(base_by_ref) & set(head_by_ref))

    bom_added: list[dict[str, Any]] = []
    bom_removed: list[dict[str, Any]] = []
    bom_modified: list[dict[str, Any]] = []
    placement_diff: list[dict[str, Any]] = []
    placement_endpoints: list[tuple[dict[str, Any], dict[str, Any]]] = []
    duplicate_refs: list[
        tuple[
            str,
            list[tuple[dict[str, Any], list[float] | None]],
            list[tuple[dict[str, Any], list[float] | None]],
        ]
    ] = []

    def _append_added(hc: dict[str, Any], hbox: list[float] | None, *, is_dup: bool) -> None:
        entry: dict[str, Any] = {**hc, "bbox_mm": hbox}
        if is_dup:
            entry["instance_location"] = _instance_location_label(hc)
        bom_added.append(entry)

    def _append_removed(bc: dict[str, Any], bbox: list[float] | None, *, is_dup: bool) -> None:
        entry: dict[str, Any] = {**bc, "bbox_mm": bbox}
        if is_dup:
            entry["instance_location"] = _instance_location_label(bc)
        bom_removed.append(entry)

    def _compare_pair(
        ref: str,
        bc: dict[str, Any],
        bbox: list[float] | None,
        hc: dict[str, Any],
        hbox: list[float] | None,
        *,
        is_dup: bool,
    ) -> None:
        fields: dict[str, dict[str, Any]] = {}
        for fld in _BOM_TRACKED_FIELDS:
            if bc[fld] != hc[fld]:
                fields[fld] = {"base": bc[fld], "head": hc[fld]}
        comp_bbox = _union_bbox([bbox, hbox])
        b_loc = _instance_location_label(bc) if is_dup else ""
        h_loc = _instance_location_label(hc) if is_dup else ""
        if fields:
            mod_entry: dict[str, Any] = {
                "refdes": ref,
                "fields": fields,
                "base": bc,
                "head": hc,
                "bbox_mm": comp_bbox,
            }
            if is_dup:
                mod_entry["instance_location"] = h_loc if b_loc == h_loc else f"{b_loc} -> {h_loc}"
            bom_modified.append(mod_entry)

        dx = _q(hc["x_mm"] - bc["x_mm"])
        dy = _q(hc["y_mm"] - bc["y_mm"])
        dist = _q(math.hypot(dx, dy))
        drot = _angle_delta_deg(bc["rotation_deg"], hc["rotation_deg"])
        side_flipped = _is_side_flip(bc["layer"], hc["layer"])
        if dist > tol or abs(drot) > 0.5 or side_flipped:
            mv_entry: dict[str, Any] = {
                "refdes": ref,
                "dx_mm": dx,
                "dy_mm": dy,
                "distance_mm": dist,
                "drot_deg": drot,
                "side_flipped": side_flipped,
                "base_layer": bc["layer"],
                "head_layer": hc["layer"],
                "bbox_mm": comp_bbox,
            }
            if is_dup:
                mv_entry["instance_location"] = f"{b_loc} -> {h_loc}"
            placement_diff.append(mv_entry)
            placement_endpoints.append((bc, hc))

    for ref in added_refs:
        h_list = head_by_ref[ref]
        is_dup = len(h_list) > 1
        if is_dup:
            duplicate_refs.append((ref, [], h_list))
        for hc, hbox in h_list:
            _append_added(hc, hbox, is_dup=is_dup)

    for ref in removed_refs:
        b_list = base_by_ref[ref]
        is_dup = len(b_list) > 1
        if is_dup:
            duplicate_refs.append((ref, b_list, []))
        for bc, bbox in b_list:
            _append_removed(bc, bbox, is_dup=is_dup)

    for ref in common_refs:
        b_list = base_by_ref[ref]
        h_list = head_by_ref[ref]
        if len(b_list) == 1 and len(h_list) == 1:
            bc, bbox = b_list[0]
            hc, hbox = h_list[0]
            _compare_pair(ref, bc, bbox, hc, hbox, is_dup=False)
            continue

        duplicate_refs.append((ref, b_list, h_list))
        matched_pairs, unmatched_base, unmatched_head = _match_duplicate_bom_instances(
            b_list, h_list
        )
        for (bc, bbox), (hc, hbox) in matched_pairs:
            _compare_pair(ref, bc, bbox, hc, hbox, is_dup=True)
        for bc, bbox in unmatched_base:
            _append_removed(bc, bbox, is_dup=True)
        for hc, hbox in unmatched_head:
            _append_added(hc, hbox, is_dup=True)

    # 2. Netlist & pin-reassignment diff (multi-net set mapping for duplicate refdes safety)
    base_netlist_raw = base_snapshot.get("netlist")
    head_netlist_raw = head_snapshot.get("netlist")
    base_netlist: dict[str, list[str]] = (
        {
            _norm_net(k): sorted({_norm_str(p) for p in v if _norm_str(p)})
            for k, v in base_netlist_raw.items()
            if _norm_net(k) and isinstance(v, (list, tuple))
        }
        if isinstance(base_netlist_raw, Mapping)
        else {}
    )
    head_netlist: dict[str, list[str]] = (
        {
            _norm_net(k): sorted({_norm_str(p) for p in v if _norm_str(p)})
            for k, v in head_netlist_raw.items()
            if _norm_net(k) and isinstance(v, (list, tuple))
        }
        if isinstance(head_netlist_raw, Mapping)
        else {}
    )

    added_nets = sorted(set(head_netlist) - set(base_netlist))
    removed_nets = sorted(set(base_netlist) - set(head_netlist))

    base_pin_to_nets: dict[str, set[str]] = {}
    for net, pins in base_netlist.items():
        for pin in pins:
            base_pin_to_nets.setdefault(pin, set()).add(net)
    head_pin_to_nets: dict[str, set[str]] = {}
    for net, pins in head_netlist.items():
        for pin in pins:
            head_pin_to_nets.setdefault(pin, set()).add(net)

    added_ref_set = set(added_refs)
    removed_ref_set = set(removed_refs)
    pin_reassignments: list[dict[str, Any]] = []
    for pin_ref in sorted(set(base_pin_to_nets) | set(head_pin_to_nets)):
        b_nets = base_pin_to_nets.get(pin_ref, set())
        h_nets = head_pin_to_nets.get(pin_ref, set())
        if b_nets == h_nets:
            continue
        pin_owner = pin_ref.split(".", 1)[0] if "." in pin_ref else ""
        removed_pin_nets = sorted(b_nets - h_nets)
        added_pin_nets = sorted(h_nets - b_nets)
        pair_count = min(len(removed_pin_nets), len(added_pin_nets))
        transitions: list[tuple[str | None, str | None]] = [
            (removed_pin_nets[i], added_pin_nets[i]) for i in range(pair_count)
        ]
        transitions.extend((b_net, None) for b_net in removed_pin_nets[pair_count:])
        transitions.extend((None, h_net) for h_net in added_pin_nets[pair_count:])

        for b_net, h_net in transitions:
            # Skip pins purely caused by adding/removing an entire component in BOM.
            if b_net is None and pin_owner in added_ref_set:
                continue
            if h_net is None and pin_owner in removed_ref_set:
                continue
            risk = (
                "critical"
                if (_is_critical_net(b_net or "") or _is_critical_net(h_net or ""))
                else "high"
            )
            pin_reassignments.append(
                {
                    "pin_ref": pin_ref,
                    "base_net": b_net,
                    "head_net": h_net,
                    "risk": risk,
                }
            )

    netlist_diff = {
        "added_nets": added_nets,
        "removed_nets": removed_nets,
        "pin_reassignments": pin_reassignments,
    }

    # 3. Stackup & Outline diff
    stackup_diff = _diff_stackup_and_outline(
        base_snapshot,
        head_snapshot,
        base_geom["outline"],
        head_geom["outline"],
    )

    # 4. Per-layer geometry diff (single-pass grouping + spatially indexed matching)
    base_layers, base_by_layer = _group_geometry_by_layer(base_geom)
    head_layers, head_by_layer = _group_geometry_by_layer(head_geom)
    layer_names = base_layers | head_layers

    layer_diff: dict[str, dict[str, Any]] = {}
    geometry_added = 0
    geometry_removed = 0
    geometry_modified = 0

    for layer_name in sorted(layer_names):
        entry: dict[str, Any] = {}
        for kind in _GEOM_KINDS:
            res = _match_geometry_category(
                base_by_layer.get((layer_name, kind), []),
                head_by_layer.get((layer_name, kind), []),
                kind=kind,
            )
            entry[kind] = res
            geometry_added += len(res["added"])
            geometry_removed += len(res["removed"])
            geometry_modified += len(res["modified"])
        layer_diff[layer_name] = entry

    # Quick lookup maps for pad/net bounding boxes to enrich ECNs
    pad_bbox_by_pin: dict[str, list[float]] = {}
    pad_bbox_by_pin_net: dict[tuple[str, str], list[float]] = {}
    net_bboxes: dict[str, list[list[float]]] = {}
    for geom_src in (head_geom, base_geom):
        for pad in geom_src["pads"]:
            key = f"{pad['refdes']}.{pad['pin']}" if pad["refdes"] and pad["pin"] else pad["id"]
            if key and key not in pad_bbox_by_pin:
                pad_bbox_by_pin[key] = pad["bbox_mm"]
            if key and pad["net"] and (key, pad["net"]) not in pad_bbox_by_pin_net:
                pad_bbox_by_pin_net[(key, pad["net"])] = pad["bbox_mm"]
            if pad["net"]:
                net_bboxes.setdefault(pad["net"], []).append(pad["bbox_mm"])
        for kind in ("traces", "vias", "pours"):
            for item in geom_src[kind]:
                if item.get("net"):
                    net_bboxes.setdefault(item["net"], []).append(item["bbox_mm"])

    board_bbox = _union_bbox([base_meta["bbox_mm"], head_meta["bbox_mm"]])

    # 5. Build 4-tier ECN Risk Items
    raw_ecns: list[dict[str, Any]] = []

    def _add_ecn(
        *,
        severity: str,
        category: str,
        title: str,
        detail: str,
        refdes: str | None = None,
        net: str | None = None,
        layer: str | None = None,
        bbox_mm: list[float] | None = None,
        base_value: Any = None,
        head_value: Any = None,
        sheet_name: str | None = None,
        schematic_item_id: str | None = None,
    ) -> None:
        entry: dict[str, Any] = {
            "id": "",
            "severity": severity,
            "category": category,
            "title": title,
            "detail": detail,
            "refdes": refdes,
            "net": net,
            "layer": layer,
            "bbox_mm": bbox_mm,
            "base_value": base_value,
            "head_value": head_value,
        }
        if sheet_name is not None:
            entry["sheet_name"] = sheet_name
        if schematic_item_id is not None:
            entry["schematic_item_id"] = schematic_item_id
        raw_ecns.append(entry)

    # 5a. Stackup & Outline ECNs (critical)
    if stackup_diff["outline_changed"]:
        _add_ecn(
            severity="critical",
            category="outline",
            title="Board outline changed",
            detail=(
                f"Board outline geometry modified "
                f"(area delta {stackup_diff['area_delta_pct']:+.2f}%)."
            ),
            bbox_mm=board_bbox,
            base_value=f"{base_meta['width_mm']}x{base_meta['height_mm']}mm",
            head_value=f"{head_meta['width_mm']}x{head_meta['height_mm']}mm",
        )
    for lyr in stackup_diff["added_layers"]:
        _add_ecn(
            severity="critical",
            category="stackup",
            title=f"Stackup layer added: {lyr['name']}",
            detail=f"Added {lyr['kind']} layer '{lyr['name']}' ({lyr['thickness_mm']} mm).",
            layer=lyr["name"],
            bbox_mm=board_bbox,
            base_value=None,
            head_value=lyr["thickness_mm"],
        )
    for lyr in stackup_diff["removed_layers"]:
        _add_ecn(
            severity="critical",
            category="stackup",
            title=f"Stackup layer removed: {lyr['name']}",
            detail=f"Removed {lyr['kind']} layer '{lyr['name']}' ({lyr['thickness_mm']} mm).",
            layer=lyr["name"],
            bbox_mm=board_bbox,
            base_value=lyr["thickness_mm"],
            head_value=None,
        )
    for lyr in stackup_diff["modified_layers"]:
        fld_desc = ", ".join(
            f"{k}: {v['base']} -> {v['head']}" for k, v in sorted(lyr["fields"].items())
        )
        _add_ecn(
            severity="critical",
            category="stackup",
            title=f"Stackup layer modified: {lyr['name']}",
            detail=f"Modified stackup parameters on '{lyr['name']}': {fld_desc}.",
            layer=lyr["name"],
            bbox_mm=board_bbox,
            base_value={k: v["base"] for k, v in lyr["fields"].items()},
            head_value={k: v["head"] for k, v in lyr["fields"].items()},
        )

    # 5b. Netlist ECNs
    for net in removed_nets:
        _add_ecn(
            severity="critical" if _is_critical_net(net) else "high",
            category="netlist",
            title=f"Net removed: {net}",
            detail=f"Net '{net}' ({len(base_netlist.get(net, []))} pins) removed from netlist.",
            net=net,
            bbox_mm=_union_bbox(net_bboxes.get(net, [])),
            base_value=len(base_netlist.get(net, [])),
            head_value=0,
        )
    for net in added_nets:
        _add_ecn(
            severity="high" if _is_critical_net(net) else "medium",
            category="netlist",
            title=f"Net added: {net}",
            detail=f"New net '{net}' ({len(head_netlist.get(net, []))} pins) added to netlist.",
            net=net,
            bbox_mm=_union_bbox(net_bboxes.get(net, [])),
            base_value=0,
            head_value=len(head_netlist.get(net, [])),
        )
    for pr in pin_reassignments:
        pin_ref = pr["pin_ref"]
        owner_ref = pin_ref.split(".", 1)[0] if "." in pin_ref else None
        b_net = pr["base_net"]
        h_net = pr["head_net"]
        if h_net is None:
            title = f"Pin disconnected: {pin_ref} from {b_net}"
            detail = f"Pin '{pin_ref}' disconnected from net '{b_net}'."
        elif b_net is None:
            title = f"Pin connected: {pin_ref} to {h_net}"
            detail = f"Pin '{pin_ref}' newly connected to net '{h_net}'."
        else:
            title = f"Pin reassigned: {pin_ref} ({b_net} -> {h_net})"
            detail = f"Pin '{pin_ref}' moved from net '{b_net}' to '{h_net}'."
        bbox = (
            (pad_bbox_by_pin_net.get((pin_ref, h_net)) if h_net else None)
            or (pad_bbox_by_pin_net.get((pin_ref, b_net)) if b_net else None)
            or pad_bbox_by_pin.get(pin_ref)
            or (head_ref_bbox.get(owner_ref) if owner_ref else None)
            or (base_ref_bbox.get(owner_ref) if owner_ref else None)
        )
        _add_ecn(
            severity=pr["risk"],
            category="netlist",
            title=title,
            detail=detail,
            refdes=owner_ref,
            net=h_net or b_net,
            bbox_mm=bbox,
            base_value=b_net,
            head_value=h_net,
        )

    # 5c. BOM ECNs
    for comp in bom_removed:
        ref = comp["refdes"]
        is_ic = _is_ic_or_connector(ref, comp["part_class"], comp["footprint"])
        loc_suffix = f" at {comp['instance_location']}" if comp.get("instance_location") else ""
        _add_ecn(
            severity="critical" if is_ic else "high",
            category="bom",
            title=f"Component removed: {ref} ({comp['value'] or comp['footprint'] or 'part'})",
            detail=(
                f"Removed {ref}{loc_suffix} (value='{comp['value']}', "
                f"footprint='{comp['footprint']}', layer='{comp['layer']}')."
            ),
            refdes=ref,
            layer=comp["layer"] or None,
            bbox_mm=comp.get("bbox_mm"),
            base_value=comp["value"] or comp["footprint"],
            head_value=None,
        )
    for comp in bom_added:
        ref = comp["refdes"]
        is_ic = _is_ic_or_connector(ref, comp["part_class"], comp["footprint"])
        loc_suffix = f" at {comp['instance_location']}" if comp.get("instance_location") else ""
        _add_ecn(
            severity="high" if is_ic else "medium",
            category="bom",
            title=f"Component added: {ref} ({comp['value'] or comp['footprint'] or 'part'})",
            detail=(
                f"Added {ref}{loc_suffix} (value='{comp['value']}', "
                f"footprint='{comp['footprint']}', layer='{comp['layer']}')."
            ),
            refdes=ref,
            layer=comp["layer"] or None,
            bbox_mm=comp.get("bbox_mm"),
            base_value=None,
            head_value=comp["value"] or comp["footprint"],
        )
    for mod in bom_modified:
        ref = mod["refdes"]
        fields = mod["fields"]
        bc = mod["base"]
        hc = mod["head"]
        is_ic = _is_ic_or_connector(
            ref,
            hc["part_class"] or bc["part_class"],
            hc["footprint"] or bc["footprint"],
        )
        if is_ic and ("footprint" in fields or "dnp" in fields):
            sev = "critical"
        elif any(
            k in fields for k in ("value", "footprint", "lcsc_part", "mpn", "manufacturer", "dnp")
        ):
            sev = "high"
        else:
            sev = "low"
        summary_str = ", ".join(
            f"{k}: {v['base']!r} -> {v['head']!r}" for k, v in sorted(fields.items())
        )
        loc_suffix = f" [{mod['instance_location']}]" if mod.get("instance_location") else ""
        _add_ecn(
            severity=sev,
            category="bom",
            title=f"BOM modified: {ref} ({', '.join(sorted(fields.keys()))})",
            detail=f"Updated {ref}{loc_suffix}: {summary_str}.",
            refdes=ref,
            layer=hc["layer"] or bc["layer"] or None,
            bbox_mm=mod.get("bbox_mm"),
            base_value={k: v["base"] for k, v in fields.items()},
            head_value={k: v["head"] for k, v in fields.items()},
        )

    # 5c-diag. Duplicate refdes diagnostic ECNs
    for ref, b_list, h_list in sorted(duplicate_refs, key=lambda item: item[0]):
        base_locs = [_instance_location_label(c) for c, _ in b_list]
        head_locs = [_instance_location_label(c) for c, _ in h_list]
        all_boxes = [box for _, box in b_list] + [box for _, box in h_list]
        all_layers = {c["layer"] for c, _ in b_list if c["layer"]} | {
            c["layer"] for c, _ in h_list if c["layer"]
        }
        diag_layer = next(iter(all_layers)) if len(all_layers) == 1 else None
        base_desc = ", ".join(base_locs) if base_locs else "none"
        head_desc = ", ".join(head_locs) if head_locs else "none"
        _add_ecn(
            severity="high",
            category="diagnostic",
            title=f"Duplicate refdes detected: {ref} (base={len(b_list)}, head={len(h_list)})",
            detail=(
                f"Duplicate reference designator '{ref}' found "
                f"(base={len(b_list)}: [{base_desc}]; head={len(h_list)}: [{head_desc}])."
            ),
            refdes=ref,
            layer=diag_layer,
            bbox_mm=_union_bbox(all_boxes),
            base_value=f"{len(b_list)}x ({base_desc})",
            head_value=f"{len(h_list)}x ({head_desc})",
        )

    # 5d. Placement ECNs
    for mv, (bc, hc) in zip(placement_diff, placement_endpoints, strict=True):
        ref = mv["refdes"]
        loc_suffix = f" [{mv['instance_location']}]" if mv.get("instance_location") else ""
        if mv["side_flipped"]:
            sev = "high"
            title = f"Component side flipped: {ref} ({mv['base_layer']} -> {mv['head_layer']})"
            detail = (
                f"{ref}{loc_suffix} flipped from {mv['base_layer']} to {mv['head_layer']} "
                f"(dx={mv['dx_mm']:+.3f}, dy={mv['dy_mm']:+.3f} mm, "
                f"drot={mv['drot_deg']:+.1f} deg)."
            )
        elif mv["distance_mm"] > 0.2 or abs(mv["drot_deg"]) > 5.0:
            sev = "medium"
            title = f"Component moved: {ref} ({mv['distance_mm']:.2f} mm)"
            detail = (
                f"{ref}{loc_suffix} shifted by dx={mv['dx_mm']:+.3f} mm, dy={mv['dy_mm']:+.3f} mm "
                f"(dist={mv['distance_mm']:.3f} mm, drot={mv['drot_deg']:+.1f} deg)."
            )
        else:
            sev = "low"
            title = f"Minor placement nudge: {ref} ({mv['distance_mm']:.3f} mm)"
            detail = (
                f"{ref}{loc_suffix} nudged by dx={mv['dx_mm']:+.3f} mm, dy={mv['dy_mm']:+.3f} mm "
                f"(drot={mv['drot_deg']:+.1f} deg)."
            )
        _add_ecn(
            severity=sev,
            category="placement",
            title=title,
            detail=detail,
            refdes=ref,
            layer=mv["head_layer"] or mv["base_layer"] or None,
            bbox_mm=mv["bbox_mm"],
            base_value=f"{mv['base_layer']}@({bc['x_mm']},{bc['y_mm']})",
            head_value=f"{mv['head_layer']}@({hc['x_mm']},{hc['y_mm']})",
        )

    # 5e. Per-layer geometry ECNs
    def _pad_label(p: Mapping[str, Any]) -> str:
        if p.get("refdes") and p.get("pin"):
            return f"{p['refdes']}.{p['pin']}"
        return p.get("id") or p.get("refdes") or "pad"

    def _pad_value_summary(p: Mapping[str, Any]) -> str:
        parts = [f"{p['w_mm']}x{p['h_mm']}mm"]
        drill = _q(p.get("drill_mm", 0.0))
        plated_raw = p.get("plated", True)
        plated = True if plated_raw is None else bool(plated_raw)
        if drill > 0.0 or not plated:
            parts.append(f"drill={drill}mm")
            parts.append("PTH" if plated else "NPTH")
        if p.get("copper_polygons"):
            parts.append(f"polys={len(p['copper_polygons'])}")
        return ", ".join(parts)

    for layer_name, ldiff in sorted(layer_diff.items()):
        for ko in ldiff["keepouts"]["added"]:
            _add_ecn(
                severity="high",
                category="keepout",
                title=f"Keepout added on {layer_name}",
                detail=f"New keepout region '{ko['id']}' added on {layer_name}.",
                layer=layer_name,
                bbox_mm=ko["bbox_mm"],
                base_value=None,
                head_value=ko["id"],
            )
        for ko in ldiff["keepouts"]["removed"]:
            _add_ecn(
                severity="high",
                category="keepout",
                title=f"Keepout removed on {layer_name}",
                detail=f"Keepout region '{ko['id']}' removed from {layer_name}.",
                layer=layer_name,
                bbox_mm=ko["bbox_mm"],
                base_value=ko["id"],
                head_value=None,
            )
        for ko in ldiff["keepouts"]["modified"]:
            _add_ecn(
                severity="high",
                category="keepout",
                title=f"Keepout modified on {layer_name}",
                detail=f"Keepout region modified on {layer_name} ({', '.join(ko['changes'])}).",
                layer=layer_name,
                bbox_mm=ko["bbox_mm"],
                base_value=ko["base"]["id"],
                head_value=ko["head"]["id"],
            )

        for tr in ldiff["traces"]["removed"]:
            net = tr["net"]
            _add_ecn(
                severity="high" if _is_critical_net(net) else "medium",
                category="routing",
                title=f"Trace removed: {net or 'unassigned'} ({layer_name})",
                detail=(
                    f"Removed {tr['width_mm']:.3f} mm trace on net '{net or 'unassigned'}' "
                    f"({layer_name})."
                ),
                net=net or None,
                layer=layer_name,
                bbox_mm=tr["bbox_mm"],
                base_value=f"{tr['width_mm']}mm",
                head_value=None,
            )
        for tr in ldiff["traces"]["modified"]:
            net = tr.get("net") or tr["head"]["net"] or tr["base"]["net"]
            narrowed = tr["head"]["width_mm"] < tr["base"]["width_mm"] - 1e-6
            _add_ecn(
                severity="high" if (_is_critical_net(net) and narrowed) else "medium",
                category="routing",
                title=f"Trace modified: {net or 'unassigned'} ({layer_name})",
                detail=(
                    f"Trace on '{net or 'unassigned'}' ({layer_name}) modified: "
                    f"{', '.join(tr['changes'])}."
                ),
                net=net or None,
                layer=layer_name,
                bbox_mm=tr["bbox_mm"],
                base_value=f"{tr['base']['width_mm']}mm",
                head_value=f"{tr['head']['width_mm']}mm",
            )
        for tr in ldiff["traces"]["added"]:
            net = tr["net"]
            _add_ecn(
                severity="medium",
                category="routing",
                title=f"Trace added: {net or 'unassigned'} ({layer_name})",
                detail=(
                    f"Added {tr['width_mm']:.3f} mm trace on net '{net or 'unassigned'}' "
                    f"({layer_name})."
                ),
                net=net or None,
                layer=layer_name,
                bbox_mm=tr["bbox_mm"],
                base_value=None,
                head_value=f"{tr['width_mm']}mm",
            )

        for via in ldiff["vias"]["removed"]:
            net = via["net"]
            _add_ecn(
                severity="high" if _is_critical_net(net) else "medium",
                category="via",
                title=f"Via removed: {net or 'unassigned'} at ({via['x_mm']}, {via['y_mm']})",
                detail=(
                    f"Removed via (drill {via['drill_mm']} mm, outer {via['outer_mm']} mm) "
                    f"on net '{net or 'unassigned'}'."
                ),
                net=net or None,
                layer=layer_name,
                bbox_mm=via["bbox_mm"],
                base_value=f"drill={via['drill_mm']}mm",
                head_value=None,
            )
        for via in ldiff["vias"]["modified"]:
            net = via.get("net") or via["head"]["net"] or via["base"]["net"]
            net_changed = via["base"]["net"] != via["head"]["net"]
            _add_ecn(
                severity="high" if (net_changed and _is_critical_net(net)) else "medium",
                category="via",
                title=f"Via modified: {net or 'unassigned'}",
                detail=f"Via modified on {layer_name}: {', '.join(via['changes'])}.",
                net=net or None,
                layer=layer_name,
                bbox_mm=via["bbox_mm"],
                base_value=via["base"]["net"] or f"{via['base']['drill_mm']}mm",
                head_value=via["head"]["net"] or f"{via['head']['drill_mm']}mm",
            )
        for via in ldiff["vias"]["added"]:
            net = via["net"]
            _add_ecn(
                severity="medium",
                category="via",
                title=f"Via added: {net or 'unassigned'} at ({via['x_mm']}, {via['y_mm']})",
                detail=(
                    f"Added via (drill {via['drill_mm']} mm, outer {via['outer_mm']} mm) "
                    f"on net '{net or 'unassigned'}'."
                ),
                net=net or None,
                layer=layer_name,
                bbox_mm=via["bbox_mm"],
                base_value=None,
                head_value=f"drill={via['drill_mm']}mm",
            )

        for pad in ldiff["pads"]["removed"]:
            net = pad["net"]
            label = _pad_label(pad)
            summary_val = _pad_value_summary(pad)
            _add_ecn(
                severity="high" if _is_critical_net(net) else "medium",
                category="pad",
                title=f"Pad removed: {label} ({layer_name})",
                detail=(
                    f"Removed pad '{label}' ({summary_val}) on net '{net or 'unassigned'}' "
                    f"({layer_name})."
                ),
                refdes=pad["refdes"] or None,
                net=net or None,
                layer=layer_name,
                bbox_mm=pad["bbox_mm"],
                base_value=summary_val,
                head_value=None,
            )
        for pad in ldiff["pads"]["modified"]:
            b_pad = pad["base"]
            h_pad = pad["head"]
            net = pad.get("net") or h_pad["net"] or b_pad["net"]
            refdes = h_pad["refdes"] or b_pad["refdes"] or None
            label = (
                _pad_label(h_pad)
                if (h_pad.get("refdes") or h_pad.get("id"))
                else _pad_label(b_pad)
            )
            net_changed = b_pad["net"] != h_pad["net"]
            b_drill = _q(b_pad.get("drill_mm", 0.0))
            h_drill = _q(h_pad.get("drill_mm", 0.0))
            drill_changed = b_drill != h_drill
            b_plated_raw = b_pad.get("plated", True)
            h_plated_raw = h_pad.get("plated", True)
            b_plated = True if b_plated_raw is None else bool(b_plated_raw)
            h_plated = True if h_plated_raw is None else bool(h_plated_raw)
            plated_changed = b_plated != h_plated
            is_high = (
                plated_changed
                or drill_changed
                or net_changed
                or _is_critical_net(b_pad["net"])
                or _is_critical_net(h_pad["net"])
            )
            b_val = _pad_value_summary(b_pad)
            h_val = _pad_value_summary(h_pad)
            if net_changed:
                b_val = f"net={b_pad['net'] or 'unassigned'}, {b_val}"
                h_val = f"net={h_pad['net'] or 'unassigned'}, {h_val}"
            _add_ecn(
                severity="high" if is_high else "medium",
                category="pad",
                title=f"Pad modified: {label} ({layer_name})",
                detail=(
                    f"Pad '{label}' on net '{net or 'unassigned'}' ({layer_name}) modified: "
                    f"{', '.join(pad['changes'])}."
                ),
                refdes=refdes,
                net=net or None,
                layer=layer_name,
                bbox_mm=pad["bbox_mm"],
                base_value=b_val,
                head_value=h_val,
            )
        for pad in ldiff["pads"]["added"]:
            net = pad["net"]
            label = _pad_label(pad)
            summary_val = _pad_value_summary(pad)
            _add_ecn(
                severity="high" if _is_critical_net(net) else "medium",
                category="pad",
                title=f"Pad added: {label} ({layer_name})",
                detail=(
                    f"Added pad '{label}' ({summary_val}) on net '{net or 'unassigned'}' "
                    f"({layer_name})."
                ),
                refdes=pad["refdes"] or None,
                net=net or None,
                layer=layer_name,
                bbox_mm=pad["bbox_mm"],
                base_value=None,
                head_value=summary_val,
            )

        for pour in ldiff["pours"]["removed"]:
            net = pour["net"]
            _add_ecn(
                severity="high" if _is_power_or_gnd_net(net) else "medium",
                category="pour",
                title=f"Copper pour removed: {net or 'unassigned'} ({layer_name})",
                detail=f"Copper pour on net '{net or 'unassigned'}' removed from {layer_name}.",
                net=net or None,
                layer=layer_name,
                bbox_mm=pour["bbox_mm"],
                base_value=pour["id"],
                head_value=None,
            )
        for pour in ldiff["pours"]["modified"]:
            net = pour.get("net") or pour["head"]["net"] or pour["base"]["net"]
            _add_ecn(
                severity="medium",
                category="pour",
                title=f"Copper pour modified: {net or 'unassigned'} ({layer_name})",
                detail=f"Copper pour geometry edited on '{net or 'unassigned'}' ({layer_name}).",
                net=net or None,
                layer=layer_name,
                bbox_mm=pour["bbox_mm"],
                base_value=pour["base"]["id"],
                head_value=pour["head"]["id"],
            )
        for pour in ldiff["pours"]["added"]:
            net = pour["net"]
            _add_ecn(
                severity="medium",
                category="pour",
                title=f"Copper pour added: {net or 'unassigned'} ({layer_name})",
                detail=f"New copper pour on net '{net or 'unassigned'}' added on {layer_name}.",
                net=net or None,
                layer=layer_name,
                bbox_mm=pour["bbox_mm"],
                base_value=None,
                head_value=pour["id"],
            )

    # 5e. Semantic schematic diff & schematic-origin ECNs
    base_bom_first = {ref: rows[0][0] for ref, rows in base_by_ref.items() if rows}
    head_bom_first = {ref: rows[0][0] for ref, rows in head_by_ref.items() if rows}
    schematic_diff = compute_schematic_diff(
        base_snapshot.get("schematic"),
        head_snapshot.get("schematic"),
        base_bom_by_ref=base_bom_first,
        head_bom_by_ref=head_bom_first,
        base_ref_bbox={ref: bb for ref, bb in base_ref_bbox.items() if bb is not None},
        head_ref_bbox={ref: bb for ref, bb in head_ref_bbox.items() if bb is not None},
        pad_bbox_by_pin=pad_bbox_by_pin,
        pad_bbox_by_pin_net=pad_bbox_by_pin_net,
        net_bboxes=net_bboxes,
    )
    for sch_item in schematic_diff["items"]:
        pcb_match = sch_item.get("pcb_match") or {}
        action_verb = (
            "added"
            if sch_item["change_kind"] == "added"
            else ("removed" if sch_item["change_kind"] == "removed" else "modified")
        )
        _add_ecn(
            severity=sch_item["severity"],
            category="schematic",
            title=f"Schematic {action_verb}: {sch_item['entity']} ({sch_item['sheet_name']})",
            detail=sch_item["detail"],
            refdes=sch_item.get("refdes") or pcb_match.get("refdes"),
            net=sch_item.get("net") or pcb_match.get("net"),
            layer=pcb_match.get("layer"),
            bbox_mm=pcb_match.get("bbox_mm"),
            base_value=sch_item.get("base_value"),
            head_value=sch_item.get("head_value"),
            sheet_name=sch_item["sheet_name"],
            schematic_item_id=sch_item["id"],
        )

    raw_ecns.sort(
        key=lambda e: (
            _SEVERITY_RANK.get(e["severity"], 9),
            e["category"],
            e["refdes"] or "",
            e["net"] or "",
            e["layer"] or "",
            e["title"],
            e["detail"],
        )
    )
    sch_ecn_by_id: dict[str, str] = {}
    for idx, item in enumerate(raw_ecns, start=1):
        item["id"] = f"ECN-{idx:03d}"
        if item.get("schematic_item_id"):
            sch_ecn_by_id[str(item["schematic_item_id"])] = item["id"]
    for sch_item in schematic_diff["items"]:
        sch_item["ecn_id"] = sch_ecn_by_id.get(sch_item["id"])

    risk_counts = {
        "critical": sum(1 for e in raw_ecns if e["severity"] == "critical"),
        "high": sum(1 for e in raw_ecns if e["severity"] == "high"),
        "medium": sum(1 for e in raw_ecns if e["severity"] == "medium"),
        "low": sum(1 for e in raw_ecns if e["severity"] == "low"),
    }

    sch_summary = schematic_diff["summary"]
    total_changes = (
        len(bom_added)
        + len(bom_removed)
        + len(bom_modified)
        + len(placement_diff)
        + len(added_nets)
        + len(removed_nets)
        + len(pin_reassignments)
        + geometry_added
        + geometry_removed
        + geometry_modified
        + (1 if stackup_diff["outline_changed"] else 0)
        + len(stackup_diff["added_layers"])
        + len(stackup_diff["removed_layers"])
        + len(stackup_diff["modified_layers"])
        + sch_summary["total_changes"]
    )

    unchanged_canonical = total_changes == 0

    summary = {
        "total_changes": total_changes,
        "risk_counts": risk_counts,
        "bom_added": len(bom_added),
        "bom_removed": len(bom_removed),
        "bom_modified": len(bom_modified),
        "placement_moved": len(placement_diff),
        "net_added": len(added_nets),
        "net_removed": len(removed_nets),
        "pin_reassignments": len(pin_reassignments),
        "geometry_added": geometry_added,
        "geometry_removed": geometry_removed,
        "geometry_modified": geometry_modified,
        "schematic_changes": sch_summary["total_changes"],
        "schematic_added": sch_summary["added"],
        "schematic_removed": sch_summary["removed"],
        "schematic_modified": sch_summary["modified"],
        "unchanged_canonical": unchanged_canonical,
    }

    return {
        "schema_version": SCHEMA_DIFF_V1,
        "summary": summary,
        "bom_diff": {
            "added": bom_added,
            "removed": bom_removed,
            "modified": bom_modified,
        },
        "placement_diff": placement_diff,
        "netlist_diff": netlist_diff,
        "stackup_diff": stackup_diff,
        "layer_diff": layer_diff,
        "schematic_diff": schematic_diff,
        "ecn_items": raw_ecns,
        "base_meta": base_meta,
        "head_meta": head_meta,
        "base_geometry": base_geom,
        "head_geometry": head_geom,
        "physics_attribution": [],
    }
