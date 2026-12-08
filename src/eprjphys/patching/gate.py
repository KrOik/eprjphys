"""DRC-gated patch executor with automatic rollback on clearance violations."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from eprjphys.adapters.base import BoardAdapter, DrcIssue, DrcReport
from eprjphys.core.payload import (
    PREC_MM,
    drc_issue_sort_key,
    quantize_float,
    sanitize_error_text,
    truncate_top_n,
)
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
    """Return issues present in `after` beyond baseline multiset counts, canonically sorted."""
    remaining: Counter[tuple[object, ...]] = Counter(_drc_issue_key(i) for i in baseline.issues)
    added: list[DrcIssue] = []
    for issue in after.issues:
        key = _drc_issue_key(issue)
        if remaining[key] > 0:
            remaining[key] -= 1
        else:
            added.append(issue)
    added.sort(key=drc_issue_sort_key)
    return added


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


@dataclass(slots=True)
class GateOutcome:
    patch_id: str
    status: str  # "applied" | "dry_run" | "rolled_back"
    new_drc_errors: int = 0
    blocking_issues: list[DrcIssue] = field(default_factory=list)
    advice: str | None = None

    def to_compact_dict(self, *, top_n: int = 10) -> dict[str, Any]:
        """Return a canonical, compact dict omitting zero/empty/null defaults."""
        out: dict[str, Any] = {
            "patch_id": self.patch_id,
            "status": self.status,
        }
        if self.new_drc_errors:
            out["new_drc_errors"] = int(self.new_drc_errors)
        if self.blocking_issues:
            kept, omitted = truncate_top_n(
                self.blocking_issues, top_n, sort_key=drc_issue_sort_key
            )
            out["blocking_issues"] = [_compact_drc_issue(i) for i in kept]
            if omitted:
                out["blocking_issues_omitted"] = omitted
        if self.advice:
            out["advice"] = sanitize_error_text(self.advice)
        return out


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
                advice=f"Post-patch DRC raised {type(exc).__name__}: "
                f"{sanitize_error_text(str(exc))}. "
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
