"""Shared full-precision DRC multiset checks for native, guarded and joint LINE edits."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, Any

from eprjphys.core.payload import PREC_DRC_MM, drc_issue_sort_key

if TYPE_CHECKING:
    from eprjphys.adapters.base import DrcIssue, DrcReport


def drc_issue_identity(issue: DrcIssue) -> tuple[Any, ...]:
    """Stable identity key for a DRC issue (independent of list order)."""
    rx = round(issue.x_mm, PREC_DRC_MM) if issue.x_mm is not None else None
    ry = round(issue.y_mm, PREC_DRC_MM) if issue.y_mm is not None else None
    return (
        issue.rule.strip().lower(),
        issue.severity.strip().lower(),
        rx,
        ry,
        (issue.layer or "").strip().lower(),
        issue.message.strip(),
    )


def diff_drc_reports(baseline: DrcReport, after: DrcReport) -> list[DrcIssue]:
    """Return DRC issues present in `after` that were NOT present in `baseline`.

    Compares issues by multiset identity rather than raw `error_count` so a
    new violation is still detected even if an unrelated pre-existing issue
    disappears during repour.
    """
    base_counts = Counter(drc_issue_identity(item) for item in baseline.issues)
    new_issues: list[DrcIssue] = []
    for item in after.issues:
        ident = drc_issue_identity(item)
        if base_counts[ident] > 0:
            base_counts[ident] -= 1
        else:
            new_issues.append(item)
    new_issues.sort(key=drc_issue_sort_key)
    return new_issues


def complete_drc(report: DrcReport) -> bool:
    return (report.passed == (report.error_count == 0)) and not any(
        item.rule.strip().upper() == "INCOMPLETE_RESULT" for item in report.issues
    )


def same_drc(before: DrcReport, after: DrcReport) -> bool:
    """A rollback must recover the full baseline including repeated violations."""
    return (
        complete_drc(before)
        and complete_drc(after)
        and before.passed == after.passed
        and not diff_drc_reports(before, after)
        and not diff_drc_reports(after, before)
    )
