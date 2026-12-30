"""Check caller-specified board-coordinate transforms against a second saved PCB."""

from __future__ import annotations

import math

from eprjphys.core.pcb_geometry import canonical_layer

from .pad_probes import PadIndex
from .placement_geometry import Motion, project
from .placement_scene import part_row


def _offset(expected, observed):
    dx, dy = (round(b - a, 6) for a, b in zip(expected, observed, strict=True))
    return [dx, dy], round(math.hypot(dx, dy), 6)


def _land(index, ref, pin):
    name = f"{ref}.{pin}"
    if not index.raw_counts[name]:
        return None, "missing"
    if index.raw_counts[name] != 1:
        return None, "ambiguous"
    pad = index.by_label.get(name)
    if not pin or pad is None or pad.refdes != ref or pad.pin != pin:
        return None, "unresolved"
    return pad, "resolved"


def _check_lands(before, after, planned, ref, pins):
    exceptions = []
    compared = nets = layers = 0
    worst = None
    for pin in sorted(pins):
        p, old = _land(before, ref, pin)
        q, new = _land(after, ref, pin)
        name = f"{ref}.{pin}"
        if p is None or q is None:
            exceptions.append(dict(pad=name, baseline=old, after=new))
            continue
        compared += 1
        expected, actual = project(p, planned), project(q, {})
        dxy, distance = _offset(expected, actual)
        worst = max(worst or 0.0, distance)
        changed = {}
        if p.net != q.net:
            changed.update(baseline_net=p.net, after_net=q.net)
            nets += 1
        if canonical_layer(p.layer, board=before.board) != canonical_layer(
            q.layer, board=after.board
        ):
            changed.update(baseline_layer=p.layer, after_layer=q.layer)
            layers += 1
        if distance or changed:
            exceptions.append(
                dict(pad=name, expected_xy_mm=expected, after_xy_mm=actual, dxy_mm=dxy, **changed)
            )
    return dict(
        compared_pads=compared,
        unresolved_pads=len(pins) - compared,
        max_pad_error_mm=worst,
        changed_pad_nets=nets,
        changed_pad_layers=layers,
        pad_exceptions=exceptions,
    )


def check_poses(
    before: PadIndex,
    after: PadIndex,
    planned: dict[str, Motion],
    comparison: dict,
) -> dict:
    """Attach residuals only. The existing measurements and deltas stay on saved copper."""
    pins = {ref: set() for ref in planned}
    for index in (before, after):
        for pad in index.board.pads:
            if pad.refdes in pins:
                pins[pad.refdes].add(pad.pin)
    parts = []
    for ref in planned:
        expected = part_row(before.part(ref), planned)
        actual = part_row(after.part(ref), {})
        dxy, gap = _offset(expected["xy_mm"], actual["xy_mm"])
        turn = (actual["angle_deg"] - expected["angle_deg"]) % 360
        parts.append(
            dict(
                refdes=ref,
                expected_xy_mm=expected["xy_mm"],
                after_xy_mm=actual["xy_mm"],
                dxy_mm=dxy,
                anchor_error_mm=gap,
                expected_angle_deg=expected["angle_deg"],
                after_angle_deg=actual["angle_deg"],
                angle_error_deg=round(turn - 360 if turn > 180 else turn, 6),
                layer_changed=canonical_layer(actual["layer"], board=after.board)
                != canonical_layer(expected["layer"], board=before.board),
                footprint_changed=actual["footprint"] != expected["footprint"],
                **_check_lands(before, after, planned, ref, pins[ref]),
            )
        )
    summary = dict(
        requested=len(parts),
        max_anchor_error_mm=max(p["anchor_error_mm"] for p in parts),
        max_abs_angle_error_deg=max(abs(p["angle_error_deg"]) for p in parts),
        max_pad_error_mm=max(
            (p["max_pad_error_mm"] for p in parts if p["compared_pads"]), default=None
        ),
        parts_without_pad_comparison=sum(p["compared_pads"] == 0 for p in parts),
    )
    for key in (
        "compared_pads",
        "unresolved_pads",
        "changed_pad_nets",
        "changed_pad_layers",
        "layer_changed",
        "footprint_changed",
    ):
        summary[key] = sum(p[key] for p in parts)
    check = dict(basis="after_minus_requested", parts=parts)
    if pairs := comparison["after"].get("pairs"):
        # Also catch a moved far endpoint, even when the requested anchor is exact.
        distances = []
        for row in pairs:
            a = project(before.pad(row["from_pad"]), planned)
            b = project(before.pad(row["to_pad"]), planned)
            expected_mm = round(math.dist(a, b), 6)
            distances.append(
                dict(
                    from_pad=row["from_pad"],
                    to_pad=row["to_pad"],
                    expected_mm=expected_mm,
                    after_mm=row["distance_mm"],
                    error_mm=round(row["distance_mm"] - expected_mm, 6),
                )
            )
        check["pairs"] = distances
        summary["max_abs_pair_error_mm"] = max(abs(v["error_mm"]) for v in distances)

    comparison["summary"]["pose_check"] = summary
    comparison["pose_check"] = check
    comparison["guidance"]["pose_check"] = (
        "Saved after minus requested. Board XY and pad centers rounded to 1e-6 mm. "
        "Check side, footprint and missing lands separately. No assembly tolerance applied. "
        "Delta and copper paths still compare only the saved boards."
    )
    return comparison
