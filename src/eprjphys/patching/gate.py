"""DRC-gated patch executor with automatic rollback on clearance violations."""

from __future__ import annotations

from dataclasses import dataclass, field

from eprjphys.adapters.base import BoardAdapter, DrcIssue
from eprjphys.patching.models import AdditivePatch


@dataclass(slots=True)
class GateOutcome:
    patch_id: str
    status: str  # "applied" | "dry_run" | "rolled_back"
    new_drc_errors: int = 0
    blocking_issues: list[DrcIssue] = field(default_factory=list)
    advice: str | None = None


class PatchGate:
    """Applies additive patches conservatively and rolls back on any new DRC error."""

    def __init__(self, adapter: BoardAdapter) -> None:
        self._adapter = adapter

    def execute(self, patch: AdditivePatch, *, dry_run: bool = False) -> GateOutcome:
        if dry_run:
            return GateOutcome(
                patch_id=patch.patch_id,
                status="dry_run",
                advice=f"Dry-run preview only: {patch.kind.value} on {patch.net} ({patch.layer}).",
            )

        baseline = self._adapter.run_drc()
        self._adapter.apply_patch(patch)
        after = self._adapter.run_drc()

        delta_errors = after.error_count - baseline.error_count
        if delta_errors > 0:
            self._adapter.rollback_patch(patch)
            new_issues = after.issues[len(baseline.issues) :]
            return GateOutcome(
                patch_id=patch.patch_id,
                status="rolled_back",
                new_drc_errors=delta_errors,
                blocking_issues=new_issues,
                advice=patch.fallback_advice,
            )

        return GateOutcome(
            patch_id=patch.patch_id,
            status="applied",
            new_drc_errors=0,
        )
