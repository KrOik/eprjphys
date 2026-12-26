"""Read-only quarter turns of a two-terminal footprint at a common anchor."""

from __future__ import annotations

import math

from eprjphys.core.ir import BoardGeometry
from eprjphys.core.net_classification import are_same_assigned_net, is_unassigned_net_name

from .board_neighborhood import board_neighborhood
from .pad_probes import label, number
from .placement_geometry import project
from .placement_scene import NeighborhoodIndex


def _resolve(index, ref, pairs):
    pads = sorted((p for p in index.board.pads if p.refdes == ref), key=label)
    if len(pads) != 2:
        raise ValueError("Select a two-terminal component with exactly two pad records.")
    for p in pads:
        if index.pad(label(p)) is not p or not p.is_conductive:
            raise ValueError(f"Expected a physical conductive pad for {label(p)}.")
    if project(pads[0], {}) == project(pads[1], {}):
        raise ValueError("The two terminals must have distinct physical centers.")

    manual = {}
    for a, b in index.pairs([] if pairs is None else pairs):
        if a.refdes != ref or b.refdes == ref or not b.is_conductive:
            raise ValueError(f"Pairs must run from {ref} to an external conductive pad.")
        if not are_same_assigned_net(a.net, b.net):
            raise ValueError("Each pair must share the same assigned net.")
        if label(a) in manual:
            raise ValueError(f"Specify only one target for {label(a)}.")
        manual[label(a)] = label(b)

    rows = []
    for p in pads:
        # Include unresolved records in the count. A missing footprint does not
        # turn a multidrop net into a unique connection.
        peers = sorted(
            label(q)
            for q in index.board.pads
            if q.refdes != ref and are_same_assigned_net(q.net, p.net)
        )
        name = label(p)
        target = manual.get(name)
        if target:
            status = "explicit"
        elif is_unassigned_net_name(p.net):
            status = "unassigned"
        elif len(peers) != 1:
            status = "ambiguous" if peers else "missing"
        else:
            try:
                peer = index.pad(peers[0])
            except ValueError:
                peer = None
            status = "unresolved"
            if peer and peer.is_conductive:
                status, target = "unique", peers[0]
        rows.append(
            dict(
                from_pad=name,
                net=p.net,
                to_pad=target,
                status=status,
                candidate_count=len(peers),
                candidates=peers[:12],
            )
        )
    return rows


def _direction(link, other):
    start, end = link["from_xy_mm"], link["to_xy_mm"]
    pitch = math.dist(start, other)
    # Positive projection leaves the footprint. Bound the inward projection
    # to the span of the component so a distant peer cannot inflate the cost.
    outward = (
        math.fsum((a - b) * (c - a) for a, b, c in zip(start, other, end, strict=True)) / pitch
    )
    link.update(
        facing="toward" if outward > 1e-6 else "away" if outward < -1e-6 else "sideways",
        backtrack_mm=round(min(pitch, max(0.0, -outward)), 6),
    )


def _trial(index, ref, pairs, turn, locked, gap, center):
    original = index.part(ref)
    moves = []
    if center != [original.x_mm, original.y_mm] or turn:
        angle = (original.angle_deg + turn) % 360
        moves = [dict(refdes=ref, pose_mm=[*center, angle])]
    report = board_neighborhood(
        index, refs=[ref], pairs=pairs, moves=moves, radius_mm=gap, clearance_mm=gap or None
    )
    state = report.get("preview", report["baseline"])
    part = state["components"][0]
    edge = part["edge"]
    links = state.get("pairs", [])
    pads = {p["pad"]: p["xy_mm"] for p in part["pads"]}
    for link in links:
        _direction(link, next(xy for k, xy in pads.items() if k != link["from_pad"]))
    lost = report.get("delta", {}).get("lost_contacts", [])
    added = report.get("delta", {}).get("new_contacts", [])
    blockers = []
    if moves and locked:
        blockers.append("locked")
    if edge["status"] == "overhang":
        blockers.append("overhang")
    elif edge.get("gap_mm") is not None and edge["gap_mm"] < gap:
        blockers.append("edge_gap")
    if part["hull_overlaps"]:
        blockers.append("hull_overlap")
    elif any(n["gap_mm"] < gap for n in part["neighbors"]["items"]):
        blockers.append("body_gap")
    if part["placement_prohibitions"]:
        blockers.append("keepout")
    if part["copper_flags"]["count"]:
        blockers.append("copper_conflict")
    if lost:
        blockers.append("lost_contact")
    return dict(
        rotate_deg=turn,
        angle_deg=part["angle_deg"],
        pads=pads,
        length_mm=state.get("total_distance_mm"),
        backtrack_mm=round(math.fsum(v["backtrack_mm"] for v in links), 6) if links else None,
        crossings=state.get("crossing_count"),
        links=links,
        blockers=blockers,
        edge=edge,
        neighbors=part["neighbors"],
        hull_overlaps=part["hull_overlaps"],
        keepouts=part["keepout_intersections"],
        copper_flags=part["copper_flags"],
        same_net_contacts=part["same_net_contacts"],
        lost_contacts=lost,
        new_contacts=added,
    )


def analyze_placement_options(
    board: BoardGeometry,
    *,
    ref: str,
    pairs: list[dict] | None = None,
    placement: dict | None = None,
    gap_mm: float = 0.0,
    center_mm: tuple[float, float] | list[float] | None = None,
) -> dict:
    """Compare fixed-anchor orientations with identical endpoints and frozen copper."""
    gap = number(gap_mm, "gap_mm", 0, 100)
    index = NeighborhoodIndex(board)
    part = index.part(ref)
    center = [part.x_mm, part.y_mm]
    if center_mm is not None:
        if not isinstance(center_mm, (tuple, list)) or len(center_mm) != 2:
            raise ValueError("center_mm requires [X, Y] in board millimeters.")
        center = [number(v, "center_mm", -1e5, 1e5) for v in center_mm]
    endpoints = _resolve(index, ref, pairs)
    fixed = [dict(from_pad=e["from_pad"], to_pad=e["to_pad"]) for e in endpoints if e["to_pad"]]
    locked = (placement or {}).get(ref, {}).get("locked")
    if locked is not None and type(locked) is not bool:
        raise ValueError("Expected a boolean or unknown lock state.")
    options = [_trial(index, ref, fixed, turn, locked, gap, center) for turn in (0, 90, 180, 270)]
    unknowns = ["exact_body_clearance", "routability"]
    if locked is None:
        unknowns.append("lock_state")
    if index.scene.outline is None:
        unknowns.append("board_outline")
    if index.scene.unresolved or index.duplicates:
        unknowns.append("neighbor_hulls")
    if index.scene.omitted or len(index.lands) != len(board.pads):
        unknowns.append("incomplete_geometry")
    if len(fixed) < 2:
        unknowns.append("endpoints")
    candidates = [o for o in options if not o["blockers"]]
    suggestion = None
    if locked or not candidates:
        status = "blocked"
    elif len(fixed) < 2:
        status = "unresolved"
    else:
        status = "review"
        best = min(candidates, key=lambda o: (o["crossings"], o["backtrack_mm"], o["length_mm"]))
        suggestion = best["rotate_deg"]
    return dict(
        ref=ref,
        center_xy_mm=[round(v, 6) for v in center],
        saved_center_xy_mm=project(part, {}),
        layer=part.layer,
        locked=locked,
        status=status,
        suggested_rotate_deg=suggestion,
        endpoints=endpoints,
        options=options,
        unknowns=unknowns,
        gap_mm=gap,
        guidance=(
            "Read-only CCW increments at one anchor (+Y up). Compare only resolved pairs. "
            "Rank unblocked poses by straight XY crossings, inward projection capped at pad pitch, "
            "then center distance. Hulls use lands and available footprint graphics. "
            "Copper stays fixed. Check locks, body clearance, routing and native DRC separately."
        ),
    )
