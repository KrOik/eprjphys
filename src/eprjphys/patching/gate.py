"""DRC-gated patch executor with execution uncertainty guard, evidence grading, and rollback.

Honors evolution lesson #1: keeps simple single-patch writes lean (direct execute
+ local DRC readback) while reserving `ExpandContractTransaction` for multi-stage
non-atomic rule/board updates via `execute_transaction()`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from eprjphys.core.payload import (
    PREC_MM,
    drc_issue_sort_key,
    quantize_float,
    sanitize_error_text,
    truncate_top_n,
)
from eprjphys.patching.drc import complete_drc, diff_drc_reports, same_drc
from eprjphys.patching.execution_guard import (
    ExecutionDeadline,
    ExecutionGuard,
    ExecutionGuardError,
    ExecutionTimeoutError,
    ExecutionUncertainError,
)
from eprjphys.patching.line_edits import is_line_plan, parse_routes
from eprjphys.patching.models import AdditivePatch, PatchKind
from eprjphys.patching.transaction import (
    EvidenceReport,
    EvidenceStatus,
    EvidenceTier,
    ExpandContractTransaction,
    TierEvidence,
    TransactionOutcome,
    TransactionStage,
    TransactionStatus,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from eprjphys.adapters.base import BoardAdapter, DrcIssue, DrcReport

_PATCH_INVALIDATED_MODELS: dict[PatchKind, tuple[str, ...]] = {
    PatchKind.WIDEN_TRACE: ("dc_ir", "thermal", "return_path"),
    PatchKind.SHOVE_TRACE: ("dc_ir", "thermal", "return_path", "pdn"),
    PatchKind.ADD_COPPER_STRAP: ("dc_ir", "thermal", "return_path", "pdn"),
    PatchKind.FIT_MLCC: ("pdn", "return_path", "bom"),
    PatchKind.ADD_CURRENT_VIA: ("dc_ir", "thermal", "via_check", "return_path"),
    PatchKind.ADD_THERMAL_VIA: ("thermal", "via_check", "return_path"),
    PatchKind.ADD_PAD_VIA: ("dc_ir", "thermal", "via_check", "return_path"),
    PatchKind.ADD_STITCHING_VIA: ("return_path", "dc_ir", "thermal"),
    PatchKind.MEANDER_TRACE: ("si_impedance", "si_channel", "crosstalk", "return_path", "dc_ir"),
    PatchKind.MOVE_STITCHING_VIA: ("return_path", "dc_ir", "thermal", "si_impedance", "si_channel"),
    PatchKind.ADD_KEEPOUT_REGION: ("return_path", "si_impedance", "crosstalk", "dc_ir", "thermal"),
    PatchKind.SPLIT_ESD_BYPASS: ("si_impedance", "si_channel", "crosstalk", "return_path", "dc_ir"),
    PatchKind.ADD_TEARDROP_POUR: ("dc_ir", "thermal", "return_path", "pdn"),
    PatchKind.ROUTE_ANCHOR_SPAN: (
        "si_impedance",
        "si_channel",
        "crosstalk",
        "return_path",
        "dc_ir",
        "thermal",
        "via_check",
    ),
}


def invalidated_models_for_patch(patch: AdditivePatch) -> list[str]:
    """Return the solver models invalidated by mutating geometry with `patch`."""
    return list(_PATCH_INVALIDATED_MODELS.get(patch.kind, ("dc_ir", "thermal", "return_path")))


def _compact_drc_issue(issue: DrcIssue) -> dict[str, Any]:
    out: dict[str, Any] = {
        "rule": issue.rule,
        "severity": issue.severity,
        "message": sanitize_error_text(issue.message.strip()),
    }
    if issue.layer:
        out["layer"] = issue.layer
    if issue.x_mm is not None:
        xq = quantize_float(issue.x_mm, PREC_MM)
        if xq is not None:
            out["x_mm"] = xq
    if issue.y_mm is not None:
        yq = quantize_float(issue.y_mm, PREC_MM)
        if yq is not None:
            out["y_mm"] = yq
    return out


def _geometric_status(geometric_passed: bool | None) -> EvidenceStatus:
    if geometric_passed is True:
        return EvidenceStatus.PASS
    if geometric_passed is False:
        return EvidenceStatus.FAIL
    return EvidenceStatus.UNKNOWN


@dataclass(slots=True)
class GateOutcome:
    patch_id: str
    status: str  # "applied" | "dry_run" | "rolled_back" | "uncertain" | "blocked"
    new_drc_errors: int = 0
    blocking_issues: list[DrcIssue] = field(default_factory=list)
    advice: str | None = None
    evidence: EvidenceReport = field(default_factory=EvidenceReport.empty)
    invalidated_models: list[str] = field(default_factory=list)
    error: dict[str, Any] | None = None

    def to_compact_dict(self, *, top_n: int = 10) -> dict[str, Any]:
        """Return a canonical, compact dict omitting zero/empty/null defaults."""
        out: dict[str, Any] = {
            "patch_id": self.patch_id,
            "status": self.status,
        }
        if self.new_drc_errors:
            out["new_drc_errors"] = int(self.new_drc_errors)
        if self.blocking_issues:
            kept, omitted = truncate_top_n(self.blocking_issues, top_n, sort_key=drc_issue_sort_key)
            out["blocking_issues"] = [_compact_drc_issue(i) for i in kept]
            if omitted:
                out["blocking_issues_omitted"] = omitted
        if self.advice:
            out["advice"] = sanitize_error_text(self.advice)
        return out


class PatchGate:
    """Applies additive patches with guard isolation, evidence grading, and DRC rollback."""

    def __init__(
        self,
        adapter: BoardAdapter,
        *,
        guard: ExecutionGuard | None = None,
        target_id: str = "default",
    ) -> None:
        self._adapter = adapter
        self._guard = guard if guard is not None else ExecutionGuard()
        self._target_id = target_id

    @property
    def adapter(self) -> BoardAdapter:
        """Native endpoint for verified batch transitions using this gate's guard."""
        return self._adapter

    @property
    def guard(self) -> ExecutionGuard:
        return self._guard

    @property
    def target_id(self) -> str:
        return self._target_id

    def execute(
        self,
        patch: AdditivePatch,
        *,
        dry_run: bool = False,
        deadline: ExecutionDeadline | None = None,
        drc_scope: str = "full",
        geometric_passed: bool | None = None,
    ) -> GateOutcome:
        """Apply a single additive patch via lean direct execute + DRC verification."""
        routed = is_line_plan(patch)
        if routed:
            try:
                parse_routes(patch)
                if geometric_passed is False:
                    raise ValueError("Unsafe route geometry")
            except ValueError as exc:
                return GateOutcome(
                    patch.patch_id,
                    "blocked",
                    advice=str(exc),
                    evidence=EvidenceReport.from_statuses(geometric_model=EvidenceStatus.FAIL),
                )
        if dry_run:
            return GateOutcome(
                patch_id=patch.patch_id,
                status="dry_run",
                advice=f"Dry-run preview only: {patch.kind.value} on {patch.net} ({patch.layer}).",
                evidence=EvidenceReport.from_statuses(
                    geometric_model=_geometric_status(geometric_passed),
                    native_readback=EvidenceStatus.SKIPPED,
                    scoped_drc=EvidenceStatus.SKIPPED,
                    full_board_drc=EvidenceStatus.SKIPPED,
                    summaries={
                        EvidenceTier.NATIVE_READBACK.value: "Dry-run preview; no native write.",
                    },
                ),
                invalidated_models=[],
            )

        try:
            self._guard.assert_write_allowed(
                self._target_id,
                deadline=deadline,
                operation=f"patch:{patch.patch_id}",
            )
        except ExecutionGuardError as exc:
            return GateOutcome(
                patch_id=patch.patch_id,
                status="blocked",
                advice=f"{exc.error_code}: {exc.next_action}",
                evidence=EvidenceReport.from_statuses(
                    geometric_model=_geometric_status(geometric_passed),
                ),
                invalidated_models=[],
                error=exc.to_envelope(),
            )

        try:
            baseline = self._guard.run_read(
                self._target_id,
                self._adapter.run_drc,
                request_id=f"{patch.patch_id}:baseline_drc",
                operation="baseline_drc",
                deadline=deadline,
            )
        except ExecutionTimeoutError as exc:
            return GateOutcome(
                patch_id=patch.patch_id,
                status="blocked",
                advice=(
                    f"Baseline DRC timed out before applying patch; safe to retry. "
                    f"{exc.next_action}"
                ),
                evidence=EvidenceReport.from_statuses(
                    geometric_model=_geometric_status(geometric_passed),
                ),
                invalidated_models=[],
                error=exc.to_envelope(),
            )

        if routed and not complete_drc(baseline):
            return GateOutcome(patch.patch_id, "blocked", advice="Incomplete baseline DRC.")

        try:
            self._guard.run_write(
                self._target_id,
                lambda: self._adapter.apply_patch(patch),
                request_id=patch.patch_id,
                operation=f"apply_patch:{patch.kind.value}",
                deadline=deadline,
                isolate_on_exception=routed,
            )
        except ExecutionUncertainError as exc:
            return GateOutcome(
                patch_id=patch.patch_id,
                status="uncertain",
                advice=(
                    f"Patch apply unverified; target '{self._target_id}' is isolated until "
                    f"reconciled. {patch.fallback_advice}"
                ),
                evidence=EvidenceReport.from_statuses(
                    geometric_model=_geometric_status(geometric_passed),
                    native_readback=EvidenceStatus.UNKNOWN,
                    scoped_drc=EvidenceStatus.UNKNOWN,
                    full_board_drc=EvidenceStatus.UNKNOWN,
                ),
                invalidated_models=invalidated_models_for_patch(patch),
                error=exc.to_envelope(),
            )

        try:
            after = self._adapter.run_drc()
        except Exception as exc:
            rollback_err = self._safe_rollback(patch, baseline)
            if rollback_err is not None:
                return GateOutcome(
                    patch_id=patch.patch_id,
                    status="uncertain",
                    new_drc_errors=0,
                    blocking_issues=[],
                    advice=(
                        f"Post-patch DRC raised {type(exc).__name__}: {exc}, and rollback failed. "
                        f"Target '{self._target_id}' is isolated until reconciled. "
                        f"{patch.fallback_advice}"
                    ),
                    evidence=EvidenceReport.from_statuses(
                        geometric_model=_geometric_status(geometric_passed),
                        native_readback=EvidenceStatus.UNKNOWN,
                        scoped_drc=EvidenceStatus.UNKNOWN,
                        full_board_drc=EvidenceStatus.UNKNOWN,
                    ),
                    invalidated_models=invalidated_models_for_patch(patch),
                    error=rollback_err.to_envelope(),
                )
            return GateOutcome(
                patch_id=patch.patch_id,
                status="rolled_back",
                new_drc_errors=0,
                blocking_issues=[],
                advice=f"Post-patch DRC raised {type(exc).__name__}: "
                f"{sanitize_error_text(str(exc))}. "
                f"Patch rolled back. {patch.fallback_advice}",
                evidence=EvidenceReport.from_statuses(
                    geometric_model=_geometric_status(geometric_passed),
                    native_readback=EvidenceStatus.PASS,
                    scoped_drc=EvidenceStatus.UNKNOWN,
                    full_board_drc=EvidenceStatus.UNKNOWN,
                ),
                invalidated_models=[],
            )

        new_issues = diff_drc_reports(baseline, after)
        new_errors = [i for i in new_issues if i.severity.strip().lower() == "error"]
        blocking = new_issues if routed else new_errors
        if blocking or (routed and not complete_drc(after)):
            rollback_err = self._safe_rollback(patch, baseline)
            if rollback_err is not None:
                return GateOutcome(
                    patch_id=patch.patch_id,
                    status="uncertain",
                    new_drc_errors=len(new_errors),
                    blocking_issues=blocking,
                    advice=(
                        f"DRC was incomplete or had {len(blocking)} new issue(s); rollback failed; "
                        f"target '{self._target_id}' is isolated. {patch.fallback_advice}"
                    ),
                    evidence=EvidenceReport.from_statuses(
                        geometric_model=_geometric_status(geometric_passed),
                        native_readback=EvidenceStatus.UNKNOWN,
                        scoped_drc=EvidenceStatus.FAIL,
                        full_board_drc=(
                            EvidenceStatus.FAIL if drc_scope == "full" else EvidenceStatus.UNKNOWN
                        ),
                    ),
                    invalidated_models=invalidated_models_for_patch(patch),
                    error=rollback_err.to_envelope(),
                )
            return GateOutcome(
                patch_id=patch.patch_id,
                status="rolled_back",
                new_drc_errors=len(new_errors),
                blocking_issues=blocking,
                advice=patch.fallback_advice,
                evidence=EvidenceReport.from_statuses(
                    geometric_model=_geometric_status(geometric_passed),
                    native_readback=EvidenceStatus.PASS,
                    scoped_drc=EvidenceStatus.FAIL,
                    full_board_drc=(
                        EvidenceStatus.FAIL if drc_scope == "full" else EvidenceStatus.UNKNOWN
                    ),
                    summaries={
                        EvidenceTier.SCOPED_DRC.value: (
                            f"DRC incomplete or {len(blocking)} new issue(s); patch rolled back."
                        ),
                    },
                ),
                invalidated_models=[],
            )

        if drc_scope == "full":
            scoped_status = EvidenceStatus.PASS
            full_status = EvidenceStatus.PASS
        elif drc_scope == "scoped":
            scoped_status = EvidenceStatus.PASS
            full_status = EvidenceStatus.UNKNOWN
        else:
            scoped_status = EvidenceStatus.UNKNOWN
            full_status = EvidenceStatus.UNKNOWN

        return GateOutcome(
            patch_id=patch.patch_id,
            status="applied",
            new_drc_errors=0,
            evidence=EvidenceReport.from_statuses(
                geometric_model=_geometric_status(geometric_passed),
                native_readback=EvidenceStatus.PASS,
                scoped_drc=scoped_status,
                full_board_drc=full_status,
                summaries={
                    EvidenceTier.NATIVE_READBACK.value: (
                        "Direct patch applied and post-patch DRC ran."
                    ),
                    EvidenceTier.FULL_BOARD_DRC.value: (
                        "Zero new full-board DRC errors."
                        if full_status == EvidenceStatus.PASS
                        else "Full-board DRC not run."
                    ),
                },
            ),
            invalidated_models=invalidated_models_for_patch(patch),
        )

    def _safe_rollback(
        self, patch: AdditivePatch, baseline: DrcReport
    ) -> ExecutionUncertainError | None:
        try:
            self._adapter.rollback_patch(patch)
            if is_line_plan(patch) and not same_drc(baseline, self._adapter.run_drc()):
                raise ValueError("Restored DRC fingerprint mismatch")
            return None
        except Exception as exc:
            return self._guard.record_write_uncertain(
                self._target_id,
                request_id=f"{patch.patch_id}:rollback",
                operation=f"rollback_patch:{patch.kind.value}",
                reason=f"Rollback raised {type(exc).__name__}: {exc}",
            )

    def execute_transaction(
        self,
        transaction: ExpandContractTransaction,
        *,
        read_state: Callable[[], Any],
        write_stage: Callable[[TransactionStage], None],
        deadline: ExecutionDeadline | None = None,
        run_full_drc: bool = False,
        drc_baseline: DrcReport | None = None,
        restoring: bool = False,
    ) -> TransactionOutcome:
        """Run a multi-stage Expand-and-Contract transaction sharing this gate's guard."""
        if transaction.guard is None:
            transaction.guard = self._guard
        outcome = transaction.execute(read_state, write_stage, deadline=deadline)
        if run_full_drc and outcome.status == TransactionStatus.COMMITTED:
            try:
                report = self._guard.run_read(
                    self._target_id,
                    self._adapter.run_drc,
                    request_id=f"{transaction.operation_id}:post_drc",
                    operation="post_tx_drc",
                    deadline=deadline,
                )
            except Exception as exc:
                outcome.evidence.full_board_drc = TierEvidence(
                    EvidenceTier.FULL_BOARD_DRC,
                    EvidenceStatus.UNKNOWN,
                    f"Post-transaction DRC failed to complete: {type(exc).__name__}",
                )
                return outcome
            clean = report.passed and report.error_count == 0
            if drc_baseline is not None:
                clean = clean and (
                    same_drc(drc_baseline, report)
                    if restoring
                    else complete_drc(report) and not diff_drc_reports(drc_baseline, report)
                )
            if clean:
                outcome.evidence.scoped_drc = TierEvidence(
                    EvidenceTier.SCOPED_DRC,
                    EvidenceStatus.PASS,
                    "Covered by post-transaction full-board DRC.",
                )
                outcome.evidence.full_board_drc = TierEvidence(
                    EvidenceTier.FULL_BOARD_DRC,
                    EvidenceStatus.PASS,
                    "Post-transaction full-board DRC passed with 0 errors.",
                )
            else:
                outcome.evidence.full_board_drc = TierEvidence(
                    EvidenceTier.FULL_BOARD_DRC,
                    EvidenceStatus.FAIL,
                    "Post-transaction DRC failed or did not match its required fingerprint.",
                )
        return outcome
