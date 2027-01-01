"""Re-check of an updated board and the comparison report."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eprjphys.core.evidence import compare_metrics, prediction_vs_actual
from eprjphys.core.intent import PowerIntent
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.orchestration.analysis import (
    RAIL_ARGUMENTS,
    SOLVE_ARGUMENTS,
    BoardAnalysisBundle,
    forward_arguments,
    run_board_analysis,
)
from eprjphys.orchestration.board_cache import (
    _revision_comparison,
    compute_board_revision_fingerprint,
)
from eprjphys.orchestration.comparison import (
    _bundle_metrics_dict,
    _coerce_patch_status_entries,
    _comparison_origin,
    _compute_delta_metrics,
    _trial_conditions,
    _trial_values,
    build_before_after_comparison,
    comparison_to_dict,
)
from eprjphys.orchestration.summaries import build_html_report_data
from eprjphys.patching.generator import DowngradedRecommendation, PatchGenerationResult
from eprjphys.report.html_report import (
    BeforeAfterComparison,
    PatchStatusEntry,
    render_interactive_html_report,
)


@dataclass(slots=True)
class RecheckResult:
    after_bundle: BoardAnalysisBundle
    before_metrics: dict[str, Any]
    after_metrics: dict[str, Any]
    delta_metrics: dict[str, Any]
    comparison: BeforeAfterComparison
    revision: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.revision,
            **compare_metrics(self.before_metrics, self.after_metrics),
            "board_name": self.after_bundle.board.name,
            "net": self.after_bundle.target_net,
            "before": dict(self.before_metrics),
            "after": dict(self.after_metrics),
            "delta": dict(self.delta_metrics),
            "comparison": comparison_to_dict(
                self.comparison,
                before_metrics=self.before_metrics,
                after_metrics=self.after_metrics,
            ),
        }


def run_recheck(
    before_bundle_or_summary: BoardAnalysisBundle | Mapping[str, Any],
    updated_board_or_path: BoardGeometry | Path | str,
    *,
    pcb_index: int | None = None,
    after_bundle: BoardAnalysisBundle | None = None,
    expected_prediction: Mapping[str, Any] | None = None,
    stackup_preset: str | None = None,
    patch_entries: Sequence[PatchStatusEntry | Mapping[str, Any]] = (),
    downgrade_advice: Sequence[DowngradedRecommendation] = (),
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
    skip_return_path: bool = False,
    top_n: int = 10,
    max_grid_cells: int = 500_000,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    refine_3d_rois: bool = False,
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
) -> RecheckResult:
    """Re-read an updated board (bypassing stale cache), re-solve, and assemble Before/After."""
    _perf_budget = current_performance_budget()
    if _perf_budget is not None and max_grid_cells == 500_000:
        max_grid_cells = max(max_grid_cells, _perf_budget.max_grid_cells)
    if isinstance(before_bundle_or_summary, BoardAnalysisBundle):
        before_m = _bundle_metrics_dict(before_bundle_or_summary)
        net = net or before_bundle_or_summary.target_net
        source_refs = source_refs or before_bundle_or_summary.source_refs
        sink_refs = sink_refs or before_bundle_or_summary.sink_refs
        voltage_v = voltage_v if voltage_v is not None else before_bundle_or_summary.voltage_v
        current_a = current_a if current_a is not None else before_bundle_or_summary.current_a
        sink_currents = (
            sink_currents if sink_currents is not None else before_bundle_or_summary.sink_currents
        )
        sink_weights = (
            sink_weights if sink_weights is not None else before_bundle_or_summary.sink_weights
        )
        device_powers_w = (
            device_powers_w
            if device_powers_w is not None
            else before_bundle_or_summary.device_powers_w
        )
    else:
        raw_b = dict(before_bundle_or_summary)
        before_m = {
            "max_drop_mv": float(raw_b.get("max_drop_mv", raw_b.get("max_ir_drop_mv", 0.0)) or 0.0),
            "min_voltage_v": raw_b.get("min_voltage_v"),
            "peak_j_a_per_mm2": raw_b.get(
                "peak_j_a_per_mm2", raw_b.get("peak_current_density_a_per_mm2")
            ),
            "peak_temp_c": raw_b.get("peak_temp_c"),
            "peak_temp_rise_c": raw_b.get("peak_temp_rise_c"),
            "overloaded_vias_count": int(
                raw_b.get("overloaded_vias_count", raw_b.get("via_overloaded_count", 0)) or 0
            ),
            "warning_vias_count": int(raw_b.get("warning_vias_count", 0) or 0),
            "split_crossings_count": int(
                raw_b.get("split_crossings_count", raw_b.get("return_path_crossings", 0)) or 0
            ),
        }
        if raw_b.get("loop_drop_mv") is not None:
            before_m["loop_drop_mv"] = float(raw_b["loop_drop_mv"])

    if after_bundle is None:
        after_bundle = run_board_analysis(
            updated_board_or_path,
            pcb_index=pcb_index,
            dc_grid_origin_mm=_comparison_origin(before_bundle_or_summary, coupled),
            intent=intent,
            max_grid_cells=max_grid_cells,
            force_refresh=True,
            **forward_arguments(locals(), *RAIL_ARGUMENTS, *SOLVE_ARGUMENTS),
        )
    after_m = _bundle_metrics_dict(after_bundle)
    delta_m = _compute_delta_metrics(before_m, after_m)
    comparison = build_before_after_comparison(
        before_m,
        after_bundle,
        patch_entries=patch_entries,
        downgrade_advice=downgrade_advice,
        comparison_mode="post_patch",
    )
    revision = (
        _revision_comparison(
            before_bundle_or_summary.source_board or before_bundle_or_summary.board,
            after_bundle.source_board or after_bundle.board,
        )
        if isinstance(before_bundle_or_summary, BoardAnalysisBundle)
        else dict(
            evaluation_kind="actual_board_recheck", board_modified_on_disk=False,
            board_changed=None, geometry_changed=None, bom_changed=None,
            before_board_fingerprint=before_bundle_or_summary.get("board_fingerprint"),
            after_board_fingerprint=compute_board_revision_fingerprint(
                after_bundle.source_board or after_bundle.board
            ),
            recheck_notice="unknown_before_snapshot",
        )
    )
    conditions = _trial_conditions(
        before_bundle_or_summary if isinstance(before_bundle_or_summary, BoardAnalysisBundle)
        else after_bundle, dx_mm, kind="actual_board_recheck",
    )
    revision.update(conditions)
    if expected_prediction is not None:
        revision["prediction_vs_actual"] = prediction_vs_actual(
            expected_prediction, revision, net=after_bundle.target_net,
            actual_mv=delta_m["max_drop_mv"], baseline_mv=before_m["max_drop_mv"],
            conditions=conditions["trial_conditions"],
            after_conditions=_trial_values(after_bundle),
        )
    return RecheckResult(
        after_bundle=after_bundle,
        before_metrics=before_m,
        after_metrics=after_m,
        delta_metrics=delta_m,
        comparison=comparison,
        revision=revision,
    )


def render_comparison_html(
    before: BoardAnalysisBundle | Mapping[str, Any],
    after_bundle: BoardAnalysisBundle,
    *,
    patch_result: PatchGenerationResult | None = None,
    patch_entries: Sequence[PatchStatusEntry | Mapping[str, Any]] = (),
    downgrade_advice: Sequence[DowngradedRecommendation] = (),
    ambient_temp_c: float = 25.0,
    comparison_mode: str = "post_patch",
    out_path: Path | None = None,
) -> str:
    """Render a standalone offline HTML Before/After comparison report."""
    downgrades = list(downgrade_advice)
    if not downgrades and patch_result is not None:
        downgrades = list(patch_result.downgrade_advice)

    entries = _coerce_patch_status_entries(patch_entries)
    if not entries and patch_result is not None:
        entries = [
            PatchStatusEntry(
                patch_id=p.patch_id,
                kind=p.kind.value,
                net=p.net,
                layer=p.layer,
                status="applied",
                new_drc_errors=0,
                summary=p.rationale,
            )
            for p in patch_result.patches
        ]

    comparison = build_before_after_comparison(
        before,
        after_bundle,
        patch_entries=entries,
        downgrade_advice=downgrades,
        comparison_mode=comparison_mode,
    )
    report_data = build_html_report_data(
        after_bundle,
        patch_result=patch_result,
        comparison=comparison,
        ambient_temp_c=ambient_temp_c,
    )
    return render_interactive_html_report(report_data, out_path=out_path)
