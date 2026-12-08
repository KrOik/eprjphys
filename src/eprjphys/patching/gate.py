"""DRC-gated patch executor with automatic rollback on clearance violations."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from eprjphys.adapters.base import BoardAdapter, DrcIssue, DrcReport
from eprjphys.patching.models import AdditivePatch


def _drc_issue_key(issue: DrcIssue) -> tuple[object, ...]:
    return (
        issue.rule.strip().lower(),
        issue.severity.strip().lower(),
        issue.layer or "",
        round(issue.x_mm, 3) if issue.x_mm is not None else None,
        round(issue.y_mm, 3) if issue.y_mm is not None else None,
        issue.message.strip(),
    )


def _diff_new_drc_issues(baseline: DrcReport, after: DrcReport) -> list[DrcIssue]:
    """Return issues present in `after` beyond baseline multiset counts."""
    remaining: Counter[tuple[object, ...]] = Counter(_drc_issue_key(i) for i in baseline.issues)
    added: list[DrcIssue] = []
    for issue in after.issues:
        key = _drc_issue_key(issue)
        if remaining[key] > 0:
            remaining[key] -= 1
        else:
            added.append(issue)
    return added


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
        try:
            after = self._adapter.run_drc()
        except Exception as exc:
            self._adapter.rollback_patch(patch)
            return GateOutcome(
                patch_id=patch.patch_id,
                status="rolled_back",
                new_drc_errors=0,
                blocking_issues=[],
                advice=f"Post-patch DRC raised {type(exc).__name__}: {exc}. "
                f"Patch rolled back. {patch.fallback_advice}",
            )

        new_issues = _diff_new_drc_issues(baseline, after)
        new_errors = [i for i in new_issues if i.severity == "error"]
        if new_errors:
            self._adapter.rollback_patch(patch)
            return GateOutcome(
                patch_id=patch.patch_id,
                status="rolled_back",
                new_drc_errors=len(new_errors),
                blocking_issues=new_errors,
                advice=patch.fallback_advice,
            )

        return GateOutcome(
            patch_id=patch.patch_id,
            status="applied",
            new_drc_errors=0,
        )
