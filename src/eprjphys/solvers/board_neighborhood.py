"""Read-only, caller-directed geometry measurements. No placement policy or ranking."""

from __future__ import annotations

from eprjphys.core.ir import BoardGeometry

from .pad_probes import MAX_PARTS, items, number
from .placement_geometry import MOVE_FIELDS, motions
from .placement_scene import NeighborhoodIndex, part_row


def _contacts(records):
    return {(v["pad"], v["kind"], v["index"], v["land_index"]): v for v in records}


def _pair_changes(before, after):
    pairs = list(zip(before.get("pairs", []), after.get("pairs", []), strict=True))
    for a, b in pairs:
        if any(a[k] != b[k] for k in ("from_pad", "to_pad", "from_net", "to_net")):
            raise ValueError("The fixed pads or their nets have changed between revisions.")
    return {
        **{
            key: [round(b[key] - a[key], 6) for a, b in pairs]
            for key in ("distance_mm", "projected_gap_mm")
        },
        "crossing_count": after.get("crossing_count", 0) - before.get("crossing_count", 0),
    }


def _catalog(index):
    parts = sorted(index.board.components, key=lambda part: (part.refdes, part.component_id))
    return [
        dict(
            part_row(c, {}),
            ambiguous=c.refdes in index.duplicates,
            land_count=len(index.by_ref[c.refdes]) if c.refdes not in index.duplicates else None,
        )
        for c in parts
    ]


def board_neighborhood(
    board: BoardGeometry | NeighborhoodIndex,
    *,
    refs=None,
    moves=None,
    pairs=None,
    radius_mm=2.0,
    clearance_mm=None,
    limit=8,
    include_routes=False,
) -> dict:
    """Measure either a part catalog or selected local features and pad pairs."""
    radius = number(radius_mm, "radius_mm", 0, 1000)
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("limit must be an integer from 1 to 200.")
    if not isinstance(include_routes, bool):
        raise ValueError("include_routes must be boolean.")
    index = board if isinstance(board, NeighborhoodIndex) else NeighborhoodIndex(board)
    board = index.board
    transforms = motions(index, [] if moves is None else moves)
    selected = [
        index.part(r).refdes for r in items([] if refs is None else refs, "refs", MAX_PARTS)
    ]
    selected = list(dict.fromkeys([*selected, *transforms]))
    endpoints = index.pairs([] if pairs is None else pairs)
    if include_routes and not endpoints:
        raise ValueError("include_routes needs at least one fixed pair.")
    threshold = "unknown"
    if clearance_mm is not None:
        clearance_mm = number(clearance_mm, "clearance_mm", 0, 100)
        threshold = "caller"
    elif board.design_rules and board.design_rules.min_clearance_mm is not None:
        clearance_mm = board.design_rules.min_clearance_mm
        threshold = "board_scalar_estimate"
    summary = dict(
        component_count=len(board.components),
        physical_land_count=len(index.lands),
        excluded_pad_records=len(board.pads) - len(index.lands),
        ambiguous_ref_count=len(index.duplicates),
        selected_count=len(selected),
        pair_count=len(endpoints),
        move_count=len(transforms),
    )
    result = dict(
        evaluation_kind="geometry_preview" if transforms else "saved_geometry",
        summary=summary,
        ambiguous_refs=sorted(index.duplicates),
        parse_warnings=list(board.parse_warnings),
        conditions=dict(
            frame="board XY in mm, +Y up, rotate CCW before translation",
            radius_mm=radius,
            clearance_mm=clearance_mm,
            clearance_source=threshold,
            limit=limit,
            frozen_copper=True,
            native_drc="not_run",
        ),
    )
    if not selected and not endpoints:
        result["catalog"] = _catalog(index)
        return result

    def phase(changes):
        contacts = {}
        state = index.metrics(endpoints, changes, include_routes) if endpoints else {}
        if selected:
            local, hits = index.observe(selected, changes, radius, clearance_mm, limit)
            state.update(local)
            contacts = _contacts(hits)
        return state, contacts

    before, original = phase({})
    result["baseline"] = before
    if transforms:
        preview, proposed = phase(transforms)
        result["preview"] = preview
        result["moves"] = [{k: m[k] for k in ("refdes", *MOVE_FIELDS) if k in m} for m in moves]
        result["delta"] = {
            **_pair_changes(before, preview),
            "lost_contacts": [original[k] for k in sorted(original.keys() - proposed.keys())],
            "new_contacts": [proposed[k] for k in sorted(proposed.keys() - original.keys())],
        }
    for key in ("baseline", "preview"):
        if key not in result:
            continue
        phase_data = result[key]
        parts = phase_data.get("components", [])
        summary[key] = dict(
            hull_overlaps=phase_data.get("hull_overlaps", 0),
            copper_flags=sum(p["copper_flags"]["count"] for p in parts),
            keepout_intersections=sum(p["keepout_intersections"]["count"] for p in parts),
            overhangs=sum(p["edge"]["status"] == "overhang" for p in parts),
            total_distance_mm=phase_data.get("total_distance_mm"),
            crossing_count=phase_data.get("crossing_count"),
        )
        if any(p["edge"]["status"] == "unknown" for p in parts):
            summary[key]["overhangs"] = None
        if pairs_seen := phase_data.get("overlap_pairs"):
            # Keep the main evidence in the compact view, even at a low neighborhood limit.
            sample = pairs_seen[:2]
            if all(len(name.encode()) <= 48 for pair in sample for name in pair):
                summary[key]["overlap_pairs"] = sample
        if phase_data.get("unresolved_hulls"):
            summary[key]["unresolved_hull_count"] = len(phase_data["unresolved_hulls"])
        if phase_data.get("omitted_features"):
            summary[key]["omitted_features"] = phase_data["omitted_features"]
        if not parts:
            for key_name in ("hull_overlaps", "copper_flags", "keepout_intersections", "overhangs"):
                summary[key][key_name] = None
    result["guidance"] = {
        "distance_mm": {
            "unit": "mm",
            "basis": "pad_centers_xy",
            "preferred_direction": "lower_for_local_bypass",
            "scope": "XY pad centers only. Check both terminals, vias and return copper.",
        },
        "crossing_count": {
            "unit": "count",
            "basis": "selected_segments_xy",
            "preferred_direction": "lower",
            "scope": "Interior crossings of specified XY segments, not routed via counts.",
        },
        "hull_gap_mm": {
            "unit": "mm",
            "basis": "same_face_convex_hulls",
            "preferred_direction": "meet_constraints",
            "scope": "Same-face convex envelopes approximate space. Check assembly clearances.",
        },
        "copper_flags": {
            "unit": "count",
            "basis": threshold,
            "preferred_direction": "review",
            "scope": "Foreign or unassigned copper. Scalar screening cannot replace pair rules.",
        },
        "projected_gap_mm": {
            "unit": "mm",
            "basis": "projected_land_shapes",
            "preferred_direction": "meet_constraints",
            "scope": "Zero XY separation across different layers does not prove contact.",
        },
        "contacts": {
            "basis": "saved_copper_intersection",
            "preferred_direction": "review",
            "scope": "Check detached branches and keepout types. Reroute, repour and run "
            "native DRC before a new physical solve.",
        },
        "copper_path": {
            "unit": "mm",
            "basis": "saved_copper_graph",
            "preferred_direction": "lower_for_local_bypass",
            "scope": "Sparse length is an upper bound. Solve DC separately at fixed ports.",
        },
    }
    return result


def _part_change(a, b):
    if a["refdes"] != b["refdes"]:
        raise ValueError("The references must be identical between revisions.")
    x, y = a["xy_mm"]
    u, v = b["xy_mm"]
    turn = (b["angle_deg"] - a["angle_deg"]) % 360
    return dict(
        refdes=a["refdes"],
        dx_mm=round(u - x, 6),
        dy_mm=round(v - y, 6),
        rotate_deg=round(turn - 360 if turn > 180 else turn, 6),
        layer_changed=a["layer"] != b["layer"],
        footprint_changed=a["footprint"] != b["footprint"],
        contact_count=b["same_net_contacts"]["count"] - a["same_net_contacts"]["count"],
    )


def _path_change(a, b):
    if a["status"] != "found" or b["status"] != "found":
        return {"baseline": a["status"], "after": b["status"], "length_mm": None}
    return dict(
        length_mm=round(b["length_mm"] - a["length_mm"], 6),
        layer_changes=b["layer_changes"] - a["layer_changes"],
        sparse=a["sparse"] or b["sparse"],
    )


def compare_geometry(before: dict, after: dict) -> dict:
    """Compare measurements of saved boards, without treating trace indices as durable IDs."""
    if any(s["evaluation_kind"] != "saved_geometry" for s in (before, after)):
        raise ValueError("Use saved boards without trial moves for a geometry comparison.")
    a, b = before["baseline"], after["baseline"]
    delta = {}
    if "pairs" in a:
        delta.update(_pair_changes(a, b))
        if "copper_path" in a["pairs"][0]:
            delta["copper_path"] = [
                _path_change(x["copper_path"], y["copper_path"])
                for x, y in zip(a["pairs"], b["pairs"], strict=True)
            ]
    if "components" in a:
        delta["components"] = [
            _part_change(x, y) for x, y in zip(a["components"], b["components"], strict=True)
        ]
    conditions = dict(before["conditions"], copper_basis="each_saved_board")
    conditions.pop("frozen_copper")
    for key in ("clearance_mm", "clearance_source"):
        if conditions[key] != after["conditions"][key]:
            conditions["after_" + key] = after["conditions"][key]
    summary = dict(before["summary"], after=after["summary"]["baseline"])
    return dict(
        evaluation_kind="saved_geometry_comparison",
        conditions=conditions,
        summary=summary,
        baseline=a,
        after=b,
        delta=delta,
        after_board_counts={k: v for k, v in after["summary"].items() if k != "baseline"},
        parse_warnings=before["parse_warnings"],
        after_parse_warnings=after["parse_warnings"],
        guidance={
            **before["guidance"],
            "delta": "After minus baseline. Rotation is the shortest signed angle difference. "
            "Contact counts do not establish trace identity across saved boards.",
        },
    )
