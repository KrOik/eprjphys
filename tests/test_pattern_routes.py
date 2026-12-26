"""Offline geometry and layout-copy contract tests for local routes."""

import json
from copy import deepcopy
from dataclasses import replace
from itertools import pairwise

import pytest
from shapely import LineString

from eprjphys.adapters.jlc_layout_copy import _copper
from eprjphys.core.ir import (
    BoardDesignRules,
    BoardGeometry,
    BoardOutline,
    CopperPolygon,
    KeepoutRegion,
    NetInfo,
    Pad,
    PourRegion,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.solvers.pattern_routes import plan_group_links, plan_local_links

LINK = [("C3.1", "U5.4")]
BOTH = [*LINK, ("C3.2", "U5.5")]


def _rect(x, y, w, h):
    return ((x, y), (x + w, y), (x + w, y + h), (x, y + h))


@pytest.fixture
def board():
    return BoardGeometry(
        "local",
        nets={name: NetInfo(name) for name in ("VCC", "GND")},
        stackup=[
            StackupLayer("F.Cu", 1, "copper", 35e-6, layer_id=1),
            StackupLayer("B.Cu", 2, "copper", 35e-6, layer_id=2),
        ],
        outline=BoardOutline(_rect(0, 0, 12, 10)),
        pads=[
            Pad("C3", "1", "VCC", "F.Cu", 2, 2, 0.6, 0.6),
            Pad("U5", "4", "VCC", "F.Cu", 8, 2, 0.6, 0.6),
            Pad("C3", "2", "GND", "F.Cu", 2, 6, 0.6, 0.6),
            Pad("U5", "5", "GND", "F.Cu", 8, 6, 0.6, 0.6),
        ],
        design_rules=BoardDesignRules(min_clearance_mm=0.15, min_trace_width_mm=0.2),
    )


def _plan(board, links=LINK, width=0.2, gap=None):
    out = plan_local_links(board, links, width_mm=width, clearance_mm=gap)
    json.dumps(out, allow_nan=False)
    if out["status"] == "candidate":
        assert len(out["lines"]) == len(links)
        assert _copper(board, {"lines": out["lines"]})
    else:
        assert out["lines"] == []
        assert out["reasons"]
    return out


def test_atomic_read_only_deterministic(board):
    before = deepcopy(board)
    result = _plan(board, BOTH)
    assert board == before
    assert result["lines"] == [
        {"net": net, "layer": "F.Cu", "width_mm": 0.2, "points_mm": [[2, y], [8, y]]}
        for net, y in (("VCC", 2), ("GND", 6))
    ]
    board.pads.reverse()
    assert _plan(board, BOTH) == result


def test_bends_and_angle_rule(board):
    board.pads[1] = replace(board.pads[1], y_mm=4)
    board.keepouts = [KeepoutRegion("*.Cu", _rect(2.9, 2.9, 0.2, 0.2))]
    assert _plan(board)["lines"][0]["points_mm"] == [[2, 2], [6, 2], [8, 4]]
    board.keepouts.append(KeepoutRegion("Top Layer", _rect(6.9, 2.9, 0.2, 0.2)))
    board.keepouts.append(KeepoutRegion("F.Cu", _rect(1.9, 3.9, 0.2, 0.2)))
    assert _plan(board)["lines"][0]["points_mm"] == [[2, 2], [8, 2], [8, 4]]
    board.design_rules = replace(board.design_rules, min_track_angle_deg=100)
    assert _plan(board)["status"] == "blocked"


def test_crossing_links_cannot_be_issued_separately(board):
    board.pads[2] = replace(board.pads[2], x_mm=5, y_mm=1)
    board.pads[3] = replace(board.pads[3], x_mm=5, y_mm=5)
    assert _plan(board)["status"] == _plan(board, BOTH[1:])["status"] == "candidate"
    assert _plan(board, BOTH)["reasons"] == ["link_to_link_clearance"]


def test_joint_search_changes_the_shortest_leg(board):
    board.pads[1] = replace(board.pads[1], y_mm=4)
    board.pads[2] = replace(board.pads[2], x_mm=5, y_mm=3)
    board.pads[3] = replace(board.pads[3], x_mm=5, y_mm=6)
    first = _plan(board)["lines"][0]
    joint = _plan(board, BOTH)["lines"]
    assert first != joint[0]
    assert LineString(joint[0]["points_mm"]).distance(LineString(joint[1]["points_mm"])) >= 0.35


def test_existing_trace_edge_contact_and_chain(board):
    board.traces = [TraceSegment("VCC", "Top Layer", (2, 2.35), (5, 2.35), 0.2)]
    assert _plan(board)["reasons"] == ["existing_endpoint_contact"]
    board.traces.append(TraceSegment("VCC", "F.Cu", (5, 2.35), (8, 2.35), 0.2))
    assert _plan(board)["status"] == "already_connected"
    assert _plan(board, BOTH)["status"] == "blocked"


def test_frozen_fill_respects_void_and_pour_request(board):
    ring = _rect(1, 1, 8, 3)
    board.pours = [PourRegion("p", "VCC", "F.Cu", ring)]
    assert _plan(board)["status"] == "candidate"
    board.polygons = [CopperPolygon("GND", "F.Cu", ring, (_rect(1.5, 1.5, 7, 1),))]
    assert _plan(board)["status"] == "candidate"
    board.polygons = [CopperPolygon("GND", "F.Cu", ring)]
    assert _plan(board)["reasons"] == ["fill"]
    board.polygons = [CopperPolygon("VCC", "F.Cu", ring)]
    assert _plan(board)["status"] == "already_connected"


def test_layer_and_keepout_type(board):
    ring = _rect(4, 1, 1, 2)
    board.keepouts = [
        KeepoutRegion("B.Cu", ring),
        KeepoutRegion("F.Cu", ring, prohibit_types=("COMPONENT",)),
    ]
    board.traces = [TraceSegment("GND", "B.Cu", (4, 1), (4, 4), 0.3)]
    assert _plan(board)["status"] == "candidate"
    board.keepouts.append(KeepoutRegion("Multi-Layer", ring, prohibit_types=("TRACK",)))
    assert _plan(board)["reasons"] == ["keepout"]


def test_true_pad_and_slot(board):
    copper = CopperPolygon("", "F.Cu", _rect(4, 1, 1, 1))
    board.pads.append(Pad("J1", "7", "", "F.Cu", 4, 3, 0.2, 0.2, copper_polygons=(copper,)))
    assert _plan(board)["reasons"] == ["pad"]
    board.pads[-1] = Pad(
        "", "", "", "B.Cu", 4, 3, 0.3, 0.3, 0.3, False, drill_outline_mm=_rect(4, 1, 0.3, 3)
    )
    assert _plan(board)["reasons"] == ["hole"]


def test_via_and_clearance_rules(board):
    board.vias = [Via("GND", 4, 2.5, 0.2, 0.4, "F.Cu", "B.Cu")]
    assert _plan(board)["status"] == "candidate"
    assert _plan(board, gap=0.25)["reasons"] == ["via"]
    board.design_rules = replace(board.design_rules, hole_clearance_mm=0.4)
    assert _plan(board)["reasons"] == ["hole"]
    board.vias.clear()
    board.traces = [TraceSegment("GND", "F.Cu", (4, 2.5), (6, 2.5), 0.2)]
    board.design_rules = replace(board.design_rules, track_to_track_mm=0.35)
    assert _plan(board, gap=0.01)["reasons"] == ["trace"]
    assert _plan(board, width=0.19)["reasons"] == ["minimum_trace_width"]
    board.traces.clear()
    board.pads.append(Pad("X", "1", "", "F.Cu", 4, 2.5, 0.6, 0.6))
    assert _plan(board, gap=0)["reasons"] == ["pad"]
    assert _plan(board, gap=0.01)["reasons"] == ["pad"]


def test_cutout_and_missing_outline(board):
    board.outline = replace(board.outline, cutouts_mm=(_rect(3, 2.3, 2, 1),))
    assert _plan(board)["reasons"] == ["board_edge"]
    board.outline = None
    assert _plan(board)["status"] == "unknown"


@pytest.mark.parametrize(
    "change",
    [
        {"is_placeholder": True},
        {"net": "GND"},
        {"layer": "B.Cu"},
        {"drill_mm": 0.2},
        {"copper_polygons": (CopperPolygon("VCC", "F.Cu", _rect(1, 1, 0.2, 0.2)),)},
    ],
)
def test_uncertain_endpoints(board, change):
    board.pads[0] = replace(board.pads[0], **change)
    assert _plan(board)["status"] in {"unknown", "blocked"}


def test_input_guards(board):
    for links in [[], [("missing.5", "U5.4")], LINK * 2, LINK * 3]:
        assert _plan(board, links)["status"] == "unknown"
    for width in (True, float("nan"), 0, -1):
        assert _plan(board, width=width)["status"] == "unknown"
    board.pads.append(board.pads[0])
    assert _plan(board)["status"] == "unknown"


def test_invalid_pad_outline_must_not_fall_back_to_bounding_box(board):
    invalid = CopperPolygon("VCC", "F.Cu", ((1, 1), (1, 2)))
    board.pads[0] = replace(board.pads[0], copper_polygons=(invalid,))
    assert _plan(board)["status"] == "unknown"


def test_copy_requires_registered_layer_and_net(board):
    board.stackup[0] = replace(board.stackup[0], layer_id=None)
    assert _plan(board)["reasons"] == ["unresolved_copper_layer"]
    board.stackup[0] = replace(board.stackup[0], layer_id=1)
    board.nets.clear()
    assert _plan(board)["reasons"] == ["unconfirmed_net"]


def _joint(board, groups, width=0.2, gap=None):
    out = plan_group_links(board, groups, width_mm=width, clearance_mm=gap)
    json.dumps(out, allow_nan=False)
    if out["status"] == "candidate":
        assert len(out["lines"]) == sum(map(len, groups))
        assert _copper(board, {"lines": out["lines"]})
    else:
        assert out["lines"] == [] and out["reasons"]
    return out


def test_joint_shared_ground_and_readback(board):
    board.pads.extend(
        [
            Pad("C4", "1", "VCC", "F.Cu", 10, 2, 0.6, 0.6),
            Pad("U5", "6", "VCC", "F.Cu", 10, 4, 0.6, 0.6),
            Pad("C4", "2", "GND", "F.Cu", 10, 6, 0.6, 0.6),
        ]
    )
    groups = [BOTH, [("C4.1", "U5.6"), ("U5.5", "C4.2")]]
    before = deepcopy(board)
    result = _joint(board, groups)
    assert result["status"] == "candidate"
    assert board == before
    board.pads.reverse()
    assert _joint(board, groups) == result
    assert _plan(board, [BOTH[1], groups[1][1]])["status"] == "unknown"
    for line in result["lines"]:
        for a, b in pairwise(line["points_mm"]):
            board.traces.append(
                TraceSegment(line["net"], line["layer"], tuple(a), tuple(b), line["width_mm"])
            )
    assert _joint(board, groups)["status"] == "already_connected"
    board.traces.pop()
    assert _joint(board, groups)["status"] == "blocked"


def test_joint_search_checks_across_groups(board):
    board.pads[1] = replace(board.pads[1], y_mm=4)
    board.pads[2] = replace(board.pads[2], x_mm=5, y_mm=3)
    board.pads[3] = replace(board.pads[3], x_mm=5, y_mm=6)
    result = _joint(board, [LINK, BOTH[1:]])
    assert result["lines"] == _plan(board, BOTH)["lines"]
    assert result["lines"][0] != _plan(board)["lines"][0]


@pytest.mark.parametrize("same_net", [True, False])
def test_joint_rejects_crossing_without_a_shared_endpoint(board, same_net):
    net = "VCC" if same_net else "GND"
    board.pads[2] = replace(board.pads[2], x_mm=5, y_mm=1, net=net)
    board.pads[3] = replace(board.pads[3], x_mm=5, y_mm=5, net=net)
    assert _joint(board, [LINK, BOTH[1:]])["reasons"] == ["link_to_link_clearance"]


def test_joint_shared_ground_cannot_reuse_a_stroke(board):
    # A narrow pad cannot contain the departure clearance for these branches.
    board.pads[3] = replace(board.pads[3], width_mm=0.2, height_mm=0.2)
    board.pads.append(Pad("C4", "2", "GND", "F.Cu", 8, 8, 0.6, 0.6))
    groups = [BOTH[1:], [("U5.5", "C4.2")]]
    assert _joint(board, groups)["reasons"] == ["link_to_link_clearance"]
    board.pads[3] = replace(board.pads[3], width_mm=1, height_mm=1)
    assert _joint(board, groups)["status"] == "candidate"
    assert _joint(board, groups, gap=0.6)["status"] == "blocked"
    # Both links remain individually legal, but every surviving route from
    # U5.5 to C4.2 now shares at least 2 mm of centerline with the C3.2 route.
    board.pads[-1] = replace(board.pads[-1], x_mm=4, y_mm=8)
    board.keepouts = [KeepoutRegion("F.Cu", _rect(5, 7.9, 0.2, 0.2))]
    assert all(_plan(board, group)["status"] == "candidate" for group in groups)
    assert _joint(board, groups)["reasons"] == ["link_to_link_clearance"]


def test_joint_requires_ground_identity_and_limits(board):
    board.pads.append(Pad("C4", "1", "VCC", "F.Cu", 10, 2, 0.6, 0.6))
    assert _joint(board, [LINK, [("U5.4", "C4.1")]])["reasons"] == ["unsupported_shared_endpoint"]
    assert _joint(board, [BOTH[1:], [("U5.5", "C4.1")]])["reasons"] == ["unconfirmed_net"]
    for groups in (
        [],
        [LINK] * 5,
        [LINK, []],
        [LINK * 3],
        [LINK, LINK],
        [LINK, [("U5.4", "C3.1")]],
        [LINK, [("A.1", "B.1")]],
        [BOTH[1:], [("U5.5", "A.1")], [("U5.5", "B.1")]],
    ):
        assert _joint(board, groups)["status"] == "unknown"
    board.outline = None
    assert _joint(board, [LINK, BOTH[1:]])["status"] == "unknown"
