"""Read-only stop rules for one layout repair objective."""

from __future__ import annotations

from eprjphys.solvers import layout_audit


def _history(drc_counts):
    if drc_counts is None:
        return []
    if (
        not isinstance(drc_counts, (list, tuple))
        or not 1 <= len(drc_counts) <= 32
        or any(type(n) is not int or n < 0 for n in drc_counts)
    ):
        raise ValueError("drc_counts requires 1 to 32 non-negative integers in chronological order")
    return list(drc_counts)


def review_iteration(current, baseline=None, *, drc_counts=None):
    """Advise on a saved candidate. Counts end at current and must share board, rules and goal.

    A supplied baseline is authoritative. Otherwise consume the audit's comparison.
    Selection indices and history positions are separate, unrelated index spaces.
    """
    counts = _history(drc_counts)
    comparison = (
        layout_audit.compare(baseline, current)
        if baseline is not None
        else current.get("comparison") or {}
    )
    selection = current.get("selection") or {}
    candidates = selection.get("candidates") or []
    recommended = selection.get("recommended_index")
    decision = comparison.get("decision")
    reasons = []
    steps = []

    if decision == "unsafe_regression" or (candidates and candidates[0]["lost_paths"]):
        reasons.append("lost_current_path")
    if decision in {"keep_baseline", "review_tradeoff"}:
        reasons.append("physical_regression")
    if recommended is not None and recommended != 0:
        reasons.append("other_candidate_preferred")
    rollback = bool(reasons)

    no_safe_choice = selection.get("status") == "no_safe_choice"
    if no_safe_choice:
        reasons.append("no_safe_choice")
    if current.get("findings"):
        reasons.append("physical_findings")
    if (current.get("gate") or {}).get("status") == "blocked":
        reasons.append("gate_blocked")
    needs_repair = bool(reasons)
    if decision == "incomplete" or current.get("unknown"):
        reasons.append("incomplete_coverage")
    if selection.get("status") == "tradeoff":
        reasons.append("candidate_tradeoff")
    needs_review = bool(reasons)

    # Only consecutive attempts at the end matter. Repeated zeros are not stalled repairs.
    stalled = len(counts) >= 3 and counts[-1] > 0 and counts[-3] <= counts[-2] <= counts[-1]
    rebound = len(counts) >= 2 and counts[-1] > counts[-2]
    if stalled:
        reasons.append("two_non_improving_repairs")
    elif rebound:
        reasons.append("drc_rebound")
    elif counts and counts[-1] == 0:
        reasons.append("reported_zero")
    elif counts:
        reasons.append("reported_errors")

    if rollback or stalled or rebound:
        steps.append(
            "Stop local edits. Return to the best saved candidate that preserves current "
            "capacity, geometry and all other hard constraints. If none qualifies, start "
            "from the last verified placement."
        )
    if stalled or (no_safe_choice and (rollback or rebound)):
        action = "revisit_placement"
        steps.append(
            "Change strategy. Revisit placement, pad escapes and routing corridors before "
            "rerouting the affected nets."
        )
    elif rollback or rebound:
        action = "restore_best"
    elif needs_repair:
        action = "repair_physics"
        steps.append("Resolve blocking issues and review physical findings before optimizing.")
    elif needs_review:
        action = "inspect"
        steps.append("Check missing evidence and candidate tradeoffs before further edits.")
    elif counts and counts[-1] > 0:
        action = "continue_repair"
        steps.append("Isolate one error cluster and test one reversible change on a copy.")
    else:
        action = "verify_physics"
        if not counts:
            reasons.append("no_drc_history")

    steps.append(
        "Refill, save and reload. Recheck native DRC and connectivity, current paths, "
        "geometry, assembly and return paths on the actual board with the same rules."
    )
    return dict(
        action=action,
        reasons=reasons,
        next_steps=steps,
        drc_counts=counts,
        best_count_index=counts.index(min(counts)) if counts else None,
        recommended_index=recommended,
        scope="Read-only advice. User counts are not native DRC evidence or approval. "
        "The lowest count does not establish the safest candidate.",
    )
