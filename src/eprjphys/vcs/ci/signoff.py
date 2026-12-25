"""Waivers, blocking annotations and the graded sign-off verdict."""

from __future__ import annotations

import fnmatch
from collections.abc import Mapping
from datetime import date
from typing import Any

from eprjphys.vcs.ci.catalog import (
    DEFAULT_REQUIRED_STAGES,
    SIGNOFF_BLOCKING_POLICY,
    STAGE_IDS,
)
from eprjphys.vcs.ci.context import CiRunContext
from eprjphys.vcs.ci.findings import _make_finding
from eprjphys.vcs.manifest import GatesConfig, TargetConfig, WaiverEntry, normalize_stage_ref


def _waiver_matches_finding(waiver: WaiverEntry, finding: Mapping[str, Any]) -> bool:
    rule_id = str(finding.get("rule_id") or "")
    if not fnmatch.fnmatchcase(rule_id.upper(), waiver.rule_id.upper()):
        return False

    scope = waiver.scope.strip()
    if not scope or scope == "*":
        return True

    if ":" in scope:
        prefix, pattern = scope.split(":", 1)
        key = prefix.strip().lower()
        target_val = str(finding.get(key) or "")
        return bool(target_val) and fnmatch.fnmatchcase(target_val, pattern.strip())

    for key in ("net", "refdes", "layer", "stage"):
        val = str(finding.get(key) or "")
        if val and fnmatch.fnmatchcase(val, scope):
            return True
    return False


def _apply_waivers(
    findings: list[dict[str, Any]],
    waivers: list[WaiverEntry],
    *,
    today: date,
    fail_on_expired_waivers: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Partition findings into active & waived, plus emit findings for expired waivers."""
    active_waivers: list[WaiverEntry] = []
    expired_findings: list[dict[str, Any]] = []

    for waiver in waivers:
        if waiver.expires_on is not None:
            exp_date = date.fromisoformat(waiver.expires_on)
            if exp_date < today:
                expired_findings.append(
                    _make_finding(
                        rule_id="WAIVER_EXPIRED",
                        severity="error" if fail_on_expired_waivers else "warning",
                        stage="waivers",
                        message=(
                            f"Waiver for rule '{waiver.rule_id}' (scope '{waiver.scope}', "
                            f"approved_by '{waiver.approved_by or 'unknown'}') expired on "
                            f"{waiver.expires_on}."
                        ),
                        measured=today.isoformat(),
                        limit=waiver.expires_on,
                    )
                )
                continue
        active_waivers.append(waiver)

    remaining: list[dict[str, Any]] = []
    waived: list[dict[str, Any]] = []
    for finding in findings:
        if finding.get("waived_by") is not None:
            waived.append(dict(finding))
            continue
        matched: WaiverEntry | None = None
        for waiver in active_waivers:
            if _waiver_matches_finding(waiver, finding):
                matched = waiver
                break
        if matched is not None:
            entry = dict(finding)
            entry["waived_by"] = matched.to_dict()
            waived.append(entry)
        else:
            remaining.append(finding)

    remaining.extend(expired_findings)
    return remaining, waived, expired_findings


def _resolve_required_stages(gates: GatesConfig) -> frozenset[str]:
    """Stage names whose skipping fails sign-off (manifest override or default)."""
    refs = getattr(gates, "required_stages", None)
    if refs is None:
        return frozenset(DEFAULT_REQUIRED_STAGES)
    names = {normalize_stage_ref(ref) for ref in refs}
    return frozenset(n for n in names if n is not None)


def _annotate_blocking(
    findings: list[dict[str, Any]],
    *,
    waived: bool,
) -> list[dict[str, Any]]:
    """Stamp each finding with *why* it does or does not block sign-off (in place)."""
    for f in findings:
        if waived:
            f["blocks_signoff"] = False
            f["blocking_reason"] = "waived"
        elif str(f.get("severity") or "").lower() == "error":
            f["blocks_signoff"] = True
            f["blocking_reason"] = "severity_error"
        else:
            f["blocks_signoff"] = False
            f["blocking_reason"] = "severity_below_error"
    return findings


def _build_signoff(
    *,
    overall_status: str,
    stage_records: list[dict[str, Any]],
    active_findings: list[dict[str, Any]],
    waived_findings: list[dict[str, Any]],
    require_full_signoff: bool = False,
    conditional_reasons: list[str] | None = None,
) -> dict[str, Any]:
    """Derive the graded sign-off verdict (full/conditional/waived/warn/fail/error).

    Precedence: ``error`` > ``fail`` (unwaived error finding or a skipped *required*
    stage) > ``waived`` (passes only thanks to waivers) > ``warn`` > ``conditional``
    (an optional stage such as S5 native DRC did not execute, or 3D model coverage
    is partial with ``strict_3d_models=False``) > ``full``.
    """
    executed = [r for r in stage_records if r.get("status") != "skipped"]
    skipped = [r for r in stage_records if r.get("status") == "skipped"]
    required_skipped = [str(r.get("id")) for r in skipped if r.get("required")]
    optional_skipped = [str(r.get("id")) for r in skipped if not r.get("required")]
    blocking_count = sum(1 for f in active_findings if f.get("blocks_signoff"))
    cond_reasons = list(conditional_reasons or [])
    non_coverage_warnings = [
        f
        for f in active_findings
        if str(f.get("severity") or "").lower() == "warning"
        and str(f.get("rule_id") or "") != "COLLISION3D_NO_3D_MODEL"
    ]

    if overall_status == "error":
        level = "error"
    elif overall_status == "fail" or required_skipped:
        level = "fail"
    elif waived_findings:
        level = "waived"
    elif cond_reasons and not non_coverage_warnings:
        level = "conditional"
    elif overall_status == "warn":
        level = "warn"
    elif optional_skipped or cond_reasons:
        level = "conditional"
    else:
        level = "full"

    out = {
        "level": level,
        "stages_executed": len(executed),
        "stages_total": len(stage_records),
        "required_stages": [str(r.get("id")) for r in stage_records if r.get("required")],
        "optional_skipped": optional_skipped,
        "required_skipped": required_skipped,
        "waived_count": len(waived_findings),
        "blocking_count": blocking_count,
        "blocking_policy": SIGNOFF_BLOCKING_POLICY,
        "require_full_signoff": bool(require_full_signoff),
    }
    if cond_reasons:
        out["conditional_reasons"] = cond_reasons
    return out


def _release_review(report: Mapping[str, Any]) -> dict[str, Any]:
    """Separate automated release evidence from success under a selected CI policy."""
    metrics = report.get("metrics") or {}
    signoff = report.get("signoff") or {}
    review = report.get("design_review") or {}
    gaps = []
    if report.get("target") != "tapeout-signoff":
        gaps.append("not_release_target")
    if not report.get("source_integrity_verified"):
        gaps.append("source_unverified")
    if not any(
        s.get("name") == "native_drc" and s.get("executed") for s in report.get("stages", ())
    ):
        gaps.append("native_drc_missing")
    if metrics.get("electrical_errors") is None:
        gaps.append("schematic_erc_or_netcheck_missing")
    elif metrics["electrical_errors"]:
        gaps.append("electrical_errors")
    if metrics.get("impedance_violations") is None:
        gaps.append("impedance_scan_missing")
    elif metrics["impedance_violations"]:
        gaps.append("impedance_violations")
    if not review or review.get("incomplete", True):
        gaps.append("physical_review_incomplete")
    if signoff.get("level") != "full" or report.get("exit_code") != 0:
        gaps.append("signoff_not_full")
    return {
        "scope": "automated_checks",
        "ready": not gaps,
        "gaps": gaps,
        "warning_count": sum(f.get("severity") == "warning" for f in report.get("findings", ())),
        "impedance_violations": metrics.get("impedance_violations"),
        "electrical_errors": metrics.get("electrical_errors"),
    }


def _ci_conditions(target_cfg: TargetConfig) -> dict[str, Any]:
    """Operating conditions of a CI target (feeds ledger `conditions_hash`)."""
    return {
        "target": target_cfg.name,
        "dx_mm": float(target_cfg.dx_mm),
        "coupled": bool(target_cfg.coupled),
        "include_return_path": bool(target_cfg.include_return_path),
        "include_impedance": bool(target_cfg.include_impedance),
    }


def review_stages(
    ctx: CiRunContext,
    records: list[dict[str, Any]],
    summary: dict[str, Any],
    findings: list[dict[str, Any]],
    *,
    today: date,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Grade completed stages identically in snapshots and in the final report.

    Updates the status of `records` and the layout counters of `summary` in place, and
    returns the active and the waived findings.
    """
    active, waived, _ = _apply_waivers(
        findings,
        ctx.manifest.waivers,
        today=today,
        fail_on_expired_waivers=ctx.gates.fail_on_expired_waivers,
    )
    _apply_layout_budget(ctx, summary, active)

    # Recompute per-stage status using post-waiver findings
    findings_by_stage: dict[str, list[dict[str, Any]]] = {}
    for f in active:
        findings_by_stage.setdefault(str(f.get("stage") or ""), []).append(f)
    for rec in records:
        if rec["status"] == "skipped":
            continue
        st_findings = findings_by_stage.get(rec["id"], [])
        rec["finding_count"] = len(st_findings)
        warnings = [f for f in st_findings if f.get("severity") == "warning"]
        if any(f.get("severity") == "error" for f in st_findings):
            rec["status"] = "fail"
        elif (
            ctx.collision_3d_conditional_stage is not None
            and rec["id"] == ctx.collision_3d_conditional_stage
            and all(str(f.get("rule_id") or "") == "COLLISION3D_NO_3D_MODEL" for f in warnings)
        ):
            rec["status"] = "conditional"
        else:
            rec["status"] = "warn" if warnings else "pass"
    return active, waived


def _apply_layout_budget(
    ctx: CiRunContext, summary: dict[str, Any], active: list[dict[str, Any]]
) -> None:
    if "layout_checks_count" not in summary:
        return
    count = sum(f.get("category") == "layout" for f in active)
    summary["layout_unwaived_count"] = count
    limit = ctx.gates.max_layout_findings
    incomplete = bool(summary["layout_skipped_count"] or not summary["layout_checks_count"])
    if limit is not None:
        summary["layout_limit"] = limit
        summary["layout_gate_failed"] = count > limit or incomplete
    if summary.get("layout_gate_failed"):
        note = "存在未能核实的铜路或器件，请先补齐资料。" if incomplete else ""
        active.append(
            _make_finding(
                rule_id="GATE_MAX_LAYOUT_FINDINGS",
                severity="error",
                stage=STAGE_IDS[ctx.layout_stage],
                measured=count,
                limit=limit,
                message=f"尚有 {count} 处布线待复核，允许上限为 {limit} 处。{note}",
            )
        )
