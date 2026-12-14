"""Non-destructive, in-memory "what-if" application of additive patches.

`apply_patches_to_geometry` clones a `BoardGeometry`, applies each `AdditivePatch` to the
clone, and reports exactly which patches landed. The caller's board is never mutated,
so solvers can be re-run on the patched clone for before/after comparisons without
touching the EDA project on disk.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from eprjphys.core.capacitor_derating import capacitor_properties
from eprjphys.core.ir import BoardGeometry, Point2D, TraceSegment, Via
from eprjphys.patching.corridor import Scene
from eprjphys.patching.gate import invalidated_models_for_patch
from eprjphys.patching.line_edits import is_line_plan, parse_routes
from eprjphys.patching.models import AdditivePatch, PatchKind

DEFAULT_VIA_DRILL_MM = 0.3
DEFAULT_VIA_PAD_MM = 0.6
DUPLICATE_VIA_TOL_MM = 0.05
# Endpoint tolerance when matching `start_mm`/`end_mm` to an existing segment.
_ENDPOINT_MATCH_TOL_MM = 0.05

_VIA_KINDS: frozenset[PatchKind] = frozenset(
    {
        PatchKind.ADD_CURRENT_VIA,
        PatchKind.ADD_THERMAL_VIA,
        PatchKind.ADD_STITCHING_VIA,
        PatchKind.ADD_PAD_VIA,
    }
)


@dataclass(frozen=True, slots=True)
class VirtualPatchSummary:
    """Outcome of a virtual patch run: which patches applied and what they changed."""

    applied_patch_ids: tuple[str, ...]
    skipped_patches: tuple[tuple[str, str], ...]  # (patch_id, reason)
    added_vias: int
    widened_traces: int
    invalidated_models: tuple[str, ...]
    added_stub_segments: int = 0
    added_route_segments: int = 0
    added_straps: int = 0


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _as_point(value: Any) -> Point2D | None:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    x = _as_float(value[0])
    y = _as_float(value[1])
    if x is None or y is None:
        return None
    return (x, y)


def _point_segment_distance(p: Point2D, a: Point2D, b: Point2D) -> float:
    ax, ay = a
    dx = b[0] - ax
    dy = b[1] - ay
    seg_len2 = dx * dx + dy * dy
    if seg_len2 <= 1.0e-18:
        return math.hypot(p[0] - ax, p[1] - ay)
    t = max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / seg_len2))
    return math.hypot(p[0] - (ax + t * dx), p[1] - (ay + t * dy))


def _endpoint_mismatch(seg: TraceSegment, start: Point2D, end: Point2D) -> float:
    """Return the worst endpoint distance, accepting either segment direction."""
    fwd = max(math.dist(seg.start_mm, start), math.dist(seg.end_mm, end))
    rev = max(math.dist(seg.start_mm, end), math.dist(seg.end_mm, start))
    return min(fwd, rev)


def _find_trace_index(
    traces: Sequence[TraceSegment],
    net: str,
    layer: str,
    params: Mapping[str, Any],
) -> int | None:
    candidates = [i for i, t in enumerate(traces) if t.net == net and t.layer == layer]
    if not candidates:
        return None

    start = _as_point(params.get("start_mm"))
    end = _as_point(params.get("end_mm"))
    if start is not None and end is not None:
        best = min(candidates, key=lambda i: (_endpoint_mismatch(traces[i], start, end), i))
        if _endpoint_mismatch(traces[best], start, end) <= _ENDPOINT_MATCH_TOL_MM:
            return best

    x = _as_float(params.get("x_mm"))
    y = _as_float(params.get("y_mm"))
    probe: Point2D | None = (x, y) if x is not None and y is not None else None
    if probe is None and start is not None and end is not None:
        # Endpoints given but no exact match: fall back to the segment nearest the midpoint.
        probe = (0.5 * (start[0] + end[0]), 0.5 * (start[1] + end[1]))
    if probe is None:
        return None
    pt = probe
    return min(
        candidates,
        key=lambda i: (_point_segment_distance(pt, traces[i].start_mm, traces[i].end_mm), i),
    )


def _resolve_via_layers(
    patch: AdditivePatch,
    copper_names: Sequence[str],
) -> tuple[str, str] | None:
    start = patch.params.get("start_layer")
    end = patch.params.get("end_layer")
    if isinstance(start, str) and start and isinstance(end, str) and end:
        return start, end
    if "->" in patch.layer:
        lhs, rhs = (part.strip() for part in patch.layer.split("->", 1))
        if lhs and rhs:
            return lhs, rhs
    if len(copper_names) >= 2:
        return copper_names[0], copper_names[-1]
    if len(copper_names) == 1:
        return copper_names[0], copper_names[0]
    return None


def _apply_widen_trace(board: BoardGeometry, patch: AdditivePatch) -> str | None:
    params = patch.params
    new_width: float | None = None
    for key in ("new_width_mm", "target_width_mm", "width_mm"):
        if key in params:
            new_width = _as_float(params[key])
            break
    if new_width is None or new_width <= 0.0:
        return "invalid_width"

    raw_segments = params.get("segments_mm")
    if isinstance(raw_segments, (list, tuple)) and len(raw_segments) > 1:
        matched_indices: list[int] = []
        seen: set[int] = set()
        for seg in raw_segments:
            if not isinstance(seg, (list, tuple)) or len(seg) < 2:
                continue
            seg_params = {"start_mm": seg[0], "end_mm": seg[1]}
            seg_idx = _find_trace_index(board.traces, patch.net, patch.layer, seg_params)
            if seg_idx is not None and seg_idx not in seen:
                seen.add(seg_idx)
                matched_indices.append(seg_idx)
        if matched_indices:
            for seg_idx in matched_indices:
                old = board.traces[seg_idx]
                board.traces[seg_idx] = TraceSegment(
                    net=old.net,
                    layer=old.layer,
                    start_mm=old.start_mm,
                    end_mm=old.end_mm,
                    width_mm=new_width,
                )
            return None

    idx = _find_trace_index(board.traces, patch.net, patch.layer, params)
    if idx is None:
        return "trace_not_found"
    old = board.traces[idx]
    board.traces[idx] = TraceSegment(
        net=old.net,
        layer=old.layer,
        start_mm=old.start_mm,
        end_mm=old.end_mm,
        width_mm=new_width,
    )
    return None


def _apply_add_via(board: BoardGeometry, patch: AdditivePatch) -> str | None:
    params = patch.params
    x = _as_float(params.get("x_mm"))
    y = _as_float(params.get("y_mm"))
    if x is None or y is None:
        return "missing_coordinates"
    drill = _as_float(params.get("drill_mm", DEFAULT_VIA_DRILL_MM))
    pad = _as_float(params.get("pad_mm", DEFAULT_VIA_PAD_MM))
    if drill is None or drill <= 0.0 or pad is None or pad < drill:
        return "invalid_via_size"

    copper_names = [layer.name for layer in board.copper_layers()]
    layers = _resolve_via_layers(patch, copper_names)
    if layers is None:
        return "no_copper_layers"
    if copper_names and (layers[0] not in copper_names or layers[1] not in copper_names):
        return "unknown_via_layer"

    for via in board.vias:
        if via.net == patch.net and math.hypot(via.x_mm - x, via.y_mm - y) <= (
            DUPLICATE_VIA_TOL_MM
        ):
            return "duplicate_via"

    if patch.kind == PatchKind.ADD_PAD_VIA:
        raw = params.get("stub_points_mm")
        width = _as_float(params.get("stub_width_mm"))
        layer = params.get("stub_layer")
        if (
            not isinstance(raw, (list, tuple))
            or len(raw) not in (2, 3)
            or not width
            or not 0.2 <= width <= 0.4
            or layer not in layers
        ):
            return "invalid_stub"
        points = [_as_point(pt) for pt in raw]
        if None in points or math.dist(points[-1], (x, y)) > 1e-5:
            return "invalid_stub"
        segments = []
        for a, b in zip(points[:-1], points[1:], strict=True):
            dx, dy = abs(b[0] - a[0]), abs(b[1] - a[1])
            if max(dx, dy) < 1e-6 or min(dx, dy, abs(dx - dy)) > 1e-5:
                return "invalid_stub"
            segments.append(TraceSegment(patch.net, layer, a, b, width))
        board.traces.extend(segments)

    board.vias.append(
        Via(
            net=patch.net,
            x_mm=x,
            y_mm=y,
            drill_mm=drill,
            pad_mm=pad,
            start_layer=layers[0],
            end_layer=layers[1],
        )
    )
    return None


def _apply_mlcc(board: BoardGeometry, patch: AdditivePatch) -> str | None:
    """A population ECO never invents footprints, copper, or a connection to a new net."""
    p = patch.params
    matches = [i for i, c in enumerate(board.components) if c.refdes == p.get("refdes")]
    if len(matches) != 1:
        return "ambiguous_bom_site"
    idx = matches[0]
    old = board.components[idx]
    pads = [pad for pad in board.pads if pad.refdes == old.refdes]
    if (
        p.get("component_id") != old.component_id
        or old.value != p.get("original_value")
        or p.get("action") != ("populate" if old.dnp else "replace")
        or capacitor_properties(old)[2] != p.get("package")
        or len(pads) != 2
        or {q.net for q in pads} != {patch.net, p.get("gnd_net")}
        or not all(p.get(k) for k in ("mpn", "manufacturer", "value", "dielectric", "rated_v"))
    ):
        return "stale_bom_site"
    # Preserve unrelated fields; do not carry the previous procurement code to a new MPN.
    attrs = {
        k: v
        for k, v in old.attributes.items()
        if k.lower().replace(" ", "").replace("_", "")
        not in {
            "model",
            "partname",
            "title",
            "mpn",
            "manufacturerpart",
            "manufacturerpartnumber",
            "supplierpart",
            "lcsc",
            "lcscpart",
            "lcscpartnumber",
            "manufacturer",
            "supplier",
            "value",
            "dielectric",
            "ratedvoltage",
            "voltage",
            "description",
            "dnp",
            "bom",
            "型号",
            "品牌",
            "供应商编号",
            "耐压",
            "描述",
        }
    }
    attrs.update(
        {
            "model": p["mpn"],
            "manufacturer": p["manufacturer"],
            "value": p["value"],
            "dielectric": p["dielectric"],
            "rated_voltage": f"{p['rated_v']}V",
        }
    )
    board.components[idx] = replace(old, attributes=attrs, value=p["value"], dnp=False)
    return None


def apply_patches_to_geometry(
    board: BoardGeometry,
    patches: Sequence[AdditivePatch],
) -> tuple[BoardGeometry, VirtualPatchSummary]:
    """Apply `patches` to a deep copy of `board` and return `(patched_board, summary)`.

    Patches are applied in order, so a later via patch sees vias added by earlier ones
    (duplicates within `DUPLICATE_VIA_TOL_MM` on the same net are skipped). Unusable
    patches are recorded in `summary.skipped_patches` instead of raising.
    """
    patched = copy.deepcopy(board)
    applied: list[str] = []
    skipped: list[tuple[str, str]] = []
    added_vias = 0
    widened = 0
    route_segments = straps = 0
    invalidated: set[str] = set()

    for patch in patches:
        if is_line_plan(patch):
            # Compile and bind the entire edit ledger before mutating the
            # clone. A stale third segment must not leave two partial edits.
            try:
                edits = Scene(patched, params=patch.params).validate(parse_routes(patch))
            except (TypeError, ValueError) as exc:
                reason = str(exc)
            else:
                for index, line in edits:
                    if index is None:
                        patched.traces.append(line)
                        route_segments += 1
                    else:
                        patched.traces[index] = line
                        widened += 1
                straps += int(patch.kind == PatchKind.ADD_COPPER_STRAP)
                reason = None
        elif patch.kind == PatchKind.WIDEN_TRACE:
            reason = _apply_widen_trace(patched, patch)
            if reason is None:
                widened += 1
        elif patch.kind == PatchKind.FIT_MLCC:
            reason = _apply_mlcc(patched, patch)
        elif patch.kind in _VIA_KINDS:
            reason = _apply_add_via(patched, patch)
            if reason is None:
                added_vias += 1
        else:  # pragma: no cover - future PatchKind values
            reason = f"unsupported_kind:{patch.kind}"

        if reason is None:
            applied.append(patch.patch_id)
            invalidated.update(invalidated_models_for_patch(patch))
        else:
            skipped.append((patch.patch_id, reason))

    summary = VirtualPatchSummary(
        applied_patch_ids=tuple(applied),
        skipped_patches=tuple(skipped),
        added_vias=added_vias,
        added_stub_segments=len(patched.traces) - len(board.traces) - route_segments,
        added_route_segments=route_segments,
        added_straps=straps,
        widened_traces=widened,
        invalidated_models=tuple(sorted(invalidated)),
    )
    return patched, summary
