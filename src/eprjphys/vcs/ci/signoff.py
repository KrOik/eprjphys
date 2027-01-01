"""Waivers, blocking annotations and the graded sign-off verdict."""

from __future__ import annotations

import fnmatch
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

from eprjphys.vcs.ci.catalog import (
    DEFAULT_REQUIRED_STAGES,
    SIGNOFF_BLOCKING_POLICY,
    STAGE_IDS,
)
from eprjphys.vcs.ci.context import CiRunContext
from eprjphys.vcs.ci.findings import _make_finding
from eprjphys.vcs.manifest import (
    GatesConfig,
    TargetConfig,
    WaiverEntry,
    load_manifest,
    normalize_stage_ref,
)


def _normalize_scope_value(value: Any) -> str:
    """Normalize comma-separated whitespace (and list/tuple values) for waiver matching."""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        parts = [str(item).strip() for item in value if str(item).strip()]
        return ",".join(parts)
    text = str(value).strip()
    if "," in text:
        parts = [part.strip() for part in text.split(",") if part.strip()]
        return ",".join(parts)
    return text


def _waiver_matches_finding(waiver: WaiverEntry, finding: Mapping[str, Any]) -> bool:
    waiver_rule = waiver.rule_id.upper()
    rule_candidates: list[str] = []
    for key in ("rule_id", "code"):
        raw = str(finding.get(key) or "").strip().upper()
        if raw and raw not in rule_candidates:
            rule_candidates.append(raw)
    if not any(fnmatch.fnmatchcase(cand, waiver_rule) for cand in rule_candidates):
        return False

    scope = _normalize_scope_value(waiver.scope)
    if not scope or scope == "*":
        return True

    if ":" in scope:
        prefix, pattern = scope.split(":", 1)
        key = prefix.strip().lower()
        norm_pattern = _normalize_scope_value(pattern)
        raw_target = finding.get(key)
        if raw_target is None and key == "net":
            raw_target = finding.get("nets")
        elif raw_target is None and key == "refdes":
            raw_target = finding.get("refs")
        target_val = _normalize_scope_value(raw_target)
        return bool(target_val) and fnmatch.fnmatchcase(target_val, norm_pattern)

    for key in ("net", "nets", "refdes", "refs", "layer", "stage"):
        val = _normalize_scope_value(finding.get(key))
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
                        extra={"expired_waiver": waiver.to_dict()},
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
    executed = [
        r
        for r in stage_records
        if r.get("status") != "skipped"
        and r.get("executed", True) is not False
        and r.get("status") not in ("cancelled", "error")
    ]
    skipped = [r for r in stage_records if r.get("status") == "skipped"]
    anomalous_error = [r for r in stage_records if r.get("status") == "error"]
    anomalous_fail = [
        r
        for r in stage_records
        if r.get("status") in ("fail", "cancelled")
        or (r.get("status") != "skipped" and r.get("executed", True) is False)
    ]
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

    if overall_status == "error" or anomalous_error:
        level = "error"
    elif overall_status == "fail" or required_skipped or anomalous_fail:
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
    cond: dict[str, Any] = {
        "target": target_cfg.name,
        "dx_mm": float(target_cfg.dx_mm),
        "coupled": bool(target_cfg.coupled),
        "include_return_path": bool(target_cfg.include_return_path),
        "include_impedance": bool(target_cfg.include_impedance),
    }
    if getattr(target_cfg, "include_loop_gnd", False):
        cond["include_loop_gnd"] = True
    return cond


_STAGE_ERROR_COUNT_METRICS: tuple[str, ...] = (
    "drc_errors",
    "padcheck_errors",
    "constraint_violations",
    "format_audit_errors",
    "electrical_errors",
    "electrical_erc_errors",
    "electrical_netcheck_errors",
    "diff_geometry_errors",
    "assertions_errors",
    "dfm_errors",
    "duplicate_refdes_count",
)


def _stage_has_recorded_error_count(rec: Mapping[str, Any]) -> bool:
    raw_err = rec.get("error_count")
    if isinstance(raw_err, (int, float)) and not isinstance(raw_err, bool) and raw_err > 0:
        return True
    metrics = rec.get("metrics")
    if isinstance(metrics, Mapping):
        for key in _STAGE_ERROR_COUNT_METRICS:
            val = metrics.get(key)
            if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
                return True
    return False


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
    waived_by_stage: dict[str, list[dict[str, Any]]] = {}
    for f in waived:
        waived_by_stage.setdefault(str(f.get("stage") or ""), []).append(f)

    def _record_integrity_alert(rec: dict[str, Any], st_findings: list[dict[str, Any]], reason: str) -> None:
        rec["integrity_warning"] = reason
        note = str(rec.get("note") or "").strip()
        if reason not in note:
            rec["note"] = f"{note} {reason}".strip() if note else reason
        if not any(f.get("rule_id") == "SIGNOFF_STAGE_INTEGRITY_ERROR" for f in st_findings):
            alert = _make_finding(
                rule_id="SIGNOFF_STAGE_INTEGRITY_ERROR",
                severity="error",
                stage=str(rec.get("id") or rec.get("name") or "signoff"),
                message=reason,
            )
            active.append(alert)
            st_findings.append(alert)
        rec["finding_count"] = max(int(rec.get("finding_count") or 0), len(st_findings))

    for rec in records:
        prior_status = str(rec.get("status") or "").lower()
        if prior_status == "skipped":
            continue
        stage_id = str(rec.get("id") or "")
        st_findings = findings_by_stage.setdefault(stage_id, [])
        st_waived = waived_by_stage.get(stage_id, [])

        # Fail-closed guard: never overwrite cancelled, error, or unexecuted stages to pass.
        if prior_status in ("cancelled", "error") or rec.get("executed") is False:
            if prior_status not in ("cancelled", "error"):
                rec["status"] = "fail"
            _record_integrity_alert(
                rec,
                st_findings,
                (
                    f"Stage '{stage_id}' cannot be marked pass because "
                    f"status='{prior_status or 'unknown'}', executed={rec.get('executed')!r}."
                ),
            )
            continue

        # Fail-closed guard: a historical failed stage (or stage with recorded error counts)
        # whose active AND waived findings are both empty cannot silently become pass.
        if (
            (prior_status == "fail" or _stage_has_recorded_error_count(rec))
            and not st_findings
            and not st_waived
        ):
            rec["status"] = "fail"
            _record_integrity_alert(
                rec,
                st_findings,
                (
                    f"Stage '{stage_id}' recorded failure or error count in base report "
                    "without corresponding active or waived findings."
                ),
            )
            continue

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


def load_gate_manifest_waivers(
    *,
    manifest_path: str | Path | None = None,
    repo_root: str | Path | None = None,
    board_path: str | Path | None = None,
) -> tuple[list[WaiverEntry], bool]:
    """Discover and load waivers + ``fail_on_expired_waivers`` from ``eprjphys.yaml``.

    Returns ``([], True)`` gracefully when no repository root or manifest file exists.
    """
    candidates: list[Path] = []
    if manifest_path is not None and str(manifest_path).strip():
        mp = Path(manifest_path)
        if not mp.is_absolute():
            if repo_root is not None and str(repo_root).strip():
                mp = Path(repo_root) / mp
            elif board_path is not None:
                bp = Path(board_path)
                mp = (bp if bp.is_dir() else bp.parent) / mp
        candidates.append(mp)
    else:
        search_dirs: list[Path] = []
        if repo_root is not None and str(repo_root).strip():
            search_dirs.append(Path(repo_root))
        if board_path is not None:
            bp = Path(board_path)
            parent = bp if bp.is_dir() else bp.parent
            if parent not in search_dirs:
                search_dirs.append(parent)
        for directory in search_dirs:
            for fname in ("eprjphys.yaml", "eprjphys.yml"):
                candidates.append(directory / fname)

    for cand in candidates:
        if cand.is_file():
            manifest = load_manifest(cand)
            return list(manifest.waivers), bool(manifest.gates.fail_on_expired_waivers)
    return [], True


def _canonical_gate_rule_id(gate: str, finding: Mapping[str, Any]) -> str:
    raw = str(finding.get("rule_id") or finding.get("code") or "").strip()
    if not raw:
        return ""
    upper = raw.upper()
    if gate == "padcheck":
        return upper if upper.startswith("PADCHECK_") else f"PADCHECK_{upper}"
    if gate == "collision":
        return upper if upper.startswith("COLLISION3D_") else f"COLLISION3D_{upper}"
    return upper


def apply_gate_waivers(
    gate: str,
    report: Mapping[str, Any],
    waivers: list[WaiverEntry],
    *,
    fail_on_expired_waivers: bool = True,
    min_score: float | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """Partition standalone gate findings with ``_apply_waivers`` and recalculate verdicts.

    Preserves backward-compatible ``findings`` (active only) and adds ``waived_findings``.
    """
    out: dict[str, Any] = dict(report)
    raw_findings = list(report.get("findings") or [])
    if not waivers:
        out["waived_findings"] = list(report.get("waived_findings") or [])
        if gate == "collision":
            out["waived_count"] = len(out["waived_findings"])
        else:
            summary = dict(out.get("summary") or {})
            summary.setdefault("waived", len(out["waived_findings"]))
            out["summary"] = summary
        return out

    prepared: list[dict[str, Any]] = []
    injected_rule_ids: set[int] = set()
    for idx, item in enumerate(raw_findings):
        entry = dict(item)
        if not entry.get("rule_id"):
            canon = _canonical_gate_rule_id(gate, entry)
            if canon:
                entry["rule_id"] = canon
                injected_rule_ids.add(idx)
        entry["_ep_orig_idx"] = idx
        prepared.append(entry)

    active_raw, waived_raw, expired_raw = _apply_waivers(
        prepared,
        waivers,
        today=today or date.today(),
        fail_on_expired_waivers=fail_on_expired_waivers,
    )

    def _clean_entry(entry: dict[str, Any], *, is_waived: bool) -> dict[str, Any]:
        cleaned = dict(entry)
        orig_idx = cleaned.pop("_ep_orig_idx", None)
        if orig_idx in injected_rule_ids and not is_waived:
            cleaned.pop("rule_id", None)
        if cleaned.get("rule_id") == "WAIVER_EXPIRED" and not cleaned.get("code"):
            cleaned["code"] = "WAIVER_EXPIRED"
        return cleaned

    active = [_clean_entry(f, is_waived=False) for f in active_raw]
    waived = [_clean_entry(f, is_waived=True) for f in waived_raw]

    out["findings"] = active
    out["waived_findings"] = waived

    if gate == "collision":
        err_cnt = sum(1 for f in active if str(f.get("severity") or "").lower() == "error")
        warn_cnt = sum(
            1 for f in active if str(f.get("severity") or "").lower() in ("warn", "warning")
        )
        overlap = sum(1 for f in active if str(f.get("code") or "").upper() == "INTERSECTION")
        touch = sum(1 for f in active if str(f.get("code") or "").upper() == "TOUCH")
        height = sum(1 for f in active if str(f.get("code") or "").upper() == "HEIGHT")
        oob = sum(1 for f in active if str(f.get("code") or "").upper() == "OUT_OF_BOARD")
        contact = touch + height + oob
        missing_model = sum(1 for f in active if str(f.get("code") or "").upper() == "NO_3D_MODEL")
        unmapped = sum(1 for f in active if str(f.get("code") or "").upper() == "UNMAPPED")
        prev_cc = dict(out.get("category_counts") or {})
        cov_pct = prev_cc.get(
            "coverage_pct",
            round(float(out.get("coverage_ratio") or 0.0) * 100),
        )
        cat_counts = {
            **prev_cc,
            "overlap": overlap,
            "contact": contact,
            "touch": touch,
            "height": height,
            "out_of_board": oob,
            "missing_model": missing_model,
            "unmapped": unmapped,
            "waived": len(waived),
            "coverage_pct": cov_pct,
        }
        out["error_count"] = err_cnt
        out["warning_count"] = warn_cnt
        out["waived_count"] = len(waived)
        out["category_counts"] = cat_counts
        out["summary_labels_zh"] = {
            "overlap": f"实体交叠干涉 {overlap} 项",
            "contact": f"安全间距/接触告警 {contact} 项",
            "missing_model": (
                f"3D 模型缺失/未绑定 {missing_model} 项（模型覆盖率 {cov_pct}%）"
            ),
            "unmapped": f"未归属实体 {unmapped} 个",
        }
        raw_cov = out.get("coverage_ratio")
        cov_ratio = 1.0 if raw_cov is None else float(raw_cov)
        passed = err_cnt == 0
        if err_cnt > 0:
            verdict_status = "fail"
        elif waived:
            verdict_status = "waived"
        elif warn_cnt > 0 or cov_ratio < 1.0:
            verdict_status = "conditional"
        else:
            verdict_status = "pass"
        out["passed"] = passed
        out["verdict_status"] = verdict_status
        return out

    # padcheck / dfm
    errors = sum(1 for f in active if str(f.get("severity") or "").lower() == "error")
    warnings = sum(
        1 for f in active if str(f.get("severity") or "").lower() in ("warn", "warning")
    )
    infos = sum(1 for f in active if str(f.get("severity") or "").lower() == "info")
    summary = dict(out.get("summary") or {})
    summary["errors"] = errors
    summary["warnings"] = warnings
    summary["infos"] = infos
    summary["waived"] = len(waived)

    score_failed = False
    if gate == "dfm":
        from eprjphys.solvers.copper_dfm import DFM_RULE_WEIGHTS

        penalty = sum(DFM_RULE_WEIGHTS.get(str(f.get("code") or ""), 0) for f in active)
        score = max(0.0, 100.0 - penalty)
        score_val: int | float = int(score) if float(score).is_integer() else round(score, 4)
        penalty_val: int | float = (
            int(penalty) if float(penalty).is_integer() else round(penalty, 4)
        )
        summary["score"] = score_val
        summary["penalty"] = penalty_val
        eff_min_score = (
            min_score
            if min_score is not None
            else (
                summary.get("min_score")
                if summary.get("min_score") is not None
                else out.get("min_score")
            )
        )
        if eff_min_score is not None:
            score_ok = score >= float(eff_min_score)
            summary["min_score"] = eff_min_score
            summary["score_passed"] = score_ok
            if "min_score" in out:
                out["min_score_passed"] = score_ok
            if not score_ok:
                score_failed = True

    out["summary"] = summary
    runnable = out.get("runnable", True) is not False
    skipped = list(out.get("skipped") or [])
    if not runnable or errors > 0 or score_failed:
        out["ok"] = False
        out["passed"] = False
        out["verdict"] = "fail"
    elif waived:
        out["ok"] = True
        out["passed"] = True
        out["verdict"] = "waived"
    elif warnings > 0 or skipped:
        out["ok"] = True
        out["passed"] = True
        out["verdict"] = "conditional"
    else:
        out["ok"] = True
        out["passed"] = True
        out["verdict"] = "pass"
    return out
