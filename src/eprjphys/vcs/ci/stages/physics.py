"""S3: rails, impedance, base-versus-head physics, integrity and layout checks."""

from __future__ import annotations

import contextlib
import inspect
from typing import Any

from eprjphys.core.ir import BoardGeometry
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.vcs.ci.catalog import PARSE_FAILED_NOTE
from eprjphys.vcs.ci.context import CiRunContext, StageRun
from eprjphys.vcs.ci.diff_summary import _compact_semantic_summary
from eprjphys.vcs.ci.findings import _make_finding
from eprjphys.vcs.ci.gates import (
    _evaluate_diff_gates,
    _evaluate_impedance_gates,
    _evaluate_rail_gates,
    _layout_checks,
)


def run(ctx: CiRunContext, stage: StageRun) -> None:
    if ctx.parse_failed:
        stage.skip(PARSE_FAILED_NOTE)
        return

    loaded = ctx.ensure_board_loaded()
    _scan_rails(ctx, stage, loaded)
    impedance_summary: dict[str, Any] | None = None
    if ctx.target_cfg.include_impedance:
        stage.progress(0.44, "正在扫描高速阻抗…")
        impedance_summary = _scan_impedance(ctx, loaded)
    imp_findings, imp_metrics = _evaluate_impedance_gates(impedance_summary, ctx.gates, stage.id)
    stage.findings.extend(imp_findings)
    stage.metrics.update(imp_metrics)
    ctx.metrics.update(imp_metrics)
    if ctx.target_cfg.include_impedance:
        _check_diff_geometry(ctx, stage, loaded)
    if ctx.base_path is not None:
        _compare_with_base(ctx, stage)
    diff_findings, diff_metrics = _evaluate_diff_gates(ctx.physics_diff, ctx.gates, stage.id)
    stage.findings.extend(diff_findings)
    stage.metrics.update(diff_metrics)
    stage.progress(0.76, "正在校验物理完整性…")
    _check_integrity_limits(ctx, stage, loaded)
    _check_layout_and_board_limits(ctx, stage, loaded)
    for mk, mv in stage.metrics.items():
        if mv is not None:
            ctx.metrics[mk] = mv


def _scan_rails(ctx: CiRunContext, stage: StageRun, loaded: BoardGeometry) -> None:
    budget = current_performance_budget()
    rail_scan_kwargs: dict[str, Any] = {}
    if budget is not None:
        rail_scan_kwargs["max_grid_cells"] = budget.max_grid_cells
        rail_scan_kwargs["max_rails"] = budget.max_rails
    if getattr(ctx.target_cfg, "include_loop_gnd", False):
        rail_scan_kwargs["include_loop_gnd"] = True
    stage.progress(0.02, "正在扫描电源轨…")
    rail_scan = ctx.deps.scan_all_rails(
        loaded,
        intent_path=ctx.intent_path(),
        dx_mm=ctx.target_cfg.dx_mm,
        coupled=ctx.target_cfg.coupled,
        **rail_scan_kwargs,
    )
    if budget is None:
        ctx.head_rails = rail_scan
    stage.findings, stage.metrics = _evaluate_rail_gates(rail_scan, ctx.gates, stage.id)


def _scan_impedance(ctx: CiRunContext, loaded: BoardGeometry) -> dict[str, Any]:
    imp_kwargs: dict[str, Any] = {}
    for k in (
        "default_er",
        "se_target_ohm",
        "tolerance_pct",
        "max_skew_ps",
        "include_soldermask",
        "detect_cpwg",
    ):
        if ctx.rules.get(k) is not None:
            imp_kwargs[k] = ctx.rules[k]
    dp_target = ctx.rules.get("dp_target_ohm")
    if dp_target is not None or imp_kwargs or ctx.pcb_index is not None:
        from eprjphys.solvers.impedance import scan_board_impedance

        sig_params = inspect.signature(scan_board_impedance).parameters
        if dp_target is not None and "dp_target_ohm" in sig_params:
            imp_kwargs["dp_target_ohm"] = float(dp_target)
        if (
            ctx.rules.get("dp_override_protocol") is not None
            and "dp_override_protocol" in sig_params
        ):
            imp_kwargs["dp_override_protocol"] = bool(ctx.rules["dp_override_protocol"])
        imp_report = scan_board_impedance(loaded, **imp_kwargs)
        result = imp_report.to_compact_dict(top_n=20)
        ctx.head_impedance = result.get("violations_count")
        return result
    result = ctx.deps.run_impedance_scan(ctx.board_path)
    ctx.head_impedance = result.get("violations_count")
    return result


def _check_diff_geometry(ctx: CiRunContext, stage: StageRun, loaded: BoardGeometry) -> None:
    from eprjphys.solvers.diff_geometry_rules import (
        evaluate_diff_geometry_rules,
    )

    dg_report = evaluate_diff_geometry_rules(
        loaded,
        xtal_clearance_mm=float(ctx.rules.get("xtal_clearance_mm") or 1.5),
    )
    stage.metrics["diff_geometry_errors"] = dg_report.error_count
    stage.metrics["diff_geometry_warnings"] = dg_report.warning_count
    stage.metrics["diff_geometry_blocking"] = dg_report.blocking_count
    ctx.metrics["diff_geometry_errors"] = dg_report.error_count
    ctx.metrics["diff_geometry_warnings"] = dg_report.warning_count
    for dgf in dg_report.findings:
        dg_at = dgf.at_mm
        stage.findings.append(
            _make_finding(
                rule_id=dgf.rule_id,
                severity="error" if dgf.blocking or dgf.severity == "error" else "warning",
                stage=stage.id,
                net=dgf.net,
                refdes=dgf.refdes,
                layer=dgf.layer,
                x_mm=dg_at[0] if dg_at else None,
                y_mm=dg_at[1] if dg_at else None,
                measured=dgf.measured,
                limit=dgf.limit,
                unit_override=dgf.unit or None,
                message=dgf.message,
            )
        )


def _compare_with_base(ctx: CiRunContext, stage: StageRun) -> None:
    stage.progress(
        0.56,
        "正在对比跨分割回流与基准板…"
        if ctx.target_cfg.include_return_path
        else "正在对比基准板物理差异…",
    )
    diff_kwargs: dict[str, Any] = {}
    if getattr(ctx.target_cfg, "include_loop_gnd", False):
        diff_kwargs["include_loop_gnd"] = True
    ctx.physics_diff = ctx.deps.run_board_diff(
        ctx.base_path,
        ctx.board_path,
        intent_path=ctx.intent_path(),
        dx_mm=ctx.target_cfg.dx_mm,
        coupled=ctx.target_cfg.coupled,
        include_return_path=ctx.target_cfg.include_return_path,
        include_impedance=ctx.target_cfg.include_impedance,
        head_board=ctx.board, head_rails=ctx.head_rails, head_impedance=ctx.head_impedance,
        force_refresh=False,
        **diff_kwargs,
    )
    if ctx.semantic_diff_result is not None:
        with contextlib.suppress(ImportError):
            from eprjphys.vcs.semantic_diff import attach_physics_diff

            ctx.semantic_diff_result = attach_physics_diff(
                ctx.semantic_diff_result, ctx.physics_diff
            )
            ctx.semantic_diff_summary = _compact_semantic_summary(ctx.semantic_diff_result)


def _check_integrity_limits(ctx: CiRunContext, stage: StageRun, loaded: BoardGeometry) -> None:
    thresholds = {
        k: getattr(ctx.gates, k)
        for k in [
            "min_pdn_worst_z_margin_db",
            "max_pdn_transient_undershoot_mv",
            "min_switcher_victim_margin_pct",
            "min_tolerance_stack_worst_margin_mv",
        ]
        if getattr(ctx.gates, k) is not None
    }
    if not thresholds:
        return
    from eprjphys.pipeline import run_integrity

    studies = {"crosstalk" if "switcher" in k else "margins" for k in thresholds}
    for index, action in enumerate(sorted(studies)):
        stage.progress(
            0.78 + index * 0.04,
            "正在校验串扰…" if action == "crosstalk" else "正在校验供电裕量…",
        )
        study = run_integrity(loaded, action, intent_path=ctx.intent_path())
        stage.metrics.update(study["metrics"])
    for key, limit in thresholds.items():
        direction, metric = key.split("_", 1)
        value = stage.metrics.get(metric)
        if value is None or (value > limit if direction == "max" else value < limit):
            stage.findings.append(
                _make_finding(
                    rule_id="GATE_" + key.upper(),
                    severity="error",
                    stage=stage.id,
                    measured=value,
                    limit=limit,
                    message=(
                        f"{metric} = "
                        f"{value if value is not None else 'INCOMPLETE'} "
                        f"({direction} {limit})"
                    ),
                )
            )


def _check_layout_and_board_limits(
    ctx: CiRunContext, stage: StageRun, loaded: BoardGeometry
) -> None:
    from eprjphys.solvers.board_studies import METRIC_UNITS, study_metrics

    limits = {k: getattr(ctx.gates, k) for k in METRIC_UNITS if getattr(ctx.gates, k) is not None}
    intent = ctx.load_intent(loaded)
    stage.progress(0.86, "正在检查布线与回流路径…")
    layout_rows, layout_metrics = _layout_checks(
        loaded,
        intent,
        stage.id,
        layout_limit_overrides=ctx.layout_limits or None,
    )
    stage.findings.extend(layout_rows)
    stage.metrics.update(layout_metrics)
    if limits:
        stage.progress(0.95, "正在校验板级指标…")
        stage.metrics.update(study_metrics(loaded, intent, limits))
        for key, limit in limits.items():
            value = stage.metrics[key]
            if value is None or (value < limit if key.startswith("min_") else value > limit):
                stage.findings.append(
                    _make_finding(
                        rule_id="GATE_" + key.upper(),
                        severity="error",
                        stage=stage.id,
                        measured=value,
                        limit=limit,
                        message=(
                            f"{key} = {value if value is not None else 'INCOMPLETE'}, limit {limit}"
                        ),
                    )
                )
