"""Layer evidence for plated terminals in the native anchor router."""

from dataclasses import replace

import pytest

from eprjphys.core.ir import BoardGeometry, BoardOutline, CopperPolygon, NetInfo, Pad, StackupLayer
from eprjphys.patching.anchor_router import (
    AnchorNode,
    AnchorRouteConfig,
    SpanConstraint,
    SpanSpec,
    plan_anchor_routes,
)


@pytest.fixture
def board():
    return BoardGeometry(
        "plated",
        outline=BoardOutline(((0, 0), (40, 0), (40, 30), (0, 30))),
        stackup=[
            StackupLayer("Top Layer", 0, "copper", 35e-6, layer_id=1),
            StackupLayer("FR4", 1, "dielectric", 0.0002, permittivity=4.2),
            StackupLayer("Bottom Layer", 2, "copper", 35e-6, layer_id=2),
        ],
        pads=[
            Pad("U1", str(i), net, "Top Layer", 5, y, 0.5, 0.5)
            for i, net, y in [(1, "A", 12), (2, "B", 14)]
        ]
        + [
            Pad("J1", str(i), net, "Multi-Layer", 30, y, 1.4, 1.4, 0.8)
            for i, net, y in [(1, "A", 12), (2, "B", 14)]
        ],
        nets={net: NetInfo(net) for net in ("A", "B")},
    )


def _plan(board, *, pair=False, reverse=False, pair_name="LAN", anchor=None):
    a, b = ("U1.1,U1.2", "J1.1,J1.2") if pair else ("U1.1", "J1.1")
    if reverse:
        a, b = b, a
    span = SpanSpec(
        "link",
        start_endpoint=a,
        end_endpoint=b,
        via_anchors=(anchor.node_id,) if anchor else (),
        pair=pair_name if pair else None,
        nets=("A", "B") if pair else ("A",),
        constraints=SpanConstraint(tune_allowed=False, lock=False, width_mm=0.2),
    )
    plan = plan_anchor_routes(
        board, AnchorRouteConfig(spans=(span,), anchors=(anchor,) if anchor else (), style="45deg")
    )
    assert not plan.spans[0].tune_allowed and not plan.spans[0].lock
    assert plan.spans[0].layer != "Multi-Layer"
    if plan.status == "blocked":
        assert not plan.patches and not plan.rule_check_passed
    return plan


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("layer", ["Top Layer", "Bottom Layer"])
def test_plated_endpoint_follows_opposite_pad(board, reverse, layer):
    board.pads[0] = replace(board.pads[0], layer=layer)
    plan = _plan(board, reverse=reverse)
    assert plan.status == "planned" and plan.spans[0].layer == layer
    (patch,) = plan.patches
    assert all(t["layer"] == layer for t in patch.to_compact_dict()["params"]["tracks_mm"])


@pytest.mark.parametrize("reverse", [True, False])
def test_pair_lands_on_one_real_layer(board, reverse):
    plan = _plan(board, pair=True, reverse=reverse)
    # An independent impedance gate may still reject a route.
    assert plan.spans[0].status == "routed" and plan.spans[0].layer == "Top Layer"
    board.pads[3] = replace(board.pads[3], plated=False)
    invalid = _plan(board, pair=True, reverse=reverse)
    assert invalid.status == "blocked" and "J1.2" in invalid.blocked_reason


@pytest.mark.parametrize(
    "change",
    [
        dict(plated=False),
        dict(drill_mm=0),
        dict(is_placeholder=True),
        dict(width_mm=0.7),
        dict(drill_outline_mm=((3, 3), (4, 3), (4, 4), (3, 4))),
        dict(
            copper_polygons=(
                CopperPolygon("A", "Bottom Layer", ((29, 11), (31, 11), (31, 13), (29, 13))),
            )
        ),
        dict(
            copper_polygons=(
                CopperPolygon("A", "Multi-Layer", ((29, 11), (30, 11), (30, 13), (29, 13))),
            )
        ),
    ],
)
def test_through_hole_requires_plating_and_real_land(board, change):
    board.pads[2] = replace(board.pads[2], **change)
    assert _plan(board).status == "blocked"


def test_ambiguous_terminals_need_real_anchor(board):
    board.pads[0] = replace(board.pads[0], layer="*.Cu", width_mm=1.5, height_mm=1.5, drill_mm=0.7)
    assert _plan(board).status == "blocked"
    assert _plan(board, anchor=AnchorNode("M", 16, 12, "Multi-Layer")).status == "blocked"
    plan = _plan(board, anchor=AnchorNode("M", 16, 12, "Bottom Layer"))
    assert plan.status == "planned" and plan.spans[0].layer == "Bottom Layer"


def test_missing_stack_or_duplicate_pad(board):
    board.pads.append(board.pads[2])
    assert _plan(board).status == "blocked"
    board.pads.pop()
    board.stackup.clear()
    assert _plan(board).status == "blocked"


def test_unrecognized_pair_does_not_become_bus(board):
    plan = _plan(board, pair=True, pair_name=None)
    assert plan.status == "blocked" and "--pair" in plan.blocked_reason
