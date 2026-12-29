"""Multi-rail health scan and board-to-board comparison."""

from __future__ import annotations

import contextvars
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eprjphys.core.dc_precheck import (
    DEFAULT_POWER_GRID_CELLS,
    EnvelopePolicy,
    envelope_spec,
    most_valuable_question,
    nominal_loads,
    resolve_precheck,
    screening_options,
)
from eprjphys.core.evidence import evidence_summary, parameter_sources, prediction_vs_actual
from eprjphys.core.intent import DEFAULT_MAX_IR_DROP_MV, PowerIntent, is_ground_net_name
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.payload import (
    PREC_A,
    PREC_MV,
    PREC_PCT,
    PREC_RATIO,
    PREC_TEMP_C,
    PREC_V,
    normalize_path_str,
    quantize_float,
)
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.progressive import current_progressive_tracker
from eprjphys.core.stackup_presets import apply_stackup_preset
from eprjphys.orchestration.analysis import _extract_loop_drop_mv, run_board_analysis
from eprjphys.orchestration.board_cache import (
    _ensure_board,
    _revision_comparison,
    load_board_cached,
)
from eprjphys.orchestration.common import _q0, _seal_pipeline_dict, _write_json_result
from eprjphys.orchestration.comparison import _trial_values
from eprjphys.orchestration.intent_io import load_or_draft_intent
from eprjphys.report.board_diff import compute_board_diff, render_board_diff_markdown
from eprjphys.solvers.impedance import scan_board_impedance
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.progressive_hooks import check_solver_cancelled, record_progress_hook
from eprjphys.solvers.return_path import scan_board_return_paths
from eprjphys.solvers.safe_current_envelope import envelope_health, solve_safe_current_envelope
from eprjphys.solvers.worker_runner import SolverWorkerError


@dataclass(slots=True)
class RailScanItem:
    rank: int
    net: str
    health_level: str  # "error" | "warn" | "ok"
    severity_score: float
    nominal_voltage_v: float
    current_a: float
    max_drop_mv: float
    max_drop_limit_mv: float
    ir_drop_ratio: float
    voltage_drop_pct: float
    peak_temp_c: float | None
    peak_temp_rise_c: float | None
    via_max_utilization: float
    overloaded_vias_count: int
    source_refs: list[str]
    sink_refs: list[str]
    loop_drop_mv: float | None = None
    error: str | None = None
    precheck: dict[str, Any] = field(default_factory=dict)
    safe_current_envelope: dict[str, Any] = field(default_factory=dict)
    trial_conditions: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)
    input_sources: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "rank": self.rank,
            "net": self.net,
            "health_level": self.health_level,
            "severity_score": _q0(self.severity_score, 3),
            "nominal_voltage_v": _q0(self.nominal_voltage_v, PREC_V),
            "current_a": _q0(self.current_a, PREC_A),
            "max_drop_mv": _q0(self.max_drop_mv, PREC_MV),
            "max_drop_limit_mv": _q0(self.max_drop_limit_mv, PREC_MV),
            "precheck": self.precheck,
            "safe_current_envelope": self.safe_current_envelope,
            "health_basis": self.precheck.get("current_purpose", "operating"),
            "ir_drop_ratio": _q0(self.ir_drop_ratio, PREC_RATIO),
            "voltage_drop_pct": _q0(self.voltage_drop_pct, PREC_PCT),
            "peak_temp_c": (
                quantize_float(self.peak_temp_c, PREC_TEMP_C)
                if self.peak_temp_c is not None
                else None
            ),
            "peak_temp_rise_c": (
                quantize_float(self.peak_temp_rise_c, PREC_TEMP_C)
                if self.peak_temp_rise_c is not None
                else None
            ),
            "via_max_utilization": _q0(self.via_max_utilization, PREC_RATIO),
            "overloaded_vias_count": int(self.overloaded_vias_count),
            "source_refs": list(self.source_refs),
            "sink_refs": list(self.sink_refs),
        }
        if self.loop_drop_mv is not None:
            out["loop_drop_mv"] = _q0(self.loop_drop_mv, PREC_MV)
        if self.error:
            out["error"] = self.error
        return out


@dataclass(slots=True)
class RailScanReport:
    board_name: str
    rails: list[RailScanItem] = field(default_factory=list)
    skipped_rails: list[str] = field(default_factory=list)
    skipped_envelopes: list[dict[str, Any]] = field(default_factory=list)

    @property
    def safe_current_envelope(self) -> dict[str, Any]:
        reports = [r.safe_current_envelope for r in self.rails] + self.skipped_envelopes
        branches = [b for e in reports for b in e.get("branches", ())]
        rated = sum(b.get("i_max_a") is not None for b in branches)
        summary = f"识别到 {len(reports)} 条电源轨，{len(branches)} 条支路中 {rated} 条可估算电流。"
        if any(r.precheck.get("mode") == "normalized" for r in self.rails):
            summary += "未知电流时，1 A 只是单位激励，原有健康分级不代表实际合格或超限。"
        if any(r.precheck.get("current_purpose") == "copper_stress" for r in self.rails):
            summary += "铜路压力试算的压降、铜耗和温度仅适用于指定测试电流。"
        return {
            "version": 1,
            "signoff": False,
            "branch_count": len(branches),
            "rated_count": rated,
            "summary_zh": summary,
            "question": most_valuable_question(reports),
            "skipped_rails": [
                {k: v for k, v in r.items() if k != "question"} for r in self.skipped_envelopes
            ],
        }

    def to_dict(self, *, surface: str | None = None) -> dict[str, Any]:
        rows = [r.to_dict() for r in self.rails]
        # Exactly one decision question for the board, not one per rail.
        for row in rows:
            row["safe_current_envelope"] = {
                k: v for k, v in row["safe_current_envelope"].items() if k != "question"
            }
        result = {
            "board_name": self.board_name,
            "scanned_count": len(self.rails),
            "skipped_rails": list(self.skipped_rails),
            "rails": rows,
            "safe_current_envelope": self.safe_current_envelope,
        }
        return _seal_pipeline_dict(result, surface) if surface else result


def scan_all_rails(
    board_or_path: BoardGeometry | Path | str,
    *,
    discretization: BoardDiscretization | None = None,
    dc_grid_origins_mm: Mapping[str, tuple[float, float]] | None = None,
    intent: PowerIntent | None = None,
    intent_path: Path | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float | None = None,
    max_grid_cells: int = DEFAULT_POWER_GRID_CELLS,
    include_loop_gnd: bool = False,
    max_rails: int | None = None,
    max_ir_drop_mv: float | None = None,
    drop_pct: float | None = None,
    max_trace_rise_c: float | None = None,
    max_via_rise_c: float | None = None,
    max_density_a_mm2: float | None = None,
    on_rail_done: Callable[[dict[str, Any]], None] | None = None,
) -> RailScanReport:
    """Scan analyzable rails, reporting each completion before the final severity sort.

    on_rail_done receives a detached item dictionary (rank 0 until ranking) or
    a skipped envelope for each attempted rail. Pre-excluded nets are listed
    separately in rails_init; they never enter the executor.
    """
    tracker = current_progressive_tracker()
    check_solver_cancelled()
    if tracker is not None:
        tracker.start_stage("rails_init")
    _perf_budget = current_performance_budget()
    if _perf_budget is not None:
        if max_grid_cells == DEFAULT_POWER_GRID_CELLS:
            max_grid_cells = max(max_grid_cells, _perf_budget.max_grid_cells)
        if max_rails == 20 and _perf_budget.max_rails is None:
            max_rails = None
    board = _ensure_board(board_or_path)
    if intent is None:
        intent, _ = load_or_draft_intent(
            board,
            board_path=None if isinstance(board_or_path, BoardGeometry) else board_or_path,
            intent_path=intent_path,
        )

    copper_nets = {p.net for p in board.polygons if p.net} | {t.net for t in board.traces if t.net}
    copper_nets.update(v.net for v in board.vias if v.net)
    candidate_nets: list[str] = []
    seen: set[str] = set()

    for rail in sorted(intent.rails, key=lambda item: item.net):
        if rail.net in copper_nets and rail.net not in seen:
            pad_refs = sorted(
                dict.fromkeys(p.refdes for p in board.pads_on_net(rail.net) if p.refdes)
            )
            if len(pad_refs) >= 2:
                candidate_nets.append(rail.net)
                seen.add(rail.net)

    # Fallback if no power-named nets were analyzable: include non-ground copper nets with >=2 refs.
    if not candidate_nets:
        for net_name in sorted(copper_nets):
            if net_name in seen or is_ground_net_name(net_name):
                continue
            pad_refs = sorted(
                dict.fromkeys(p.refdes for p in board.pads_on_net(net_name) if p.refdes)
            )
            if len(pad_refs) >= 2:
                candidate_nets.append(net_name)
                seen.add(net_name)

    options = screening_options(
        {
            "max_ir_drop_mv": max_ir_drop_mv,
            "drop_pct": drop_pct,
            "max_trace_rise_c": max_trace_rise_c,
            "max_via_rise_c": max_via_rise_c,
            "max_density_a_mm2": max_density_a_mm2,
        }
    )
    items: list[RailScanItem] = []
    skipped: list[str] = []
    skipped_envelopes = []

    scan_count = len(candidate_nets) if max_rails is None else max(1, int(max_rails))
    for rail in intent.rails:
        if rail.net not in seen:
            skipped_envelopes.append(
                {
                    "net": rail.net,
                    "status": "unrated",
                    "reason": "missing_copper"
                    if rail.net not in copper_nets
                    else "missing_terminals",
                }
            )
    for net_name in candidate_nets[scan_count:]:
        skipped_envelopes.append({"net": net_name, "status": "omitted", "reason": "max_rails"})

    def _scan_one_rail(net_name: str) -> tuple[str, Any]:
        check_solver_cancelled()
        matching = next((r for r in intent.rails if r.net == net_name), None)
        limit_mv = (
            float(matching.max_ir_drop_mv)
            if (matching is not None and matching.max_ir_drop_mv > 0.0)
            else DEFAULT_MAX_IR_DROP_MV
        )
        try:
            bundle = run_board_analysis(
                board,
                discretization=discretization,
                dc_grid_origin_mm=(dc_grid_origins_mm or {}).get(net_name),
                net=net_name,
                intent=intent,
                intent_path=intent_path,
                dx_mm=dx_mm,
                coupled=coupled,
                ambient_temp_c=ambient_temp_c,
                skip_return_path=True,
                top_n=5,
                max_grid_cells=max_grid_cells,
                include_loop_gnd=include_loop_gnd,
                **options,
            )
        except Exception as exc:
            if isinstance(exc, SolverWorkerError) and exc.error_code == "CANCELLED":
                raise
            check_solver_cancelled()
            err_msg = str(exc).strip() or type(exc).__name__
            # A disconnected legacy aggregate must not hide a valid independent
            # connector. Preserve every unrated terminal and the legacy skipped list.
            if matching and matching.source_refs:
                fallback = resolve_precheck(
                    matching,
                    voltage_v=matching.nominal_voltage_v or 3.3,
                    current_a=None,
                    sink_currents=matching.sink_currents,
                    sink_weights=matching.sink_weights,
                    temp_c=ambient_temp_c if ambient_temp_c is not None else intent.ambient_temp_c,
                    source_refs=matching.source_refs,
                    sink_refs=matching.load_refs,
                    budget_mv=max_ir_drop_mv,
                    warn_pct=drop_pct,
                )
                physical = (
                    apply_stackup_preset(board, intent.stackup_preset)
                    if intent.stackup_preset
                    else board
                )
                req = envelope_spec(
                    physical,
                    matching,
                    fallback,
                    net=net_name,
                    source_refs=matching.source_refs,
                    sink_refs=matching.load_refs,
                    sink_currents=matching.sink_currents,
                    sink_weights=matching.sink_weights,
                    nominal_currents=nominal_loads(intent.analysis, net_name),
                    policy=EnvelopePolicy.from_options(
                        intent.analysis.get("safe_current_envelope") or {}, options
                    ),
                    dx_mm=dx_mm,
                    max_grid_cells=max_grid_cells,
                    include_loop_gnd=include_loop_gnd,
                )
                env_out = dict(solve_safe_current_envelope(physical, req))
                env_out.setdefault("declared_rail", True)
                env_out["solve_error"] = err_msg
                return ("skip", (net_name, env_out))
            return (
                "skip",
                (
                    net_name,
                    {
                        "net": net_name,
                        "status": "unrated",
                        "reason": "solve_failed" if matching is not None else "missing_roles",
                        "declared_rail": matching is not None,
                        "solve_error": err_msg,
                    },
                ),
            )

        limit_mv = float(bundle.precheck.get("budget_mv", limit_mv))
        max_drop_mv = float(bundle.ir_result.max_ir_drop_v) * 1.0e3
        ir_ratio = max_drop_mv / max(limit_mv, 1e-6)
        v_drop_pct = (max_drop_mv / max(abs(bundle.voltage_v) * 1e3, 1e-6)) * 100.0
        peak_t = (
            float(bundle.coupled_result.peak_temp_c) if bundle.coupled_result is not None else None
        )
        peak_tr = (
            float(bundle.coupled_result.peak_temp_rise_c)
            if bundle.coupled_result is not None
            else None
        )
        via_util = float(bundle.via_report.max_utilization)
        ov_count = int(bundle.via_report.overloaded_count)
        loop_mv = _extract_loop_drop_mv(bundle.loop_ir_result)

        # Severity scoring: IR-drop violation ratio + temp rise + via overload/utilization.
        temp_term = max(0.0, (peak_tr or 0.0) / 30.0)
        via_term = via_util + 0.5 * ov_count
        severity = ir_ratio * 2.0 + temp_term * 1.5 + via_term

        if ir_ratio >= 1.0 or ov_count > 0 or (peak_tr is not None and peak_tr >= 40.0):
            health = "error"
        elif ir_ratio >= 0.6 or via_util >= 0.8 or (peak_tr is not None and peak_tr >= 20.0):
            health = "warn"
        else:
            health = "ok"

        return (
            "ok",
            RailScanItem(
                rank=0,
                net=net_name,
                health_level=envelope_health(health, bundle.safe_current_envelope),
                severity_score=severity,
                nominal_voltage_v=bundle.voltage_v,
                current_a=bundle.current_a,
                max_drop_mv=max_drop_mv,
                max_drop_limit_mv=limit_mv,
                ir_drop_ratio=ir_ratio,
                voltage_drop_pct=v_drop_pct,
                peak_temp_c=peak_t,
                peak_temp_rise_c=peak_tr,
                via_max_utilization=via_util,
                overloaded_vias_count=ov_count,
                source_refs=sorted(bundle.source_refs),
                sink_refs=sorted(bundle.sink_refs),
                loop_drop_mv=loop_mv,
                precheck=bundle.precheck,
                safe_current_envelope=bundle.safe_current_envelope,
                trial_conditions=_trial_values(bundle),
                input_sources=bundle.input_sources,
            ),
        )

    target_nets = candidate_nets[:scan_count]
    total = len(target_nets)
    if tracker is not None:
        tracker.emit_delta(
            "rails_init",
            {
                "board_name": board.name,
                "nets": target_nets,
                "total_rails": total,
                "skipped_envelopes": skipped_envelopes,
            },
            stage_id="rails_init",
            mark_stage_done=True,
        )
        tracker.start_stage("rail_scan")

    # Publish from the request thread as soon as a job finishes. Keep input
    # order for the legacy skipped lists as well as the eventual severity sort.
    rail_results: dict[str, tuple[str, Any]] = {}

    def _publish(net_name, result):
        check_solver_cancelled()
        rail_results[net_name] = result
        if on_rail_done is None and tracker is None:
            return
        done = len(rail_results)
        kind, payload = result
        row = payload.to_dict() if kind == "ok" else payload[1]
        if tracker is not None:
            tracker.update_subprogress(
                "rail_scan", done / total, f"已完成 {done}/{total} 路电源", done, total
            )
            key, field_name = (
                ("rail_item", "rail") if kind == "ok" else ("rail_skipped", "skipped_envelope")
            )
            tracker.emit_delta(key, {field_name: row, "done_rails": done, "total_rails": total})
        if on_rail_done is not None:
            on_rail_done(deepcopy(row))
        check_solver_cancelled()

    workers = min(total, _perf_budget.cpu_threads if _perf_budget is not None else 4)
    if workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(contextvars.copy_context().run, _scan_one_rail, net): net
                for net in target_nets
            }
            for future in as_completed(futures):
                _publish(futures[future], future.result())
    else:
        for net_name in target_nets:
            _publish(net_name, _scan_one_rail(net_name))

    for target in target_nets:
        kind, payload = rail_results[target]
        if kind == "ok":
            items.append(payload)
        else:
            net_name, env_entry = payload
            skipped.append(net_name)
            skipped_envelopes.append(env_entry)

    health_rank = {"error": 0, "warn": 1, "ok": 2}
    items.sort(
        key=lambda r: (
            health_rank.get(r.health_level, 2),
            -round(r.severity_score, 4),
            -round(r.max_drop_mv, 4),
            r.net,
        )
    )
    for idx, item in enumerate(items, start=1):
        item.rank = idx

    if tracker is not None:
        tracker.finish_stage("rail_scan")
    if tracker is not None or on_rail_done is not None:
        record_progress_hook("rail_scan", total)
    return RailScanReport(
        board_name=board.name,
        rails=items,
        skipped_rails=skipped,
        skipped_envelopes=skipped_envelopes,
    )


def run_board_diff(
    before_board_path: Path | str,
    after_board_path: Path | str,
    *,
    expected_prediction: Mapping[str, Any] | None = None,
    intent_path: Path | str | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float | None = None,
    include_loop_gnd: bool = False,
    include_return_path: bool = True,
    include_impedance: bool = True,
    max_rails: int = 20,
    drop_regression_tol_mv: float = 1.0,
    temp_regression_tol_c: float = 1.0,
    top_n: int = 20,
    out_markdown: Path | None = None,
    out_json: Path | None = None,
    pretty: bool = False,
    head_board: BoardGeometry | None = None,
    head_rails=None,
    head_impedance: int | None = None,
    force_refresh: bool = True,
) -> dict[str, Any]:
    """Compare two board revisions across rails, return-path splits, and SI impedance."""
    before_p = Path(before_board_path)
    after_p = Path(after_board_path)
    before_board = load_board_cached(before_p, force_refresh=force_refresh)
    after_board = (
        head_board
        if head_board is not None
        else load_board_cached(after_p, force_refresh=force_refresh)
    )
    resolved_intent_path = Path(intent_path) if intent_path is not None else None
    _perf_budget = current_performance_budget()
    effective_max_rails: int | None = max_rails
    if _perf_budget is not None and max_rails == 20 and _perf_budget.max_rails is None:
        effective_max_rails = None

    before_scan = scan_all_rails(
        before_board,
        intent_path=resolved_intent_path,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        include_loop_gnd=include_loop_gnd,
        max_rails=effective_max_rails,
    )
    # Preserve the common lattice required by the physical diff.
    origins = {
        r.net: tuple(r.trial_conditions["grid_lower_mm"])
        for r in before_scan.rails
        if not coupled and r.trial_conditions.get("grid_lower_mm")
    }
    if head_rails is not None and (
        (effective_max_rails is not None and len(head_rails.rails) > effective_max_rails)
        or any(
            r.net in origins
            and tuple(r.trial_conditions.get("grid_lower_mm", ())) != origins[r.net]
            for r in head_rails.rails
        )
    ):
        head_rails = None
    after_scan = (
        head_rails
        if head_rails is not None
        else scan_all_rails(
            after_board,
            dc_grid_origins_mm=origins,
            intent_path=resolved_intent_path,
            dx_mm=dx_mm,
            coupled=coupled,
            ambient_temp_c=ambient_temp_c,
            include_loop_gnd=include_loop_gnd,
            max_rails=effective_max_rails,
        )
    )

    before_rp_crossings: int | None = None
    after_rp_crossings: int | None = None
    if include_return_path:
        before_rp_crossings = len(scan_board_return_paths(before_board).crossings)
        after_rp_crossings = len(scan_board_return_paths(after_board).crossings)

    before_imp_violations: int | None = None
    after_imp_violations: int | None = None
    if include_impedance:
        before_imp_violations = int(
            scan_board_impedance(before_board, top_n=top_n).violations_count
        )
        after_imp_violations = int(
            head_impedance
            if head_impedance is not None
            else scan_board_impedance(after_board, top_n=top_n).violations_count
        )

    from eprjphys.solvers.board_studies import study_metrics

    def scan_metrics(board, scan):
        payload = scan.to_dict()
        if include_impedance:
            intent = load_or_draft_intent(board, intent_path=resolved_intent_path)[0]
            payload.update(study_metrics(board, intent))
        return payload

    diff = compute_board_diff(
        scan_metrics(before_board, before_scan),
        scan_metrics(after_board, after_scan),
        before_board_name=before_board.name or before_p.name,
        after_board_name=after_board.name or after_p.name,
        before_return_crossings=before_rp_crossings,
        after_return_crossings=after_rp_crossings,
        before_impedance_violations=before_imp_violations,
        after_impedance_violations=after_imp_violations,
        before_parse_warnings=len(before_board.parse_warnings),
        after_parse_warnings=len(after_board.parse_warnings),
        drop_regression_tol_mv=drop_regression_tol_mv,
        temp_regression_tol_c=temp_regression_tol_c,
    )
    summary = diff.to_compact_dict(top_n=top_n)
    summary.update(_revision_comparison(before_board, after_board))
    summary["evidence_summary"] = evidence_summary(
        "actual_board_recheck",
        requested_dx_mm=dx_mm,
        reasons=["unchanged_board_snapshot"] if not summary["board_changed"] else [],
    )
    if expected_prediction is not None:
        rail = expected_prediction.get("net")
        if not rail:
            raise ValueError("Specify the expected_delta.net for a multi-rail board comparison.")
        row = next((r for r in diff.rail_diffs if r.net == rail), None)
        before = next((r for r in before_scan.rails if r.net == rail), None)
        after = next((r for r in after_scan.rails if r.net == rail), None)
        if before:
            summary["trial_conditions"] = before.trial_conditions
            summary["input_sources"] = before.input_sources
            summary["evidence_summary"] = evidence_summary(
                "actual_board_recheck",
                sources=parameter_sources(before.input_sources),
                requested_dx_mm=dx_mm,
                effective_dx_mm=before.trial_conditions.get("dx_mm"),
                reasons=["unchanged_board_snapshot"] if not summary["board_changed"] else [],
            )
        summary["prediction_vs_actual"] = prediction_vs_actual(
            expected_prediction,
            summary,
            net=rail,
            actual_mv=row.delta_drop_mv if row else None,
            baseline_mv=row.before_drop_mv if row else None,
            conditions=before.trial_conditions if before else None,
            after_conditions=after.trial_conditions if after else None,
        )

    if out_markdown is not None:
        md_path = Path(out_markdown)
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(
            render_board_diff_markdown(diff, max_rows=top_n),
            encoding="utf-8",
            newline="\n",
        )
        summary["out_markdown"] = normalize_path_str(md_path)

    return _write_json_result(summary, out_json, pretty=pretty)
