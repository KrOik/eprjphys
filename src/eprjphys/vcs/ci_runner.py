"""Multi-stage Hardware CI/CD signoff runner and its public entry points.

- Strictly read-only on source board artifacts (verified via pre/post SHA-256).
- Runs the ordered signoff stages in `eprjphys.vcs.ci.stages`, then applies waivers,
  derives the graded verdict, writes artifacts and records the result.
- The parts live in `eprjphys.vcs.ci`: `preparation` (settings and base revision),
  `context` (shared state), `stages`, `constraints`, `gates`, `signoff`, `progress`,
  `report` and `emitters`. Every name this module used to define stays importable here.
- Clean layering: never imports `server`, `mcp`, or `cli`.
"""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from eprjphys.adapters import LcedaCliAdapter, inspect_lceda_cli
from eprjphys.core.ir import BoardGeometry
from eprjphys.pipeline import load_board_cached as load_board
from eprjphys.pipeline import run_board_diff, run_impedance_scan, scan_all_rails
from eprjphys.solvers.worker_runner import check_solver_cancelled, current_cancel
from eprjphys.vcs.ci import stages as _stages
from eprjphys.vcs.ci.board_inputs import (  # noqa: F401 - compatible re-exports
    _bom_rows_from_board,
    _compute_file_sha256,
    _compute_path_sha256,
    _extract_bom,
    _is_jlc_container_path,
    _resolve_design_json,
    _resolve_intent_path,
)
from eprjphys.vcs.ci.catalog import (  # noqa: F401 - compatible re-exports
    _RULE_DESCRIPTIONS,
    CI_REPORT_SCHEMA_VERSION,
    DEFAULT_REQUIRED_STAGES,
    PR_COMMENT_MARKER,
    SARIF_SCHEMA_URL,
    SIGNOFF_BLOCKING_POLICY,
    SIGNOFF_LEVELS,
    STAGE_IDS,
    STAGE_LABELS_ZH,
    TARGET_LABELS_ZH,
    format_target_label_zh,
)
from eprjphys.vcs.ci.constraints import (  # noqa: F401 - compatible re-exports
    _EDGE_CONNECTOR_META_RE,
    _EDGE_CONNECTOR_REFDES_RE,
    _GENERIC_KEEPOUT_TOKENS,
    _INNER_LAYER_ZH_RE,
    _INTERFACE_PIN_RE,
    _build_copper_polygon_geom,
    _build_outline_polygon,
    _coerce_constraints,
    _describe_keepout_location_zh,
    _describe_keepout_zh,
    _extract_keepout_label,
    _find_nearby_components,
    _format_pad_subject_zh,
    _format_pour_subject_zh,
    _format_trace_subject_zh,
    _format_via_subject_zh,
    _is_edge_exempt_connector,
    _keepout_matches_layer,
    _keepout_prohibits,
    _layer_zh,
    _pad_box_or_point,
    evaluate_constraints,
)
from eprjphys.vcs.ci.context import (  # noqa: F401 - compatible re-exports
    CiDependencies,
    CiRunContext,
    StageRun,
)
from eprjphys.vcs.ci.diff_summary import (  # noqa: F401 - compatible re-exports
    _compact_semantic_summary,
    _fallback_semantic_diff,
)
from eprjphys.vcs.ci.emitters import (  # noqa: F401 - compatible re-exports
    _build_ci_watermark_payload,
    _sarif_level,
    _status_badge,
    emit_ci_json,
    emit_junit_xml,
    emit_pr_comment_markdown,
    emit_sarif_210,
)
from eprjphys.vcs.ci.findings import (  # noqa: F401 - compatible re-exports
    _RULE_UNIT_OVERRIDES,
    _SEVERITY_ZH,
    _gate_location_fields,
    _make_finding,
    _plain_language_fields,
    _q,
)
from eprjphys.vcs.ci.gates import (  # noqa: F401 - compatible re-exports
    _evaluate_diff_gates,
    _evaluate_impedance_gates,
    _evaluate_rail_gates,
    _layout_checks,
)
from eprjphys.vcs.ci.preparation import (  # noqa: F401 - compatible re-exports
    CiConfigError,
    resolve_base,
    resolve_intent_override,
    resolve_settings,
)
from eprjphys.vcs.ci.progress import (  # noqa: F401 - compatible re-exports
    _CI_STAGE_PRIOR_MS,
    ProgressReporter,
    _CiProgressClock,
)
from eprjphys.vcs.ci.report import (  # noqa: F401 - compatible re-exports
    _config_error_report,
    overall_verdict,
    record_in_repository,
    review_design,
    run_conditions,
    source_mutation_finding,
    write_artifacts,
)
from eprjphys.vcs.ci.signoff import (  # noqa: F401 - compatible re-exports
    _annotate_blocking,
    _apply_waivers,
    _build_signoff,
    _ci_conditions,
    _release_review,
    _resolve_required_stages,
    _waiver_matches_finding,
    review_stages,
)
from eprjphys.vcs.manifest import ProjectManifest
from eprjphys.vcs.metric_catalog import conditions_hash as _conditions_hash

_STAGE_RUNNERS: dict[str, Callable[[CiRunContext, StageRun], None]] = {
    "integrity": _stages.integrity.run,
    "netcheck": _stages.netcheck.run,
    "bom_netlist": _stages.bom_netlist.run,
    "semantic_diff": _stages.semantic_diff.run,
    "physics": _stages.physics.run,
    "constraints": _stages.constraints.run,
    "native_drc": _stages.native_drc.run,
}


def run_ci_pipeline(
    board_path: str | Path,
    *,
    pcb_index: int | None = None,
    manifest_path: str | Path | None = None,
    manifest: ProjectManifest | None = None,
    target: str = "pr-fast",
    base_board: str | Path | None = None,
    repo_root: str | Path | None = None,
    base_ref: str | None = None,
    out_dir: str | Path | None = None,
    write_visual_diff: bool = False,
    commit_id: str | None = None,
    now_date: str | None = None,
    require_full_signoff: bool = False,
    on_progress: Any | None = None,
    host_drc: Mapping[str, Any] | None = None,
    host_schematic: Mapping[str, Any] | None = None,
    schematic_fetch_diag: Mapping[str, Any] | None = None,
    intent_override: Any | None = None,
    rule_overrides: Mapping[str, Any] | None = None,
    layout_limit_overrides: Mapping[str, Any] | None = None,
    review: dict | None = None,
    settings_blob: str | None = None,
    cancel_event: threading.Event | None = None,
    _inspected_board: tuple[str, BoardGeometry] | None = None,
) -> dict[str, Any]:
    """Execute the multi-stage read-only hardware CI/CD signoff pipeline.

    Exit codes:
    - `0`: pass or warn (no unwaived error gates failed)
    - `1`: one or more unwaived quality/regression/constraint gates failed
    - `2`: configuration, manifest validation, environment, or source-integrity error

    With ``require_full_signoff=True`` an otherwise-passing run whose graded
    ``signoff.level`` is ``conditional`` or ``fail`` (a stage did not execute) exits 1.
    """
    from eprjphys.vcs.archive import materialized_board_path

    if repo_root is not None and manifest_path is None and manifest is None:
        root = Path(repo_root)
        manifest_path = next(
            (root / name for name in ("eprjphys.yaml", "eprjphys.yml") if (root / name).is_file()),
            None,
        )
    cancel_token = current_cancel.set(cancel_event) if cancel_event is not None else None
    try:
        check_solver_cancelled()
        with contextlib.ExitStack() as stack:
            board = stack.enter_context(materialized_board_path(board_path))
            base = stack.enter_context(materialized_board_path(base_board)) if base_board else None
            return _run_ci_pipeline(
                board,
                pcb_index=pcb_index,
                base_board=base,
                manifest_path=manifest_path,
                manifest=manifest,
                target=target,
                repo_root=repo_root,
                base_ref=base_ref,
                out_dir=out_dir,
                write_visual_diff=write_visual_diff,
                commit_id=commit_id,
                now_date=now_date,
                require_full_signoff=require_full_signoff,
                on_progress=on_progress,
                host_drc=host_drc,
                host_schematic=host_schematic,
                schematic_fetch_diag=schematic_fetch_diag,
                intent_override=intent_override,
                rule_overrides=rule_overrides,
                layout_limit_overrides=layout_limit_overrides,
                review=review,
                settings_blob=settings_blob,
                _inspected_board=_inspected_board,
            )
    finally:
        if cancel_token is not None:
            current_cancel.reset(cancel_token)


def _run_ci_pipeline(
    board_path: str | Path,
    *,
    pcb_index: int | None = None,
    manifest_path: str | Path | None = None,
    manifest: ProjectManifest | None = None,
    target: str = "pr-fast",
    base_board: str | Path | None = None,
    repo_root: str | Path | None = None,
    base_ref: str | None = None,
    out_dir: str | Path | None = None,
    write_visual_diff: bool = False,
    commit_id: str | None = None,
    now_date: str | None = None,
    require_full_signoff: bool = False,
    on_progress: Any | None = None,
    host_drc: Mapping[str, Any] | None = None,
    host_schematic: Mapping[str, Any] | None = None,
    schematic_fetch_diag: Mapping[str, Any] | None = None,
    intent_override: Any | None = None,
    rule_overrides: Mapping[str, Any] | None = None,
    layout_limit_overrides: Mapping[str, Any] | None = None,
    review: dict | None = None,
    settings_blob: str | None = None,
    _inspected_board: tuple[str, BoardGeometry] | None = None,
) -> dict[str, Any]:
    started_at = time.perf_counter()
    board_p = Path(board_path)

    def elapsed_ms() -> float:
        return (time.perf_counter() - started_at) * 1000.0

    try:
        settings = resolve_settings(
            board_p,
            manifest=manifest,
            manifest_path=Path(manifest_path) if manifest_path is not None else None,
            target=target,
            repo_root=repo_root,
            now_date=now_date,
            host_schematic=host_schematic,
            schematic_fetch_diag=schematic_fetch_diag,
            rule_overrides=rule_overrides,
            layout_limit_overrides=layout_limit_overrides,
        )
    except CiConfigError as exc:
        return _config_error_report(
            board_path=board_p,
            target=target,
            project_name=exc.project_name,
            messages=exc.messages,
            duration_ms=_q(elapsed_ms(), 2) or 0.0,
        )

    # Strictly read-only pre-run SHA-256
    source_sha256 = _compute_path_sha256(board_p)
    repo = _open_repository(repo_root)
    with contextlib.ExitStack() as stack:
        intent, intent_path = resolve_intent_override(intent_override, stack)
        if settings_blob is not None:
            _require_bound_revision(repo, commit_id, source_sha256, settings_blob)
        base = resolve_base(base_board, base_ref, repo, board_p.name, stack)
        ctx = CiRunContext(
            # Looked up here on every run, so replacing a name on this module takes effect.
            deps=CiDependencies(
                load_board=load_board,
                scan_all_rails=scan_all_rails,
                run_impedance_scan=run_impedance_scan,
                run_board_diff=run_board_diff,
                inspect_lceda_cli=inspect_lceda_cli,
                lceda_cli_adapter=LcedaCliAdapter,
            ),
            board_path=board_p,
            manifest=settings.manifest,
            manifest_path=settings.manifest_path,
            target_cfg=settings.target_cfg,
            source_sha256=source_sha256,
            rules=settings.rules,
            layout_limits=settings.layout_limits,
            layout_stage=settings.layout_stage,
            design=_resolve_design_json(
                settings.manifest.constraints,
                manifest_path=settings.manifest_path,
                board_path=board_p,
            ),
            host_drc=host_drc,
            host_schematic=settings.host_schematic,
            host_schematic_diag=settings.host_schematic_diag,
            report_schematic_diag=(
                dict(settings.host_schematic_diag)
                if settings.host_schematic_diag is not None
                else None
            ),
            base_path=base.path,
            base_snapshot=base.snapshot,
            base_note=base.note,
            intent_override=intent,
            intent_override_path=intent_path,
            inspected_board=_inspected_board,
            pcb_index=pcb_index,
        )

        def review_results(records, summary, findings):
            active, waived = review_stages(ctx, records, summary, findings, today=settings.today)
            _annotate_blocking(active, waived=False)
            _annotate_blocking(waived, waived=True)
            return active, waived

        progress = ProgressReporter(
            ctx,
            on_progress=on_progress,
            required=_resolve_required_stages(ctx.gates),
            review=review_results,
            elapsed_ms=elapsed_ms,
        )
        for index, name in enumerate(ctx.target_cfg.stages):
            check_solver_cancelled()
            stage_started = time.perf_counter()
            stage = progress.begin(index, name)
            if runner := _STAGE_RUNNERS.get(name):
                runner(ctx, stage)
            check_solver_cancelled()
            progress.finish(stage, _q((time.perf_counter() - stage_started) * 1000.0, 2) or 0.0)
        check_solver_cancelled()
        active, waived = review_results(progress.records, ctx.metrics, progress.findings)

        design_review: dict[str, Any] = {}
        if review is not None:
            design_review = review_design(
                ctx,
                review,
                repo=repo,
                base_ref=base_ref,
                target=target,
                settings_blob=settings_blob,
            )
            ctx.metrics["review"] = design_review["metrics"]

        # Strictly read-only post-run SHA-256 verification
        source_sha256_after = _compute_path_sha256(board_p)
        source_verified = source_sha256 == source_sha256_after
        if not source_verified:
            active.append(source_mutation_finding(source_sha256, source_sha256_after))
            _annotate_blocking(active, waived=False)

        status, exit_code = overall_verdict(active, source_verified=source_verified)
        signoff = _build_signoff(
            overall_status=status,
            stage_records=progress.records,
            active_findings=active,
            waived_findings=waived,
            require_full_signoff=require_full_signoff,
            conditional_reasons=ctx.conditional_reasons,
        )
        if (
            require_full_signoff
            and exit_code == 0
            and (signoff["optional_skipped"] or signoff["required_skipped"])
        ):
            exit_code = 1
            signoff["exit_promoted"] = True
        conditions = run_conditions(ctx, review=review, settings_blob=settings_blob)

        result: dict[str, Any] = {
            "schema_version": CI_REPORT_SCHEMA_VERSION,
            "status": status,
            "exit_code": exit_code,
            "target": target,
            "target_label": format_target_label_zh(target),
            "project": ctx.manifest.project.name,
            "board": board_p.name,
            **({"board_name": ctx.board.name} if ctx.board is not None else {}),
            **({"pcb_index": pcb_index} if pcb_index is not None else {}),
            "source_sha256": source_sha256,
            "source_integrity_verified": source_verified,
            "stages": progress.records,
            "findings": active,
            "waived_findings": waived,
            "metrics": ctx.metrics,
            "physics_diff": ctx.physics_diff,
            "semantic_diff_summary": ctx.semantic_diff_summary,
            "signoff": signoff,
            "conditions": conditions,
            "conditions_hash": _conditions_hash(conditions),
            **(
                {"design_review": design_review, "settings_blob": settings_blob}
                if review is not None
                else {}
            ),
            **(
                {"schematic_fetch_diag": ctx.report_schematic_diag}
                if ctx.report_schematic_diag is not None
                else {}
            ),
            "artifacts": {},
            "duration_ms": _q(elapsed_ms(), 2) or 0.0,
        }
        result["release_review"] = _release_review(result)

        check_solver_cancelled()
        if out_dir is not None:
            write_artifacts(
                result,
                out_dir,
                semantic_diff=ctx.semantic_diff_result if write_visual_diff else None,
                repo=repo,
                base_label=base_ref or (base.path.name if base.path else "Base"),
                head_label=commit_id or board_p.name,
            )
        if repo is not None and commit_id is not None:
            record_in_repository(
                result,
                repo,
                commit_id,
                settings_blob=settings_blob,
                host_drc_supplied=host_drc is not None,
            )
        progress.emit(detail="签核流程已结束", report=result)
        return result


def _open_repository(repo_root: str | Path | None) -> Any | None:
    if repo_root is None:
        return None
    with contextlib.suppress(Exception):
        from eprjphys.vcs.store import HardwareRepo

        return HardwareRepo(repo_root)
    return None


def _require_bound_revision(
    repo: Any | None, commit_id: str | None, source_sha256: str, settings_blob: str
) -> None:
    """A savepoint verdict must describe exactly the board and settings it was saved with."""
    if repo is None or not commit_id:
        raise ValueError("A savepoint requires a hardware revision")
    bound = repo.get_commit(commit_id)
    if bound.get("source_sha256") != source_sha256 or bound.get("settings_blob") != settings_blob:
        raise ValueError("PCB or settings changed between snapshot and CI")


__all__ = [
    "CI_REPORT_SCHEMA_VERSION",
    "DEFAULT_REQUIRED_STAGES",
    "PR_COMMENT_MARKER",
    "SARIF_SCHEMA_URL",
    "SIGNOFF_BLOCKING_POLICY",
    "SIGNOFF_LEVELS",
    "STAGE_IDS",
    "emit_ci_json",
    "emit_junit_xml",
    "emit_pr_comment_markdown",
    "emit_sarif_210",
    "evaluate_constraints",
    "run_ci_pipeline",
]
