"""In-memory what-if trials. The source board is never modified."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eprjphys.core.evidence import compare_metrics
from eprjphys.core.intent import PowerIntent
from eprjphys.core.ir import BoardGeometry, Via
from eprjphys.core.payload import PREC_MM
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.units import MIL_TO_MM
from eprjphys.orchestration.analysis import (
    RAIL_ARGUMENTS,
    SOLVE_ARGUMENTS,
    BoardAnalysisBundle,
    forward_arguments,
    run_board_analysis,
)
from eprjphys.orchestration.common import _q0
from eprjphys.orchestration.comparison import (
    _bundle_metrics_dict,
    _comparison_origin,
    _compute_delta_metrics,
    _trial_conditions,
)
from eprjphys.patching.line_edits import LINE_KINDS
from eprjphys.patching.models import AdditivePatch, PatchKind
from eprjphys.patching.virtual_apply import VirtualPatchSummary, apply_patches_to_geometry
from eprjphys.solvers.mesh_25d import BoardDiscretization


def _default_via_span(board: BoardGeometry) -> tuple[str, str]:
    layers = board.copper_layers()
    if len(layers) >= 2:
        return layers[0].name, layers[-1].name
    if len(layers) == 1:
        return layers[0].name, layers[0].name
    return "TopLayer", "BottomLayer"


def inject_virtual_vias(
    board: BoardGeometry,
    candidate_vias: Sequence[Mapping[str, Any] | AdditivePatch | Via],
    *,
    default_net: str | None = None,
) -> tuple[BoardGeometry, list[Via]]:
    """Return an in-memory copy of `board` with `candidate_vias` appended (no disk mutation)."""
    default_start, default_end = _default_via_span(board)
    injected: list[Via] = []

    for item in candidate_vias:
        if isinstance(item, Via):
            injected.append(item)
            continue
        if isinstance(item, AdditivePatch):
            if item.kind not in {
                PatchKind.ADD_CURRENT_VIA,
                PatchKind.ADD_THERMAL_VIA,
                PatchKind.ADD_STITCHING_VIA,
            }:
                continue
            p = item.params
            drill = float(p.get("drill_mm", 0.3))
            pad = float(p.get("pad_mm", max(drill * 2.0, 0.5)))
            injected.append(
                Via(
                    net=item.net or default_net or "",
                    x_mm=float(p["x_mm"]),
                    y_mm=float(p["y_mm"]),
                    drill_mm=drill,
                    pad_mm=pad,
                    start_layer=str(p.get("start_layer") or default_start),
                    end_layer=str(p.get("end_layer") or default_end),
                )
            )
            continue
        if isinstance(item, Mapping):
            if item.get("x_mm") is not None and item.get("y_mm") is not None:
                x_mm = float(item["x_mm"])
                y_mm = float(item["y_mm"])
            elif item.get("x_mil") is not None and item.get("y_mil") is not None:
                x_mm = float(item["x_mil"]) * MIL_TO_MM
                y_mm = float(item["y_mil"]) * MIL_TO_MM
            else:
                raise ValueError(
                    "Each candidate via must provide either (x_mm, y_mm) or (x_mil, y_mil)."
                )
            if item.get("drill_mm") is not None:
                drill_mm = float(item["drill_mm"])
            elif item.get("hole_mil") is not None:
                drill_mm = float(item["hole_mil"]) * MIL_TO_MM
            else:
                drill_mm = 0.3
            if item.get("pad_mm") is not None:
                pad_mm = float(item["pad_mm"])
            elif item.get("diameter_mil") is not None:
                pad_mm = float(item["diameter_mil"]) * MIL_TO_MM
            else:
                pad_mm = max(drill_mm * 2.0, 0.5)
            net_name = str(item.get("net") or default_net or "").strip()
            start_layer = str(item.get("start_layer") or default_start)
            end_layer = str(item.get("end_layer") or default_end)
            injected.append(
                Via(
                    net=net_name,
                    x_mm=x_mm,
                    y_mm=y_mm,
                    drill_mm=drill_mm,
                    pad_mm=pad_mm,
                    start_layer=start_layer,
                    end_layer=end_layer,
                )
            )
            continue
        raise TypeError(f"Unsupported candidate via spec: {type(item)!r}")

    cloned = BoardGeometry(
        name=board.name,
        source_eda=board.source_eda,
        stackup=list(board.stackup),
        nets=dict(board.nets),
        polygons=list(board.polygons),
        traces=list(board.traces),
        vias=[*board.vias, *injected],
        pads=list(board.pads),
        keepouts=list(board.keepouts),
        components=list(board.components),
        net_classes=list(board.net_classes),
        variants=list(board.variants),
        outline=board.outline,
        pours=list(board.pours),
        layer_id_to_name=dict(board.layer_id_to_name),
        parse_warnings=list(board.parse_warnings),
        design_rules=board.design_rules,
    )
    return cloned, injected


def _coerce_what_if_patch(
    item: AdditivePatch | Mapping[str, Any],
    *,
    default_net: str,
    default_layer: str,
    index: int,
) -> AdditivePatch:
    """Normalize an `AdditivePatch` or dict payload into an `AdditivePatch` for virtual apply."""
    if isinstance(item, AdditivePatch):
        if item.net or not default_net:
            return item
        return AdditivePatch(
            patch_id=item.patch_id,
            kind=item.kind,
            net=default_net,
            layer=item.layer or default_layer,
            params=dict(item.params),
            rationale=item.rationale,
            fallback_advice=item.fallback_advice,
        )
    if not isinstance(item, Mapping):
        raise TypeError(f"Unsupported candidate patch spec: {type(item)!r}")

    raw_kind = str(item.get("kind") or "").strip().lower()
    if not raw_kind:
        raise ValueError("Candidate patch dict must specify 'kind'.")
    try:
        kind = PatchKind(raw_kind)
    except ValueError as exc:
        raise ValueError(f"Unsupported candidate patch kind: {raw_kind!r}") from exc

    params: dict[str, Any] = dict(item["params"]) if isinstance(item.get("params"), Mapping) else {}
    for key in (
        "routes_mm",
        "trace_index",
        "clearances_mm",
        "segment_count",
        "start_mm",
        "end_mm",
        "x_mm",
        "y_mm",
        "target_width_mm",
        "new_width_mm",
        "width_mm",
        "current_width_mm",
        "drill_mm",
        "pad_mm",
        "start_layer",
        "end_layer",
    ):
        if key not in params and item.get(key) is not None:
            params[key] = item[key]

    if "x_mm" not in params and item.get("x_mil") is not None:
        params["x_mm"] = float(item["x_mil"]) * MIL_TO_MM
    if "y_mm" not in params and item.get("y_mil") is not None:
        params["y_mm"] = float(item["y_mil"]) * MIL_TO_MM
    if "drill_mm" not in params and item.get("hole_mil") is not None:
        params["drill_mm"] = float(item["hole_mil"]) * MIL_TO_MM
    if "pad_mm" not in params and item.get("diameter_mil") is not None:
        params["pad_mm"] = float(item["diameter_mil"]) * MIL_TO_MM
    if (
        "target_width_mm" not in params
        and "new_width_mm" not in params
        and "width_mm" not in params
        and item.get("target_width_mil") is not None
    ):
        params["target_width_mm"] = float(item["target_width_mil"]) * MIL_TO_MM

    if "start_mm" not in params and isinstance(item.get("start_mil"), (list, tuple)):
        sm = item["start_mil"]
        if len(sm) == 2:
            params["start_mm"] = (float(sm[0]) * MIL_TO_MM, float(sm[1]) * MIL_TO_MM)
    if "end_mm" not in params and isinstance(item.get("end_mil"), (list, tuple)):
        em = item["end_mil"]
        if len(em) == 2:
            params["end_mm"] = (float(em[0]) * MIL_TO_MM, float(em[1]) * MIL_TO_MM)

    return AdditivePatch(
        patch_id=str(item.get("patch_id") or f"whatif_patch_{index}"),
        kind=kind,
        net=str(item.get("net") or default_net).strip(),
        layer=str(item.get("layer") or default_layer).strip(),
        params=params,
        rationale=str(item.get("rationale") or ""),
    )


@dataclass(slots=True)
class WhatIfResult:
    before_bundle: BoardAnalysisBundle
    after_bundle: BoardAnalysisBundle
    injected_vias: list[Via]
    before_metrics: dict[str, Any]
    after_metrics: dict[str, Any]
    delta_metrics: dict[str, Any]
    applied_patches_count: int = 0
    widened_traces_count: int = 0
    patch_summary: VirtualPatchSummary | None = None
    preview: dict[str, Any] | None = None
    conditions: dict[str, Any] | None = None
    pdn_preview: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "board_name": self.before_bundle.board.name,
            "net": self.before_bundle.target_net,
            "injected_vias_count": len(self.injected_vias),
            "injected_vias": [
                {
                    "net": v.net,
                    "x_mm": _q0(v.x_mm, PREC_MM),
                    "y_mm": _q0(v.y_mm, PREC_MM),
                    "drill_mm": _q0(v.drill_mm, PREC_MM),
                    "pad_mm": _q0(v.pad_mm, PREC_MM),
                    "start_layer": v.start_layer,
                    "end_layer": v.end_layer,
                }
                for v in self.injected_vias
            ],
            "applied_patches_count": int(self.applied_patches_count),
            "widened_traces_count": int(self.widened_traces_count),
            "before": dict(self.before_metrics),
            "after": dict(self.after_metrics),
            "delta": dict(self.delta_metrics),
        }
        if self.patch_summary is not None:
            out["applied_patch_ids"] = list(self.patch_summary.applied_patch_ids)
            out["added_straps"] = self.patch_summary.added_straps
            out["added_route_segments"] = self.patch_summary.added_route_segments
            if self.patch_summary.skipped_patches:
                out["skipped_patches"] = [
                    {"patch_id": pid, "reason": reason}
                    for pid, reason in self.patch_summary.skipped_patches
                ]
        if self.preview is not None:
            out["preview"] = self.preview
            out.update(self.conditions or {})
            skipped = [*self.preview["rejected"], *out.get("skipped_patches", [])]
            out["skipped_patches"] = skipped
            out["requested_count"] = self.preview["requested"]
            out["skipped_patches_count"] = len(skipped)
            out["complete"] = not skipped and (
                self.applied_patches_count == self.preview["requested"]
            )
            out["status"] = (
                "complete"
                if out["complete"]
                else ("partial" if self.applied_patches_count else "blocked")
            )
            out["whatif_status"] = {
                "complete": "all_applied",
                "partial": "partial_applied",
                "blocked": "none_applied",
            }[out["status"]]
            out.update(compare_metrics(self.before_metrics, self.after_metrics))
            if self.pdn_preview:
                out["pdn_preview"] = self.pdn_preview
                out["metrics_comparison"].update(self.pdn_preview["metrics_comparison"])
                for k in ("improved_metrics", "degraded_metrics"):
                    out[k].extend(self.pdn_preview[k])
            reasons = list(out.get("review_reasons", []))
            if out["degraded_metrics"]:
                reasons.append("metric_regression")
            if not out["complete"]:
                reasons.append("incomplete_preview")
            if self.preview["legacy_vias_unchecked"]:
                reasons.append("unchecked_legacy_vias")
            evidence = out["evidence_summary"]
            geometry = {"complete": "pass", "partial": "partial", "blocked": "fail"}[out["status"]]
            if self.preview["legacy_vias_unchecked"]:
                geometry = "skipped" if not self.preview["patches"] else "partial"
            evidence["evidence_levels"]["geometric_check"] = geometry
            evidence["skipped_or_blocked"] = {"skipped_count": len(skipped)}
            evidence["unconfirmed_assumptions"] = list(
                dict.fromkeys([*evidence["unconfirmed_assumptions"], *reasons])
            )
            if reasons or evidence["review_items"]:
                evidence.update(
                    requires_engineering_review=True, physical_confidence="review_required"
                )
            out.update(
                review_required=evidence["requires_engineering_review"], review_reasons=reasons
            )
        return out


def run_what_if(
    board_or_path: BoardGeometry | Path | str,
    candidate_vias: Sequence[Mapping[str, Any] | AdditivePatch | Via] = (),
    *,
    discretization: BoardDiscretization | None = None,
    candidate_patches: Sequence[AdditivePatch | Mapping[str, Any]] | None = None,
    geometry_requests: Sequence[Mapping[str, Any]] | None = None,
    catalog: Mapping[str, Any] | None = None,
    include_pdn_preview: bool = False,
    pdn: Mapping[str, Any] | None = None,
    stackup_preset: str | None = None,
    baseline_bundle: BoardAnalysisBundle | None = None,
    net: str | None = None,
    intent: PowerIntent | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    device_powers_w: Mapping[str, float] | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float | None = None,
    skip_return_path: bool = True,
    top_n: int = 10,
    max_grid_cells: int = 500_000,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
) -> WhatIfResult:
    """Apply candidate vias/patches to an in-memory copy of `BoardGeometry` and compare."""
    _perf_budget = current_performance_budget()
    if _perf_budget is not None and max_grid_cells == 500_000:
        max_grid_cells = max(max_grid_cells, _perf_budget.max_grid_cells)
    if baseline_bundle is None:
        # The virtual board below must always get a freshly built graph.
        before_bundle = run_board_analysis(
            board_or_path,
            discretization=discretization,
            intent=intent,
            max_grid_cells=max_grid_cells,
            **forward_arguments(locals(), *RAIL_ARGUMENTS, *SOLVE_ARGUMENTS),
        )
    else:
        before_bundle = baseline_bundle

    default_layer, _ = _default_via_span(before_bundle.board)
    via_only_items: list[Mapping[str, Any] | AdditivePatch | Via] = []
    legacy_lines: list[AdditivePatch] = []
    patches_to_apply: list[AdditivePatch] = []
    for idx, item in enumerate(candidate_vias):
        is_widen_patch = (isinstance(item, AdditivePatch) and item.kind in LINE_KINDS) or (
            isinstance(item, Mapping) and str(item.get("kind") or "").strip().lower() in LINE_KINDS
        )
        if is_widen_patch:
            assert isinstance(item, (AdditivePatch, Mapping))
            line = _coerce_what_if_patch(
                item,
                default_net=before_bundle.target_net,
                default_layer=default_layer,
                index=idx,
            )
            if geometry_requests is not None:
                # Older clients sent LINEs through candidate_vias, sometimes in mils.
                # Keep these out of the unchecked via path and validate them like new requests.
                legacy_lines.append(line)
            else:
                patches_to_apply.append(line)
        else:
            via_only_items.append(item)

    if geometry_requests is None and candidate_patches:
        # Preserve the internal AdditivePatch and legacy endpoint-based interfaces.
        semantic = [
            p
            for p in candidate_patches
            if isinstance(p, Mapping)
            and (
                "trace_index" in p
                or p.get("kind") == PatchKind.FIT_MLCC
                or ("params" not in p and "start_mm" not in p and "start_mil" not in p)
            )
        ]
        if semantic:
            geometry_requests = semantic
            candidate_patches = [p for p in candidate_patches if p not in semantic]
    if candidate_patches:
        offset = len(patches_to_apply)
        for idx, patch_item in enumerate(candidate_patches):
            patches_to_apply.append(
                _coerce_what_if_patch(
                    patch_item,
                    default_net=before_bundle.target_net,
                    default_layer=default_layer,
                    index=offset + idx,
                )
            )

    work_board = before_bundle.board
    injected: list[Via] = []
    patch_summary: VirtualPatchSummary | None = None
    widened_traces_count = 0
    applied_patches_count = 0

    if via_only_items or (not patches_to_apply and not geometry_requests):
        work_board, injected = inject_virtual_vias(
            work_board,
            via_only_items,
            default_net=before_bundle.target_net,
        )
        applied_patches_count += len(injected)

    preview = None
    ground = (
        gnd_net
        or (before_bundle.layout_intent and before_bundle.layout_intent.primary_ground_net())
        or "GND"
    )
    temp_c = (
        ambient_temp_c
        if ambient_temp_c is not None
        else (before_bundle.layout_intent.ambient_temp_c if before_bundle.layout_intent else 25.0)
    )
    if geometry_requests is None and (
        include_pdn_preview or any(p.kind == PatchKind.FIT_MLCC for p in patches_to_apply)
    ):
        geometry_requests = []
    if geometry_requests is not None:
        from eprjphys.patching.semantic_candidates import (
            compile_semantic_candidates,
            describe_patch,
        )

        requested = len(candidate_vias) + len(candidate_patches or []) + len(geometry_requests)
        patches_to_apply, rejected = compile_semantic_candidates(
            work_board,
            [*legacy_lines, *geometry_requests],
            default_net=before_bundle.target_net,
            default_gnd_net=ground,
            voltage_v=before_bundle.voltage_v,
            temp_c=temp_c,
            existing=patches_to_apply,
            intent=before_bundle.layout_intent,
            catalog=catalog,
        )
        preview = {
            "requested": requested,
            "patches": [describe_patch(work_board, p) for p in patches_to_apply],
            "rejected": rejected,
            "legacy_vias_unchecked": len(via_only_items),
            "native_drc": "skipped",
            "native_readback": "skipped",
            "physical_verification": "unverified",
        }
    if patches_to_apply:
        vias_before_n = len(work_board.vias)
        work_board, patch_summary = apply_patches_to_geometry(work_board, patches_to_apply)
        if len(work_board.vias) > vias_before_n:
            injected.extend(work_board.vias[vias_before_n:])
        widened_traces_count = int(patch_summary.widened_traces)
        applied_patches_count += len(patch_summary.applied_patch_ids)

    applied = [
        p
        for p in patches_to_apply
        if patch_summary and p.patch_id in patch_summary.applied_patch_ids
    ]
    after_intent = before_bundle.layout_intent or intent
    has_mlcc = any(p.kind == PatchKind.FIT_MLCC for p in applied)
    if has_mlcc:
        from eprjphys.patching.joint_synthesis import updated_bom_intent

        after_intent = updated_bom_intent(after_intent, applied)
    after_bundle = run_board_analysis(
        work_board,
        dc_grid_origin_mm=_comparison_origin(before_bundle, coupled),
        net=before_bundle.target_net,
        intent=after_intent,
        intent_path=intent_path,
        source_refs=before_bundle.source_refs,
        sink_refs=before_bundle.sink_refs,
        voltage_v=before_bundle.voltage_v,
        current_a=before_bundle.current_a,
        sink_currents=before_bundle.sink_currents,
        sink_weights=before_bundle.sink_weights,
        device_powers_w=before_bundle.device_powers_w,
        max_grid_cells=max_grid_cells,
        **forward_arguments(locals(), *SOLVE_ARGUMENTS),
    )

    before_m = _bundle_metrics_dict(before_bundle)
    after_m = _bundle_metrics_dict(after_bundle)
    delta_m = _compute_delta_metrics(before_m, after_m)
    conditions = _trial_conditions(before_bundle, dx_mm) if preview is not None else None
    pdn_preview = None
    if has_mlcc or include_pdn_preview:
        from eprjphys.patching.semantic_candidates import compare_pdn

        pdn_preview, reviews = compare_pdn(
            before_bundle,
            after_bundle,
            ground=ground,
            temp_c=temp_c,
            options=dict(pdn or {}),
            applied=applied,
        )
        assert conditions is not None
        conditions["evidence_summary"]["review_items"] = reviews
        if has_mlcc:
            conditions["review_reasons"].append("confirm_bom_and_model")
    return WhatIfResult(
        before_bundle=before_bundle,
        after_bundle=after_bundle,
        injected_vias=injected,
        before_metrics=before_m,
        after_metrics=after_m,
        delta_metrics=delta_m,
        applied_patches_count=applied_patches_count,
        widened_traces_count=widened_traces_count,
        patch_summary=patch_summary,
        preview=preview,
        conditions=conditions,
        pdn_preview=pdn_preview,
    )
