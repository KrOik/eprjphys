"""Metrics and before/after comparison of solved bundles."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from typing import Any

from eprjphys.core.dc_precheck import dc_grid
from eprjphys.core.evidence import evidence_summary, parameter_sources
from eprjphys.core.payload import PREC_J, PREC_MV, PREC_PCT, PREC_RATIO, PREC_TEMP_C, quantize_float
from eprjphys.orchestration.analysis import BoardAnalysisBundle, _extract_loop_drop_mv
from eprjphys.orchestration.common import _q0
from eprjphys.patching.generator import DowngradedRecommendation
from eprjphys.report.html_report import BeforeAfterComparison, PatchStatusEntry


def _comparison_origin(before, coupled):
    """Match the reference DC lattice across crops. Thermal grids cover the full board."""
    if coupled or not isinstance(before, BoardAnalysisBundle):
        return None
    lower = dc_grid(before.ir_result).get("grid_lower_mm")
    return tuple(lower) if lower else None


def _trial_values(bundle: BoardAnalysisBundle) -> dict[str, Any]:
    return {
        "source_refs": sorted(bundle.source_refs),
        "sink_refs": sorted(bundle.sink_refs),
        "sink_currents": bundle.sink_currents,
        "sink_weights": bundle.sink_weights,
        "ambient_temp_c": bundle.precheck.get("copper_temp_c"),
        "coupled": bundle.coupled_result is not None,
        "device_powers_w": bundle.device_powers_w if bundle.coupled_result else None,
        "current_a": bundle.current_a,
        "voltage_v": bundle.voltage_v,
        **dc_grid(bundle.ir_result),
        "stackup_preset": bundle.board.stackup_preset,
        "mesh_check": "local_roi" if getattr(bundle.roi_result, "rois", ()) else "unchecked",
        "return_path_checked": bundle.return_path_report is not None,
        "loop_drop_computed": bundle.loop_ir_result is not None,
        "skipped_sinks": sorted(bundle.ir_result.skipped_sinks),
    }


def _trial_conditions(bundle, requested_dx_mm, *, kind="virtual_prediction", geometry="skipped"):
    """Record effective inputs, without copying local paths into the report."""
    origins = bundle.input_sources
    ir = bundle.ir_result
    refined = bool(getattr(bundle.roi_result, "rois", ()))
    reasons = []
    if not origins.get("rail_confirmed"):
        reasons.append("unconfirmed_rail")
    if ir.skipped_sinks:
        reasons.append("skipped_sinks")
    if bundle.precheck.get("mode") == "normalized":
        reasons.append("normalized_unit_current")
    evidence = evidence_summary(
        kind,
        sources=parameter_sources(origins),
        requested_dx_mm=requested_dx_mm,
        effective_dx_mm=ir.dx_mm,
        refined=refined,
        geometry=geometry,
        reasons=reasons,
        numerical={"balance_passed": ir.balance.passed if ir.balance else None},
    )
    return {
        "evaluation_kind": kind,
        "board_modified_on_disk": False,
        "input_sources": origins,
        "evidence_summary": evidence,
        "review_required": evidence["requires_engineering_review"],
        "review_reasons": reasons,
        "trial_conditions": _trial_values(bundle),
    }


def _bundle_metrics_dict(bundle: BoardAnalysisBundle) -> dict[str, Any]:
    ir = bundle.ir_result
    max_drop_mv = float(ir.max_ir_drop_v) * 1.0e3
    min_v = float(ir.reference_voltage_v - ir.max_ir_drop_v)
    peak_t = (
        quantize_float(bundle.coupled_result.peak_temp_c, PREC_TEMP_C)
        if bundle.coupled_result is not None
        else None
    )
    peak_tr = (
        quantize_float(bundle.coupled_result.peak_temp_rise_c, PREC_TEMP_C)
        if bundle.coupled_result is not None
        else None
    )
    loop_mv = _extract_loop_drop_mv(bundle.loop_ir_result)
    out: dict[str, Any] = {
        "max_drop_mv": _q0(max_drop_mv, PREC_MV),
        "min_voltage_v": _q0(min_v, 5),
        "peak_j_a_per_mm2": _q0(ir.peak_current_density_a_per_mm2, PREC_J),
        "peak_temp_c": peak_t,
        "peak_temp_rise_c": peak_tr,
        "overloaded_vias_count": int(bundle.via_report.overloaded_count),
        "warning_vias_count": int(bundle.via_report.warning_count),
        "via_max_utilization": _q0(bundle.via_report.max_utilization, PREC_RATIO),
        "split_crossings_count": (
            len(bundle.return_path_report.crossings) if bundle.return_path_report is not None else 0
        ),
    }
    if loop_mv is not None:
        out["loop_drop_mv"] = _q0(loop_mv, PREC_MV)
    return out


def _compute_delta_metrics(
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


def _coerce_patch_status_entries(
    raw_entries: Sequence[PatchStatusEntry | Mapping[str, Any]] | None,
) -> list[PatchStatusEntry]:
    if not raw_entries:
        return []
    out: list[PatchStatusEntry] = []
    for item in raw_entries:
        if isinstance(item, PatchStatusEntry):
            out.append(item)
        elif isinstance(item, Mapping):
            out.append(
                PatchStatusEntry(
                    patch_id=str(item.get("patch_id") or "patch"),
                    kind=str(item.get("kind") or "add_current_via"),
                    net=str(item.get("net") or ""),
                    layer=str(item.get("layer") or "TopLayer"),
                    status=str(item.get("status") or "applied"),
                    new_drc_errors=int(item.get("new_drc_errors", 0) or 0),
                    summary=str(item.get("summary") or item.get("description") or ""),
                )
            )
    return out


def build_before_after_comparison(
    before: BoardAnalysisBundle | Mapping[str, Any],
    after_bundle: BoardAnalysisBundle,
    *,
    patch_entries: Sequence[PatchStatusEntry | Mapping[str, Any]] = (),
    downgrade_advice: Sequence[DowngradedRecommendation] = (),
    comparison_mode: str = "post_patch",
) -> BeforeAfterComparison:
    """Build `BeforeAfterComparison`, populating optional Phase 2 fields when supported."""
    b_m = _bundle_metrics_dict(before) if isinstance(before, BoardAnalysisBundle) else dict(before)
    a_m = _bundle_metrics_dict(after_bundle)

    entries = _coerce_patch_status_entries(patch_entries)
    kwargs: dict[str, Any] = {
        "before_max_ir_drop_mv": float(b_m.get("max_drop_mv", 0.0) or 0.0),
        "after_max_ir_drop_mv": float(a_m.get("max_drop_mv", 0.0) or 0.0),
        "before_peak_temp_c": b_m.get("peak_temp_c"),
        "after_peak_temp_c": a_m.get("peak_temp_c"),
        "before_peak_j_a_per_mm2": b_m.get("peak_j_a_per_mm2"),
        "after_peak_j_a_per_mm2": a_m.get("peak_j_a_per_mm2"),
        "before_return_crossings": int(b_m.get("split_crossings_count", 0) or 0),
        "after_return_crossings": int(a_m.get("split_crossings_count", 0) or 0),
        "patch_entries": entries,
        "downgrade_advice": list(downgrade_advice),
    }

    # Feature-detect optional Phase 2 fields added by @ux-panel on BeforeAfterComparison.
    comp_fields = {f.name for f in dataclasses.fields(BeforeAfterComparison)}
    optional_values: dict[str, Any] = {
        "net": after_bundle.target_net,
        "comparison_mode": comparison_mode,
        "before_overloaded_vias": int(b_m.get("overloaded_vias_count", 0) or 0),
        "after_overloaded_vias": int(a_m.get("overloaded_vias_count", 0) or 0),
        "before_loop_drop_mv": b_m.get("loop_drop_mv"),
        "after_loop_drop_mv": a_m.get("loop_drop_mv"),
    }
    for k, v in optional_values.items():
        if k in comp_fields:
            kwargs[k] = v

    return BeforeAfterComparison(**kwargs)


def comparison_to_dict(
    comparison: BeforeAfterComparison,
    *,
    before_metrics: Mapping[str, Any] | None = None,
    after_metrics: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Serialize `BeforeAfterComparison` to canonical JSON dict for HTTP/MCP responses."""
    b_ov = getattr(comparison, "before_overloaded_vias", None)
    if b_ov is None and before_metrics is not None:
        b_ov = int(before_metrics.get("overloaded_vias_count", 0) or 0)
    a_ov = getattr(comparison, "after_overloaded_vias", None)
    if a_ov is None and after_metrics is not None:
        a_ov = int(after_metrics.get("overloaded_vias_count", 0) or 0)

    b_loop = getattr(comparison, "before_loop_drop_mv", None)
    if b_loop is None and before_metrics is not None:
        b_loop = before_metrics.get("loop_drop_mv")
    a_loop = getattr(comparison, "after_loop_drop_mv", None)
    if a_loop is None and after_metrics is not None:
        a_loop = after_metrics.get("loop_drop_mv")

    out: dict[str, Any] = {
        "before_max_ir_drop_mv": _q0(comparison.before_max_ir_drop_mv, PREC_MV),
        "after_max_ir_drop_mv": _q0(comparison.after_max_ir_drop_mv, PREC_MV),
        "before_peak_temp_c": (
            quantize_float(comparison.before_peak_temp_c, PREC_TEMP_C)
            if comparison.before_peak_temp_c is not None
            else None
        ),
        "after_peak_temp_c": (
            quantize_float(comparison.after_peak_temp_c, PREC_TEMP_C)
            if comparison.after_peak_temp_c is not None
            else None
        ),
        "before_peak_j_a_per_mm2": (
            quantize_float(comparison.before_peak_j_a_per_mm2, PREC_J)
            if comparison.before_peak_j_a_per_mm2 is not None
            else None
        ),
        "after_peak_j_a_per_mm2": (
            quantize_float(comparison.after_peak_j_a_per_mm2, PREC_J)
            if comparison.after_peak_j_a_per_mm2 is not None
            else None
        ),
        "before_overloaded_vias": b_ov,
        "after_overloaded_vias": a_ov,
        "before_return_crossings": int(comparison.before_return_crossings),
        "after_return_crossings": int(comparison.after_return_crossings),
        "patch_entries": [
            {
                "patch_id": p.patch_id,
                "kind": p.kind,
                "net": p.net,
                "layer": p.layer,
                "status": p.status,
                "new_drc_errors": int(p.new_drc_errors),
                "summary": p.summary,
            }
            for p in comparison.patch_entries
        ],
    }
    if b_loop is not None or a_loop is not None:
        out["before_loop_drop_mv"] = (
            quantize_float(float(b_loop), PREC_MV) if b_loop is not None else None
        )
        out["after_loop_drop_mv"] = (
            quantize_float(float(a_loop), PREC_MV) if a_loop is not None else None
        )
    return out
