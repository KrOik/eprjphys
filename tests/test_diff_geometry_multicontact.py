"""Repeated pad banks and connector forks must not depend on input enumeration."""

from dataclasses import replace
from itertools import permutations

import pytest

from eprjphys.core.ir import BoardGeometry, Component, Pad, TraceSegment
from eprjphys.solvers.diff_geometry_rules import (
    SI_DIFF_ASYMMETRIC_FANOUT,
    SI_TRACE_RIGHT_OR_ACUTE_ANGLE,
    evaluate_diff_geometry_rules,
)


def _check(board):
    return evaluate_diff_geometry_rules(
        board,
        pairs=[("lane", "DP", "DM")],
        rules=[SI_DIFF_ASYMMETRIC_FANOUT, SI_TRACE_RIGHT_OR_ACUTE_ANGLE],
    ).findings


def _line(a, b, net="DP"):
    return TraceSegment(net, "Top", a, b, 0.2)


def _bank():
    rows = [
        ("B6", "DP", 0, -1),
        ("A7", "DM", 0.501, 1),
        ("A6", "DP", 1, 1),
        ("B7", "DM", 1.501, -1),
    ]
    return BoardGeometry(
        "bank",
        pads=[Pad("J3", pin, net, "Top", 0, y, 0.3, 0.3) for pin, net, y, _ in rows],
        traces=[_line((0, y), (side * 3, y), net) for _, net, y, side in rows],
    )


def test_repeated_pin_banks_are_independent_of_pad_enumeration():
    board = _bank()
    for pads in permutations(board.pads):
        assert not _check(replace(board, pads=list(pads)))


def test_ambiguous_banks_and_missing_exits_need_review():
    board = _bank()
    board.pads[0] = replace(board.pads[0], pin="1")
    (row,) = _check(board)
    assert not row.blocking and row.details["subrule"] == "ambiguous_pad_pairing"
    board = _bank()
    board.traces.pop()
    (row,) = _check(board)
    assert not row.blocking and row.details["subrule"] == "ambiguous_pad_exit"
    board.traces = [s for s in board.traces if s.net == "DP"]
    rows = _check(board)
    assert len(rows) == 2
    assert all(r.details["subrule"] == "ambiguous_pad_exit" for r in rows)


def test_repeated_contacts_do_not_waive_severe_off_center_exit():
    board = _bank()
    board.pads[0] = replace(board.pads[0], height_mm=0.5)
    board.traces[0] = _line((0, -0.22), (-3, -0.22))
    (row,) = _check(board)
    assert row.blocking and row.details["off_center"]
    assert row.details["off_center_pos_mm"] == pytest.approx(0.22)


def _fork(a=(-1, 1), b=(-1, -1), ref="J1"):
    points = [a, b, (2, 0)]
    return BoardGeometry(
        "fork",
        pads=[
            Pad(part, pin, "DP", "Top", *xy, 0.25, 0.25)
            for part, pin, xy in zip([ref, ref, "U2"], ["A7", "B7", "5"], points, strict=True)
        ],
        traces=[_line((0, 0), xy) for xy in points],
    )


def test_connector_y_is_reviewed_as_branch_not_right_angle():
    board = _fork()
    (row,) = _check(board)
    assert not row.blocking and row.details["subrule"] == "connector_branch_review"
    assert row.details["through_angles_deg"] == {"A7": 135, "B7": 135}
    assert row.details["branch_angle_deg"] == 90
    assert "直角" not in row.message


@pytest.mark.parametrize(
    "board",
    [
        _fork(ref="U1"),
        _fork(a=(0, 1), b=(0, -1)),
        _fork(a=(-2, 1), b=(-2, -1)),
        replace(_fork(), pads=[]),
        replace(_fork(), components=[Component("J1", "c", "Top", 0, 0, dnp=True)]),
        replace(_fork(), pads=_fork().pads[:2]),
        replace(_fork(), traces=_fork().traces[:2]),
        replace(_fork(), traces=[_line((-1, 0), (1, 0)), _line((0, 0), (0, 1))]),
    ],
)
def test_unproven_forks_tee_and_sharp_angles_are_still_blocking(board):
    (row,) = _check(board)
    assert row.blocking and row.rule_id == SI_TRACE_RIGHT_OR_ACUTE_ANGLE


def test_inline_contact_uses_outgoing_half_of_chain_and_preserves_reverse_bridge():
    # One arm bridges A6 to the middle of the B6 trace. The other polarity
    # merges two 45-degree approaches at a single trunk.
    pads = [
        Pad("J1", pin, net, "Top", 0, y, 0.25, 0.25)
        for pin, net, y in [("B6", "DP", 0), ("A7", "DM", 0.5), ("A6", "DP", 1), ("B7", "DM", 1.5)]
    ]
    pads += [
        Pad("U1", "1", "DP", "Top", 5, 0.4, 0.25, 0.25),
        Pad("U1", "2", "DM", "Top", 5, 1, 0.25, 0.25),
    ]
    traces = [
        _line((0, 1), (-1, 1)),
        _line((-1, 1), (-1.25, 0.75)),
        _line((-1.25, 0.75), (-1.25, 0.25)),
        _line((-1.25, 0.25), (-1, 0)),
        _line((-1, 0), (1.3, 0)),
        _line((1.3, 0), (1.7, 0.4)),
        _line((1.7, 0.4), (5, 0.4)),
        _line((0, 0.5), (1, 0.5), "DM"),
        _line((1, 0.5), (1.5, 1), "DM"),
        _line((0, 1.5), (1, 1.5), "DM"),
        _line((1, 1.5), (1.5, 1), "DM"),
        _line((1.5, 1), (5, 1), "DM"),
    ]
    for order in [pads, pads[::-1]]:
        rows = _check(BoardGeometry("bridge", pads=order, traces=traces))
        assert len(rows) == 2
        (bad,) = [r for r in rows if r.blocking]
        assert (bad.details["pin_pos"], bad.details["pin_neg"]) == ("A6", "A7")
        assert bad.details["exit_angle_asym_deg"] == 180
        assert any(r.details.get("subrule") == "connector_branch_review" for r in rows)
