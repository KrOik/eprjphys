"""Assemble the CI report, write its artifacts and record it in the hardware repository."""

from __future__ import annotations

import contextlib
import hashlib
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from eprjphys.adapters.format_errors import describe_error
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
from eprjphys.vcs.metric_catalog import conditions_hash as _conditions_hash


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


def run_conditions(
    ctx: CiRunContext, *, review: dict | None, settings_blob: str | None
) -> dict[str, Any]:
    conditions = _ci_conditions(ctx.target_cfg)
    if review is not None:
        conditions["review_hash"] = _conditions_hash(review)
        conditions["review_schema"] = 1
        conditions["settings_blob"] = settings_blob
        conditions["host_drc_supplied"] = ctx.host_drc is not None
    # The same solver settings do not imply the same operating conditions.
    # Only include digests in ledger metadata, never the private intent itself.
    conditions["limits_hash"] = _conditions_hash(
        {
            "rules": ctx.rules,
            "layout_limits": ctx.layout_limits,
            "gates": ctx.manifest.to_dict()["gates"],
        }
    )
    applied_intent = ctx.intent_path()
    if applied_intent is not None:
        from eprjphys.vcs.archive import read_board_bytes

        conditions["intent_hash"] = hashlib.sha256(read_board_bytes(applied_intent)).hexdigest()
    else:
        conditions["intent_source"] = "auto_draft"
    return conditions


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
