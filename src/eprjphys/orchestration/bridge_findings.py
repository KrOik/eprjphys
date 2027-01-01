"""Findings assembly, hotspot merging, patch linking, rules, and return-path feed."""

from __future__ import annotations

import contextlib
import hashlib
import inspect
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from dataclasses import fields as dataclass_fields
from typing import Any

import numpy as np

from eprjphys.core.envelope import canonical_json_fingerprint
from eprjphys.core.intent import PowerIntent
from eprjphys.core.ir import BoardGeometry, TraceSegment
from eprjphys.core.payload import PREC_J, PREC_MM, PREC_MV, PREC_PCT, PREC_TEMP_C, quantize_float
from eprjphys.core.units import MIL_TO_MM
from eprjphys.demo import DEMO_PCB_UUID, DEMO_PROJECT_KEY_SEED
from eprjphys.patching.generator import PatchConstraints, PatchGenerationResult
from eprjphys.patching.line_edits import LINE_KINDS, ROUTED_KINDS, is_line_plan, parse_routes
from eprjphys.patching.models import AdditivePatch, PatchKind, widening_disabled
from eprjphys.pipeline import (
    BoardAnalysisBundle,
    generate_patches_for_bundle,
    layout_cache_inputs,
    run_layout_audit,
)
from eprjphys.report.rule_catalog import (
    IR_DROP_ERROR_PCT,
    IR_DROP_WARN_PCT,
    TEMP_ERROR_C,
    TEMP_RISE_ERROR_C,
    TEMP_RISE_WARN_C,
    TEMP_WARN_C,
    rule_limit_text,
    rule_why,
)
from eprjphys.report.summary import (
    SEVERITY_RANK,
    describe_downgraded,
    describe_patch,
    describe_return_path,
    grade_ir_drop,
    grade_temperature,
    layer_display_name,
    make_finding_id,
)
from eprjphys.solvers.layout_review import LayoutCache
from eprjphys.solvers.return_path import BoardReturnPathCrossing
from eprjphys.solvers.thermal_25d import CoupledElectroThermal25DResult

from .bridge_cache import CachedBoardEntry, _LayoutAuditCache, _ReturnPathCache
from .bridge_common import (
    _NATIVE_VIA_PATCH_KINDS,
    CACHE_ITEM_CAP,
    MM_TO_MIL,
    BridgeValidationError,
    _mm_to_mil,
    _parse_finite_float,
    _parse_point_2d_mm,
    _q0,
    _zoom_box_mil,
)

_LINE_KEYS = (
    "routes_mm", "clearances_mm", "segment_count", "target_width_mm",
    "neck_width_mm", "original_width_mm", "max_offset_mm", "start_mm", "end_mm",
)


def _format_patches_payload(patch_res: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    patches_payload = []
    for p in patch_res.patches:
        native_ok = p.kind in _NATIVE_VIA_PATCH_KINDS
        widen_extra: dict[str, Any] = {}
        if native_ok:
            px_mm = float(p.params["x_mm"])
            py_mm = float(p.params["y_mm"])
            drill_mm = float(p.params.get("drill_mm", 0.3))
            pad_mm = float(p.params.get("pad_mm", max(drill_mm * 2.0, 0.5)))
            hole_mil = max(round(drill_mm * MM_TO_MIL, 2), 4.0)
            diameter_mil = max(round(pad_mm * MM_TO_MIL, 2), round(hole_mil + 4.0, 2))
            if diameter_mil <= hole_mil:
                diameter_mil = round(hole_mil + 4.0, 2)
        else:
            start = p.params.get("start_mm", (0.0, 0.0))
            end = p.params.get("end_mm", (0.0, 0.0))
            sx_mm, sy_mm = float(start[0]), float(start[1])
            ex_mm, ey_mm = float(end[0]), float(end[1])
            px_mm = 0.5 * (sx_mm + ex_mm)
            py_mm = 0.5 * (sy_mm + ey_mm)
            hole_mil = None
            diameter_mil = None
            if p.kind in LINE_KINDS:
                raw_cur_w = p.params.get("original_width_mm")
                if raw_cur_w is None:
                    raw_cur_w = p.params.get("current_width_mm")
                raw_tgt_w = p.params.get("target_width_mm")
                if raw_tgt_w is None:
                    raw_tgt_w = p.params.get("new_width_mm")
                if raw_tgt_w is None:
                    raw_tgt_w = p.params.get("width_mm")
                cur_w_mm = _q0(float(raw_cur_w), PREC_MM) if raw_cur_w is not None else None
                tgt_w_mm = _q0(float(raw_tgt_w), PREC_MM) if raw_tgt_w is not None else None
                tgt_w_mil = _mm_to_mil(float(raw_tgt_w)) if raw_tgt_w is not None else None
                raw_segs = p.params.get("segments_mm")
                segs_mm: list[list[list[float]]] = []
                segs_mil: list[list[list[float]]] = []
                if isinstance(raw_segs, (list, tuple)) and raw_segs:
                    for seg in raw_segs:
                        if isinstance(seg, (list, tuple)) and len(seg) >= 2:
                            s0, s1 = seg[0], seg[1]
                            if len(s0) >= 2 and len(s1) >= 2:
                                ax, ay = float(s0[0]), float(s0[1])
                                bx, by = float(s1[0]), float(s1[1])
                                segs_mm.append(
                                    [
                                        [_q0(ax, PREC_MM), _q0(ay, PREC_MM)],
                                        [_q0(bx, PREC_MM), _q0(by, PREC_MM)],
                                    ]
                                )
                                segs_mil.append(
                                    [
                                        [_mm_to_mil(ax), _mm_to_mil(ay)],
                                        [_mm_to_mil(bx), _mm_to_mil(by)],
                                    ]
                                )
                if not segs_mm:
                    segs_mm = [
                        [
                            [_q0(sx_mm, PREC_MM), _q0(sy_mm, PREC_MM)],
                            [_q0(ex_mm, PREC_MM), _q0(ey_mm, PREC_MM)],
                        ]
                    ]
                    segs_mil = [
                        [
                            [_mm_to_mil(sx_mm), _mm_to_mil(sy_mm)],
                            [_mm_to_mil(ex_mm), _mm_to_mil(ey_mm)],
                        ]
                    ]
                widen_extra = {
                    "start_mm": [_q0(sx_mm, PREC_MM), _q0(sy_mm, PREC_MM)],
                    "end_mm": [_q0(ex_mm, PREC_MM), _q0(ey_mm, PREC_MM)],
                    "start_mil": [_mm_to_mil(sx_mm), _mm_to_mil(sy_mm)],
                    "end_mil": [_mm_to_mil(ex_mm), _mm_to_mil(ey_mm)],
                    "segments_mm": segs_mm,
                    "segments_mil": segs_mil,
                    "segment_count": len(segs_mm),
                    "current_width_mm": cur_w_mm,
                    "target_width_mm": tgt_w_mm,
                    "target_width_mil": tgt_w_mil,
                }

        pdesc = describe_patch(
            kind=p.kind.value,
            net=p.net,
            layer=p.layer,
            x_mm=px_mm,
            y_mm=py_mm,
            native_supported=native_ok,
            params=dict(p.params),
        )
        patch_entry: dict[str, Any] = {
            "patch_id": p.patch_id,
            "kind": p.kind.value,
            "kind_label": pdesc["kind_label"],
            "net": p.net,
            "layer": p.layer,
            "layer_display": pdesc["layer_display"],
            "start_layer": p.params.get("start_layer"),
            "end_layer": p.params.get("end_layer"),
            "description": pdesc["explanation"],
            "rationale_raw": p.rationale or "",
            "title": pdesc["title"],
            "action_text": pdesc["action_text"],
            "signal_net": p.params.get("signal_net"),
            "explanation": pdesc["explanation"],
            "fix_suggestion": pdesc["fix_suggestion"],
            "x_mm": _q0(px_mm, PREC_MM),
            "y_mm": _q0(py_mm, PREC_MM),
            "x_mil": _mm_to_mil(px_mm),
            "y_mil": _mm_to_mil(py_mm),
            "hole_mil": hole_mil,
            "diameter_mil": diameter_mil,
            "zoom_box_mil": _zoom_box_mil(px_mm, py_mm),
            "native_supported": native_ok,
            "rc_score": p.params.get("rc_score"),
            "dual_layer_copper": p.params.get("dual_layer_copper"),
            "est_loop_inductance_nh": p.params.get("est_loop_inductance_nh"),
            "est_r_reduction_pct": p.params.get("est_r_reduction_pct"),
        }
        if p.kind == PatchKind.ADD_STITCHING_VIA:
            # Preserve the same snapped geometry for what-if, selection and native writes.
            patch_entry.update(
                resolved_finding_ids=list(p.params.get("resolved_finding_ids", ())),
                x_mm=px_mm, y_mm=py_mm, drill_mm=drill_mm, pad_mm=pad_mm,
                hole_mil=drill_mm * MM_TO_MIL, diameter_mil=pad_mm * MM_TO_MIL,
            )
        if widen_extra:
            patch_entry.update(widen_extra)
        if is_line_plan(p):
            # The iframe's native writer is via-only. Pass the exact geometry
            # to the simulator, never reinterpret a shove as a centered width.
            patch_entry.update({k: p.params[k] for k in _LINE_KEYS if k in p.params})
        patches_payload.append(patch_entry)

    downgraded_payload = []
    for d in patch_res.downgrade_advice:
        ddesc = describe_downgraded(
            kind=d.kind.value,
            net=d.net,
            layer=d.layer,
            x_mm=float(d.x_mm),
            y_mm=float(d.y_mm),
            blocking_reason=d.blocking_reason,
        )
        downgraded_payload.append(
            {
                "candidate_id": d.candidate_id,
                "kind": d.kind.value,
                "kind_label": ddesc["kind_label"],
                "net": d.net,
                "layer": d.layer,
                "layer_display": ddesc["layer_display"],
                "x_mm": _q0(d.x_mm, PREC_MM),
                "y_mm": _q0(d.y_mm, PREC_MM),
                "x_mil": _mm_to_mil(d.x_mm),
                "y_mil": _mm_to_mil(d.y_mm),
                "zoom_box_mil": _zoom_box_mil(d.x_mm, d.y_mm),
                "blocking_reason": d.blocking_reason,
                "blocking_reason_label": ddesc["blocking_reason_label"],
                "advice": ddesc["fix_suggestion"],
                "advice_raw": d.advice,
                "title": ddesc["title"],
                "explanation": ddesc["explanation"],
                "fix_suggestion": ddesc["fix_suggestion"],
            }
        )
    return patches_payload, downgraded_payload


def _audit_geometry_key(geometry_hash: str, intent: PowerIntent) -> str:
    if not intent.stackup_preset:
        return geometry_hash
    return f"{geometry_hash}:{canonical_json_fingerprint(intent.stackup_preset)}"


def _layout_input_hash(board, intent) -> str:
    """Physical copper alone cannot distinguish a fitted cap from a DNP.

    Do not persist component fields or project metadata in the cache key.
    """
    context = {
        "layout": layout_cache_inputs(board),
        "components": [
            [
                c.refdes,
                c.layer,
                c.x_mm,
                c.y_mm,
                c.value,
                c.part_class,
                c.footprint,
                c.footprint_name,
                c.attributes,
                c.dnp,
                c.pin_functions,
                c.pin_types,
            ]
            for c in sorted(board.components, key=lambda c: c.refdes)
        ],
        "stackup": intent.stackup_preset,
        "grounds": sorted(intent.ground_nets),
        "rails": [
            [r.net, r.return_gnd_net, r.max_current_a, sorted(r.source_refs), sorted(r.load_refs)]
            for r in intent.rails
        ],
        "caps": intent.models.get("capacitors"),
    }
    return hashlib.sha256(json.dumps(context, sort_keys=True, default=str).encode()).hexdigest()


_FINDING_GUIDANCE_KEYS: tuple[str, ...] = (
    "rule_code",
    "headline",
    "measured",
    "limit",
    "unit",
    "measured_text",
    "limit_text",
    "why",
    "fix_steps",
)


def _guidance_fields(desc: Mapping[str, Any]) -> dict[str, Any]:
    """Copy the structured plain-language guidance fields produced by ``describe_*``."""
    out: dict[str, Any] = {}
    for key in _FINDING_GUIDANCE_KEYS:
        if key in desc:
            val = desc[key]
            out[key] = list(val) if isinstance(val, list) else val
    return out


# Patch kinds that can fix each finding category, and the max distance (mm) between the
# finding location and a patch for the patch to count as "this finding's fix".
_FINDING_PATCH_KINDS: dict[str, frozenset[str]] = {
    "via": frozenset({"add_current_via"}),
    "ir_drop": frozenset({*LINE_KINDS, "add_current_via"}),
    "thermal": frozenset({"add_thermal_via", "add_current_via", *LINE_KINDS}),
}


_FINDING_PATCH_RADIUS_MM: dict[str, float] = {
    "via": 3.0,
    "ir_drop": 4.0,
    "thermal": 5.0,
}


def _patch_anchor_points(patch: Mapping[str, Any]) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    with contextlib.suppress(TypeError, ValueError):
        pts.append((float(patch["x_mm"]), float(patch["y_mm"])))
    for key in ("start_mm", "end_mm"):
        val = patch.get(key)
        if isinstance(val, (list, tuple)) and len(val) == 2:
            with contextlib.suppress(TypeError, ValueError):
                pts.append((float(val[0]), float(val[1])))
    return pts


def _patch_distance_mm(patch: Mapping[str, Any], fx: float, fy: float) -> float | None:
    """Distance from a finding to a patch: to the whole segment for widen patches."""
    seg = [patch.get("start_mm"), patch.get("end_mm")]
    if all(isinstance(v, (list, tuple)) and len(v) == 2 for v in seg):
        with contextlib.suppress(TypeError, ValueError):
            (x0, y0), (x1, y1) = ((float(v[0]), float(v[1])) for v in seg)  # type: ignore[index]
            dx, dy = x1 - x0, y1 - y0
            len2 = dx * dx + dy * dy
            u = (
                0.0
                if len2 <= 1e-12
                else max(0.0, min(1.0, ((fx - x0) * dx + (fy - y0) * dy) / len2))
            )
            return math.hypot(x0 + u * dx - fx, y0 + u * dy - fy)
    pts = _patch_anchor_points(patch)
    if not pts:
        return None
    return min(math.hypot(px - fx, py - fy) for px, py in pts)


def _link_findings_to_patches(
    findings: list[dict[str, Any]],
    patches: list[dict[str, Any]],
) -> None:
    """Attach nearby fixing patches to each finding and turn vague advice into numbers.

    Return-path fixes have already been attached by the planner using the
    exact finding ID. Only power and thermal findings use a distance heuristic.
    """
    for f in findings:
        cat = str(f.get("category") or "")
        kinds = _FINDING_PATCH_KINDS.get(cat)
        if not kinds:
            f.setdefault("fix_patch_ids", [])
            continue
        try:
            fx, fy = float(f["x_mm"]), float(f["y_mm"])
        except (KeyError, TypeError, ValueError):
            f.setdefault("fix_patch_ids", [])
            continue
        radius = _FINDING_PATCH_RADIUS_MM.get(cat, 4.0)
        if f.get("fix_radius_mm") == 0.0:
            radius = math.inf
        f_net = str(f.get("net") or "")
        scored: list[tuple[float, int, dict[str, Any]]] = []
        for idx, patch in enumerate(patches):
            if str(patch.get("kind")) not in kinds:
                continue
            p_net = str(patch.get("net") or "")
            if p_net != f_net:
                continue
            dist = _patch_distance_mm(patch, fx, fy)
            if dist is None:
                continue
            if dist <= radius:
                scored.append((dist, idx, patch))
        scored.sort(key=lambda item: (item[0], item[1]))
        linked = [item[2] for item in scored]
        if f.get("fix_radius_mm") == 0.0:
            linked = sorted(
                (p for p in linked if p.get("kind") in LINE_KINDS),
                key=lambda p: (float(p.get("current_width_mm") or 99.0), str(p.get("patch_id"))),
            )
        f["fix_patch_ids"] = [str(p["patch_id"]) for p in linked if p.get("patch_id")]
        f["fix_native"] = any(bool(p.get("native_supported")) for p in linked)
        actions = [str(p["action_text"]) for p in linked if p.get("action_text")]
        if not actions:
            continue
        steps = [str(s) for s in (f.get("fix_steps") or [])]
        widen = [str(p["action_text"]) for p in linked if p.get("kind") in LINE_KINDS]
        vias = [p for p in linked if p.get("kind") not in LINE_KINDS]
        via_text = ""
        if vias:
            native_suffix = (
                "（插件已算好位置，可一键放置）"
                if any(bool(p.get("native_supported")) for p in vias)
                else ""
            )
            if len(vias) == 1:
                via_text = str(vias[0]["action_text"]) + native_suffix
            else:
                first = vias[0]
                kind_label = str(first.get("kind_label") or "过孔")
                via_text = (
                    f"在 ({float(first['x_mm']):.1f}, {float(first['y_mm']):.1f}) mm 附近"
                    f"共放 {len(vias)} 个{kind_label}{native_suffix}"
                )
        lead = ([widen[0]] if widen else []) + ([via_text] if via_text else [])
        if cat == "via":
            # The generic "add N vias" step would contradict the concrete placement.
            rest = [s for s in steps if s.startswith("或点")]
        elif widen:
            # A concrete target width supersedes the generic "定位…加宽" step.
            rest = [s for s in steps if s not in lead and not s.startswith("定位到")]
        else:
            rest = [s for s in steps if s not in lead]
        f["fix_steps"] = (lead + rest)[:3]
        if widen:
            f["fix_suggestion"] = widen[0] + "。" + str(f.get("fix_suggestion") or "")


_HOTSPOT_MERGE_RADIUS_MM: float = 6.0


def _compile_low_speed_net_regex(
    rule_overrides: Mapping[str, Any] | None,
) -> re.Pattern[str] | None:
    if not isinstance(rule_overrides, Mapping):
        return None
    raw = rule_overrides.get("low_speed_net_pattern")
    if not isinstance(raw, str):
        return None
    pat = raw.strip()
    if not pat or len(pat) > 512:
        return None
    with contextlib.suppress(re.error):
        return re.compile(pat, re.IGNORECASE)
    return None


def _filter_low_speed_crossings(
    crossings: Sequence[BoardReturnPathCrossing],
    rule_overrides: Mapping[str, Any] | None,
) -> list[BoardReturnPathCrossing]:
    rx = _compile_low_speed_net_regex(rule_overrides)
    if rx is None:
        return list(crossings)
    return [cr for cr in crossings if not rx.search(str(cr.net or ""))]


class _LayerTraceLookup:
    """Vectorized per-layer trace bbox + segment projection lookup for fast O(1)/O(k) hotspot keys."""

    __slots__ = ("_by_layer",)

    def __init__(self, traces: Sequence[TraceSegment]) -> None:
        buckets: dict[str, list[tuple[int, float, float, float, float, float]]] = {}
        for idx, t in enumerate(traces):
            (x0, y0), (x1, y1) = t.start_mm, t.end_mm
            tol = max(0.5 * float(t.width_mm) + 0.6, 0.8)
            buckets.setdefault(t.layer, []).append(
                (idx, float(x0), float(y0), float(x1), float(y1), tol)
            )
        by_layer: dict[
            str,
            tuple[
                np.ndarray,
                np.ndarray,
                np.ndarray,
                np.ndarray,
                np.ndarray,
                np.ndarray,
                np.ndarray,
                np.ndarray,
                np.ndarray,
                np.ndarray,
            ],
        ] = {}
        for layer, rows in buckets.items():
            arr = np.asarray(rows, dtype=np.float64)
            idxs = arr[:, 0].astype(np.int64)
            x0 = arr[:, 1]
            y0 = arr[:, 2]
            x1 = arr[:, 3]
            y1 = arr[:, 4]
            tol = arr[:, 5]
            minx = np.minimum(x0, x1) - tol
            maxx = np.maximum(x0, x1) + tol
            miny = np.minimum(y0, y1) - tol
            maxy = np.maximum(y0, y1) + tol
            by_layer[layer] = (idxs, x0, y0, x1, y1, tol, minx, maxx, miny, maxy)
        self._by_layer = by_layer

    def query(self, layer: str, hx: float, hy: float) -> tuple[str, int] | None:
        entry = self._by_layer.get(layer)
        if entry is None:
            return None
        idxs, x0, y0, x1, y1, tol, minx, maxx, miny, maxy = entry
        cand = np.flatnonzero((hx >= minx) & (hx <= maxx) & (hy >= miny) & (hy <= maxy))
        if not cand.size:
            return None
        cx0 = x0[cand]
        cy0 = y0[cand]
        dx = x1[cand] - cx0
        dy = y1[cand] - cy0
        seg_len2 = dx * dx + dy * dy
        u = np.where(
            seg_len2 <= 1e-12,
            0.0,
            np.clip(((hx - cx0) * dx + (hy - cy0) * dy) / np.where(seg_len2 <= 1e-12, 1.0, seg_len2), 0.0, 1.0),
        )
        px = cx0 + u * dx
        py = cy0 + u * dy
        dists = np.hypot(hx - px, hy - py)
        within = dists <= tol[cand]
        if not np.any(within):
            return None
        valid_cand = cand[within]
        valid_dists = dists[within]
        # Preserve deterministic lowest-index tie-breaking on equal minimum distance.
        best_pos = int(np.argmin(valid_dists))
        min_d = float(valid_dists[best_pos])
        tied = valid_cand[valid_dists <= min_d + 1e-15]
        best_idx = int(np.min(idxs[tied])) if tied.size > 1 else int(idxs[valid_cand[best_pos]])
        return (layer, best_idx)


def _hotspot_trace_key(
    h: Mapping[str, Any],
    traces: Sequence[TraceSegment] | None,
    *,
    _lookup: _LayerTraceLookup | None = None,
) -> tuple[str, int] | None:
    """Index of the (same-layer) trace segment a hotspot lies on, if any."""
    if not traces and _lookup is None:
        return None
    try:
        hx, hy = float(h["x_mm"]), float(h["y_mm"])
    except (KeyError, TypeError, ValueError):
        return None
    layer = str(h.get("layer") or "")
    if _lookup is not None:
        return _lookup.query(layer, hx, hy)
    assert traces is not None
    best: tuple[float, int] | None = None
    for idx, t in enumerate(traces):
        if t.layer != layer:
            continue
        (x0, y0), (x1, y1) = t.start_mm, t.end_mm
        dx, dy = x1 - x0, y1 - y0
        seg_len2 = dx * dx + dy * dy
        u = (
            0.0
            if seg_len2 <= 1e-12
            else max(0.0, min(1.0, ((hx - x0) * dx + (hy - y0) * dy) / seg_len2))
        )
        px, py = x0 + u * dx, y0 + u * dy
        dist = math.hypot(hx - px, hy - py)
        if dist <= max(0.5 * t.width_mm + 0.6, 0.8) and (best is None or dist < best[0]):
            best = (dist, idx)
    return (layer, best[1]) if best is not None else None


def _merge_nearby_hotspots(
    hotspots: list[dict[str, Any]],
    traces: Sequence[TraceSegment] | None = None,
    *,
    merge_radius_mm: float = _HOTSPOT_MERGE_RADIUS_MM,
    include_ok: bool = False,
) -> list[dict[str, Any]]:
    """Collapse hotspots on the same trace segment (or within a few mm) into the worst one.

    The solver reports the top-N grid cells, which often line up along one narrow trace.
    Showing five near-identical rows for one bottleneck confuses novice users, so keep the
    first (worst-ranked) hotspot of each cluster and record how many were merged.
    """
    radius = float(merge_radius_mm)
    kept: list[dict[str, Any]] = []
    by_trace: dict[tuple[str, int], dict[str, Any]] = {}
    lookup = _LayerTraceLookup(traces) if (traces and radius > 0.0 and hotspots) else None
    for h in hotspots:
        if not include_ok and h.get("severity_level") == "ok":
            continue
        if radius <= 0.0:
            item = dict(h)
            item.setdefault("merged_count", 1)
            kept.append(item)
            continue
        try:
            hx, hy = float(h["x_mm"]), float(h["y_mm"])
        except (KeyError, TypeError, ValueError):
            kept.append(dict(h))
            continue
        tkey = _hotspot_trace_key(h, traces, _lookup=lookup)
        host = by_trace.get(tkey) if tkey is not None else None
        for k in [] if host is not None else kept:
            if k.get("layer") != h.get("layer"):
                continue
            with contextlib.suppress(KeyError, TypeError, ValueError):
                if math.hypot(float(k["x_mm"]) - hx, float(k["y_mm"]) - hy) <= radius:
                    host = k
                    break
        if host is None:
            item = dict(h)
            item["merged_count"] = int(h.get("merged_count", 1))
            kept.append(item)
            if tkey is not None:
                by_trace[tkey] = item
        else:
            count = int(host.get("merged_count", 1)) + int(h.get("merged_count", 1))
            if SEVERITY_RANK.get(h.get("severity_level", "ok"), 2) < SEVERITY_RANK.get(
                host.get("severity_level", "ok"), 2
            ):
                # A worse member represents the cluster: take over its texts and location
                # so the headline, numbers and severity stay consistent.
                host.clear()
                host.update(h)
            host["merged_count"] = count
    return kept


def _rail_drop_insert_index(findings: list[dict[str, Any]], item: Mapping[str, Any]) -> int:
    rank = SEVERITY_RANK.get(str(item.get("severity_level")), 2)
    for idx, f in enumerate(findings):
        if SEVERITY_RANK.get(str(f.get("severity_level")), 2) > rank:
            return idx
    return len(findings)


def _build_rule_thresholds(rule_overrides: Mapping[str, Any] | None) -> Any | None:
    if not isinstance(rule_overrides, Mapping) or not rule_overrides:
        return None
    try:
        from eprjphys.report.rule_catalog import RuleThresholds
    except ImportError:
        return None
    if hasattr(RuleThresholds, "from_overrides"):
        return RuleThresholds.from_overrides(rule_overrides)
    valid_names = {f.name for f in dataclass_fields(RuleThresholds)}
    kwargs: dict[str, Any] = {}
    for k, v in rule_overrides.items():
        if k in valid_names and v is not None:
            with contextlib.suppress(TypeError, ValueError):
                fval = float(v)
                if math.isfinite(fval):
                    kwargs[k] = fval
    return RuleThresholds(**kwargs) if kwargs else None


def _call_with_thresholds(fn: Any, *args: Any, thresholds: Any | None = None, **kwargs: Any) -> Any:
    if thresholds is not None and "thresholds" in inspect.signature(fn).parameters:
        kwargs["thresholds"] = thresholds
    return fn(*args, **kwargs)


def _extract_layout_limit_overrides(req: Mapping[str, Any]) -> dict[str, Any] | None:
    raw = req.get("layout_limits")
    if isinstance(raw, Mapping) and raw:
        return dict(raw)
    rules = req.get("rule_overrides")
    if isinstance(rules, Mapping):
        nested = rules.get("layout_limits")
        if isinstance(nested, Mapping) and nested:
            return dict(nested)
    return None


def _run_layout_audit_with_overrides(
    board: BoardGeometry,
    intent: PowerIntent | None = None,
    *,
    top_n: int | None = None,
    layout_limit_overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if not layout_limit_overrides:
        return run_layout_audit(board, intent, top_n=top_n)
    from eprjphys.report.summary import layout_summary
    from eprjphys.solvers.layout_pitfalls import audit_layout

    sig_params = inspect.signature(audit_layout).parameters
    if "layout_limits" in sig_params:
        from eprjphys.core.layout_limits import resolve_layout_limits

        resolved = resolve_layout_limits(layout_limit_overrides)
        return layout_summary(
            audit_layout(board, intent, layout_limits=resolved),
            top_n=top_n,
            layout_limits=resolved,
        )
    if "layout_limit_overrides" in sig_params:
        return layout_summary(
            audit_layout(board, intent, layout_limit_overrides=layout_limit_overrides), top_n=top_n
        )
    return run_layout_audit(board, intent, top_n=top_n)


def _lookup_cached_layout_audit(
    board: BoardGeometry,
    entry: CachedBoardEntry,
    *,
    geometry_hash: str,
    layout_limit_overrides: Mapping[str, Any] | None = None,
    layout_audit_cache: _LayoutAuditCache | None = None,
    force_refresh: bool = False,
) -> tuple[str, str, dict[str, Any] | None]:
    layout_hash = _layout_input_hash(board, entry.intent)
    overrides_fp = canonical_json_fingerprint(dict(layout_limit_overrides or {}))
    cached = (
        layout_audit_cache.get(geometry_hash, layout_hash, overrides_fp)
        if (layout_audit_cache is not None and not force_refresh)
        else None
    )
    return layout_hash, overrides_fp, cached


def _run_or_get_cached_layout_audit(
    board: BoardGeometry,
    entry: CachedBoardEntry,
    *,
    geometry_hash: str,
    layout_limit_overrides: Mapping[str, Any] | None = None,
    layout_audit_cache: _LayoutAuditCache | None = None,
    force_refresh: bool = False,
    top_n: int = CACHE_ITEM_CAP,
    enrich_mil: bool = False,
    precomputed: dict[str, Any] | None = None,
    cache_keys: tuple[str, str] | None = None,
) -> dict[str, Any]:
    if cache_keys is None:
        layout_hash, overrides_fp, cached = _lookup_cached_layout_audit(
            board,
            entry,
            geometry_hash=geometry_hash,
            layout_limit_overrides=layout_limit_overrides,
            layout_audit_cache=layout_audit_cache,
            force_refresh=force_refresh,
        )
        if cached is not None:
            return cached
    else:
        layout_hash, overrides_fp = cache_keys

    computed_layout = precomputed
    if computed_layout is None:
        review = LayoutCache() if force_refresh else entry.layout_review
        with review.scope(board), entry.mountings.inputs.scope(board):
            computed_layout = _run_layout_audit_with_overrides(
                board,
                entry.intent,
                top_n=top_n,
                layout_limit_overrides=layout_limit_overrides,
            )
    if enrich_mil:
        _enrich_layout_findings_mil(computed_layout)
    if layout_audit_cache is not None:
        layout_audit_cache.put(geometry_hash, layout_hash, overrides_fp, computed_layout)
    return computed_layout


def _get_layout_limits_catalog() -> list[dict[str, Any]]:
    try:
        from eprjphys.core.layout_limits import serialize_layout_limits_catalog

        return list(serialize_layout_limits_catalog())
    except ImportError:
        from eprjphys.core.layout_limits import LAYOUT_LIMITS

        return [
            {
                "id": key,
                "default_value": float(lim.value),
                "default_enabled": bool(lim.enabled),
                "value": float(lim.value),
                "enabled": bool(lim.enabled),
                "unit": lim.unit,
                "minimum": bool(lim.minimum),
                "title_zh": key,
                "category_zh": "版图审查",
            }
            for key, lim in LAYOUT_LIMITS.items()
        ]


def _rail_drop_finding(
    *,
    target_net: str,
    voltage_v: float,
    max_drop_mv: float,
    sink_voltages_v: Mapping[str, float],
    reference_voltage_v: float,
    board: BoardGeometry,
    findings: list[dict[str, Any]],
    thresholds: Any | None = None,
) -> dict[str, Any] | None:
    """One rail-level finding for the end-to-end voltage drop at the worst load.

    Hotspots are ranked by local current density, so a long thin trace that stays below
    the density limit but accumulates a >5 % drop at the load would otherwise not be named
    as a voltage problem. Anchor the finding at the worst load pad so "定位" jumps there.
    """
    drop_sev, drop_pct = _call_with_thresholds(
        grade_ir_drop, max_drop_mv, voltage_v, thresholds=thresholds
    )
    if drop_sev == "ok":
        return None
    if any(
        f.get("rule_code") == "PHY_IR_DROP"
        and SEVERITY_RANK.get(str(f.get("severity_level")), 2) <= SEVERITY_RANK[drop_sev]
        for f in findings
    ):
        return None
    worst_ref = ""
    worst_v = None
    for ref, v in sorted(sink_voltages_v.items()):
        if worst_v is None or float(v) < worst_v:
            worst_ref, worst_v = str(ref), float(v)
    pads = [p for p in board.pads_on_net(target_net) if p.refdes == worst_ref] if worst_ref else []
    if pads:
        x_mm = sum(p.x_mm for p in pads) / len(pads)
        y_mm = sum(p.y_mm for p in pads) / len(pads)
        layer = pads[0].layer
    else:
        hot = next((f for f in findings if f.get("category") == "ir_drop"), None)
        if hot is None:
            return None
        x_mm, y_mm, layer = float(hot["x_mm"]), float(hot["y_mm"]), str(hot.get("layer") or "")
    at_load = f"到 {worst_ref} " if worst_ref else "到负载端"
    load_v = (
        float(worst_v) if worst_v is not None else float(reference_voltage_v) - max_drop_mv / 1000.0
    )
    headline = f"{target_net} 供电不足：{at_load}电压只剩 {load_v:.3f} V（掉了 {drop_pct:.1f}%）"
    sev_word = "严重" if drop_sev == "error" else "警告"
    return {
        "id": make_finding_id("ir_drop", target_net, layer, x_mm, y_mm, "rail"),
        "category": "ir_drop",
        "rule": "电源压降/载流",
        "rule_code": "PHY_IR_DROP",
        "severity_level": drop_sev,
        "title": f"电源压降{sev_word}（{target_net}）",
        "headline": headline,
        "net": target_net,
        "layer": layer,
        "layer_display": layer_display_name(layer),
        "measured": round(drop_pct, 3),
        "limit": IR_DROP_ERROR_PCT if drop_sev == "error" else IR_DROP_WARN_PCT,
        "unit": "%",
        "measured_text": (
            f"总压降 {max_drop_mv:.0f} mV，占 {voltage_v:g} V 电源的 {drop_pct:.1f}%"
        ),
        "limit_text": rule_limit_text("PHY_IR_DROP"),
        "why": rule_why("PHY_IR_DROP"),
        "explanation": (
            f"从供电端到 {worst_ref or '负载'} 的整条 {target_net} 路径上累计压降 "
            f"{max_drop_mv:.1f} mV，占电源电压的 {drop_pct:.2f}%。"
        ),
        "fix_suggestion": f"加宽 {target_net} 供电路径上最细的一段走线，或改用铺铜连接。",
        "fix_steps": [
            f"加宽 {target_net} 供电路径上最细的那段走线（见下方各条走线问题里的目标线宽）",
            f"或把 {target_net} 改用整块铺铜从供电端连到 {worst_ref or '负载'}",
            "换层处多打几个过孔，减少过孔电阻",
        ],
        "x_mm": _q0(x_mm, PREC_MM),
        "y_mm": _q0(y_mm, PREC_MM),
        "x_mil": _mm_to_mil(x_mm),
        "y_mil": _mm_to_mil(y_mm),
        "zoom_box_mil": _zoom_box_mil(x_mm, y_mm),
        "fix_radius_mm": 0.0,
    }


def _dedupe_findings_by_fix(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop lower-priority IR findings whose first concrete fix duplicates an earlier one.

    After patch linking, several hotspot clusters along the same bottleneck trace end up
    recommending the very same "widen this trace" action. One row per action is clearer.
    The surviving finding counts how many duplicates it absorbed.
    """
    seen: dict[str, dict[str, Any]] = {}
    out: list[dict[str, Any]] = []
    for f in findings:
        if f.get("category") != "ir_drop" or not f.get("fix_patch_ids"):
            out.append(f)
            continue
        steps = f.get("fix_steps") or []
        key = f"{f.get('net')}|{steps[0] if steps else ''}"
        host = seen.get(key)
        if host is None:
            seen[key] = f
            out.append(f)
            continue
        host["merged_count"] = int(host.get("merged_count", 1)) + int(f.get("merged_count", 1))
    return out


def _resolve_device_xy_mm(
    board: BoardGeometry | None, refdes: str
) -> tuple[float, float]:
    if board is None or not refdes:
        return (0.0, 0.0)
    for comp in board.components:
        if comp.refdes == refdes:
            return (float(comp.x_mm), float(comp.y_mm))
    pads = [p for p in board.pads if p.refdes == refdes]
    if pads:
        return (
            sum(float(p.x_mm) for p in pads) / len(pads),
            sum(float(p.y_mm) for p in pads) / len(pads),
        )
    return (0.0, 0.0)


def _field_get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _build_device_junctions_summary(
    raw_dev_results: Sequence[Any] | None,
) -> tuple[list[dict[str, Any]], float | None, int]:
    rows = list(raw_dev_results or ())
    payload: list[dict[str, Any]] = []
    junc_temps: list[float] = []
    over_temp_devices = 0
    for dr in rows:
        junc = _field_get(dr, "junction_temp_c")
        tj_max = _field_get(dr, "tj_max_c")
        margin = _field_get(dr, "margin_c")
        is_over = bool(_field_get(dr, "over_temp", False))
        if junc is not None:
            junc_temps.append(float(junc))
        if is_over:
            over_temp_devices += 1
        payload.append(
            {
                "refdes": str(_field_get(dr, "refdes")),
                "layer": str(_field_get(dr, "layer") or ""),
                "power_w": _q0(float(_field_get(dr, "power_w")), 4),
                "board_temp_c": quantize_float(float(_field_get(dr, "board_temp_c")), PREC_TEMP_C),
                "junction_temp_c": (
                    quantize_float(float(junc), PREC_TEMP_C) if junc is not None else None
                ),
                "tj_max_c": (
                    quantize_float(float(tj_max), PREC_TEMP_C) if tj_max is not None else None
                ),
                "margin_c": (
                    quantize_float(float(margin), PREC_TEMP_C) if margin is not None else None
                ),
                "over_temp": is_over,
                "heat_to_board_w": _q0(float(_field_get(dr, "heat_to_board_w") or 0.0), 4),
                "heat_to_top_w": _q0(float(_field_get(dr, "heat_to_top_w") or 0.0), 4),
                "heat_to_board_ratio": _q0(float(_field_get(dr, "heat_to_board_ratio") or 0.0), 4),
                "model_kind": str(_field_get(dr, "model_kind") or "2r"),
                "network_topology": str(_field_get(dr, "network_topology") or "legacy_2r"),
                **(
                    {"case_top_temp_c": quantize_float(float(_field_get(dr, "case_top_temp_c")), PREC_TEMP_C)}
                    if _field_get(dr, "case_top_temp_c") is not None
                    else {}
                ),
                **{
                    k: _q0(float(_field_get(dr, k)), 4)
                    for k in (
                        "heat_to_epad_w",
                        "heat_to_leads_w",
                        "heat_to_balls_inner_w",
                        "heat_to_balls_outer_w",
                        "psi_jt_implied_c_per_w",
                        "psi_jb_implied_c_per_w",
                        "psi_jt_spec_c_per_w",
                        "psi_jb_spec_c_per_w",
                    )
                    if _field_get(dr, k) is not None
                },
            }
        )
    max_junction_temp_c = (
        quantize_float(max(junc_temps), PREC_TEMP_C) if junc_temps else None
    )
    return payload, max_junction_temp_c, over_temp_devices


def _build_temp_finding(
    *,
    target_net: str,
    peak_temp_c: float | None,
    ambient_temp_c: float,
    thermal_runaway_risk: bool,
    hotspot_x_mm: float = 0.0,
    hotspot_y_mm: float = 0.0,
    hotspot_layer: str | None = None,
    default_layer: str = "",
    thresholds: Any | None = None,
) -> dict[str, Any] | None:
    """Build a ``PHY_TEMP`` finding dictionary when temperature exceeds limits."""
    if peak_temp_c is None:
        return None
    th_peak = float(peak_temp_c)
    t_sev = _call_with_thresholds(
        grade_temperature,
        th_peak,
        ambient_temp_c,
        thresholds=thresholds,
        thermal_runaway_risk=thermal_runaway_risk,
    )
    if not thermal_runaway_risk and t_sev == "ok":
        return None
    tx = float(hotspot_x_mm)
    ty = float(hotspot_y_mm)
    tlayer = str(hotspot_layer or default_layer)
    tlayer_cn = layer_display_name(tlayer)
    # Match grade_temperature, including cases where only the rise trips the rule.
    rise = th_peak - float(ambient_temp_c)
    error = t_sev == "error"
    absolute_limit = TEMP_ERROR_C if error else TEMP_WARN_C
    rise_limit = TEMP_RISE_ERROR_C if error else TEMP_RISE_WARN_C
    if thresholds is not None:
        absolute_limit = thresholds.temp_error_c if error else thresholds.temp_warn_c
        rise_limit = thresholds.temp_rise_error_c if error else thresholds.temp_rise_warn_c
    by_rise = th_peak < absolute_limit and rise >= rise_limit
    if thermal_runaway_risk:
        title = f"存在热失控风险（峰值 {th_peak:.1f}°C）"
        explanation = (
            f"网络 {target_net} 在电热耦合迭代中温升持续发散或超过安全上限"
            f"（峰值 {th_peak:.1f}°C，温升 +{rise:.1f} K），"
            "铜阻随温度升高引发恶性发热循环。"
        )
        fix = (
            "请立即核对工作电流是否超出预期，"
            "并大幅加宽主干铜皮、增厚铜箔或并联多颗载流/散热过孔。"
        )
        headline = f"{target_net} 有热失控风险：越热电阻越大、越大越热"
    else:
        title = f"局部温升偏高（{th_peak:.1f}°C / +{rise:.1f} K）"
        explanation = (
            f"网络 {target_net} 在{tlayer_cn} ({tx:.2f}, {ty:.2f}) mm 附近稳态温度约 "
            f"{th_peak:.1f}°C"
            f"（相对环境 {ambient_temp_c:.0f}°C 温升 +{rise:.1f} K）。"
        )
        fix = "建议在高温区域扩大散热铺铜并增加散热过孔，将热量导通到其他铜层。"
        headline = f"{target_net} 附近会热到约 {th_peak:.0f} °C"
    sev_th = "error" if thermal_runaway_risk else t_sev
    pos_txt = f"({tx:.1f}, {ty:.1f}) mm"
    th_steps = [
        f"在{tlayer_cn} {pos_txt} 附近扩大 {target_net} 铺铜面积，帮助散热",
        "在发热区域加几个散热过孔，把热量导到其他铜层",
        "核对面板里填写的工作电流是否偏大",
    ]
    return {
        "id": make_finding_id("thermal", target_net, tlayer, tx, ty),
        "category": "thermal",
        "rule": "温升检查",
        "rule_code": "PHY_TEMP",
        "headline": headline,
        "measured": round(rise if by_rise else th_peak, 2),
        "limit": rise_limit if by_rise else absolute_limit,
        "unit": "K" if by_rise else "°C",
        "measured_text": (
            f"最高约 {th_peak:.2f} °C（比环境 {ambient_temp_c:.0f} °C 高 {rise:.2f} K）"
        ),
        "limit_text": _call_with_thresholds(
            rule_limit_text, "PHY_TEMP", thresholds=thresholds
        ),
        "why": rule_why("PHY_TEMP"),
        "fix_steps": th_steps,
        "severity_level": sev_th,
        "title": title,
        "net": target_net,
        "layer": tlayer,
        "layer_display": tlayer_cn,
        "explanation": explanation,
        "fix_suggestion": fix,
        "x_mm": _q0(tx, PREC_MM),
        "y_mm": _q0(ty, PREC_MM),
        "x_mil": _mm_to_mil(tx),
        "y_mil": _mm_to_mil(ty),
        "zoom_box_mil": _zoom_box_mil(tx, ty),
        "fix_patch_ids": [],
        "fix_native": False,
    }


def _build_device_tj_findings(
    *,
    target_net: str,
    device_results: Sequence[Any] | None,
    default_layer: str = "",
    board: BoardGeometry | None = None,
) -> list[dict[str, Any]]:
    """Build ``PHY_DEVICE_TJ`` finding dictionaries for over-temperature devices."""
    out: list[dict[str, Any]] = []
    for dr in device_results or ():
        if not bool(_field_get(dr, "over_temp", False)):
            continue
        ref = str(_field_get(dr, "refdes", ""))
        dx_x, dx_y = _resolve_device_xy_mm(board, ref)
        dlayer = str(_field_get(dr, "layer") or default_layer)
        dlayer_cn = layer_display_name(dlayer)
        junc_temp = _field_get(dr, "junction_temp_c")
        t_board = float(_field_get(dr, "board_temp_c"))
        t_meas = float(junc_temp if junc_temp is not None else t_board)
        raw_tj_max = _field_get(dr, "tj_max_c")
        t_lim = float(raw_tj_max) if raw_tj_max is not None else float(TEMP_ERROR_C)
        p_w = float(_field_get(dr, "power_w"))
        temp_label = "结温" if junc_temp is not None else "表面温度"
        out.append(
            {
                "id": make_finding_id("thermal", f"{target_net}:{ref}", dlayer, dx_x, dx_y),
                "category": "thermal",
                "rule": "器件结温超限",
                "rule_code": "PHY_DEVICE_TJ",
                "refdes": ref,
                "headline": (
                    f"器件 {ref} 预测{temp_label} {t_meas:.1f} °C 超过上限 {t_lim:g} °C"
                ),
                "measured": round(t_meas, 2),
                "limit": round(t_lim, 2),
                "unit": "°C",
                "measured_text": (
                    f"{ref} {temp_label}约 {t_meas:.2f} °C"
                    f"（板温 {t_board:.2f} °C，功耗 {p_w:.3f} W）"
                ),
                "limit_text": f"器件允许工作{temp_label} ≤ {t_lim:g} °C",
                "why": "半导体结温超过额定工作上限会加速老化、引发热关断甚至导致永久失效。",
                "fix_steps": [
                    f"在 {ref} 散热焊盘或周边铜皮补充散热过孔阵列，将热量导通至内层/底层完整地平面",
                    f"扩大 {dlayer_cn} ({dx_x:.1f}, {dx_y:.1f}) mm 附近散热铺铜或加装顶部散热片",
                    f"核对 {ref} 功耗（{p_w:.3f} W）与封装热阻参数，必要时降低压差或分担负载电流",
                ],
                "severity_level": "error",
                "title": f"器件 {ref} {temp_label}超限（{t_meas:.1f}°C > {t_lim:g}°C）",
                "net": target_net,
                "layer": dlayer,
                "layer_display": dlayer_cn,
                "explanation": (
                    f"器件 {ref} 在功耗 {p_w:.3f} W 与当前散热条件下，"
                    f"预测{temp_label}达到 {t_meas:.1f}°C（焊盘板温 {t_board:.1f}°C），"
                    f"超过允许上限 {t_lim:g}°C。"
                ),
                "fix_suggestion": (
                    f"建议在 {ref} 热焊盘下方增加散热过孔、扩大多层散热铜皮，"
                    "或加装散热片/增强风冷以降低结温。"
                ),
                "x_mm": _q0(dx_x, PREC_MM),
                "y_mm": _q0(dx_y, PREC_MM),
                "x_mil": _mm_to_mil(dx_x),
                "y_mil": _mm_to_mil(dx_y),
                "zoom_box_mil": _zoom_box_mil(dx_x, dx_y),
                "fix_patch_ids": [],
                "fix_native": False,
            }
        )
    return out


def _build_findings_list(
    *,
    target_net: str,
    voltage_v: float,
    ambient_temp_c: float,
    hotspots: list[dict[str, Any]],
    vias: list[dict[str, Any]],
    splits: list[dict[str, Any]],
    coupled_res: CoupledElectroThermal25DResult | None,
    traces: Sequence[TraceSegment] | None = None,
    thresholds: Any | None = None,
    board: BoardGeometry | None = None,
) -> list[dict[str, Any]]:
    """Build a unified, DRC-style prioritized list of actionable PCB findings."""
    findings: list[dict[str, Any]] = []

    if coupled_res is not None:
        th = coupled_res.thermal_result
        default_th_layer = str(th.layer_names[0]) if th.layer_names else ""
        top_th = th.hotspots[0] if th.hotspots else None
        temp_finding = _build_temp_finding(
            target_net=target_net,
            peak_temp_c=th.peak_temp_c,
            ambient_temp_c=ambient_temp_c,
            thermal_runaway_risk=bool(coupled_res.thermal_runaway_risk),
            hotspot_x_mm=float(top_th.x_mm) if top_th is not None else 0.0,
            hotspot_y_mm=float(top_th.y_mm) if top_th is not None else 0.0,
            hotspot_layer=top_th.layer if top_th is not None else None,
            default_layer=default_th_layer,
            thresholds=thresholds,
        )
        if temp_finding is not None:
            findings.append(temp_finding)
        findings.extend(
            _build_device_tj_findings(
                target_net=target_net,
                device_results=getattr(th, "device_results", None),
                default_layer=default_th_layer,
                board=board,
            )
        )

    for v in vias:
        if v["status"] not in {"OVERLOAD", "WARNING"}:
            continue
        findings.append(
            {
                "id": make_finding_id(
                    "via", v["net"], v["start_layer"], v["x_mm"], v["y_mm"], v["via_id"]
                ),
                "category": "via",
                "rule": "过孔载流",
                "severity_level": v["severity_level"],
                "title": v["title"],
                "net": v["net"],
                "layer": f"{v['start_layer']}->{v['end_layer']}",
                "layer_display": v["layer_display"],
                "explanation": v["explanation"],
                "fix_suggestion": v["fix_suggestion"],
                "x_mm": v["x_mm"],
                "y_mm": v["y_mm"],
                "x_mil": v["x_mil"],
                "y_mil": v["y_mil"],
                "zoom_box_mil": v["zoom_box_mil"],
                **_guidance_fields(v),
            }
        )

    hotspot_merge_radius = (
        float(thresholds.hotspot_merge_radius_mm)
        if thresholds is not None and hasattr(thresholds, "hotspot_merge_radius_mm")
        else _HOTSPOT_MERGE_RADIUS_MM
    )
    for h in _merge_nearby_hotspots(hotspots, traces, merge_radius_mm=hotspot_merge_radius):
        findings.append(
            {
                "id": make_finding_id("ir_drop", target_net, h["layer"], h["x_mm"], h["y_mm"]),
                "category": "ir_drop",
                "rule": "电源压降/载流",
                "severity_level": h["severity_level"],
                "title": h["title"],
                "net": target_net,
                "layer": h["layer"],
                "layer_display": h["layer_display"],
                "explanation": h["explanation"],
                "fix_suggestion": h["fix_suggestion"],
                "x_mm": h["x_mm"],
                "y_mm": h["y_mm"],
                "x_mil": h["x_mil"],
                "y_mil": h["y_mil"],
                "zoom_box_mil": h["zoom_box_mil"],
                **_guidance_fields(h),
                "merged_count": int(h.get("merged_count", 1)),
            }
        )

    for sp in splits:
        findings.append(
            {
                "id": sp["id"],
                "fix_patch_ids": sp["fix_patch_ids"],
                "fix_native": sp["fix_native"],
                "category": "return_path",
                "rule": "地平面回流",
                "kind": sp.get("kind"),
                "kind_label": sp.get("kind_label"),
                "ref_layer": sp.get("ref_layer"),
                "length_mm": sp.get("length_mm"),
                "severity_level": sp["severity_level"],
                "title": sp["title"],
                "net": sp["net"],
                "layer": sp["layer"],
                "layer_display": sp["layer_display"],
                "explanation": sp["explanation"],
                "fix_suggestion": sp["fix_suggestion"],
                "x_mm": sp["x_mm"],
                "y_mm": sp["y_mm"],
                "x_mil": sp["x_mil"],
                "y_mil": sp["y_mil"],
                "zoom_box_mil": sp["zoom_box_mil"],
                "merged_count": int(sp.get("merged_count", 1)),
                **_guidance_fields(sp),
            }
        )

    cat_order = {"thermal": 0, "via": 1, "ir_drop": 2, "return_path": 3}
    findings.sort(
        key=lambda item: (
            SEVERITY_RANK.get(item["severity_level"], 2),
            cat_order.get(item["category"], 9),
            str(item.get("net", "")),
            str(item.get("layer", "")),
            float(item.get("x_mm", 0.0)),
            float(item.get("y_mm", 0.0)),
            str(item.get("id", "")),
        )
    )
    return findings


def _return_violations(
    crossings: Sequence[BoardReturnPathCrossing],
    patch_res: PatchGenerationResult,
    *,
    thresholds: Any | None = None,
    rule_overrides: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    eff_crossings = _filter_low_speed_crossings(crossings, rule_overrides)
    fixes = patch_res.return_fixes()
    rp_payload = []
    for cr in eff_crossings:
        mx = 0.5 * (cr.start_mm[0] + cr.end_mm[0])
        my = 0.5 * (cr.start_mm[1] + cr.end_mm[1])
        patch = fixes.get(cr.finding_id)
        stitch_pt = (patch.params["x_mm"], patch.params["y_mm"]) if patch else None
        merged_count = int(getattr(cr, "merged_count", 1) or 1)
        rdesc = _call_with_thresholds(
            describe_return_path,
            net=cr.net,
            layer=cr.layer,
            ref_layer=cr.ref_layer,
            kind=cr.kind.value,
            length_mm=float(cr.length_mm),
            severity_score=float(cr.severity_score),
            stitching_net=cr.stitching_net,
            stitch_xy_mm=stitch_pt,
            distance_mm=cr.max_transition_via_dist_mm,
            merged_count=merged_count,
            thresholds=thresholds,
        )
        rp_payload.append(
            {
                "id": cr.finding_id,
                "fix_patch_ids": [patch.patch_id] if patch else [],
                "fix_native": bool(patch),
                "net": cr.net,
                "layer": cr.layer,
                "layer_display": rdesc["layer_display"],
                "ref_layer": cr.ref_layer,
                "ref_layer_display": rdesc["ref_layer_display"],
                "kind": cr.kind.value,
                "kind_label": rdesc["kind_label"],
                "length_mm": _q0(cr.length_mm, PREC_MM),
                "merged_count": merged_count,
                "antipad_vias": [asdict(v) for v in cr.antipad_vias],
                "stitching_net": cr.stitching_net or "GND",
                "severity": _q0(cr.severity_score, 3),
                "severity_level": rdesc["severity_level"],
                "x_mm": _q0(mx, PREC_MM),
                "y_mm": _q0(my, PREC_MM),
                "x_mil": _mm_to_mil(mx),
                "y_mil": _mm_to_mil(my),
                "zoom_box_mil": _zoom_box_mil(mx, my),
                "stitch_via_mil": (
                    {
                        "x_mil": _mm_to_mil(stitch_pt[0]),
                        "y_mil": _mm_to_mil(stitch_pt[1]),
                    }
                    if stitch_pt is not None
                    else None
                ),
                "message": rdesc["explanation"],
                "note_raw": cr.note,
                "title": rdesc["title"],
                "explanation": rdesc["explanation"],
                "fix_suggestion": rdesc["fix_suggestion"],
                **_guidance_fields(rdesc),
            }
        )
    return rp_payload


def _return_feed_rows(entry: CachedBoardEntry, cache: _ReturnPathCache) -> list[dict[str, Any]]:
    """Restore the rest of a sliced analysis from its board-wide audit on first use."""
    with entry._rail_cache_lock:
        last = entry.last_analysis_payload or {}
        rows = entry.last_rp_crossings or last.get("return_path_violations") or []
    total = (last.get("summary") or {}).get("split_crossings_count", 0)
    if len(rows) >= total or not entry.geometry_hash:
        return rows
    key = _audit_geometry_key(entry.geometry_hash, entry.intent)
    audit = cache.get(key + (":perf" if last.get("performance_mode") else ""))
    if (
        not audit
        or len(audit.crossings) != total
        or any(
            row.get("id") != crossing.finding_id
            for row, crossing in zip(rows, audit.crossings, strict=False)
        )
    ):
        return rows
    fixes = PatchGenerationResult(
        [
            AdditivePatch(p["patch_id"], PatchKind.ADD_STITCHING_VIA, p["net"], p["layer"], p)
            for p in last.get("patches", [])
            if p.get("resolved_finding_ids")
        ]
    )
    restored = rows + _return_violations(audit.crossings[len(rows) :], fixes)
    with entry._rail_cache_lock:
        if last is entry.last_analysis_payload:
            entry.last_rp_crossings = restored
    return restored


def _return_feed_page(rows, query, offset, limit):
    """Build filter choices before narrowing the result, then page the matches."""

    def param(key):
        return (query.get(key) or [""])[0]

    net, kind, term = param("net"), param("kind"), param("q").strip().casefold()
    severity_filter = param("severity").strip().lower()
    if param("hide_passed") == "1":
        rows = [
            r
            for r in rows
            if str(r.get("severity_level", "")).lower() not in {"ok", "pass", "info", "low"}
        ]
    result = {}
    if param("facets") == "1":
        result["nets"] = sorted({r["net"] for r in rows if r.get("net")})
        result["kinds"] = {
            r["kind"]: r.get("kind_label") or r["kind"] for r in rows if r.get("kind")
        }
    if net:
        rows = [r for r in rows if r.get("net") == net]
    if kind:
        rows = [r for r in rows if r.get("kind") == kind]
    if severity_filter:
        def _norm_sev(row):
            s = str(row.get("severity_level") or row.get("severity") or "").strip().lower()
            if s in {"error", "err", "fail", "high", "critical"}:
                return "error"
            if s in {"warn", "warning", "medium"}:
                return "warn"
            return "ok"
        rows = [r for r in rows if _norm_sev(r) == severity_filter]
    if term:
        fields = ("net", "layer", "layer_display", "ref_layer", "ref_layer_display", "message")
        rows = [r for r in rows if any(term in str(r.get(k) or "").casefold() for k in fields)]
    sort_by = param("sort_by").strip().lower()
    sort_dir = param("sort_dir").strip().lower()
    if sort_by:
        reverse = sort_dir == "desc"
        sev_rank = {
            "error": 3,
            "err": 3,
            "fail": 3,
            "high": 3,
            "warn": 2,
            "warning": 2,
            "medium": 2,
            "ok": 0,
            "pass": 0,
        }
        if sort_by == "severity":
            rows = sorted(
                rows,
                key=lambda r: sev_rank.get(
                    str(r.get("severity_level") or r.get("severity") or "").strip().lower(),
                    1,
                ),
                reverse=reverse,
            )
        elif sort_by == "net":
            rows = sorted(rows, key=lambda r: str(r.get("net") or "").casefold(), reverse=reverse)
        elif sort_by == "layer":
            rows = sorted(
                rows,
                key=lambda r: str(r.get("layer_display") or r.get("layer") or "").casefold(),
                reverse=reverse,
            )
        elif sort_by in {"kind", "length_mm"}:
            rows = sorted(
                rows,
                key=lambda r: (
                    float(r["length_mm"]) if r.get("length_mm") is not None else -1.0,
                    str(r.get("kind_label") or r.get("kind") or "").casefold(),
                ),
                reverse=reverse,
            )
    page = rows[offset : offset + limit]
    return dict(
        result,
        total=len(rows),
        offset=offset,
        limit=limit,
        has_more=offset + len(page) < len(rows),
        items=page,
    )


def _enrich_layout_findings_mil(layout: dict[str, Any]) -> dict[str, Any]:
    rows = layout.get("findings")
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, dict) and "zoom_box_mil" not in row:
                x, y = row["x_mm"], row["y_mm"]
                row["x_mil"] = _mm_to_mil(x)
                row["y_mil"] = _mm_to_mil(y)
                row["zoom_box_mil"] = _zoom_box_mil(x, y)
    return layout


def _append_manual_layout_findings(findings: list[dict], layout: dict) -> None:
    """Board-wide advisories have a zoom target but never a native DC patch."""
    for row in layout["findings"]:
        if "zoom_box_mil" in row:
            findings.append(dict(row))
        else:
            x, y = row["x_mm"], row["y_mm"]
            findings.append(
                {
                    **row,
                    "x_mil": _mm_to_mil(x),
                    "y_mil": _mm_to_mil(y),
                    "zoom_box_mil": _zoom_box_mil(x, y),
                }
            )
    findings.sort(key=lambda row: SEVERITY_RANK.get(row.get("severity_level"), 2))


def _constraints_from_rule_overrides(
    rule_overrides: dict[str, Any] | None,
    *,
    base_kwargs: Mapping[str, Any] | None = None,
) -> PatchConstraints | None:
    kwargs: dict[str, Any] = dict(base_kwargs or {})
    if isinstance(rule_overrides, Mapping) and rule_overrides:
        valid_fields = {f.name for f in dataclass_fields(PatchConstraints)}
        float_mapping = {
            "clearance_mm": "clearance_mm",
            "antipad_clearance_mm": "antipad_clearance_mm",
            "board_edge_clearance_mm": "board_edge_clearance_mm",
            "hole_clearance_mm": "hole_clearance_mm",
            "stitch_via_drill_mm": "stitching_via_drill_mm",
            "stitch_via_pad_mm": "stitching_via_pad_mm",
            "current_via_drill_mm": "current_via_drill_mm",
            "current_via_pad_mm": "current_via_pad_mm",
            "thermal_via_drill_mm": "thermal_via_drill_mm",
            "thermal_via_pad_mm": "thermal_via_pad_mm",
            "min_trace_width_mm": "min_trace_width_mm",
            "max_trace_width_mm": "max_trace_width_mm",
            "default_trace_width_mm": "default_trace_width_mm",
            "widen_factor": "widen_factor",
            "min_thermal_via_rise_c": "min_thermal_via_rise_c",
            "j_error_a_mm2": "j_error_a_mm2",
            "via_target_temp_rise_c": "via_target_temp_rise_c",
        }
        for src_k, dst_k in float_mapping.items():
            if dst_k not in valid_fields:
                continue
            val = rule_overrides.get(src_k)
            if val is not None:
                try:
                    fval = float(val)
                    if math.isfinite(fval) and fval > 0.0:
                        kwargs[dst_k] = fval
                except (TypeError, ValueError):
                    pass
        if (
            "max_patches_per_kind" in valid_fields
            and rule_overrides.get("max_patches_per_kind") is not None
        ):
            with contextlib.suppress(TypeError, ValueError):
                ival = int(rule_overrides["max_patches_per_kind"])
                if ival > 0:
                    kwargs["max_patches_per_kind"] = ival
    return PatchConstraints(**kwargs) if kwargs else None


def _bridge_constraints(
    entry: CachedBoardEntry, rule_overrides: dict[str, Any] | None
) -> PatchConstraints | None:
    is_demo = entry.project_uuid == DEMO_PROJECT_KEY_SEED or entry.document_uuid == DEMO_PCB_UUID
    demo_defaults = (
        {
            "max_trace_width_mm": 2.0,
            "stitching_via_drill_mm": 0.32,
            "stitching_via_pad_mm": 0.65,
        }
        if is_demo
        else None
    )
    return _constraints_from_rule_overrides(rule_overrides, base_kwargs=demo_defaults)


def _generate_bridge_patches(
    entry: CachedBoardEntry,
    bundle: BoardAnalysisBundle,
    rule_overrides: dict[str, Any] | None = None,
) -> PatchGenerationResult:
    target_bundle = bundle
    if bundle.return_path_report is not None and _compile_low_speed_net_regex(rule_overrides) is not None:
        from dataclasses import replace

        filtered_cr = _filter_low_speed_crossings(
            bundle.return_path_report.crossings, rule_overrides
        )
        if len(filtered_cr) != len(bundle.return_path_report.crossings):
            filtered_rp = replace(
                bundle.return_path_report,
                crossings=filtered_cr,
                total_crossings=len(filtered_cr),
                passed=(len(filtered_cr) == 0),
            )
            target_bundle = replace(bundle, return_path_report=filtered_rp)
    constraints = _bridge_constraints(entry, rule_overrides)
    if constraints is not None:
        return generate_patches_for_bundle(target_bundle, constraints=constraints)
    return generate_patches_for_bundle(target_bundle)


def _is_widen_patch_dict(item: Mapping[str, Any]) -> bool:
    raw_kind = str(item.get("kind") or "").strip().lower()
    if raw_kind:
        return raw_kind in LINE_KINDS
    nested = item.get("params") if isinstance(item.get("params"), Mapping) else {}
    widen_keys = (
        "target_width_mm",
        "target_width_mil",
        "new_width_mm",
        "line_width_mil",
        "start_mm",
        "end_mm",
        "start_mil",
        "end_mil",
    )
    return any(k in item or k in nested for k in widen_keys)


def _parse_candidate_patch_dict(
    item: Mapping[str, Any],
    *,
    default_net: str,
    default_layer: str,
    index: int,
) -> AdditivePatch:
    nested = item.get("params")
    if nested is not None and not isinstance(nested, Mapping):
        raise BridgeValidationError(f"candidate_patches[{index}].params must be an object.")
    merged: dict[str, Any] = dict(nested) if isinstance(nested, Mapping) else {}
    for k, v in item.items():
        if k != "params" and v is not None:
            merged[k] = v

    raw_kind = str(item.get("kind") or "").strip().lower()
    if not raw_kind:
        kind = PatchKind.WIDEN_TRACE if _is_widen_patch_dict(item) else PatchKind.ADD_CURRENT_VIA
    else:
        try:
            kind = PatchKind(raw_kind)
        except ValueError as exc:
            raise BridgeValidationError(
                f"Unsupported patch kind '{raw_kind}' at candidate_patches[{index}]."
            ) from exc

    if widening_disabled(kind):
        raise BridgeValidationError(
            f"Unsupported patch kind '{kind}' at candidate_patches[{index}]."
        )

    patch_id = str(item.get("patch_id") or f"cand_{index}").strip() or f"cand_{index}"
    net = str(item.get("net") or default_net).strip() or default_net
    layer = str(item.get("layer") or default_layer).strip() or default_layer
    params: dict[str, Any] = {}

    if kind in ROUTED_KINDS or "routes_mm" in merged:
        params = {k: merged[k] for k in _LINE_KEYS if k in merged}
        patch = AdditivePatch(patch_id, kind, net, layer, params)
        try:
            parse_routes(patch)
        except ValueError as exc:
            raise BridgeValidationError(
                f"Invalid LINE ledger at candidate_patches[{index}]: {exc}"
            ) from exc
        return patch

    if kind == PatchKind.WIDEN_TRACE:
        if merged.get("start_mm") is not None:
            params["start_mm"] = _parse_point_2d_mm(
                merged["start_mm"], f"candidate_patches[{index}].start_mm"
            )
        elif merged.get("start_mil") is not None:
            params["start_mm"] = _parse_point_2d_mm(
                merged["start_mil"], f"candidate_patches[{index}].start_mil", scale=MIL_TO_MM
            )
        if merged.get("end_mm") is not None:
            params["end_mm"] = _parse_point_2d_mm(
                merged["end_mm"], f"candidate_patches[{index}].end_mm"
            )
        elif merged.get("end_mil") is not None:
            params["end_mm"] = _parse_point_2d_mm(
                merged["end_mil"], f"candidate_patches[{index}].end_mil", scale=MIL_TO_MM
            )
        if merged.get("x_mm") is not None and merged.get("y_mm") is not None:
            params["x_mm"] = _parse_finite_float(merged["x_mm"], f"candidate_patches[{index}].x_mm")
            params["y_mm"] = _parse_finite_float(merged["y_mm"], f"candidate_patches[{index}].y_mm")
        elif merged.get("x_mil") is not None and merged.get("y_mil") is not None:
            x_mil = _parse_finite_float(merged["x_mil"], f"candidate_patches[{index}].x_mil")
            y_mil = _parse_finite_float(merged["y_mil"], f"candidate_patches[{index}].y_mil")
            params["x_mm"] = x_mil * MIL_TO_MM
            params["y_mm"] = y_mil * MIL_TO_MM

        target_width_mm: float | None = None
        for key in ("new_width_mm", "target_width_mm", "width_mm"):
            if merged.get(key) is not None:
                target_width_mm = _parse_finite_float(
                    merged[key],
                    f"candidate_patches[{index}].{key}",
                    min_val=0.0,
                    exclusive_min=True,
                )
                break
        if target_width_mm is None:
            for key in ("target_width_mil", "line_width_mil"):
                if merged.get(key) is not None:
                    target_width_mm = (
                        _parse_finite_float(
                            merged[key],
                            f"candidate_patches[{index}].{key}",
                            min_val=0.0,
                            exclusive_min=True,
                        )
                        * MIL_TO_MM
                    )
                    break
        if target_width_mm is None:
            raise BridgeValidationError(
                f"widen_trace patch at candidate_patches[{index}] requires a positive "
                "'target_width_mm' (or 'target_width_mil' / 'width_mm')."
            )
        params["target_width_mm"] = target_width_mm
        if not (
            ("start_mm" in params and "end_mm" in params) or ("x_mm" in params and "y_mm" in params)
        ):
            raise BridgeValidationError(
                f"widen_trace patch at candidate_patches[{index}] requires "
                "(start_mm, end_mm) or (x_mm, y_mm)."
            )
    else:
        if merged.get("x_mm") is not None and merged.get("y_mm") is not None:
            params["x_mm"] = _parse_finite_float(merged["x_mm"], f"candidate_patches[{index}].x_mm")
            params["y_mm"] = _parse_finite_float(merged["y_mm"], f"candidate_patches[{index}].y_mm")
        elif merged.get("x_mil") is not None and merged.get("y_mil") is not None:
            x_mil = _parse_finite_float(merged["x_mil"], f"candidate_patches[{index}].x_mil")
            y_mil = _parse_finite_float(merged["y_mil"], f"candidate_patches[{index}].y_mil")
            params["x_mm"] = x_mil * MIL_TO_MM
            params["y_mm"] = y_mil * MIL_TO_MM
        else:
            raise BridgeValidationError(
                f"Via patch at candidate_patches[{index}] requires (x_mm, y_mm) or (x_mil, y_mil)."
            )
        if merged.get("drill_mm") is not None:
            drill_mm = _parse_finite_float(
                merged["drill_mm"],
                f"candidate_patches[{index}].drill_mm",
                min_val=0.0,
                exclusive_min=True,
            )
        elif merged.get("hole_mil") is not None:
            drill_mm = (
                _parse_finite_float(
                    merged["hole_mil"],
                    f"candidate_patches[{index}].hole_mil",
                    min_val=0.0,
                    exclusive_min=True,
                )
                * MIL_TO_MM
            )
        else:
            drill_mm = 0.3
        if merged.get("pad_mm") is not None:
            pad_mm = _parse_finite_float(
                merged["pad_mm"],
                f"candidate_patches[{index}].pad_mm",
                min_val=0.0,
                exclusive_min=True,
            )
        elif merged.get("diameter_mil") is not None:
            pad_mm = (
                _parse_finite_float(
                    merged["diameter_mil"],
                    f"candidate_patches[{index}].diameter_mil",
                    min_val=0.0,
                    exclusive_min=True,
                )
                * MIL_TO_MM
            )
        else:
            pad_mm = max(drill_mm * 2.0, 0.5)
        params["drill_mm"] = drill_mm
        params["pad_mm"] = pad_mm
        if isinstance(merged.get("start_layer"), str) and merged["start_layer"].strip():
            params["start_layer"] = merged["start_layer"].strip()
        if isinstance(merged.get("end_layer"), str) and merged["end_layer"].strip():
            params["end_layer"] = merged["end_layer"].strip()

    return AdditivePatch(patch_id=patch_id, kind=kind, net=net, layer=layer, params=params)


def _compute_what_if_delta_metrics(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
) -> dict[str, Any]:
    b_drop = float(before.get("max_drop_mv", 0.0) or 0.0)
    a_drop = float(after.get("max_drop_mv", 0.0) or 0.0)
    d_drop = a_drop - b_drop
    d_drop_pct = (d_drop / b_drop * 100.0) if abs(b_drop) > 1e-9 else 0.0

    b_j = float(before.get("peak_j_a_per_mm2", 0.0) or 0.0)
    a_j = float(after.get("peak_j_a_per_mm2", 0.0) or 0.0)
    d_j = a_j - b_j

    b_ov = int(before.get("overloaded_vias_count", 0) or 0)
    a_ov = int(after.get("overloaded_vias_count", 0) or 0)

    b_rp = int(before.get("split_crossings_count", 0) or 0)
    a_rp = int(after.get("split_crossings_count", 0) or 0)

    delta: dict[str, Any] = {
        "max_drop_mv": _q0(d_drop, PREC_MV),
        "max_drop_pct": _q0(d_drop_pct, PREC_PCT),
        "peak_j_a_per_mm2": _q0(d_j, PREC_J),
        "overloaded_vias_count": a_ov - b_ov,
        "split_crossings_count": a_rp - b_rp,
    }
    if before.get("peak_temp_c") is not None and after.get("peak_temp_c") is not None:
        delta["peak_temp_c"] = _q0(
            float(after["peak_temp_c"]) - float(before["peak_temp_c"]), PREC_TEMP_C
        )
    if before.get("loop_drop_mv") is not None and after.get("loop_drop_mv") is not None:
        delta["loop_drop_mv"] = _q0(
            float(after["loop_drop_mv"]) - float(before["loop_drop_mv"]), PREC_MV
        )
    return delta
