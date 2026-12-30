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
import copy
import threading
import time
from collections.abc import Callable, Mapping, Sequence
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
    compute_path_sha256,
    resolve_design_json,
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
    compute_run_conditions,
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
from eprjphys.vcs.manifest import ProjectManifest, normalize_stage_ref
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

# Top-level ctx.metrics keys owned by each stage (cleared before re-running that stage).
_STAGE_OWNED_METRICS: dict[str, tuple[str, ...]] = {
    "integrity": (
        "copper_layers",
        "nets",
        "components",
        "parse_warnings_count",
        "format_audit_errors",
    ),
    "bom_netlist": (
        "duplicate_refdes_count",
        "single_pin_nets_count",
        "floating_nets_count",
    ),
    "semantic_diff": (
        "critical_ecn",
        "high_ecn",
        "total_ecn_changes",
    ),
    "physics": (
        "worst_ir_drop_mv",
        "worst_temp_rise_c",
        "impedance_violations",
        "diff_geometry_errors",
        "diff_geometry_warnings",
    ),
    "constraints": (
        "constraint_violations",
        "padcheck_errors",
        "padcheck_unresolved_pad_records",
    ),
    "netcheck": ("electrical_errors",),
    "native_drc": ("drc_errors", "drc_warnings"),
}


def _is_cancelled(cancel_event: Any | None) -> bool:
    return bool(
        cancel_event is not None
        and hasattr(cancel_event, "is_set")
        and cancel_event.is_set()
    )


_VALID_BASE_REPORT_STATUSES: frozenset[str] = frozenset({"pass", "warn", "fail"})


def _pcb_index_matches(base_value: Any, current_value: int | None) -> bool:
    if base_value is None and current_value is None:
        return True
    if isinstance(base_value, bool) or isinstance(current_value, bool):
        return False
    return type(base_value) is int and type(current_value) is int and base_value == current_value


def _cancelled_report(
    *,
    board_path: Path,
    target: str,
    project_name: str,
    source_sha256: str,
    stage_records: list[dict[str, Any]],
    metrics: dict[str, Any],
    duration_ms: float,
    pcb_index: int | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": CI_REPORT_SCHEMA_VERSION,
        "status": "cancelled",
        "cancelled": True,
        "exit_code": 0,
        "target": target,
        "target_label": format_target_label_zh(target),
        "project": project_name,
        "board": board_path.name,
        **({"pcb_index": pcb_index} if pcb_index is not None else {}),
        "source_sha256": source_sha256,
        "source_integrity_verified": False,
        "stages": stage_records,
        "findings": [],
        "waived_findings": [],
        "metrics": metrics,
        "physics_diff": None,
        "semantic_diff_summary": None,
        "artifacts": {},
        "duration_ms": duration_ms,
    }


def validate_partial_base_report(
    base_report: Mapping[str, Any] | None,
    *,
    source_sha256: str,
    target: str,
    pcb_index: int | None = None,
    reused_stages: Sequence[str] | None = None,
    current_conditions: Mapping[str, Any] | None = None,
    current_conditions_hash: str | None = None,
) -> tuple[bool, str | None]:
    """Enforce the strict baseline admission contract for partial stage reruns.

    Returns ``(is_valid, rejection_reason)``.
    """
    if not isinstance(base_report, Mapping):
        return False, "missing or invalid base report"
    if bool(base_report.get("cancelled", False)):
        return False, "base report is cancelled"
    status = str(base_report.get("status") or "").lower()
    if status not in _VALID_BASE_REPORT_STATUSES:
        return (
            False,
            f"base report status '{status or 'missing'}' is not a complete terminal status "
            "(expected pass, warn, or fail)",
        )
    if base_report.get("source_integrity_verified") is not True:
        return False, "base report did not pass post-run source integrity verification"
    if not source_sha256 or str(base_report.get("source_sha256") or "") != source_sha256:
        return False, "base report source_sha256 does not match current board"
    if str(base_report.get("target") or "") != target:
        return (
            False,
            f"base report target '{base_report.get('target')}' does not match '{target}'",
        )
    if (
        not isinstance(base_report.get("stages"), list)
        or not isinstance(base_report.get("findings"), list)
        or not isinstance(base_report.get("waived_findings"), list)
    ):
        return (
            False,
            "base report is missing required list fields (stages, findings, waived_findings)",
        )
    signoff = base_report.get("signoff")
    if (
        not isinstance(signoff, Mapping)
        or not isinstance(signoff.get("level"), str)
        or not signoff.get("level")
    ):
        return False, "base report is missing a valid signoff mapping"
    base_pcb_index = base_report.get("pcb_index")
    if not _pcb_index_matches(base_pcb_index, pcb_index):
        return (
            False,
            f"base report pcb_index ({base_pcb_index!r}) does not match current "
            f"pcb_index ({pcb_index!r})",
        )
    base_cond_hash = base_report.get("conditions_hash")
    if not isinstance(base_cond_hash, str) or not base_cond_hash.strip():
        return False, "base report is missing conditions_hash"

    if current_conditions is not None or current_conditions_hash is not None:
        expected_hash = (
            current_conditions_hash
            if isinstance(current_conditions_hash, str) and current_conditions_hash.strip()
            else (_conditions_hash(current_conditions) if current_conditions is not None else "")
        )
        if expected_hash and base_cond_hash != expected_hash:
            base_conditions = base_report.get("conditions")
            base_stage_hashes = (
                base_conditions.get("stage_conditions_hashes")
                if isinstance(base_conditions, Mapping)
                else None
            )
            cur_stage_hashes = (
                current_conditions.get("stage_conditions_hashes")
                if isinstance(current_conditions, Mapping)
                else None
            )
            if not isinstance(base_stage_hashes, Mapping) or not isinstance(
                cur_stage_hashes, Mapping
            ):
                return False, "base report conditions_hash does not match current run conditions"
            if base_stage_hashes.get("_global") != cur_stage_hashes.get("_global"):
                return False, "global run conditions changed since base report"
            stages_to_check = list(reused_stages or ())
            drifted = [
                stage_name
                for stage_name in stages_to_check
                if stage_name not in base_stage_hashes
                or stage_name not in cur_stage_hashes
                or base_stage_hashes.get(stage_name) != cur_stage_hashes.get(stage_name)
            ]
            if drifted:
                return (
                    False,
                    f"conditions changed for non-rerun stage(s): {', '.join(drifted)}",
                )
    return True, None


def resolve_partial_plan_with_reason(
    *,
    requested_stages: Sequence[str] | None,
    target_stages: Sequence[str],
    base_report: Mapping[str, Any] | None,
    source_sha256: str,
    target: str,
    pcb_index: int | None = None,
    current_conditions: Mapping[str, Any] | None = None,
    current_conditions_hash: str | None = None,
) -> tuple[list[str], Mapping[str, Any] | None, bool, bool, str | None]:
    """Decide whether to execute a stage subset merged with `base_report` or a full run.

    Returns ``(stages_to_run, verified_base_report, is_partial, downgraded_from_partial, reason)``.
    """
    full_stages = list(target_stages)
    if not requested_stages:
        return full_stages, None, False, False, None
    normalized: set[str] = set()
    for ref in requested_stages:
        name = normalize_stage_ref(ref)
        if name is not None:
            normalized.add(name)
    subset = [name for name in full_stages if name in normalized]
    if not subset:
        return full_stages, None, False, True, "no requested stages belong to target"
    if len(subset) >= len(full_stages):
        return full_stages, None, False, False, None

    base_names: set[str] = set()
    if isinstance(base_report, Mapping) and isinstance(base_report.get("stages"), list):
        base_names = {
            str(rec.get("name") or "")
            for rec in base_report["stages"]
            if isinstance(rec, Mapping)
        }
    run_set = set(subset) | {name for name in full_stages if name not in base_names}
    run_stages = [name for name in full_stages if name in run_set]
    reused_stages = [name for name in full_stages if name not in run_set]

    base_ok, reason = validate_partial_base_report(
        base_report,
        source_sha256=source_sha256,
        target=target,
        pcb_index=pcb_index,
        reused_stages=reused_stages,
        current_conditions=current_conditions,
        current_conditions_hash=current_conditions_hash,
    )
    if not base_ok:
        return full_stages, None, False, True, reason
    if len(run_stages) >= len(full_stages):
        return full_stages, None, False, False, None
    return run_stages, base_report, True, False, None


def _resolve_partial_plan(
    *,
    requested_stages: Sequence[str] | None,
    target_stages: Sequence[str],
    base_report: Mapping[str, Any] | None,
    source_sha256: str,
    target: str,
    pcb_index: int | None = None,
    current_conditions: Mapping[str, Any] | None = None,
    current_conditions_hash: str | None = None,
) -> tuple[list[str], Mapping[str, Any] | None, bool, bool]:
    """Decide whether to execute a stage subset merged with `base_report` or a full run.

    Returns ``(stages_to_run, verified_base_report, is_partial, downgraded_from_partial)``.
    """
    run_stages, verified_base, is_partial, downgraded, _ = resolve_partial_plan_with_reason(
        requested_stages=requested_stages,
        target_stages=target_stages,
        base_report=base_report,
        source_sha256=source_sha256,
        target=target,
        pcb_index=pcb_index,
        current_conditions=current_conditions,
        current_conditions_hash=current_conditions_hash,
    )
    return run_stages, verified_base, is_partial, downgraded


def _seed_context_from_base(
    ctx: CiRunContext,
    base_report: Mapping[str, Any],
    run_stages: Sequence[str],
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Seed unchanged stage records, findings, and metrics from a verified base report."""
    run_set = set(run_stages)
    base_stage_by_name: dict[str, dict[str, Any]] = {}
    for rec in base_report.get("stages") or []:
        if isinstance(rec, Mapping) and rec.get("name"):
            base_stage_by_name[str(rec["name"])] = copy.deepcopy(dict(rec))

    # Seed metrics from base report, dropping keys owned by stages being re-run.
    seeded_metrics = copy.deepcopy(dict(base_report.get("metrics") or {}))
    for stage_name in run_set:
        for k in _STAGE_OWNED_METRICS.get(stage_name, ()):
            seeded_metrics.pop(k, None)
        old_rec = base_stage_by_name.get(stage_name)
        if isinstance(old_rec, Mapping) and isinstance(old_rec.get("metrics"), Mapping):
            for k in old_rec["metrics"]:
                seeded_metrics.pop(k, None)
    if ctx.layout_stage in run_set:
        for k in (
            "layout_checks_count",
            "layout_skipped_count",
            "layout_unwaived_count",
            "layout_limit",
            "layout_gate_failed",
        ):
            seeded_metrics.pop(k, None)
    ctx.metrics.update(seeded_metrics)

    # Avoid duplicating S1 BOM findings in S4 when S1 already ran in the base report.
    s1_rec = base_stage_by_name.get("bom_netlist")
    if (
        "bom_netlist" not in run_set
        and isinstance(s1_rec, Mapping)
        and bool(s1_rec.get("executed", s1_rec.get("status") != "skipped"))
    ):
        ctx.bom_stage_ran = True

    if "physics" not in run_set and base_report.get("physics_diff") is not None:
        ctx.physics_diff = copy.deepcopy(base_report["physics_diff"])
    if "semantic_diff" not in run_set and base_report.get("semantic_diff_summary") is not None:
        ctx.semantic_diff_summary = copy.deepcopy(base_report["semantic_diff_summary"])
    if (
        "netcheck" not in run_set
        and ctx.report_schematic_diag is None
        and base_report.get("schematic_fetch_diag") is not None
    ):
        ctx.report_schematic_diag = copy.deepcopy(base_report["schematic_fetch_diag"])
    if "native_drc" not in run_set:
        base_cond = (base_report.get("signoff") or {}).get("conditional_reasons")
        if isinstance(base_cond, list):
            ctx.conditional_reasons.extend(str(r) for r in base_cond)

    # Carry over findings from unchanged stages so waivers and blocking grades re-evaluate cleanly.
    rerun_stage_ids = {STAGE_IDS.get(n, n) for n in run_set}
    carried_findings: list[dict[str, Any]] = []
    for bucket in ("findings", "waived_findings"):
        for f in base_report.get(bucket) or []:
            if not isinstance(f, Mapping):
                continue
            f_stage = str(f.get("stage") or "")
            f_rule = str(f.get("rule_id") or "")
            if f_stage in rerun_stage_ids or f_stage == "waivers":
                continue
            if f_rule in {"GATE_MAX_LAYOUT_FINDINGS", "INTEGRITY_SOURCE_MUTATED"}:
                continue
            cloned = copy.deepcopy(dict(f))
            waived_by = cloned.get("waived_by")
            if (
                isinstance(waived_by, Mapping)
                and waived_by.get("kind") != "flow_through_esd_open_link"
            ):
                cloned.pop("waived_by", None)
            cloned.pop("blocks_signoff", None)
            cloned.pop("blocking_reason", None)
            carried_findings.append(cloned)

    return base_stage_by_name, carried_findings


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
    stages: Sequence[str] | None = None,
    base_report: Mapping[str, Any] | None = None,
    base_job_id: str | None = None,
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
                stages=stages,
                base_report=base_report,
                base_job_id=base_job_id,
                cancel_event=cancel_event,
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
    stages: Sequence[str] | None = None,
    base_report: Mapping[str, Any] | None = None,
    base_job_id: str | None = None,
    cancel_event: Any | None = None,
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
    design_doc = _resolve_design_json(
        settings.manifest.constraints,
        manifest_path=settings.manifest_path,
        board_path=board_p,
    )

    with contextlib.ExitStack() as stack:
        intent, intent_path = resolve_intent_override(intent_override, stack)
        planned_conditions = compute_run_conditions(
            manifest=settings.manifest,
            manifest_path=settings.manifest_path,
            board_path=board_p,
            target_cfg=settings.target_cfg,
            rules=settings.rules,
            layout_limits=settings.layout_limits,
            layout_stage=settings.layout_stage,
            design=design_doc,
            intent_override_path=intent_path,
            host_drc=host_drc,
            host_schematic=settings.host_schematic,
            review=review,
            settings_blob=settings_blob,
        )
        (
            run_stages,
            verified_base,
            is_partial,
            downgraded_from_partial,
            downgrade_reason,
        ) = resolve_partial_plan_with_reason(
            requested_stages=stages,
            target_stages=settings.target_cfg.stages,
            base_report=base_report,
            source_sha256=source_sha256,
            target=target,
            pcb_index=pcb_index,
            current_conditions=planned_conditions,
            current_conditions_hash=_conditions_hash(planned_conditions),
        )
        if downgraded_from_partial and require_full_signoff:
            detail = f" ({downgrade_reason})" if downgrade_reason else ""
            return _config_error_report(
                board_path=board_p,
                target=target,
                project_name=settings.manifest.project.name,
                messages=[
                    "Partial stage rerun with require_full_signoff=True requires a verified "
                    f"base report matching the current board, pcb_index, target, and conditions{detail}."
                ],
                duration_ms=_q(elapsed_ms(), 2) or 0.0,
            )

        if _is_cancelled(cancel_event):
            return _cancelled_report(
                board_path=board_p,
                target=target,
                project_name=settings.manifest.project.name,
                source_sha256=source_sha256,
                stage_records=[],
                metrics={},
                duration_ms=_q(elapsed_ms(), 2) or 0.0,
                pcb_index=pcb_index,
            )

        repo = _open_repository(repo_root)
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
            design=design_doc,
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

        base_stage_by_name: dict[str, dict[str, Any]] = {}
        carried_findings: list[dict[str, Any]] = []
        if is_partial and verified_base is not None:
            base_stage_by_name, carried_findings = _seed_context_from_base(
                ctx, verified_base, run_stages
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
            stages=run_stages,
        )
        for index, name in enumerate(run_stages):
            if _is_cancelled(cancel_event):
                return _cancelled_report(
                    board_path=board_p,
                    target=target,
                    project_name=ctx.manifest.project.name,
                    source_sha256=source_sha256,
                    stage_records=progress.records,
                    metrics=ctx.metrics,
                    duration_ms=_q(elapsed_ms(), 2) or 0.0,
                    pcb_index=pcb_index,
                )
            check_solver_cancelled()
            stage_started = time.perf_counter()
            stage = progress.begin(index, name)
            if runner := _STAGE_RUNNERS.get(name):
                runner(ctx, stage)
            check_solver_cancelled()
            progress.finish(stage, _q((time.perf_counter() - stage_started) * 1000.0, 2) or 0.0)
        check_solver_cancelled()
        if _is_cancelled(cancel_event):
            return _cancelled_report(
                board_path=board_p,
                target=target,
                project_name=ctx.manifest.project.name,
                source_sha256=source_sha256,
                stage_records=progress.records,
                metrics=ctx.metrics,
                duration_ms=_q(elapsed_ms(), 2) or 0.0,
                pcb_index=pcb_index,
            )

        if is_partial:
            fresh_by_name = {rec["name"]: rec for rec in progress.records}
            merged_records = [
                fresh_by_name[name] if name in fresh_by_name else base_stage_by_name[name]
                for name in ctx.target_cfg.stages
            ]
            combined_findings = carried_findings + progress.findings
        else:
            merged_records = progress.records
            combined_findings = progress.findings

        active, waived = review_results(merged_records, ctx.metrics, combined_findings)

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
            stage_records=merged_records,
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
            "stages": merged_records,
            "findings": active,
            "waived_findings": waived,
            "metrics": ctx.metrics,
            "physics_diff": ctx.physics_diff,
            "semantic_diff_summary": ctx.semantic_diff_summary,
            "signoff": signoff,
            "conditions": conditions,
            "conditions_hash": _conditions_hash(conditions),
            **(
                {
                    "partial_rerun": {
                        "stages": list(run_stages),
                        "base_job_id": base_job_id,
                    }
                }
                if is_partial
                else {}
            ),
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
    "compute_path_sha256",
    "emit_ci_json",
    "emit_junit_xml",
    "emit_pr_comment_markdown",
    "emit_sarif_210",
    "evaluate_constraints",
    "resolve_partial_plan_with_reason",
    "run_ci_pipeline",
    "validate_partial_base_report",
]
