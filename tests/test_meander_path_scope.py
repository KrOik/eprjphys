"""Eligibility checks for whole-route length matching, without editing any board."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from eprjphys.core.ir import Component, Pad
from eprjphys.patching.meander_planner import MeanderConfig, plan_meander
from test_meander_planner import _make_diff_board

PAIR = ("USB_DP", "USB_DM")


@pytest.mark.parametrize("cause", ["missing", "exception", "invalid_report", "skipped"])
def test_internal_check_failure_can_never_authorize_meander_edits(monkeypatch, cause):
    from eprjphys.patching import meander_planner as planner

    board = _make_diff_board()
    cfg = MeanderConfig(nets=PAIR, target_skew_ps=0)
    candidate = plan_meander(board, cfg)
    assert candidate.patches and candidate.rule_check_passed
    calls = []

    def check(board, **kwargs):
        calls.append(True)
        if cause == "exception" and len(calls) == 2:
            raise ValueError("preview unavailable")
        return SimpleNamespace() if cause == "invalid_report" else SimpleNamespace(findings=[])

    module = None if cause == "missing" else SimpleNamespace(evaluate_diff_geometry_rules=check)
    monkeypatch.setattr(planner, "_load_diff_geometry_rules", lambda: module)
    if cause == "skipped":
        monkeypatch.setattr(
            planner,
            "apply_patches_to_geometry",
            lambda *args: (board, SimpleNamespace(skipped_patches=["p1"])),
        )
    passed, rows = planner._run_rule_self_check(board, candidate.patches, PAIR)
    assert not passed
    assert rows[0]["blocking"] and rows[0]["rule_id"] == "MEANDER_VALIDATION_INCOMPLETE"


def _routed_pair():
    board = _make_diff_board(pos_len_mm=20, neg_len_mm=20)
    for i, t in enumerate(board.traces):
        for ref, xy in (("J1", t.start_mm), ("U1", t.end_mm)):
            board.pads.append(Pad(ref, str(i), t.net, t.layer, *xy, 0.3, 0.3))
    return board


def _blocked(board, reason, **options):
    plan = plan_meander(board, MeanderConfig(nets=options.pop("nets", PAIR), **options))
    assert plan.status == "blocked" and reason in plan.blocked_reason
    assert not plan.patches and not plan.edits and not plan.rule_check_passed


def test_unknown_net_and_empty_trace_sets_have_no_match():
    board = _routed_pair()
    _blocked(board, "BAD_NET", nets=(PAIR[0], "BAD_NET"))
    board.traces.clear()
    _blocked(board, "no routed trace")
    _blocked(board, "no routed trace", mode="single_net", nets=PAIR[:1], target_delta_mm=1)


def test_incomplete_route_never_authorizes_compensation():
    board = _routed_pair()
    assert plan_meander(board, MeanderConfig(nets=PAIR)).status == "already_matched"
    board.traces[0] = replace(board.traces[0], end_mm=(22, 10))
    _blocked(board, "disconnected")
    _blocked(board, "disconnected", target_skew_ps=0)
    _blocked(board, "disconnected", mode="coupled_meander", target_delta_mm=1)


def test_reversible_connector_on_contiguous_copper_requires_path_selection():
    board = _routed_pair()
    board.pads.append(replace(board.pads[0], pin="B6", x_mm=6))
    _blocked(board, "J1.B6")
    _blocked(board, "orientation", target_skew_ps=0)
    span = dict(span_id="trunk", nets=PAIR, bbox_mm=[4, 9, 26, 11], tune_allowed=True)
    plan = plan_meander(
        board, MeanderConfig(nets=PAIR, match_scope="per_span", span_ledgers=(span,))
    )
    assert plan.status == "already_matched" and plan.span_results


def test_cross_pair_termination_cannot_join_the_legs_for_delay_measurement():
    board = _routed_pair()
    board.components.append(Component("R1", "R", "TopLayer", 7, 10.2, value="120R"))
    board.pads.extend(replace(p, refdes="R1", x_mm=7) for p in board.pads[::2])
    assert plan_meander(board, MeanderConfig(nets=PAIR)).status == "already_matched"
    assert board.components[0].refdes == "R1"
    board.traces[1] = replace(board.traces[1], end_mm=(26, 10.4))
    board.pads[3] = replace(board.pads[3], x_mm=26)
    plan = plan_meander(board, MeanderConfig(nets=PAIR))
    assert plan.before_skew_ps > 0


def test_detached_trace_cannot_contribute_to_whole_path_measurement():
    board = _routed_pair()
    board.traces.append(replace(board.traces[0], start_mm=(5, 15), end_mm=(7, 15)))
    _blocked(board, "disconnected trace")


def test_series_path_requires_routing_beyond_the_passive():
    board = _routed_pair()
    board.components.append(Component("R1", "R", "TopLayer", 25, 10, value="22R"))
    far_pad = replace(board.pads[1], net="AFTER", x_mm=30)
    board.pads[1] = replace(board.pads[1], refdes="R1", pin="1")
    board.pads.extend([replace(far_pad, refdes="R1", pin="2", x_mm=26), far_pad])
    _blocked(board, "AFTER")
    board.traces.append(replace(board.traces[0], net="AFTER", start_mm=(26, 10), end_mm=(30, 10)))
    plan = plan_meander(board, MeanderConfig(nets=PAIR))
    assert plan.status == "already_matched" and plan.before_skew_ps > 0
    _blocked(board, "independent targets", nets=(*PAIR, "AFTER"))


def test_read_tool_never_mints_a_failed_candidate(monkeypatch, tmp_path):
    from eprjphys.services import remedy_service as service

    board = _routed_pair()
    monkeypatch.setattr(service, "resolve_board_selector", lambda *a, **k: (tmp_path / "a", 1))
    monkeypatch.setattr(service.pipeline, "load_board_cached", lambda *a, **_k: board)
    monkeypatch.setattr(service, "mint_runtime_board_ref", lambda *a, **k: "c_readonly")

    def forbid_mint(*args, **kwargs):
        raise AssertionError("no executable handle allowed")

    monkeypatch.setattr(service, "mint_runtime_patch_refs", forbid_mint)
    for status in ("blocked", "planned"):
        candidate = dict(
            status=status,
            patches=[{"patch_id": "optional_fix"}, {"patch_id": "candidate"}],
            edits=[{"arc_3pt_mm": [[1, 2, 3]]}],
            patch_refs=["p_stale"],
            esd_crystal_fix_count=1,
            rule_check_passed=False,
            rule_check_findings=[{"rule_id": "failed"}],
        )
        monkeypatch.setattr(
            service,
            "_plan_meander_with_optional_esd_xtal_fixes",
            lambda *a, result=candidate: (None, result, []),
        )
        result = service.run_remedy_meander({})
        assert result["status"] == "blocked" and result["rule_check_passed"] is False
        assert result["patch_refs"] == result["patches"] == []
        assert not result.get("edits")
        assert result["rule_check_findings"] == [{"rule_id": "failed"}]
        assert "esd_crystal_fix_count" not in result


def test_terminal_must_bound_the_route_but_tail_inside_land_is_valid():
    board = _routed_pair()
    board.pads[1] = replace(board.pads[1], x_mm=12)
    _blocked(board, "dangling trace", target_skew_ps=0)
    _blocked(board, "dangling trace", mode="single_net", nets=PAIR[:1], target_delta_mm=2)
    board.pads[1] = replace(board.pads[1], x_mm=24.9)
    plan = plan_meander(board, MeanderConfig(nets=PAIR, target_skew_ps=0))
    assert plan.status == "already_matched"


@pytest.mark.parametrize("with_pads", [False, True])
@pytest.mark.parametrize(
    ("points", "reason"),
    [
        ([(5, 15), (7, 15)], "disconnected trace"),
        ([(12, 10), (12, 8)], "branch"),
        ([(12, 10), (12, 8), (14, 8), (14, 10)], "loop"),
        ([(12, 10), (14, 10)], "overlapping"),
    ],
)
def test_traces_outside_the_main_path_never_count_as_delay(with_pads, points, reason):
    from itertools import pairwise

    board = _routed_pair() if with_pads else _make_diff_board()
    board.traces.extend(replace(board.traces[0], start_mm=a, end_mm=b) for a, b in pairwise(points))
    _blocked(board, reason, target_skew_ps=0)


def test_trace_only_continuous_meander_can_be_remeasured():
    from eprjphys.patching.virtual_apply import apply_patches_to_geometry

    board = _make_diff_board()
    config = MeanderConfig(nets=PAIR, target_skew_ps=0)
    candidate = plan_meander(board, config)
    tuned, summary = apply_patches_to_geometry(board, candidate.patches)
    assert not summary.skipped_patches
    assert plan_meander(tuned, config).status == "already_matched"


def test_series_passives_must_not_close_the_whole_path_into_a_loop():
    board = _routed_pair()
    for i, ref in enumerate(("R1", "R2")):
        pad = board.pads[i]
        board.components.append(Component(ref, "R", "TopLayer", pad.x_mm, 9, value="22R"))
        board.pads[i] = replace(pad, refdes=ref, pin="1")
        board.pads.append(replace(pad, refdes=ref, pin="2", net="AFTER", y_mm=8))
    board.traces.append(replace(board.traces[0], net="AFTER", start_mm=(5, 8), end_mm=(25, 8)))
    _blocked(board, "series loop")


def test_layer_change_is_continuous_only_through_a_plated_via():
    from eprjphys.core.ir import Via

    board = _routed_pair()
    original = board.traces[0]
    board.traces[0] = replace(original, end_mm=(12, 10))
    board.traces.append(replace(original, start_mm=(12, 10), layer="BottomLayer"))
    board.pads[1] = replace(board.pads[1], layer="BottomLayer")
    _blocked(board, "disconnected")
    board.vias.append(Via(PAIR[0], 12, 10, 0.2, 0.4, "TopLayer", "BottomLayer"))
    assert plan_meander(board, MeanderConfig(nets=PAIR)).status == "already_matched"


@pytest.mark.parametrize("destination,depth_mm", [("Inner1", 0.155), ("BottomLayer", 1.545)])
def test_pair_delay_counts_only_traversed_barrel_once(destination, depth_mm):
    from eprjphys.core.ir import Via
    from eprjphys.patching.meander_planner import _measure_pair_delay_ps, propagation_delay_ps

    board = _routed_pair()
    original = board.traces[0]
    board.traces[0] = replace(original, end_mm=(12, 10))
    board.traces.append(replace(original, start_mm=(12, 10), layer=destination))
    board.pads[1] = replace(board.pads[1], layer=destination)
    traces_only = _measure_pair_delay_ps(board, *PAIR)
    board.vias.append(Via(PAIR[0], 12, 10, 0.2, 0.4, "TopLayer", "BottomLayer"))
    pos, neg, skew = _measure_pair_delay_ps(board, *PAIR)
    transit = propagation_delay_ps(depth_mm, (4.2 + 4.4 + 4.2) / 3)
    assert pos == pytest.approx(traces_only[0] + transit)
    assert neg == pytest.approx(traces_only[1])
    assert skew == pytest.approx(traces_only[2] - transit)


def test_cumulative_ledgers_do_not_admit_extra_fragments_inside_a_declared_section():
    board = _make_diff_board()
    board.traces.append(replace(board.traces[0], start_mm=(5, 15), end_mm=(7, 15)))
    ledger = dict(span_id="trunk", nets=PAIR, bbox_mm=[4, 9, 28, 16], tune_allowed=True)
    _blocked(board, "disconnected trace", match_scope="path_cumulative", span_ledgers=(ledger,))
