"""Resolve a small read-only geometry trial against one imported board."""

from __future__ import annotations

import math
from dataclasses import replace

import numpy as np
from shapely import LineString, Point

from eprjphys.core.evidence import compare_metrics, mounting_review
from eprjphys.patching.copper_routes import plan_widen, strap_patch
from eprjphys.patching.generator import (
    PatchConstraints,
    _get_cached_scene,
    _get_cached_spatial_index,
    verify_patch_clearance,
)
from eprjphys.patching.joint_candidates import Candidate, GeometryCandidates
from eprjphys.patching.line_edits import BIND_MM, LINE_KINDS, is_line_plan, parse_routes, same_line
from eprjphys.patching.models import AdditivePatch, PatchKind, widening_disabled
from eprjphys.solvers.joint_impedance import PdnSweep, bound_capacitors
from eprjphys.solvers.mesh_25d import ViaSpec


def describe_patch(board, patch):
    """Keep all original coordinates. A displayed rounded route cannot be replayed safely."""
    item = patch.to_compact_dict(include_rationale=True)
    item["params"] = dict(patch.params)
    if is_line_plan(patch):
        sources = [r.source for r in parse_routes(patch) if r.source]
        item["trace_indices"] = [
            i for i, trace in enumerate(board.traces) if any(same_line(t, trace) for t in sources)
        ]
    target = {"net": patch.net, "layer": patch.layer}
    if patch.kind == PatchKind.ADD_COPPER_STRAP:
        target.update(object_kind="polygon_neck", neck_width_mm=patch.params.get("neck_width_mm"))
        target["support_mm"] = patch.params["routes_mm"][0].get("support")
    elif patch.kind in LINE_KINDS:
        target.update(object_kind="trace", original_width_mm=patch.params.get("original_width_mm"))
        target["trace_indices"] = item.get("trace_indices", [])
        for i in target["trace_indices"]:
            t = board.traces[i]
            a, b = patch.params.get("start_mm"), patch.params.get("end_mm")
            if a and b and math.dist(t.start_mm, a) < BIND_MM and math.dist(t.end_mm, b) < BIND_MM:
                target.update(trace_index=i, start_mm=t.start_mm, end_mm=t.end_mm)
                break
    elif patch.kind == PatchKind.FIT_MLCC:
        target.update(object_kind="mlcc", refdes=patch.params["refdes"])
    else:
        target.update(object_kind="via_site", x_mm=patch.params["x_mm"], y_mm=patch.params["y_mm"])
    item["target_object"] = target
    return item


def compare_pdn(before, after, *, ground, temp_c, options, applied):
    """Rebuild the load-pad PDN on both virtual geometries with their own fitted BOM."""
    parts = {p.params["refdes"]: p for p in applied if p.kind == PatchKind.FIT_MLCC}
    result = {
        "status": "evaluated",
        "model": "load_pad_series_rlc_spreading",
        "band_hz": options.get("band_hz", [1e4, 3e8]),
    }
    values = []
    for key, bundle in (("before", before), ("after", after)):
        caps = bound_capacitors(
            bundle.board, ground, bundle.target_net, bundle.voltage_v, temp_c, bundle.layout_intent
        )
        sweep = PdnSweep(
            bundle.board,
            bundle.target_net,
            bundle.source_refs,
            bundle.sink_refs,
            caps,
            options,
            None,
        )
        if bundle.current_a <= 0:
            raise ValueError("PDN preview requires a positive solved rail current.")
        resistance = bundle.ir_result.joule_power_w / bundle.current_a**2
        band = sweep.evaluate({}, resistance)
        values.append(
            {
                "pdn.peak_ohm": band["peak_ohm"],
                "pdn.local_peak_ohm": band["local_peaks"][0]["ohm"] if band["local_peaks"] else 0.0,
            }
        )
        result[key] = {**band, "copper_r_ohm": resistance}
        result[key]["capacitors"] = [
            dict(
                refdes=ref,
                effective_f=caps[ref].capacitance_f,
                esr_ohm=caps[ref].esr_ohm,
                total_esl_h=caps[ref].esl_h,
                mounting_esl_nh=caps[ref].mounting_esl_h * 1e9,
            )
            for ref in parts
        ]
    result.update(compare_metrics(*values))
    result["delta"] = {
        "peak_ohm": result["after"]["peak_ohm"] - result["before"]["peak_ohm"],
        "peak_hz": result["after"]["peak_hz"] - result["before"]["peak_hz"],
    }
    models = (after.layout_intent.models or {}).get("capacitors", {}) if after.layout_intent else {}
    review = []
    for ref, site in caps.items():
        if site.power_net != after.target_net:
            continue
        source = (
            parts[ref].params.get("model_source")
            if ref in parts
            else "heuristic"
            if ref not in models
            else None
        )
        item = mounting_review(site, model_source=source)
        if ref in parts:
            item.update(
                selected_in_winner=True,
                mpn=parts[ref].params["mpn"],
                requires_engineering_review=True,
            )
        if item["requires_engineering_review"]:
            review.append(item)
    return result, review


def _gradient(ir, h):
    """Maximum local grid difference, not an estimate of a particular trace's resistance."""
    layer = ir.layer_names.index(h["layer"])
    row = int(np.argmin(abs(ir.y_coords_mm - h["y_mm"])))
    col = int(np.argmin(abs(ir.x_coords_mm - h["x_mm"])))
    active, volts = ir.active_mask[layer], ir.voltage_v[layer]
    if not active[row, col]:
        return None
    slopes = [
        abs(float(volts[y, x] - volts[row, col])) * 1000 / spacing
        for y, x, spacing in (
            (row, col + 1, ir.dx_mm),
            (row, col - 1, ir.dx_mm),
            (row + 1, col, ir.dy_mm),
            (row - 1, col, ir.dy_mm),
        )
        if 0 <= y < active.shape[0] and 0 <= x < active.shape[1] and active[y, x]
    ]
    return round(max(slopes), 6) if slopes and all(map(math.isfinite, slopes)) else None


def link_hotspots(board, net, hotspots, ir):
    """Attach matching objects only within the footprint of the hotspot cell."""
    radius = math.hypot(ir.dx_mm, ir.dy_mm) / 2
    cfg = PatchConstraints()
    index = _get_cached_spatial_index(board)
    scene = _get_cached_scene(board, cfg)
    indices = {id(t): i for i, t in enumerate(board.traces)}
    targets = {}
    for h in hotspots:
        point = Point(h["x_mm"], h["y_mm"])
        h["net"] = net
        layer, xy = h["layer"], (h["x_mm"], h["y_mm"])
        t = index.find_nearest_trace(net, layer, *xy, radius + cfg.max_trace_width_mm / 2)
        h["candidate_directions"] = ["add_current_via"]
        if t is not None:
            gap = LineString((t.start_mm, t.end_mm)).distance(point) - t.width_mm / 2
            if gap <= radius:
                i = indices[id(t)]
                h.update(
                    object_kind="trace",
                    editable=t.editable,
                    trace_index=i,
                    current_width_mm=t.width_mm,
                    start_mm=t.start_mm,
                    end_mm=t.end_mm,
                    copper_gap_mm=round(max(gap, 0), 6),
                )
                if t.editable and widening_disabled(PatchKind.WIDEN_TRACE):
                    continue
                low = max(t.width_mm + cfg.min_trace_widen_delta_mm, scene.limits.minimum)
                high = min(cfg.max_trace_width_mm, max(low, t.width_mm * cfg.widen_factor))
                if t.editable and low <= high:
                    h["candidate_directions"] = ["widen_trace", "shove_trace", "add_current_via"]
                    targets.setdefault(
                        ("trace", i),
                        dict(
                            net=net,
                            layer=layer,
                            object_kind="trace",
                            trace_index=i,
                            current_width_mm=t.width_mm,
                            start_mm=t.start_mm,
                            end_mm=t.end_mm,
                            trial_width_range_mm=[low, high],
                            local_gradient_mv_per_mm=_gradient(ir, h),
                        ),
                    )
                    continue
        # A spatial near-hit alone is insufficient to call a normal pour a bottleneck.
        width = max(0.5, 2 * scene.limits.minimum)
        if index.could_have_narrow_throat(net, layer, xy, width):
            strap = strap_patch(scene, net, layer, xy, width, "probe")
            if strap is not None:
                h.update(object_kind="polygon_neck", candidate_directions=["add_copper_strap"])
                targets.setdefault(
                    ("neck", layer, xy),
                    dict(
                        net=net,
                        layer=layer,
                        object_kind="polygon_neck",
                        x_mm=xy[0],
                        y_mm=xy[1],
                        neck_width_mm=strap.params["neck_width_mm"],
                        target_width_mm=width,
                        local_gradient_mv_per_mm=_gradient(ir, h),
                    ),
                )
    return list(targets.values())


def _as_candidate(patch):
    if patch.kind in LINE_KINDS:
        return Candidate("W", patch)
    if patch.kind == PatchKind.FIT_MLCC:
        return Candidate("M", patch)
    p = patch.params
    span = patch.layer.split("->")
    via = ViaSpec(
        p["x_mm"],
        p["y_mm"],
        p.get("drill_mm", 0.3),
        p.get("start_layer", span[0]),
        p.get("end_layer", span[-1]),
        pad_mm=p.get("pad_mm", 0.6),
        net=patch.net,
        via_id=patch.patch_id,
    )
    return Candidate("K", patch, via=via)


def _point(values):
    if (
        not isinstance(values, (list, tuple))
        or len(values) != 2
        or any(type(v) not in (int, float) or not math.isfinite(v) for v in values)
    ):
        raise ValueError("invalid_trace_anchors")
    return values


def _locate_trace(board, net, item):
    index = item.get("trace_index")
    if index is not None:
        if type(index) is not int or not 0 <= index < len(board.traces):
            raise ValueError("unknown_trace")
        possible = [(index, board.traces[index])]
    else:
        if not item.get("layer"):
            raise ValueError("missing_trace_locator")
        possible = enumerate(board.traces)
    endpoints = "start_mm" in item or "end_mm" in item
    if endpoints:
        a, b = _point(item.get("start_mm")), _point(item.get("end_mm"))
    point = None
    if "x_mm" in item or "y_mm" in item:
        point = Point(_point((item.get("x_mm"), item.get("y_mm"))))
    if not endpoints and point is None and index is None:
        raise ValueError("missing_trace_locator")
    matches = []
    for i, t in possible:
        if t.net != net or item.get("layer", t.layer) != t.layer:
            continue
        if endpoints and not any(
            math.dist(t.start_mm, p) <= BIND_MM and math.dist(t.end_mm, q) <= BIND_MM
            for p, q in ((a, b), (b, a))
        ):
            continue
        if point is not None:
            distance = LineString((t.start_mm, t.end_mm)).distance(point)
            if distance > t.width_mm / 2 + BIND_MM:
                continue
        matches.append(i)
    if not matches:
        raise ValueError("stale_trace_geometry" if index is not None else "unknown_trace")
    if len(matches) > 1:
        raise ValueError("ambiguous_trace")
    if not board.traces[matches[0]].editable:
        raise ValueError("non_editable_trace")
    return matches[0]


def _width_hint(builder, index, requested):
    """Largest width found by bounded bisection. It is not a global clearance guarantee."""
    trace = builder.board.traces[index]
    low = trace.width_mm + builder.constraints.min_trace_widen_delta_mm
    high = min(requested, builder.constraints.max_trace_width_mm)
    if low > high or not plan_widen(builder.routes, trace, low)[0]:
        return None
    for _ in range(9):
        mid = (low + high) / 2
        if plan_widen(builder.routes, trace, mid)[0]:
            low = mid
        else:
            high = mid
    return low


def _build(builder, raw, ident, caps, catalog, volts, temp):
    item = dict(raw)
    kind = item.pop("kind", "widen_trace" if "trace_index" in item else None)
    if kind not in {v.value for v in PatchKind}:
        raise ValueError("unsupported_kind")
    kind = PatchKind(kind)
    if widening_disabled(kind):
        raise ValueError("unsupported_kind")
    net = item.pop("net", builder.ground if kind == PatchKind.ADD_STITCHING_VIA else builder.net)
    if (
        net not in builder.nets
        or (
            kind in LINE_KINDS | {PatchKind.FIT_MLCC, PatchKind.ADD_CURRENT_VIA}
            and net != builder.net
        )
        or (kind == PatchKind.ADD_STITCHING_VIA and net != builder.ground)
    ):
        raise ValueError("unmodelled_net")
    params = item.get("params", item)
    if not isinstance(params, dict):
        raise ValueError("invalid_params")
    if "routes_mm" in params:
        if kind not in LINE_KINDS:
            raise ValueError("invalid_route_ledger")
        patch = AdditivePatch(ident, kind, net, item.get("layer", ""), dict(params))
        ok, why = verify_patch_clearance(builder.board, patch, builder.constraints)
        if not ok:
            raise ValueError("stale_trace_geometry" if why == "stale_trace" else why)
        if kind != PatchKind.ADD_COPPER_STRAP and (
            "trace_index" in params or "start_mm" in params or "end_mm" in params
        ):
            # The displayed seed and the ledger must identify the same source object.
            try:
                i = _locate_trace(builder.board, net, {**params, "layer": patch.layer})
            except ValueError as exc:
                raise ValueError("stale_trace_geometry") from exc
            t = builder.board.traces[i]
            if (
                not any(same_line(t, r.source) for r in parse_routes(patch))
                or abs(params.get("original_width_mm", t.width_mm) - t.width_mm) > BIND_MM
            ):
                raise ValueError("stale_trace_geometry")
        return _as_candidate(patch), None
    if "params" not in item:
        if kind == PatchKind.FIT_MLCC:
            allowed = {"refdes", "mpn"}
        elif kind in LINE_KINDS:
            allowed = {"layer", "x_mm", "y_mm", "target_width_mm"}
            if kind != PatchKind.ADD_COPPER_STRAP:
                allowed.update({"trace_index", "start_mm", "end_mm"})
        else:
            allowed = {"x_mm", "y_mm", "drill_mm", "pad_mm", "start_layer", "end_layer"}
        if item.keys() - allowed:
            raise ValueError("unknown_candidate_field")
    if kind == PatchKind.FIT_MLCC:
        if not params.get("refdes") or not params.get("mpn"):
            raise ValueError("missing_refdes_or_mpn")
        if params["refdes"] not in builder.parts:
            raise ValueError("unknown_refdes")
        if "params" in item and "component_id" in params:
            full = AdditivePatch(ident, kind, net, item.get("layer", ""), params)
            if not verify_patch_clearance(builder.board, full)[0]:
                raise ValueError("stale_bom_site")
        return builder.mlcc(
            dict(refdes=params["refdes"], mpn=params["mpn"]),
            ident,
            caps=caps,
            catalog=catalog,
            volts=volts,
            temp=temp,
        )
    if kind in {PatchKind.WIDEN_TRACE, PatchKind.SHOVE_TRACE}:
        trace = dict(params)
        if "layer" in item:
            trace["layer"] = item["layer"]
        index = _locate_trace(builder.board, net, trace)
        return builder.explicit(
            dict(kind="widen_trace", trace_index=index, target_width_mm=params["target_width_mm"]),
            ident,
        )
    if kind == PatchKind.ADD_COPPER_STRAP:
        return builder.explicit({**params, "kind": kind, "layer": item["layer"], "net": net}, ident)
    if kind == PatchKind.ADD_PAD_VIA:
        raise ValueError("use_patch_ref_for_pad_via")
    via = {
        k: params[k]
        for k in ("x_mm", "y_mm", "drill_mm", "pad_mm", "start_layer", "end_layer")
        if k in params
    }
    if any(
        v.net == net and math.dist((v.x_mm, v.y_mm), (via["x_mm"], via["y_mm"])) <= 0.05
        for v in builder.board.vias
    ):
        raise ValueError("duplicate_via")
    candidate, why = builder.explicit({"kind": "add_current_via", **via, "net": net}, ident)
    if candidate:
        candidate = replace(candidate, patch=replace(candidate.patch, kind=kind))
    return candidate, "invalid_via_size" if why == "via_size" else why


def compile_semantic_candidates(
    board,
    raw_candidates,
    *,
    default_net,
    default_gnd_net,
    voltage_v,
    temp_c,
    catalog=None,
    existing=(),
    intent=None,
):
    """Use joint eligibility without ranking. Preserve request order and report every rejection."""
    if len(existing) + len(raw_candidates) > 128:
        raise ValueError("Preview at most 128 patches at a time.")
    if catalog is not None and (not isinstance(catalog, dict) or len(catalog) > 128):
        raise ValueError("Provide at most 128 MLCC models keyed by MPN.")
    builder = (
        GeometryCandidates(board, default_net, default_gnd_net, [default_net, default_gnd_net])
        if raw_candidates
        else None
    )
    chosen = []
    rejected = []
    seen = {p.patch_id for p in existing}
    if len(seen) != len(existing):
        raise ValueError("Duplicate patch ID. Submit each patch once.")
    raw_indexes = {}
    candidates = [_as_candidate(p) for p in existing if not widening_disabled(p.kind)]
    caps = None
    for n, request in enumerate(raw_candidates):
        if isinstance(request, AdditivePatch):
            params = dict(request.params)
            if request.kind == PatchKind.WIDEN_TRACE and "target_width_mm" not in params:
                params["target_width_mm"] = params.get("new_width_mm", params.get("width_mm"))
            request = dict(
                patch_id=request.patch_id,
                kind=request.kind,
                net=request.net,
                layer=request.layer,
                params=params,
            )
        if not isinstance(request, dict):
            raise ValueError("Provide a candidate object.")
        request = dict(request)
        ident = request.pop("patch_id", f"candidate-{n + 1:04d}")
        if not isinstance(ident, str) or not ident.strip() or len(ident) > 128:
            raise ValueError("Provide a nonempty patch ID up to 128 characters.")
        if ident in seen:
            raise ValueError(f"Duplicate patch ID {ident}. Submit each patch once.")
        seen.add(ident)
        raw_indexes[ident] = n
        if request.get("kind") == PatchKind.FIT_MLCC and caps is None:
            caps = bound_capacitors(board, default_gnd_net, default_net, voltage_v, temp_c, intent)
        try:
            candidate, why = _build(builder, request, ident, caps, catalog or {}, voltage_v, temp_c)
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            candidate, why = None, str(exc) if isinstance(exc, ValueError) else "invalid_parameters"
        if candidate is None:
            row = dict(patch_id=ident, reason=why, index=n)
            index = request.get("trace_index")
            width = request.get("target_width_mm")
            if (
                not widening_disabled(PatchKind.WIDEN_TRACE)
                and type(index) is int
                and 0 <= index < len(board.traces)
                and board.traces[index].net == default_net
                and board.traces[index].editable
                and type(width) in (int, float)
                and math.isfinite(width)
            ):
                hint = _width_hint(builder, index, width)
                if hint is not None:
                    row["max_feasible_width_mm"] = hint
            rejected.append(row)
            continue
        candidates.append(candidate)
    for candidate in candidates:
        patch = candidate.patch
        clearance = (
            builder.clearance
            if builder
            else (getattr(board.design_rules, "min_clearance_mm", None) or 0.15)
        )
        conflict = next((other for other in chosen if candidate.conflicts(other, clearance)), None)
        if conflict:
            rejected.append(
                dict(
                    patch_id=patch.patch_id,
                    reason="conflicting_patch",
                    conflicts_with=conflict.patch.patch_id,
                    **(
                        {"index": raw_indexes[patch.patch_id]}
                        if patch.patch_id in raw_indexes
                        else {}
                    ),
                )
            )
        else:
            chosen.append(candidate)
    rejected.sort(key=lambda r: r.get("index", -1))
    return [item.patch for item in chosen], rejected
