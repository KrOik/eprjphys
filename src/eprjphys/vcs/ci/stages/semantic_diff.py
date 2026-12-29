"""S2: semantic ECN diff against the base revision."""

from __future__ import annotations

from eprjphys.vcs.ci.catalog import PARSE_FAILED_NOTE
from eprjphys.vcs.ci.context import CiRunContext, StageRun
from eprjphys.vcs.ci.diff_summary import _compact_semantic_summary, _fallback_semantic_diff
from eprjphys.vcs.ci.findings import _make_finding


def run(ctx: CiRunContext, stage: StageRun) -> None:
    if ctx.parse_failed:
        stage.skip(PARSE_FAILED_NOTE)
        return

    if ctx.base_path is None and ctx.base_snapshot is None:
        stage.skip(ctx.base_note or "No base board or base_ref supplied.")
        return
    _compare_with_base(ctx, stage)
    if ctx.semantic_diff_result is not None:
        _grade_changes(ctx, stage)
        ctx.semantic_diff_summary = _compact_semantic_summary(ctx.semantic_diff_result)


def _compare_with_base(ctx: CiRunContext, stage: StageRun) -> None:
    def head():
        from eprjphys.vcs.archive import _extract_snapshot

        # CI already materialized this path and verifies the hash again on exit.
        return _extract_snapshot(
            ctx.board_path,
            board=ctx.ensure_board_loaded(),
            source_digest=ctx.source_sha256 if ctx.board_path.is_file() else None,
        )

    if ctx.base_path is not None:
        try:
            from eprjphys.vcs.archive import extract_board_snapshot
            from eprjphys.vcs.semantic_diff import compute_semantic_diff

            ctx.semantic_diff_result = compute_semantic_diff(
                extract_board_snapshot(ctx.base_path, board=ctx.deps.load_board(ctx.base_path)),
                head(),
            )
        except ImportError:
            ctx.semantic_diff_result = _fallback_semantic_diff(
                ctx.base_path, ctx.board_path, load_board=ctx.deps.load_board
            )
        return
    try:
        from eprjphys.vcs.semantic_diff import compute_semantic_diff

        ctx.semantic_diff_result = compute_semantic_diff(ctx.base_snapshot, head())
    except ImportError:
        stage.skip("Semantic diff module unavailable for snapshot-only base.")


def _grade_changes(ctx: CiRunContext, stage: StageRun) -> None:
    summary_obj = ctx.semantic_diff_result.get("summary") or {}
    risk_counts = summary_obj.get("risk_counts") or {}
    crit_cnt = int(risk_counts.get("critical", 0))
    high_cnt = int(risk_counts.get("high", 0))
    med_cnt = int(risk_counts.get("medium", 0))
    low_cnt = int(risk_counts.get("low", 0))
    total_changes = int(summary_obj.get("total_changes", 0))

    stage.metrics = {
        "total_changes": total_changes,
        "critical_ecn": crit_cnt,
        "high_ecn": high_cnt,
        "medium_ecn": med_cnt,
        "low_ecn": low_cnt,
    }
    ctx.metrics["critical_ecn"] = crit_cnt
    ctx.metrics["high_ecn"] = high_cnt
    ctx.metrics["total_ecn_changes"] = total_changes

    if ctx.gates.max_critical_ecn is not None and crit_cnt > int(ctx.gates.max_critical_ecn):
        stage.findings.append(
            _make_finding(
                rule_id="GATE_MAX_CRITICAL_ECN",
                severity="error",
                stage=stage.id,
                message=(
                    f"Semantic diff detected {crit_cnt} Critical ECN(s), "
                    f"exceeding gate limit {ctx.gates.max_critical_ecn}."
                ),
                measured=crit_cnt,
                limit=int(ctx.gates.max_critical_ecn),
            )
        )
    if ctx.gates.max_high_ecn is not None and high_cnt > int(ctx.gates.max_high_ecn):
        stage.findings.append(
            _make_finding(
                rule_id="GATE_MAX_HIGH_ECN",
                severity="error",
                stage=stage.id,
                message=(
                    f"Semantic diff detected {high_cnt} High ECN(s), "
                    f"exceeding gate limit {ctx.gates.max_high_ecn}."
                ),
                measured=high_cnt,
                limit=int(ctx.gates.max_high_ecn),
            )
        )
