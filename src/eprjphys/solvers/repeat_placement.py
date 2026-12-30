"""Repeat an explicitly paired group in board coordinates without editing the board."""

from __future__ import annotations

import math
import re

import shapely as sh

from eprjphys.core.net_classification import (
    is_ground_like_net,
    is_power_or_supply_net,
    is_unassigned_net_name,
)
from eprjphys.core.pcb_geometry import canonical_layer, pad_drill_polygon

from .board_neighborhood import board_neighborhood
from .pad_probes import MAX_PARTS, fields, items, label, number
from .placement_geometry import Motion
from .placement_scene import NeighborhoodIndex

_TOL = 1e-6
_NC = re.compile(r"(?:N\.?C\.?|NO[_ -]?CONNECT)(?:[_ -]?\d+)?", re.I)


def _between(a, b):
    return Motion(
        (a.x_mm, a.y_mm), b.x_mm - a.x_mm, b.y_mm - a.y_mm, (b.angle_deg - a.angle_deg) % 360
    )


def _net_role(board, net):
    info = board.nets.get(net)
    if (info and info.is_ground) or is_ground_like_net(net):
        return "ground"
    if (info and info.is_power) or is_power_or_supply_net(net):
        return "power"
    return "signal"


def _pins(index, part):
    pins = {}
    for p in index.by_ref[part.refdes]:
        if not p.pin.strip() or index.pad(label(p)) is not p or not p.is_conductive:
            raise ValueError(f"unresolved_pad {label(p)}")
        pins[p.pin] = p
    if not pins:
        raise ValueError(f"no_physical_pins {part.refdes}")
    return pins


def _same_land(scene, motion, a, b):
    first, second = scene.lands[id(a)], scene.lands[id(b)]
    if first.layers != second.layers or a.plated != b.plated:
        return False
    if math.dist(motion.center(a), (b.x_mm, b.y_mm)) > _TOL:
        return False
    for src, dst in ((first.shape, second.shape), (pad_drill_polygon(a), pad_drill_polygon(b))):
        if src is None or dst is None:
            if src is not dst:
                return False
            continue
        projected = motion.apply(src)
        if not projected.buffer(_TOL).covers(dst) or not dst.buffer(_TOL).covers(projected):
            return False
    return True


def _unmapped(net):
    return is_unassigned_net_name(net) or bool(_NC.fullmatch(net.rsplit("/", 1)[-1].strip()))


def _same_device(a, b):
    identifiers = ("model", "supplier_part")
    return (
        any(a.attributes.get(key, "").strip() for key in identifiers)
        and all(
            a.attributes.get(key) == b.attributes.get(key)
            for key in (*identifiers, "manufacturer", "part_name")
        )
        and a.value == b.value
        and a.part_class == b.part_class
        and a.pin_functions == b.pin_functions
        and a.pin_types == b.pin_types
    )


def _match(index, pairs, unmapped):
    forward, reverse = {}, {}
    for a, b in pairs:
        if a.dnp or b.dnp:
            return f"dnp {a.refdes} {b.refdes}"
        if not (a.footprint or a.footprint_name).strip():
            raise ValueError(f"missing_footprint {a.refdes}")
        if (a.footprint or a.footprint_name) != (b.footprint or b.footprint_name):
            return f"footprint_mismatch {a.refdes} {b.refdes}"
        source, target = _pins(index, a), _pins(index, b)
        if source.keys() != target.keys():
            return f"pin_mismatch {a.refdes} {b.refdes}"
        motion = _between(a, b)
        isolated = []
        for pin in sorted(source):
            p, q = source[pin], target[pin]
            if not _same_land(index.scene, motion, p, q):
                return f"land_mismatch {label(p)} {label(q)}"
            if _unmapped(p.net) or _unmapped(q.net):
                # Empty copper is not proof of a no-connect. Keep both physical
                # lands, but never use either as an electrical correspondence.
                function = a.pin_functions.get(pin, "").strip()
                kind = a.pin_types.get(pin, "").strip()
                if (
                    not _same_device(a, b)
                    or not (p.net == q.net == "" or (_NC.fullmatch(p.net) and _NC.fullmatch(q.net)))
                    or (function and not _NC.fullmatch(function))
                    or (kind and not _NC.fullmatch(kind))
                    or any(
                        cp.net and cp.net != pad.net for pad in (p, q) for cp in pad.copper_polygons
                    )
                ):
                    raise ValueError(f"unassigned_net {label(p)} {label(q)}")
                isolated.append([label(p), label(q)])
                continue
            if _net_role(index.board, p.net) != _net_role(index.board, q.net):
                return f"net_role_mismatch {label(p)} {label(q)}"
            if (
                forward.setdefault(p.net, q.net) != q.net
                or reverse.setdefault(q.net, p.net) != p.net
            ):
                return f"net_mapping_conflict {label(p)} {label(q)}"
        if isolated:
            if len({p.net for p in source.values() if not _unmapped(p.net)}) < 2:
                raise ValueError(f"insufficient_assigned_pins {a.refdes} {b.refdes}")
            unmapped.extend(isolated)
    return None


def _violations(rows, gap):
    for row in rows:
        ref, edge = row["refdes"], row["edge"]
        if edge["status"] != "inside":
            yield f"overhang {ref}"
        elif edge["gap_mm"] < gap:
            yield f"edge_gap {ref}"
        if row["hull_overlaps"]:
            yield f"hull_overlap {ref}"
        elif any(n["gap_mm"] < gap for n in row["neighbors"]["items"]):
            yield f"body_gap {ref}"
        if row["keepout_intersections"]["count"]:
            yield f"keepout {ref}"
        if row["copper_flags"]["count"]:
            yield f"copper_conflict {ref}"


def _evaluate(index, roles, gap, placement, unmapped):
    board = index.board
    pairs = [(index.part(a), index.part(b)) for a, b in roles]
    anchor, target = pairs[0]
    refs = [part.refdes for pair in pairs for part in pair]
    if len(set(refs)) != len(refs):
        return "blocked", ["repeated_reference"], []
    faces = {canonical_layer(index.parts[r].layer, board=board) for r in refs}
    if not faces <= {"Top Layer", "Bottom Layer"}:
        return "unknown", ["unknown_face"], []
    if len(faces) != 1:
        return "blocked", ["different_faces"], []
    if index.duplicates or index.scene.unresolved:
        return "unknown", ["unresolved_hulls"], []
    if index.scene.omitted or len(index.lands) != len(board.pads):
        return "unknown", ["incomplete_geometry"], []
    if index.scene.outline is None or any(
        re.search(r"outline|edge\.cuts|boundary", warning, re.I) for warning in board.parse_warnings
    ):
        return "unknown", ["board_outline"], []
    if reason := _match(index, pairs, unmapped):
        return "blocked", [reason], []

    transform = _between(anchor, target)
    moves, poses = [], []
    for a, b in pairs[1:]:
        x, y = (round(v, 9) for v in transform.center(a))
        angle = round((a.angle_deg + transform.degrees) % 360, 9) % 360
        if (
            math.dist((x, y), (b.x_mm, b.y_mm)) <= _TOL
            and abs(math.remainder(angle - b.angle_deg, 360)) <= _TOL
        ):
            continue
        metadata = placement.get(b.refdes, {})
        if metadata.get("locked") is True:
            return "blocked", [f"locked {b.refdes}"], []
        if metadata.get("locked") is not False:
            return "unknown", [f"lock_state {b.refdes}"], []
        if (
            metadata.get("anchor", (b.x_mm, b.y_mm)) != (b.x_mm, b.y_mm)
            or metadata.get("angle", b.angle_deg) != b.angle_deg
        ):
            return "unknown", [f"stale_placement {b.refdes}"], []
        moves.append(dict(ref=b.refdes, x_mm=x, y_mm=y, angle_deg=angle))
        poses.append(dict(refdes=b.refdes, pose_mm=[x, y, angle]))

    clearance = board.design_rules.min_clearance_mm if board.design_rules else None
    report = board_neighborhood(
        index, refs=refs, moves=poses, radius_mm=gap, clearance_mm=max(gap, clearance or 0)
    )
    # Validate the saved source independently. A proposal cannot fix a bad template.
    sources = {a.refdes for a, _ in pairs}
    saved = report["baseline"]["components"]
    reasons = list(_violations((r for r in saved if r["refdes"] in sources), gap))
    if moves:
        moving = {m["ref"] for m in moves}
        for row in saved:
            # Existing foreign/unassigned metal under the pad is also routed copper.
            touches = any(f["gap_mm"] == 0 for f in row["copper_flags"]["items"])
            if row["refdes"] in moving and (touches or row["same_net_contacts"]["count"]):
                reasons.append(f"routed {row['refdes']}")
        if report["delta"]["lost_contacts"]:
            reasons.append("lost_contact")
        if report["delta"]["new_contacts"]:
            reasons.append("new_contact")
    final = report.get("preview", report["baseline"])["components"]
    reasons.extend(_violations(final, gap))
    if unmapped:
        # A literal "NC" label can still be a named net in the saved copper.
        names = {name for pair in unmapped for name in pair if index.pad(name).net}
        owners = {index.pad(name).refdes for name in names}
        for row in (*saved, *final):
            contacts = row["same_net_contacts"]
            if row["refdes"] in owners and (
                contacts["omitted"] or any(hit["pad"] in names for hit in contacts["items"])
            ):
                reasons.append(f"unverified_nc_contact {row['refdes']}")
    if reasons:
        return "blocked", list(dict.fromkeys(reasons)), []
    return "candidate" if moves else "unchanged", [], moves


def repeat_placement(board, recipe, *, placement: dict) -> dict:
    """First pair fixes the transform. Any unresolved or unsafe role vetoes the full group."""
    fields(recipe, "recipe", {"kind", "roles"}, ("gap_mm",))
    roles = items(recipe["roles"], "roles", MAX_PARTS // 2)
    if (
        recipe["kind"] != "repeat-placement"
        or len(roles) < 2
        or any(not isinstance(pair, list) or len(pair) != 2 for pair in roles)
    ):
        raise ValueError("repeat-placement requires an anchor pair and at least one role pair.")
    gap = number(recipe.get("gap_mm", 0), "gap_mm", 0, 100)
    unmapped = []
    try:
        status, reasons, moves = _evaluate(
            NeighborhoodIndex(board), roles, gap, placement, unmapped
        )
    except (ValueError, sh.errors.GEOSException) as exc:
        status, reasons, moves = "unknown", [str(exc)], []
    result = dict(
        status=status,
        reasons=reasons,
        moves=moves,
        roles=roles,
        gap_mm=gap,
        scope="Same-face XY, approximate footprint hulls and frozen copper. Native DRC not run.",
    )
    if unmapped:
        result["unmapped_pin_pairs"] = unmapped
        result["scope"] += (
            " Unmapped lands remain obstacles. Verify each pin against the schematic and datasheet."
        )
    return result
