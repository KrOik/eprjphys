import json
from copy import deepcopy

import pytest

from eprjphys.solvers import layout_audit, layout_choice
from eprjphys.solvers.layout_recovery import review_iteration


def _audit(margin=1, gap=1):
    return dict(
        schema=layout_audit.SCHEMA,
        conditions={"topology": "fixed"},
        metrics={"clearance/U1": gap, "margin/feed": margin},
        ampacity={
            "paths": [dict(role="feed", margin_a=margin, status="pass" if margin >= 0 else "fail")]
        },
        functional_findings=[],
        findings=[],
        unknown=[],
    )


@pytest.mark.parametrize("bad", [[], [-1], [0, True], [1.0], ["1"], "12", [None], 1, [1] * 33])
def test_invalid_history(bad):
    with pytest.raises(ValueError, match="drc_counts"):
        review_iteration(_audit(), drc_counts=bad)


@pytest.mark.parametrize(
    ("counts", "action", "best"),
    [
        (None, "verify_physics", None),
        ([3], "continue_repair", 0),
        ([8, 3, 4], "restore_best", 1),
        ([8, 3, 3], "continue_repair", 1),
        ([3, 4, 4], "revisit_placement", 0),
        ([8, 3, 3, 3], "revisit_placement", 1),
        ([1, 2, 3], "revisit_placement", 0),
        ([8, 9, 10, 5], "continue_repair", 3),
        ([3, 0], "verify_physics", 1),
        ([0] * 32, "verify_physics", 0),
        ([0, 1], "restore_best", 0),
    ],
)
def test_chronological_tail_only(counts, action, best):
    current = _audit()
    original = deepcopy(current)
    result = review_iteration(current, drc_counts=counts)
    assert current == original
    assert result["action"] == action
    assert result["best_count_index"] == best
    assert result["recommended_index"] is None
    assert result["drc_counts"] == (counts or [])
    assert result["reasons"] and result["next_steps"]
    assert "native_drc" not in result and "gate" not in result
    assert json.loads(json.dumps(result, allow_nan=False)) == result


def test_current_regression_overrides_reported_zero_with_either_source():
    old, new = _audit(), _audit(-1, 2)
    new["selection"] = layout_choice.select(new, [old])
    selection_only = review_iteration(new, drc_counts=[5, 0])
    assert selection_only["recommended_index"] == 1
    assert selection_only["action"] == "restore_best"
    assert "lost_current_path" in selection_only["reasons"]
    del new["selection"]
    direct = review_iteration(new, old, drc_counts=[5, 0])
    assert direct["action"] == "restore_best"
    assert "lost_current_path" in direct["reasons"]
    new["comparison"] = layout_audit.compare(old, new)
    assert review_iteration(new, drc_counts=[5, 0]) == direct


def test_geometry_tradeoff_and_incompatible_baseline():
    old, new = _audit(), _audit(2, 0.5)
    result = review_iteration(new, old, drc_counts=[10, 1])
    assert result["action"] == "restore_best"
    assert "physical_regression" in result["reasons"]
    with pytest.raises(ValueError, match="incompatible"):
        review_iteration(new, dict(old, conditions={}))


def test_zero_cannot_displace_blockers_or_missing_evidence():
    current = _audit()
    current["gate"] = {"status": "blocked"}
    assert review_iteration(current, drc_counts=[0])["action"] == "repair_physics"
    del current["gate"]
    current["unknown"] = ["unverified_path"]
    assert review_iteration(current, drc_counts=[0])["action"] == "inspect"
    current["findings"] = ["route_limit/diff_geometry/pair"]
    assert review_iteration(current, drc_counts=[0])["action"] == "repair_physics"


def test_no_safe_candidate_does_not_recommend_restoring_a_failed_layout():
    current, other = _audit(-1), _audit()
    current["ampacity"]["paths"].append(dict(role="aux", margin_a=1))
    other["ampacity"]["paths"].append(dict(role="aux", margin_a=-1))
    current["selection"] = layout_choice.select(current, [other])
    advice = review_iteration(current, drc_counts=[0, 1])
    assert advice["action"] == "revisit_placement"
    assert advice["recommended_index"] is None
    assert "no_safe_choice" in advice["reasons"]
    assert "lost_current_path" in advice["reasons"]


def test_stall_keeps_the_current_constraint_in_recovery_steps():
    advice = review_iteration(_audit(-1), _audit(), drc_counts=[2, 2, 3])
    assert advice["action"] == "revisit_placement"
    assert advice["reasons"] == ["lost_current_path", "two_non_improving_repairs"]
    assert "current capacity" in advice["next_steps"][0]
