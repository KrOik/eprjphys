"""Two-phase Expand-and-Contract transaction engine and 4-tier EvidenceReport.

Pure stdlib + `eprjphys.core.envelope` + `eprjphys.patching.execution_guard`.
- `EvidenceReport`: strict 4-tier grading (`geometric_model`, `native_readback`,
  `scoped_drc`, `full_board_drc`) that never conflates `ok=True` with engineering
  verification.
- `ExpandContractTransaction`: safe multi-stage non-atomic updates
  (`expand` -> `migrate` -> `contract`) with canonical SHA-256
  `expected_fingerprint` verification, idempotent reverse-phase `reconcile()`,
  safe `resume()`, and explicit `invalidated_models`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from eprjphys.core.envelope import canonical_json_fingerprint, make_error_envelope
from eprjphys.patching.execution_guard import (
    ExecutionDeadline,
    ExecutionGuard,
    ExecutionGuardError,
    ExecutionUncertainError,
    TaskDeadlineExceededError,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

DEFAULT_INVALIDATED_MODELS: tuple[str, ...] = ("dc_ir", "thermal", "return_path")
_OPERATION_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,96}$")


class EvidenceTier(StrEnum):
    """Strict 4-tier engineering verification hierarchy."""

    GEOMETRIC_MODEL = "geometric_model"
    NATIVE_READBACK = "native_readback"
    SCOPED_DRC = "scoped_drc"
    FULL_BOARD_DRC = "full_board_drc"


class EvidenceStatus(StrEnum):
    """Per-tier verification outcome status."""

    PASS = "pass"
    WARN = "warn"
    FAIL = "fail"
    UNKNOWN = "unknown"
    SKIPPED = "skipped"


@dataclass(frozen=True, slots=True)
class TierEvidence:
    """Verification record for one tier of `EvidenceReport`."""

    tier: EvidenceTier
    status: EvidenceStatus = EvidenceStatus.UNKNOWN
    summary: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "tier": self.tier.value,
            "status": self.status.value,
        }
        if self.summary:
            out["summary"] = self.summary
        if self.details:
            out["details"] = dict(self.details)
        return out


@dataclass(slots=True)
class EvidenceReport:
    """Strict 4-tier evidence report that separates transport `ok` from engineering signoff."""

    geometric_model: TierEvidence = field(
        default_factory=lambda: TierEvidence(EvidenceTier.GEOMETRIC_MODEL)
    )
    native_readback: TierEvidence = field(
        default_factory=lambda: TierEvidence(EvidenceTier.NATIVE_READBACK)
    )
    scoped_drc: TierEvidence = field(
        default_factory=lambda: TierEvidence(EvidenceTier.SCOPED_DRC)
    )
    full_board_drc: TierEvidence = field(
        default_factory=lambda: TierEvidence(EvidenceTier.FULL_BOARD_DRC)
    )
    suppressions: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def empty(cls) -> EvidenceReport:
        """Return an evidence report with all 4 tiers marked `unknown`."""
        return cls()

    @classmethod
    def from_statuses(
        cls,
        *,
        geometric_model: EvidenceStatus = EvidenceStatus.UNKNOWN,
        native_readback: EvidenceStatus = EvidenceStatus.UNKNOWN,
        scoped_drc: EvidenceStatus = EvidenceStatus.UNKNOWN,
        full_board_drc: EvidenceStatus = EvidenceStatus.UNKNOWN,
        summaries: Mapping[str, str] | None = None,
        suppressions: Sequence[Mapping[str, Any]] = (),
    ) -> EvidenceReport:
        notes = summaries or {}
        return cls(
            geometric_model=TierEvidence(
                EvidenceTier.GEOMETRIC_MODEL,
                geometric_model,
                notes.get(EvidenceTier.GEOMETRIC_MODEL.value, ""),
            ),
            native_readback=TierEvidence(
                EvidenceTier.NATIVE_READBACK,
                native_readback,
                notes.get(EvidenceTier.NATIVE_READBACK.value, ""),
            ),
            scoped_drc=TierEvidence(
                EvidenceTier.SCOPED_DRC,
                scoped_drc,
                notes.get(EvidenceTier.SCOPED_DRC.value, ""),
            ),
            full_board_drc=TierEvidence(
                EvidenceTier.FULL_BOARD_DRC,
                full_board_drc,
                notes.get(EvidenceTier.FULL_BOARD_DRC.value, ""),
            ),
            suppressions=[dict(item) for item in suppressions],
        )

    @property
    def tiers(self) -> dict[str, TierEvidence]:
        return {
            EvidenceTier.GEOMETRIC_MODEL.value: self.geometric_model,
            EvidenceTier.NATIVE_READBACK.value: self.native_readback,
            EvidenceTier.SCOPED_DRC.value: self.scoped_drc,
            EvidenceTier.FULL_BOARD_DRC.value: self.full_board_drc,
        }

    @property
    def highest_passed_tier(self) -> EvidenceTier | None:
        for tier_ev in (
            self.full_board_drc,
            self.scoped_drc,
            self.native_readback,
            self.geometric_model,
        ):
            if tier_ev.status == EvidenceStatus.PASS:
                return tier_ev.tier
        return None

    @property
    def overall_status(self) -> EvidenceStatus:
        statuses = [ev.status for ev in self.tiers.values()]
        if any(s == EvidenceStatus.FAIL for s in statuses):
            return EvidenceStatus.FAIL
        if any(s == EvidenceStatus.UNKNOWN for s in statuses):
            return EvidenceStatus.UNKNOWN
        if any(s in {EvidenceStatus.WARN, EvidenceStatus.SKIPPED} for s in statuses):
            return EvidenceStatus.WARN
        if self.suppressions:
            return EvidenceStatus.WARN
        return EvidenceStatus.PASS

    @property
    def engineering_verified(self) -> bool:
        """True ONLY when native readback and full-board DRC pass with no failures/suppressions."""
        statuses = [ev.status for ev in self.tiers.values()]
        if any(s == EvidenceStatus.FAIL for s in statuses):
            return False
        if self.suppressions:
            return False
        return (
            self.native_readback.status == EvidenceStatus.PASS
            and self.full_board_drc.status == EvidenceStatus.PASS
        )

    @property
    def gate_passed(self) -> bool:
        return self.overall_status in {EvidenceStatus.PASS, EvidenceStatus.WARN}

    @property
    def gate_complete(self) -> bool:
        return self.overall_status == EvidenceStatus.PASS

    def to_dict(self) -> dict[str, Any]:
        return {
            "tiers": {name: ev.to_dict() for name, ev in self.tiers.items()},
            "overall_status": self.overall_status.value,
            "highest_passed_tier": (
                self.highest_passed_tier.value if self.highest_passed_tier is not None else None
            ),
            "engineering_verified": self.engineering_verified,
            "gate_passed": self.gate_passed,
            "gate_complete": self.gate_complete,
            "suppressions": list(self.suppressions),
        }


class TransactionPhase(StrEnum):
    """Expand-and-Contract mutation phase."""

    EXPAND = "expand"
    MIGRATE = "migrate"
    CONTRACT = "contract"


class TransactionStatus(StrEnum):
    """Outcome state of an `ExpandContractTransaction`."""

    COMMITTED = "committed"
    PARTIAL = "partial"
    NOT_APPLIED = "not_applied"
    UNCERTAIN = "uncertain"
    CONFLICT = "conflict"
    STALE_SNAPSHOT = "stale_snapshot"


@dataclass(frozen=True, slots=True)
class TransactionStage:
    """Single deterministic state transition inside an Expand-and-Contract plan."""

    phase: TransactionPhase
    name: str
    before_state: Any
    after_state: Any
    before_fingerprint: str
    after_fingerprint: str

    @classmethod
    def create(
        cls,
        phase: TransactionPhase,
        name: str,
        before_state: Any,
        after_state: Any,
    ) -> TransactionStage:
        return cls(
            phase=phase,
            name=name,
            before_state=before_state,
            after_state=after_state,
            before_fingerprint=canonical_json_fingerprint(before_state),
            after_fingerprint=canonical_json_fingerprint(after_state),
        )


@dataclass(slots=True)
class TransactionOutcome:
    """Structured result of executing, reconciling, or resuming a transaction."""

    operation_id: str
    status: TransactionStatus
    expected_fingerprint: str
    current_fingerprint: str
    completed_stages: int
    total_stages: int
    completed_phases: list[str]
    remaining_phases: list[str]
    invalidated_models: list[str]
    evidence: EvidenceReport
    error: dict[str, Any] | None = None
    reconciled: bool = False

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "operation_id": self.operation_id,
            "status": self.status.value,
            "expected_fingerprint": self.expected_fingerprint,
            "current_fingerprint": self.current_fingerprint,
            "completed_stages": self.completed_stages,
            "total_stages": self.total_stages,
            "completed_phases": list(self.completed_phases),
            "remaining_phases": list(self.remaining_phases),
            "invalidated_models": list(self.invalidated_models),
            "evidence": self.evidence.to_dict(),
            "reconciled": self.reconciled,
        }
        if self.error is not None:
            payload["error"] = dict(self.error)
        return payload


class ExpandContractTransaction:
    """Two-phase Expand-and-Contract transaction engine for non-atomic multi-step updates.

    Lifecycle:
      1. `expand`: add new definitions/objects alongside old.
      2. `migrate`: switch references/scopes from old to new.
      3. `contract`: remove retired old definitions/objects.
    No-op phases (identical canonical JSON fingerprint) are elided automatically.
    """

    def __init__(
        self,
        *,
        operation_id: str,
        target_id: str,
        expected_fingerprint: str,
        before_state: Any,
        expand_state: Any,
        migrate_state: Any,
        contract_state: Any,
        invalidated_models: Sequence[str] = DEFAULT_INVALIDATED_MODELS,
        guard: ExecutionGuard | None = None,
    ) -> None:
        raw_stages = [
            TransactionStage.create(TransactionPhase.EXPAND, "expand", before_state, expand_state),
            TransactionStage.create(
                TransactionPhase.MIGRATE, "migrate", expand_state, migrate_state
            ),
            TransactionStage.create(
                TransactionPhase.CONTRACT, "contract", migrate_state, contract_state
            ),
        ]
        self._init_validated(
            operation_id=operation_id,
            target_id=target_id,
            expected_fingerprint=expected_fingerprint,
            raw_stages=raw_stages,
            invalidated_models=invalidated_models,
            guard=guard,
        )

    @classmethod
    def from_stages(
        cls,
        *,
        operation_id: str,
        target_id: str,
        expected_fingerprint: str,
        stages: Sequence[TransactionStage],
        invalidated_models: Sequence[str] = DEFAULT_INVALIDATED_MODELS,
        guard: ExecutionGuard | None = None,
    ) -> ExpandContractTransaction:
        """Construct a transaction from explicit stages (e.g. multi-scope migrations)."""
        instance = cls.__new__(cls)
        instance._init_validated(
            operation_id=operation_id,
            target_id=target_id,
            expected_fingerprint=expected_fingerprint,
            raw_stages=list(stages),
            invalidated_models=invalidated_models,
            guard=guard,
        )
        return instance

    def _init_validated(
        self,
        *,
        operation_id: str,
        target_id: str,
        expected_fingerprint: str,
        raw_stages: list[TransactionStage],
        invalidated_models: Sequence[str],
        guard: ExecutionGuard | None,
    ) -> None:
        if not _OPERATION_ID_RE.match(operation_id):
            raise ValueError(
                f"Invalid operation_id '{operation_id}': expected 1..96 chars of [A-Za-z0-9._-]."
            )
        if not target_id.strip():
            raise ValueError("target_id must be non-empty.")
        if not expected_fingerprint.strip():
            raise ValueError("expected_fingerprint must be non-empty.")

        active_stages: list[TransactionStage] = []
        cursor_fp = expected_fingerprint
        for stage in raw_stages:
            if stage.before_fingerprint != cursor_fp:
                raise ValueError(
                    f"Stage '{stage.name}' before_fingerprint does not match prior state "
                    f"({stage.before_fingerprint[:12]} != {cursor_fp[:12]})."
                )
            if stage.before_fingerprint == stage.after_fingerprint:
                # Skip no-op phases deterministically.
                continue
            active_stages.append(stage)
            cursor_fp = stage.after_fingerprint

        self.operation_id = operation_id
        self.target_id = target_id
        self.expected_fingerprint = expected_fingerprint
        self.stages: tuple[TransactionStage, ...] = tuple(active_stages)
        self.final_fingerprint: str = cursor_fp
        self.invalidated_models: tuple[str, ...] = tuple(dict.fromkeys(invalidated_models))
        self.guard: ExecutionGuard | None = guard

    def detect_completed_stages(self, live_fingerprint: str) -> int:
        """Reverse-phase match: returns 0..len(stages), or -1 if live state conflicts."""
        for idx in range(len(self.stages) - 1, -1, -1):
            if live_fingerprint == self.stages[idx].after_fingerprint:
                return idx + 1
        if live_fingerprint == self.expected_fingerprint:
            return 0
        return -1

    def _phase_lists(self, completed: int) -> tuple[list[str], list[str]]:
        safe_idx = max(0, min(completed, len(self.stages)))
        done = [s.name for s in self.stages[:safe_idx]]
        rem = [s.name for s in self.stages[safe_idx:]]
        return done, rem

    def execute(
        self,
        read_state: Callable[[], Any],
        write_stage: Callable[[TransactionStage], None],
        *,
        deadline: ExecutionDeadline | None = None,
    ) -> TransactionOutcome:
        """Execute all stages from `expected_fingerprint` with per-stage readback checks."""
        if self.guard is not None:
            try:
                self.guard.assert_write_allowed(
                    self.target_id,
                    deadline=deadline,
                    operation=f"tx:{self.operation_id}",
                )
            except ExecutionGuardError as exc:
                done, rem = self._phase_lists(0)
                return TransactionOutcome(
                    operation_id=self.operation_id,
                    status=TransactionStatus.UNCERTAIN,
                    expected_fingerprint=self.expected_fingerprint,
                    current_fingerprint="",
                    completed_stages=0,
                    total_stages=len(self.stages),
                    completed_phases=done,
                    remaining_phases=rem,
                    invalidated_models=[],
                    evidence=EvidenceReport.empty(),
                    error=exc.to_envelope(),
                )

        live_state = read_state()
        live_fp = canonical_json_fingerprint(live_state)
        if live_fp != self.expected_fingerprint:
            done, rem = self._phase_lists(0)
            return TransactionOutcome(
                operation_id=self.operation_id,
                status=TransactionStatus.STALE_SNAPSHOT,
                expected_fingerprint=self.expected_fingerprint,
                current_fingerprint=live_fp,
                completed_stages=0,
                total_stages=len(self.stages),
                completed_phases=done,
                remaining_phases=rem,
                invalidated_models=[],
                evidence=EvidenceReport.from_statuses(
                    native_readback=EvidenceStatus.FAIL,
                    summaries={
                        EvidenceTier.NATIVE_READBACK.value: (
                            "Live state does not match expected_fingerprint."
                        ),
                    },
                ),
                error=make_error_envelope(
                    "STALE_SNAPSHOT",
                    "Live target fingerprint does not match expected_fingerprint.",
                    retry_safe=False,
                    phase="preflight",
                    next_action="Re-read live state, rebuild transaction or run reconcile().",
                    executed=False,
                    details={
                        "expected_fingerprint": self.expected_fingerprint,
                        "current_fingerprint": live_fp,
                    },
                ),
            )

        if not self.stages:
            return TransactionOutcome(
                operation_id=self.operation_id,
                status=TransactionStatus.COMMITTED,
                expected_fingerprint=self.expected_fingerprint,
                current_fingerprint=live_fp,
                completed_stages=0,
                total_stages=0,
                completed_phases=[],
                remaining_phases=[],
                invalidated_models=[],
                evidence=EvidenceReport.from_statuses(
                    native_readback=EvidenceStatus.PASS,
                    summaries={
                        EvidenceTier.NATIVE_READBACK.value: (
                            "No-op transaction; state already matches."
                        ),
                    },
                ),
            )

        return self._run_from_stage(
            start_index=0,
            current_fp=live_fp,
            read_state=read_state,
            write_stage=write_stage,
            deadline=deadline,
        )

    def _run_from_stage(
        self,
        *,
        start_index: int,
        current_fp: str,
        read_state: Callable[[], Any],
        write_stage: Callable[[TransactionStage], None],
        deadline: ExecutionDeadline | None,
    ) -> TransactionOutcome:
        completed = start_index
        live_fp = current_fp
        total = len(self.stages)

        for idx in range(start_index, total):
            stage = self.stages[idx]
            if deadline is not None:
                try:
                    deadline.assert_not_expired(
                        operation=f"tx:{self.operation_id}:{stage.name}",
                        read_only=False,
                        target_id=self.target_id,
                    )
                except TaskDeadlineExceededError as exc:
                    done, rem = self._phase_lists(completed)
                    return TransactionOutcome(
                        operation_id=self.operation_id,
                        status=(
                            TransactionStatus.PARTIAL
                            if completed > 0
                            else TransactionStatus.NOT_APPLIED
                        ),
                        expected_fingerprint=self.expected_fingerprint,
                        current_fingerprint=live_fp,
                        completed_stages=completed,
                        total_stages=total,
                        completed_phases=done,
                        remaining_phases=rem,
                        invalidated_models=(
                            list(self.invalidated_models) if completed > 0 else []
                        ),
                        evidence=EvidenceReport.from_statuses(
                            native_readback=(
                                EvidenceStatus.PASS if completed > 0 else EvidenceStatus.UNKNOWN
                            ),
                        ),
                        error=exc.to_envelope(),
                    )

            # Re-verify pre-stage fingerprint before mutating.
            pre_fp = canonical_json_fingerprint(read_state())
            if pre_fp != stage.before_fingerprint:
                done, rem = self._phase_lists(completed)
                return TransactionOutcome(
                    operation_id=self.operation_id,
                    status=TransactionStatus.CONFLICT,
                    expected_fingerprint=self.expected_fingerprint,
                    current_fingerprint=pre_fp,
                    completed_stages=completed,
                    total_stages=total,
                    completed_phases=done,
                    remaining_phases=rem,
                    invalidated_models=list(self.invalidated_models),
                    evidence=EvidenceReport.from_statuses(
                        native_readback=EvidenceStatus.FAIL,
                        summaries={
                            EvidenceTier.NATIVE_READBACK.value: (
                                f"Concurrent state change detected before stage '{stage.name}'."
                            ),
                        },
                    ),
                    error=make_error_envelope(
                        "TRANSACTION_CONCURRENT_CHANGE",
                        f"Live state drifted before stage '{stage.name}'.",
                        retry_safe=False,
                        phase=stage.phase.value,
                        next_action="Run reconcile() to inspect live state before resuming.",
                        details={
                            "stage": stage.name,
                            "expected_stage_before": stage.before_fingerprint,
                            "live_fingerprint": pre_fp,
                        },
                    ),
                )

            try:
                if self.guard is not None:
                    self.guard.run_write(
                        self.target_id,
                        lambda s=stage: write_stage(s),
                        request_id=f"{self.operation_id}:{stage.name}",
                        operation=f"tx:{self.operation_id}:{stage.name}",
                        deadline=deadline,
                        isolate_on_exception=True,
                    )
                else:
                    write_stage(stage)
            except ExecutionUncertainError as exc:
                done, rem = self._phase_lists(completed)
                return TransactionOutcome(
                    operation_id=self.operation_id,
                    status=TransactionStatus.UNCERTAIN,
                    expected_fingerprint=self.expected_fingerprint,
                    current_fingerprint=live_fp,
                    completed_stages=completed,
                    total_stages=total,
                    completed_phases=done,
                    remaining_phases=rem,
                    invalidated_models=list(self.invalidated_models),
                    evidence=EvidenceReport.empty(),
                    error=exc.to_envelope(),
                )
            except TimeoutError as exc:
                done, rem = self._phase_lists(completed)
                return TransactionOutcome(
                    operation_id=self.operation_id,
                    status=TransactionStatus.UNCERTAIN,
                    expected_fingerprint=self.expected_fingerprint,
                    current_fingerprint=live_fp,
                    completed_stages=completed,
                    total_stages=total,
                    completed_phases=done,
                    remaining_phases=rem,
                    invalidated_models=list(self.invalidated_models),
                    evidence=EvidenceReport.empty(),
                    error=make_error_envelope(
                        "EXECUTION_UNCERTAIN",
                        f"Stage '{stage.name}' timed out: {exc}",
                        retry_safe=False,
                        phase=stage.phase.value,
                        next_action="Inspect live state and run reconcile() before retrying.",
                        details={"stage": stage.name},
                    ),
                )
            except Exception as exc:
                done, rem = self._phase_lists(completed)
                return TransactionOutcome(
                    operation_id=self.operation_id,
                    status=TransactionStatus.UNCERTAIN,
                    expected_fingerprint=self.expected_fingerprint,
                    current_fingerprint=live_fp,
                    completed_stages=completed,
                    total_stages=total,
                    completed_phases=done,
                    remaining_phases=rem,
                    invalidated_models=list(self.invalidated_models),
                    evidence=EvidenceReport.from_statuses(
                        native_readback=EvidenceStatus.FAIL,
                    ),
                    error=make_error_envelope(
                        "STAGE_WRITE_FAILED",
                        f"Stage '{stage.name}' failed with {type(exc).__name__}: {exc}",
                        retry_safe=False,
                        phase=stage.phase.value,
                        next_action="Run reconcile() to determine which stages landed.",
                        details={"stage": stage.name},
                    ),
                )

            # Native readback verification for this stage.
            after_fp = canonical_json_fingerprint(read_state())
            if after_fp != stage.after_fingerprint:
                if self.guard is not None:
                    self.guard.record_write_uncertain(
                        self.target_id,
                        request_id=f"{self.operation_id}:{stage.name}",
                        operation=f"tx:{self.operation_id}:{stage.name}",
                        reason="Stage readback fingerprint did not match expected after_state.",
                    )
                done, rem = self._phase_lists(completed)
                return TransactionOutcome(
                    operation_id=self.operation_id,
                    status=TransactionStatus.UNCERTAIN,
                    expected_fingerprint=self.expected_fingerprint,
                    current_fingerprint=after_fp,
                    completed_stages=completed,
                    total_stages=total,
                    completed_phases=done,
                    remaining_phases=rem,
                    invalidated_models=list(self.invalidated_models),
                    evidence=EvidenceReport.from_statuses(
                        native_readback=EvidenceStatus.FAIL,
                        summaries={
                            EvidenceTier.NATIVE_READBACK.value: (
                                f"Readback mismatch after stage '{stage.name}'."
                            ),
                        },
                    ),
                    error=make_error_envelope(
                        "STAGE_READBACK_MISMATCH",
                        f"Readback after stage '{stage.name}' did not match expected fingerprint.",
                        retry_safe=False,
                        phase=stage.phase.value,
                        next_action="Inspect live state and run reconcile() before further writes.",
                        details={
                            "stage": stage.name,
                            "expected_after": stage.after_fingerprint,
                            "actual_after": after_fp,
                        },
                    ),
                )

            live_fp = after_fp
            completed = idx + 1

        done, rem = self._phase_lists(completed)
        return TransactionOutcome(
            operation_id=self.operation_id,
            status=TransactionStatus.COMMITTED,
            expected_fingerprint=self.expected_fingerprint,
            current_fingerprint=live_fp,
            completed_stages=completed,
            total_stages=total,
            completed_phases=done,
            remaining_phases=rem,
            invalidated_models=list(self.invalidated_models),
            evidence=EvidenceReport.from_statuses(
                native_readback=EvidenceStatus.PASS,
                summaries={
                    EvidenceTier.NATIVE_READBACK.value: (
                        f"All {total} Expand-and-Contract stage(s) verified via readback."
                    ),
                },
            ),
        )

    def reconcile(
        self,
        read_state: Callable[[], Any],
        *,
        clear_guard: bool = True,
    ) -> TransactionOutcome:
        """Idempotently scan stages in reverse order to classify live state without replaying."""
        live_fp = canonical_json_fingerprint(read_state())
        completed = self.detect_completed_stages(live_fp)
        total = len(self.stages)

        if completed == -1:
            done, rem = self._phase_lists(0)
            return TransactionOutcome(
                operation_id=self.operation_id,
                status=TransactionStatus.CONFLICT,
                expected_fingerprint=self.expected_fingerprint,
                current_fingerprint=live_fp,
                completed_stages=0,
                total_stages=total,
                completed_phases=done,
                remaining_phases=rem,
                invalidated_models=list(self.invalidated_models),
                evidence=EvidenceReport.from_statuses(
                    native_readback=EvidenceStatus.FAIL,
                    summaries={
                        EvidenceTier.NATIVE_READBACK.value: (
                            "Live state matches neither initial snapshot nor any stage output."
                        ),
                    },
                ),
                error=make_error_envelope(
                    "TRANSACTION_RECONCILE_CONFLICT",
                    "Live target state does not match any known Expand-and-Contract stage.",
                    retry_safe=False,
                    phase="reconcile",
                    next_action="Manually inspect target state before clearing isolation.",
                    details={"current_fingerprint": live_fp},
                ),
                reconciled=False,
            )

        if clear_guard and self.guard is not None:
            self.guard.clear_uncertainty(self.target_id, reconciled_by=f"tx:{self.operation_id}")

        done, rem = self._phase_lists(completed)
        if completed == total:
            status = TransactionStatus.COMMITTED
            inv = list(self.invalidated_models) if total > 0 else []
        elif completed == 0:
            status = TransactionStatus.NOT_APPLIED
            inv = []
        else:
            status = TransactionStatus.PARTIAL
            inv = list(self.invalidated_models)

        return TransactionOutcome(
            operation_id=self.operation_id,
            status=status,
            expected_fingerprint=self.expected_fingerprint,
            current_fingerprint=live_fp,
            completed_stages=completed,
            total_stages=total,
            completed_phases=done,
            remaining_phases=rem,
            invalidated_models=inv,
            evidence=EvidenceReport.from_statuses(
                native_readback=EvidenceStatus.PASS,
                summaries={
                    EvidenceTier.NATIVE_READBACK.value: (
                        f"Reconciled at stage {completed}/{total} ({status.value})."
                    ),
                },
            ),
            reconciled=True,
        )

    def resume(
        self,
        read_state: Callable[[], Any],
        write_stage: Callable[[TransactionStage], None],
        *,
        expected_current_fingerprint: str,
        deadline: ExecutionDeadline | None = None,
    ) -> TransactionOutcome:
        """Resume remaining stages after reconciliation without replaying completed phases."""
        live_fp = canonical_json_fingerprint(read_state())
        if live_fp != expected_current_fingerprint:
            done, rem = self._phase_lists(0)
            return TransactionOutcome(
                operation_id=self.operation_id,
                status=TransactionStatus.STALE_SNAPSHOT,
                expected_fingerprint=expected_current_fingerprint,
                current_fingerprint=live_fp,
                completed_stages=0,
                total_stages=len(self.stages),
                completed_phases=done,
                remaining_phases=rem,
                invalidated_models=[],
                evidence=EvidenceReport.from_statuses(native_readback=EvidenceStatus.FAIL),
                error=make_error_envelope(
                    "STALE_SNAPSHOT",
                    "Live state changed since reconcile(); expected_current_fingerprint mismatch.",
                    retry_safe=False,
                    phase="resume",
                    next_action="Run reconcile() again to obtain fresh current_fingerprint.",
                    executed=False,
                    details={
                        "expected_current_fingerprint": expected_current_fingerprint,
                        "current_fingerprint": live_fp,
                    },
                ),
            )

        completed = self.detect_completed_stages(live_fp)
        total = len(self.stages)
        if completed == -1:
            return self.reconcile(read_state, clear_guard=False)
        if completed == total:
            done, rem = self._phase_lists(total)
            return TransactionOutcome(
                operation_id=self.operation_id,
                status=TransactionStatus.COMMITTED,
                expected_fingerprint=self.expected_fingerprint,
                current_fingerprint=live_fp,
                completed_stages=total,
                total_stages=total,
                completed_phases=done,
                remaining_phases=rem,
                invalidated_models=list(self.invalidated_models) if total > 0 else [],
                evidence=EvidenceReport.from_statuses(
                    native_readback=EvidenceStatus.PASS,
                    summaries={
                        EvidenceTier.NATIVE_READBACK.value: (
                            "Transaction already committed; no replay."
                        ),
                    },
                ),
                reconciled=True,
            )

        if self.guard is not None:
            try:
                self.guard.assert_write_allowed(
                    self.target_id,
                    deadline=deadline,
                    operation=f"tx:{self.operation_id}:resume",
                )
            except ExecutionGuardError as exc:
                done, rem = self._phase_lists(completed)
                return TransactionOutcome(
                    operation_id=self.operation_id,
                    status=TransactionStatus.UNCERTAIN,
                    expected_fingerprint=self.expected_fingerprint,
                    current_fingerprint=live_fp,
                    completed_stages=completed,
                    total_stages=total,
                    completed_phases=done,
                    remaining_phases=rem,
                    invalidated_models=list(self.invalidated_models) if completed > 0 else [],
                    evidence=EvidenceReport.empty(),
                    error=exc.to_envelope(),
                )

        return self._run_from_stage(
            start_index=completed,
            current_fp=live_fp,
            read_state=read_state,
            write_stage=write_stage,
            deadline=deadline,
        )


__all__ = [
    "DEFAULT_INVALIDATED_MODELS",
    "EvidenceReport",
    "EvidenceStatus",
    "EvidenceTier",
    "ExpandContractTransaction",
    "TierEvidence",
    "TransactionOutcome",
    "TransactionPhase",
    "TransactionStage",
    "TransactionStatus",
]
