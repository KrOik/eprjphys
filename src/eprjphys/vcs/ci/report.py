"""Assemble the CI report, write its artifacts and record it in the hardware repository."""

from __future__ import annotations

import contextlib
import hashlib
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from eprjphys.adapters.format_errors import describe_error
from eprjphys.vcs.ci.board_inputs import _resolve_intent_path
from eprjphys.vcs.ci.catalog import CI_REPORT_SCHEMA_VERSION, format_target_label_zh
from eprjphys.vcs.ci.context import CiRunContext
from eprjphys.vcs.ci.emitters import (
    emit_ci_json,
    emit_junit_xml,
    emit_pr_comment_markdown,
    emit_sarif_210,
)
from eprjphys.vcs.ci.findings import _make_finding
from eprjphys.vcs.ci.signoff import _annotate_blocking, _build_signoff, _ci_conditions
from eprjphys.vcs.manifest import ProjectManifest, TargetConfig
from eprjphys.vcs.metric_catalog import conditions_hash as _conditions_hash

_INTEGRITY_GATE_KEYS: frozenset[str] = frozenset({"fail_on_parse_warnings"})
_SEMANTIC_DIFF_GATE_KEYS: frozenset[str] = frozenset({"max_critical_ecn", "max_high_ecn"})
_PHYSICS_GATE_KEYS: frozenset[str] = frozenset(
    {
        "min_pdn_worst_z_margin_db",
        "max_pdn_transient_undershoot_mv",
        "min_switcher_victim_margin_pct",
        "min_tolerance_stack_worst_margin_mv",
        "max_ir_drop_mv",
        "max_ir_drop_regression_pct",
        "max_ir_drop_regression_mv",
        "max_return_split_increase",
        "worst_lane_insertion_loss_db",
        "min_lane_eye_height_mv",
        "max_lane_scd21_db",
        "max_lane_sdc21_db",
        "min_lane_sdd21_db",
        "max_lane_sdd11_db",
        "min_lane_pda_height_mv",
        "min_lane_pda_width_ui",
        "max_next_pct",
        "max_fext_pct",
        "fab_band_violations_count",
        "worst_ic_pdn_ratio",
        "max_impedance_violations",
        "max_temp_rise_c",
    }
)
_CONSTRAINTS_GATE_KEYS: frozenset[str] = frozenset(
    {
        "enable_padcheck",
        "max_padcheck_errors",
        "enable_dfm_precheck",
        "min_dfm_score",
    }
)
_NATIVE_DRC_GATE_KEYS: frozenset[str] = frozenset({"enable_3d_collision", "strict_3d_models"})
# Post-merge gates re-evaluated during review_stages() on every run (never stale from base).
_POST_MERGE_GATE_KEYS: frozenset[str] = frozenset(
    {"fail_on_expired_waivers", "max_layout_findings"}
)
_KNOWN_STAGE_GATE_KEYS: frozenset[str] = (
    _INTEGRITY_GATE_KEYS
    | _SEMANTIC_DIFF_GATE_KEYS
    | _PHYSICS_GATE_KEYS
    | _CONSTRAINTS_GATE_KEYS
    | _NATIVE_DRC_GATE_KEYS
    | _POST_MERGE_GATE_KEYS
    | {"required_stages"}
)


def _config_error_report(
    *,
    board_path: str | Path,
    target: str,
    project_name: str,
    messages: list[str],
    duration_ms: float,
) -> dict[str, Any]:
    findings = [
        _make_finding(rule_id="CI_CONFIG_ERROR", severity="error", stage="config", message=msg)
        for msg in messages
    ]
    return {
        "schema_version": CI_REPORT_SCHEMA_VERSION,
        "status": "error",
        "exit_code": 2,
        "target": target,
        "target_label": format_target_label_zh(target),
        "project": project_name,
        "board": Path(board_path).name,
        "source_sha256": "",
        "source_integrity_verified": False,
        "stages": [],
        "findings": _annotate_blocking(findings, waived=False),
        "waived_findings": [],
        "metrics": {},
        "physics_diff": None,
        "semantic_diff_summary": None,
        "signoff": _build_signoff(
            overall_status="error",
            stage_records=[],
            active_findings=findings,
            waived_findings=[],
        ),
        "artifacts": {},
        "duration_ms": duration_ms,
    }


def review_design(
    ctx: CiRunContext,
    review: dict,
    *,
    repo: Any | None,
    base_ref: str | None,
    target: str,
    settings_blob: str | None,
) -> dict[str, Any]:
    """Run the incremental design review under the same layout limits as the stages."""
    from eprjphys.core.layout_limits import resolve_layout_limits, use_layout_limits
    from eprjphys.solvers.design_review import incremental_review

    loaded = ctx.ensure_board_loaded()
    intent = ctx.load_intent(loaded)
    with use_layout_limits(resolve_layout_limits(ctx.layout_limits or None)):
        return incremental_review(loaded, intent, review, repo, base_ref, target, settings_blob)


def source_mutation_finding(before: str, after: str) -> dict[str, Any]:
    return _make_finding(
        rule_id="INTEGRITY_SOURCE_MUTATED",
        severity="error",
        stage="S0:integrity",
        message=(
            "Source board SHA-256 changed during read-only CI execution "
            f"({before[:12]} -> {after[:12]})."
        ),
        measured=after,
        limit=before,
    )


def overall_verdict(findings: list[dict[str, Any]], *, source_verified: bool) -> tuple[str, int]:
    """Overall status and deterministic exit code."""
    if not source_verified:
        return "error", 2
    severities = {f.get("severity") for f in findings}
    if "error" in severities:
        return "fail", 1
    return ("warn", 0) if "warning" in severities else ("pass", 0)


def _stage_condition_fingerprints(
    *,
    manifest: ProjectManifest,
    target_cfg: TargetConfig,
    rules: Mapping[str, Any],
    layout_limits: Mapping[str, Any],
    layout_stage: str,
    design: Mapping[str, Any] | None,
    intent_fingerprint: Mapping[str, Any],
    host_schematic_supplied: bool,
    host_drc_supplied: bool,
    review: dict | None,
    settings_blob: str | None,
) -> dict[str, str]:
    """Compute per-stage condition fingerprints excluding waivers and post-merge gates."""
    gates_dict = manifest.gates.to_dict()
    constraints_dict = manifest.constraints.to_dict()
    unmapped_gates = {
        k: v for k, v in gates_dict.items() if k not in _KNOWN_STAGE_GATE_KEYS
    }
    global_payload: dict[str, Any] = {
        "target": target_cfg.name,
        "stages": list(target_cfg.stages),
        "required_stages": gates_dict.get("required_stages"),
        "unmapped_gates": unmapped_gates,
    }
    if review is not None:
        global_payload["review_hash"] = _conditions_hash(review)
        global_payload["review_schema"] = 1
        global_payload["settings_blob"] = settings_blob
        global_payload["host_drc_supplied"] = host_drc_supplied

    layout_budget_enabled = gates_dict.get("max_layout_findings") is not None
    constraints_payload: dict[str, Any] = {
        "constraints": constraints_dict,
        "design": dict(design) if isinstance(design, Mapping) else None,
        "gates": {k: gates_dict.get(k) for k in sorted(_CONSTRAINTS_GATE_KEYS)},
        "layout_stage": layout_stage,
    }
    if layout_stage == "constraints":
        constraints_payload["layout_limits"] = dict(layout_limits)
        constraints_payload["layout_budget_enabled"] = layout_budget_enabled
        if layout_budget_enabled:
            constraints_payload["intent"] = dict(intent_fingerprint)

    stage_payloads: dict[str, dict[str, Any]] = {
        "_global": global_payload,
        "integrity": {
            "gates": {k: gates_dict.get(k) for k in sorted(_INTEGRITY_GATE_KEYS)},
        },
        "bom_netlist": {
            "required_bom_fields": constraints_dict.get("required_bom_fields"),
            "disallowed_dnp_nets": constraints_dict.get("disallowed_dnp_nets"),
            "design": dict(design) if isinstance(design, Mapping) else None,
            "host_schematic_supplied": host_schematic_supplied,
        },
        "semantic_diff": {
            "gates": {k: gates_dict.get(k) for k in sorted(_SEMANTIC_DIFF_GATE_KEYS)},
        },
        "physics": {
            "dx_mm": float(target_cfg.dx_mm),
            "coupled": bool(target_cfg.coupled),
            "include_return_path": bool(target_cfg.include_return_path),
            "include_impedance": bool(target_cfg.include_impedance),
            "rules": dict(rules),
            "layout_limits": dict(layout_limits),
            "gates": {k: gates_dict.get(k) for k in sorted(_PHYSICS_GATE_KEYS)},
            "intent": dict(intent_fingerprint),
        },
        "constraints": constraints_payload,
        "native_drc": {
            "has_netcheck_stage": "netcheck" in target_cfg.stages,
            "gates": (
                {k: gates_dict.get(k) for k in sorted(_NATIVE_DRC_GATE_KEYS)}
                if "netcheck" not in target_cfg.stages
                else {}
            ),
        },
        "netcheck": {
            "host_schematic_supplied": host_schematic_supplied,
        },
    }
    return {
        stage_name: _conditions_hash(payload)
        for stage_name, payload in stage_payloads.items()
    }


def compute_run_conditions(
    *,
    manifest: ProjectManifest,
    manifest_path: Path | None,
    board_path: Path,
    target_cfg: TargetConfig,
    rules: Mapping[str, Any],
    layout_limits: Mapping[str, Any],
    layout_stage: str,
    design: Mapping[str, Any] | None = None,
    intent_override_path: Path | None = None,
    host_drc: Mapping[str, Any] | None = None,
    host_schematic: Mapping[str, Any] | None = None,
    review: dict | None = None,
    settings_blob: str | None = None,
) -> dict[str, Any]:
    """Compute canonical CI run operating conditions and per-stage fingerprints."""
    conditions = _ci_conditions(target_cfg)
    if review is not None:
        conditions["review_hash"] = _conditions_hash(review)
        conditions["review_schema"] = 1
        conditions["settings_blob"] = settings_blob
        conditions["host_drc_supplied"] = host_drc is not None
    # The same solver settings do not imply the same operating conditions.
    # Only include digests in ledger metadata, never the private intent itself.
    conditions["limits_hash"] = _conditions_hash(
        {
            "rules": dict(rules),
            "layout_limits": dict(layout_limits),
            "gates": manifest.to_dict()["gates"],
        }
    )
    applied_intent = (
        intent_override_path
        if intent_override_path is not None
        else _resolve_intent_path(manifest, manifest_path=manifest_path, board_path=board_path)
    )
    intent_fingerprint: dict[str, Any]
    if applied_intent is not None:
        from eprjphys.vcs.archive import read_board_bytes

        intent_digest = hashlib.sha256(read_board_bytes(applied_intent)).hexdigest()
        conditions["intent_hash"] = intent_digest
        intent_fingerprint = {"intent_hash": intent_digest}
    else:
        conditions["intent_source"] = "auto_draft"
        intent_fingerprint = {"intent_source": "auto_draft"}
    conditions["stage_conditions_hashes"] = _stage_condition_fingerprints(
        manifest=manifest,
        target_cfg=target_cfg,
        rules=rules,
        layout_limits=layout_limits,
        layout_stage=layout_stage,
        design=design,
        intent_fingerprint=intent_fingerprint,
        host_schematic_supplied=host_schematic is not None,
        host_drc_supplied=host_drc is not None,
        review=review,
        settings_blob=settings_blob,
    )
    return conditions


def run_conditions(
    ctx: CiRunContext, *, review: dict | None, settings_blob: str | None
) -> dict[str, Any]:
    return compute_run_conditions(
        manifest=ctx.manifest,
        manifest_path=ctx.manifest_path,
        board_path=ctx.board_path,
        target_cfg=ctx.target_cfg,
        rules=ctx.rules,
        layout_limits=ctx.layout_limits,
        layout_stage=ctx.layout_stage,
        design=ctx.design,
        intent_override_path=ctx.intent_override_path,
        host_drc=ctx.host_drc,
        host_schematic=ctx.host_schematic,
        review=review,
        settings_blob=settings_blob,
    )


def write_artifacts(
    result: dict[str, Any],
    out_dir: str | Path,
    *,
    semantic_diff: Mapping[str, Any] | None,
    repo: Any | None,
    base_label: str,
    head_label: str,
) -> None:
    """Write the machine-readable reports, and the visual diff when one was computed."""
    out_path = Path(out_dir)
    resolved_out = out_path.resolve()
    if any(part.casefold() in {".git", ".eprjphys"} for part in resolved_out.parts):
        raise ValueError("Writing CI artifacts inside .git or .eprjphys directory is forbidden.")
    out_path.mkdir(parents=True, exist_ok=True)
    artifacts = result["artifacts"]
    if semantic_diff is not None:
        with contextlib.suppress(ImportError):
            from eprjphys.vcs.visual_diff import render_visual_diff_html

            ledger_rows: list[dict[str, Any]] | None = None
            if repo is not None:
                with contextlib.suppress(Exception):
                    ledger_rows = repo.read_ledger(limit=30)
            html_text = render_visual_diff_html(
                semantic_diff,
                title=f"EprjPhys Visual Diff — {result['project']}",
                base_label=base_label,
                head_label=head_label,
                history_ledger=ledger_rows,
            )
            (out_path / "visual-diff.html").write_text(html_text, encoding="utf-8", newline="\n")
            artifacts["visual_diff_html"] = "visual-diff.html"

    # Every emitter lists the artifacts, so all names must be known first.
    outputs = (
        ("ci_json", "ci-report.json", emit_ci_json),
        ("sarif", "ci-report.sarif.json", emit_sarif_210),
        ("junit_xml", "ci-report.junit.xml", emit_junit_xml),
        ("pr_comment_md", "pr-comment.md", emit_pr_comment_markdown),
    )
    artifacts.update({key: name for key, name, _ in outputs})
    for _, name, emit in outputs:
        (out_path / name).write_text(emit(result) + "\n", encoding="utf-8", newline="\n")


def record_in_repository(
    result: dict[str, Any],
    repo: Any,
    commit_id: str,
    *,
    settings_blob: str | None,
    host_drc_supplied: bool,
) -> None:
    """Store the report, the check status and the QoR ledger row of a commit.

    Recording problems never change the verdict; they are listed in `recording_error`
    by exception type, with a readable reason per step in `recording_error_detail`.
    """

    def failed(step: str, exc: Exception) -> None:
        result.setdefault("recording_error", {})[step] = type(exc).__name__
        result.setdefault("recording_error_detail", {})[step] = describe_error(exc)

    signoff = result["signoff"]
    counts = {
        "finding_count": len(result["findings"]),
        "waived_count": len(result["waived_findings"]),
    }
    verdict = {
        "signoff_level": signoff["level"],
        "required_skipped": list(signoff["required_skipped"]),
        "stages_executed": signoff["stages_executed"],
    }
    # Reuse the repository's authenticated object store. The public ledger
    # only needs a content address, never plaintext coordinates or net names.
    report_id = None
    try:
        report_id = repo.put_blob(emit_ci_json(result).encode("utf-8"))
        result["report_id"] = report_id
    except Exception as exc:
        failed("report", exc)
    try:
        repo.record_check_status(
            commit_id,
            f"ci/{result['target']}",
            result["status"],
            details={
                "exit_code": result["exit_code"],
                **counts,
                "source_sha256": result["source_sha256"],
                **verdict,
            },
        )
    except Exception as exc:
        failed("check", exc)
    try:
        repo.append_ledger(
            {
                "timestamp_utc": datetime.now(UTC).isoformat(),
                "commit_id": commit_id,
                "report_id": report_id,
                **counts,
                "target": result["target"],
                "status": result["status"],
                "exit_code": result["exit_code"],
                "source_sha256": result["source_sha256"],
                "metrics": result["metrics"],
                "scope": "board",
                **(
                    {"settings_blob": settings_blob, "host_drc_supplied": host_drc_supplied}
                    if settings_blob
                    else {}
                ),
                "conditions_hash": result["conditions_hash"],
                **verdict,
            }
        )
    except Exception as exc:
        failed("ledger", exc)
