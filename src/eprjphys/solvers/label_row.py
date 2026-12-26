"""Read-only silkscreen anchor checks in board coordinates on either face."""

from itertools import pairwise
from math import isfinite

from eprjphys.core.net_classification import is_unassigned_net_name

from .layout_model import LayoutContext
from .pad_probes import MAX_PAIRS, PadIndex, fields, items, label


def _bounds(values):
    if len(items(values, "bounds_mm", 4)) != 4 or any(
        type(v) not in (int, float) or not isfinite(v) for v in values
    ):
        raise ValueError("bounds_mm requires four finite coordinates.")
    left, bottom, right, top = values
    if left >= right or bottom >= top:
        raise ValueError("Expected increasing bounds_mm [xmin, ymin, xmax, ymax].")
    return left, bottom, right, top


def _row_pads(index, ctx, pins, labels, allow_nc):
    pads = [index.pad(name) for name in pins]
    ref = pads[0].refdes
    if len(set(pins)) != len(pins) or any(p.refdes != ref for p in pads):
        raise ValueError("Expected distinct pins on one component.")
    if index.part(ref).dnp or ref not in ctx.parts:
        raise ValueError(f"Expected a fitted component for {ref}.")
    for p, expected in zip(pads, labels, strict=True):
        if not p.is_conductive or not isfinite(p.x_mm) or not isfinite(p.y_mm):
            raise ValueError(f"Expected a physical copper land for {label(p)}.")
        if allow_nc and expected == "NC":
            # Only a literal empty board net qualifies. Named or synthetic
            # unassigned nets cannot establish the intent of a printed NC.
            if p.net != "":
                raise ValueError(f"Expected an empty net for NC label on {label(p)}.")
        elif is_unassigned_net_name(p.net):
            raise ValueError(f"Expected an assigned physical land for {label(p)}.")
    return pads


def check_label_row(index: PadIndex, ctx: LayoutContext, recipe: dict) -> dict:
    """Compare declared pin/text pairs to the ordered anchors in one explicit window."""
    fields(
        recipe,
        "label-row",
        {"kind", "layer", "axis", "bounds_mm", "pins", "labels"},
        ("allow_nc_labels",),
    )
    allow_nc = recipe.get("allow_nc_labels", False)
    if type(allow_nc) is not bool:
        raise ValueError("allow_nc_labels must be a boolean.")
    axis, layer = recipe["axis"], recipe["layer"]
    if recipe["kind"] != "label-row" or axis not in ("x", "-x", "y", "-y"):
        raise ValueError("A label-row requires axis x, -x, y or -y.")
    if not isinstance(layer, str) or not layer.strip():
        raise ValueError("Expected a silkscreen layer name.")
    left, bottom, right, top = _bounds(recipe["bounds_mm"])
    pins = items(recipe["pins"], "pins", MAX_PAIRS)
    labels = items(recipe["labels"], "labels", MAX_PAIRS)
    if (
        len(pins) < 2
        or len(labels) != len(pins)
        or any(not isinstance(s, str) or not s.strip() for s in labels)
    ):
        raise ValueError("Expected at least two pins and one exact label per pin.")
    pads = _row_pads(index, ctx, pins, labels, allow_nc)

    def position(point):
        coordinate = point.x_mm if axis.endswith("x") else point.y_mm
        # Suppress rotation roundoff in projected ties and midpoint comparisons.
        return round(-coordinate if axis.startswith("-") else coordinate, 9)

    texts = sorted(
        (
            t
            for t in index.board.silkscreen_texts
            if t.layer == layer and left <= t.x_mm <= right and bottom <= t.y_mm <= top
        ),
        key=position,
    )
    metrics = dict(
        count_error=abs(len(texts) - len(pads)),
        text_mismatches=None,
        pin_order_errors=None,
        row_errors=None,
        max_axis_offset_mm=None,
    )
    case = dict(
        case="label-row",
        links=list(zip(pins, labels, strict=True)),
        nets=[p.net for p in pads],
        unassigned_pins_for_review=[label(p) for p in pads if p.net == ""],
        audit_args=[],
        layer=layer,
        axis=axis,
        bounds_mm=recipe["bounds_mm"],
        anchor_count=len(texts),
        rows=[],
        metrics=metrics,
        status="unresolved",
        scope="Board-axis anchors only. Verify pin functions, glyph visibility, orientation, "
        "clearances and assembly separately. An empty net does not establish electrical NC.",
    )
    if metrics["count_error"]:
        return dict(case, reason="anchor_count_mismatch")
    if len(set(map(position, texts))) != len(texts):
        return dict(case, reason="ambiguous_anchor_axis")
    ordered = sorted(pads, key=position)
    coordinates = list(map(position, ordered))
    if len(set(coordinates)) != len(pads):
        return dict(case, reason="ambiguous_pin_axis")

    # Midpoints delimit each pin's interval. Extend the two outer intervals by
    # half their adjacent pitch so a distant anchor cannot belong to an end pin.
    edges = [round((a + b) / 2, 10) for a, b in pairwise(coordinates)]
    edges.insert(0, round(2 * coordinates[0] - edges[0], 10))
    edges.append(round(2 * coordinates[-1] - edges[-1], 10))
    rows = case["rows"]
    for pad, expected, text, physical in zip(pads, labels, texts, ordered, strict=True):
        at = position(text)
        owner = next(
            (
                label(p)
                for p, (lo, hi) in zip(ordered, pairwise(edges), strict=True)
                if lo < at < hi
            ),
            None,
        )
        rows.append(
            dict(
                pin=label(pad),
                net=pad.net,
                unassigned_for_review=pad.net == "",
                expected=expected,
                actual=text.text,
                pad_mm=[pad.x_mm, pad.y_mm],
                anchor_mm=[text.x_mm, text.y_mm],
                axis_offset_mm=round(at - position(pad), 9),
                pin_at_rank=label(physical),
                row_owner=owner,
                text_matches=text.text == expected,
                pin_order_matches=physical is pad,
                row_matches=owner == label(pad),
            )
        )
    metrics.update(
        text_mismatches=sum(not r["text_matches"] for r in rows),
        pin_order_errors=sum(not r["pin_order_matches"] for r in rows),
        row_errors=sum(not r["row_matches"] for r in rows),
        max_axis_offset_mm=max(abs(r["axis_offset_mm"]) for r in rows),
    )
    mismatch = metrics["text_mismatches"] or metrics["pin_order_errors"] or metrics["row_errors"]
    case["status"] = "mismatch" if mismatch else "aligned_review"
    return case
