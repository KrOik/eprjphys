"""Paired requests use ordered lands, never two individual hand-routed legs."""

from copy import deepcopy
from dataclasses import replace

import pytest

from eprjphys.core.ir import TraceSegment
from eprjphys.mcp.schemas.remedy import RemedyAnchorsRequest
from eprjphys.solvers.connection_patterns import bind_pattern, compare_patterns
from test_connection_patterns import _board


@pytest.fixture
def protected():
    board = _board(
        [
            ("J1", 2, "Header", [("3", "DP", 3), ("4", "DM", 5)]),
            ("D1", 5, "TVS", [("1", "DP", 3), ("2", "DM", 5)]),
            ("R1", 9, "120R", [("1", "DM", 5), ("2", "DP", 3)]),
            ("U1", 12, "PHY", [("7", "DP", 3), ("6", "DM", 5)]),
        ]
    )
    spec = dict(
        kind="differential",
        pins=["J1.3", "U1.7", "J1.4", "U1.6"],
        through=["D1.1", "D1.2", "R1.2", "R1.1"],
    )
    return board, spec


def _existing_trunks(board):
    board.traces = [
        TraceSegment(net, "F.Cu", (2, y), (12, y), 0.2) for net, y in [("DP", 3), ("DM", 5)]
    ]


def test_inline_order_is_measured_on_physical_copper(protected):
    board, spec = protected
    before = bind_pattern(board, spec)
    case = before["cases"][0]
    assert not case["through"]["verified"]
    assert case["metrics"]["through_legs_failed"] is None
    route = case["planner"]["route"]
    request = RemedyAnchorsRequest(board_path="b.epro2", **route["arguments"])
    assert [(s.start_endpoint, s.end_endpoint) for s in request.spans] == [
        ("J1.3,J1.4", "D1.1,D1.2"),
        ("D1.1,D1.2", "R1.2,R1.1"),
        ("R1.2,R1.1", "U1.7,U1.6"),
    ]
    assert all(s.nets == ["DP", "DM"] and not s.constraints.tune_allowed for s in request.spans)
    _existing_trunks(board)
    saved = deepcopy(board)
    after = bind_pattern(board, spec)
    assert board == saved
    result = after["cases"][0]
    assert result["through"]["verified"] and result["metrics"]["through_legs_failed"] == 0
    assert result["through"]["legs"][0]["intervals_mm"] == [[[2.7, 3.3]], [[6.7, 7.3]]]
    assert "length_match" not in result["planner"]
    assert compare_patterns(after, before)["action"] == "lost_coverage"
    swapped = bind_pattern(board, dict(spec, through=["R1.2", "R1.1", "D1.1", "D1.2"]))
    assert not swapped["cases"][0]["through"]["verified"]
    assert swapped["cases"][0]["metrics"]["through_legs_failed"] == 2
    with pytest.raises(ValueError, match="changed"):
        compare_patterns(after, swapped)


def test_branch_is_not_an_inline_contact(protected):
    board, spec = protected
    _existing_trunks(board)
    board.pads[2] = replace(board.pads[2], y_mm=1.5)
    loose = bind_pattern(board, spec)["cases"][0]
    assert not loose["through"]["verified"]
    assert loose["through"]["legs"][0]["status"] == "unchecked"
    board.traces.append(TraceSegment("DP", "F.Cu", (5, 3), (5, 1.5), 0.2))
    result = bind_pattern(board, spec)["cases"][0]
    assert result["through"]["legs"][0]["status"] == "off_trunk"
    assert result["metrics"]["through_legs_failed"] == 1
    assert result["metrics"]["longest_stub_mm"] == 1.5


def test_verified_contacts_do_not_hide_an_unrouted_other_connector(protected):
    board, spec = protected
    _existing_trunks(board)
    board.pads.append(replace(board.pads[0], refdes="J2", y_mm=8))
    result = bind_pattern(board, spec)
    assert result["cases"][0]["through"]["verified"]
    assert not result["all_trunks_measured"] and result["worst_skew_mm"] is None
    assert "length_match" not in result["cases"][0]["planner"]


@pytest.mark.parametrize(
    "through",
    [
        [],
        ["D1.1"],
        ["D1.2", "D1.1"],
        ["D1.1", "R1.1"],
        ["D1.1", "D1.2"] * 2,
        ["J1.3", "J1.4"],
        ["D1.1", "D1.404"],
        ["D1.1", None],
    ],
)
def test_each_step_must_be_a_fitted_pair_on_the_target_nets(protected, through):
    board, spec = protected
    with pytest.raises(ValueError):
        bind_pattern(board, dict(spec, through=through))


def test_both_usb_faces_share_intermediate_contacts_but_not_the_first_span(protected):
    board, spec = protected
    board.pads.extend([replace(board.pads[i], pin=f"B{i + 6}", x_mm=1) for i in range(2)])
    usb = dict(
        kind="usb2",
        part="J1",
        pins=["U1.7", "U1.6"],
        contacts=["J1.3", "J1.4", "J1.B6", "J1.B7"],
        through=spec["through"],
    )
    cases = bind_pattern(board, usb)["cases"]
    a, b = [c["planner"]["route"]["arguments"]["spans"] for c in cases]
    assert a[0]["start_endpoint"] != b[0]["start_endpoint"]
    assert a[0]["end_endpoint"] == b[0]["end_endpoint"] == "D1.1,D1.2"
    assert all("length_match" not in c["planner"] for c in cases)
    board.components[1] = replace(board.components[1], dnp=True)
    with pytest.raises(ValueError):
        bind_pattern(board, usb)
