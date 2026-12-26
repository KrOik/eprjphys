import json
import math
from copy import deepcopy

import pytest

from eprjphys.core.ir import (
    BoardGeometry,
    Component,
    CopperPolygon,
    Pad,
    PourRegion,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.solvers.route_style import analyze_route_style


def line(a, b, net="SIG", layer="Top", width=0.1, **kwargs):
    return TraceSegment(net, layer, a, b, width, **kwargs)


def items(report, kind):
    return [row for row in report["findings"] if row["kind"] == kind]


def test_lengths_thresholds_priority_and_maximum_do_not_change_totals():
    board = BoardGeometry(
        "style",
        traces=[
            line((0, 0), (0.25, 0)),
            line((0.25, 0), (0.25, 0.5)),
            line((0.25, 0.5), (3.25, 3.5)),
            line((3.25, 3.5), (5.25, 4.5)),
            line((0.25, 0), (0, 0)),
        ],
    )
    original = deepcopy(board)
    report = analyze_route_style(board)
    assert report["metrics"]["by_kind"] == dict(
        fragment=1,
        right_angle=1,
        off_grid_angle=1,
        long_diagonal=1,
        duplicate=1,
        dangling_end=2,
        under_passive=0,
        t_junction=0,
        acute_corner=0,
    )
    assert report["metrics"]["line_length_mm"] == pytest.approx(1 + math.sqrt(18) + math.sqrt(5))
    assert report["metrics"]["line_count"] == 5
    assert items(report, "duplicate")[0]["trace_indices"] == [0, 4]
    assert items(report, "right_angle")[0]["xy_mm"] == [0.25, 0]
    assert report["findings"][0]["severity"] == "review"
    assert not report["truncated"]
    assert all(
        f["suggestion"] and f["net"] == "SIG" and f["layer"] == "Top" for f in report["findings"]
    )
    for limit in (0, 1, 3):
        partial = analyze_route_style(board, limit=limit)
        assert partial["metrics"] == report["metrics"]
        assert partial["findings"] == report["findings"][:limit]
        assert partial["truncated"] and partial["omitted_count"] == 7 - limit
    custom = analyze_route_style(board, fragment_mm=0.25, diagonal_mm=5)
    assert not items(custom, "fragment") and not items(custom, "long_diagonal")
    assert original == board
    json.dumps(report, allow_nan=False)


def test_separate_nets_layers_and_acute_corner():
    board = BoardGeometry(
        "corners",
        traces=[
            line((1, 0), (0, 0)),
            line((1, 1), (0, 0)),
            line((0, 0), (1, 0), layer="Bottom"),
            line((0, 0), (1, 0), net="OTHER"),
            line((0, 0), (0, 1), net=""),
        ],
    )
    result = analyze_route_style(board)
    assert result["metrics"]["net_count"] == 2
    assert result["coverage"]["unassigned_lines"] == 1
    assert items(result, "acute_corner")[0]["angle_deg"] == 45
    assert len(items(result, "dangling_end")) == 6
    assert not items(result, "duplicate") and not items(result, "t_junction")


@pytest.mark.parametrize("split", [True, False])
def test_split_or_unsplit_trunk_is_one_branch_not_two_bends(split):
    trunk = [line((-1, 0), (0, 0)), line((0, 0), (1, 0))] if split else [line((-1, 0), (1, 0))]
    board = BoardGeometry("branch", traces=[*trunk, line((0, 0), (0, 1))])
    report = analyze_route_style(board)
    assert len(items(report, "t_junction")) == 1
    assert items(report, "t_junction")[0]["trace_indices"] == list(range(len(board.traces)))
    assert not items(report, "right_angle")
    assert len(items(report, "dangling_end")) == 3


def test_tip_can_touch_trunk_copper_without_meeting_axis():
    board = BoardGeometry(
        "width", traces=[line((-2, 0), (2, 0), width=0.6), line((0, 0.32), (0, 1))]
    )
    assert len(items(analyze_route_style(board), "dangling_end")) == 3


def test_arc_length_strokes_and_degenerate_input():
    board = BoardGeometry(
        "arc",
        traces=[
            line((0, 0), (1, 0)),
            line((1, 0), (1.1, 0.02), is_arc=True, arc_length_mm=0.105, editable=False),
            line((-0.1, 0.03), (0, 0), editable=False),
            line((2, 2), (2, 2)),
            line((1, 0), (math.nan, 1)),
        ],
    )
    report = analyze_route_style(board)
    assert report["coverage"]["skipped_invalid"] == 2
    assert report["metrics"]["line_length_mm"] == 1
    assert report["metrics"]["arc_length_mm"] == 0.105
    assert report["findings"] == []
    json.dumps(report, allow_nan=False)


def test_conductive_contacts_and_blind_via_span():
    stack = [
        StackupLayer(name, i, "copper", 35e-6)
        for i, name in enumerate(("Top", "In1", "In2", "Bottom"))
    ]
    board = BoardGeometry(
        "contacts",
        stackup=stack,
        traces=[line((0, 0), (2, 0), layer=layer.name) for layer in stack],
        pads=[
            Pad("U1", "1", "SIG", "Top", 0, 0, 0.6, 0.6, drill_mm=0.2),
            Pad("U1", "2", "SIG", "Bottom", 2, 0, 1, 1, is_placeholder=True),
            Pad("U1", "3", "OTHER", "Bottom", 2, 0, 1, 1),
        ],
        vias=[Via("SIG", 2.2, 0, 0.2, 0.45, "In2", "Top")],
    )
    report = analyze_route_style(board)
    assert report["metrics"]["via_count"] == 1
    assert [(row["layer"], row["xy_mm"]) for row in report["findings"]] == [("Bottom", [2, 0])]


def test_fill_respects_holes_and_unrealized_pour_boundaries():
    outline = ((-1, -1), (4, -1), (4, 1), (-1, 1))
    hole = ((1, -0.5), (3, -0.5), (3, 0.5), (1, 0.5))
    board = BoardGeometry(
        "copper",
        traces=[line((0, 0), (2, 0))],
        pours=[PourRegion("zone", "SIG", "Top", outline)],
        polygons=[CopperPolygon("SIG", "Top", outline, (hole,))],
    )
    report = analyze_route_style(board)
    assert [row["xy_mm"] for row in report["findings"]] == [[2, 0]]


def test_rotated_passive_gap_requires_foreign_net_same_side_and_fitted():
    board = BoardGeometry(
        "gap",
        traces=[
            line((-1, 0), (1, 0)),
            line((-1, 0), (1, 0), net="GND"),
            line((-1, 0), (1, 0), layer="Bottom"),
            line((-1, 0.7), (1, 0.7)),
        ],
        pads=[
            Pad("R1", "1", "GND", "Top", 0, -1, 0.6, 0.6),
            Pad("R1", "2", "VDD", "Top", 0, 1, 0.6, 0.6),
        ],
    )
    crossings = items(analyze_route_style(board), "under_passive")
    assert [(x["refdes"], x["trace_indices"], x["xy_mm"]) for x in crossings] == [
        ("R1", [0], [0, 0])
    ]
    board.components.append(Component("R1", "r", "Top", 0, 0, dnp=True))
    assert not items(analyze_route_style(board), "under_passive")


@pytest.mark.parametrize("args", [{"limit": -1}, {"diagonal_mm": math.nan}, {"fragment_mm": 0}])
def test_invalid_controls(args):
    with pytest.raises(ValueError):
        analyze_route_style(BoardGeometry("empty"), **args)


def test_custom_pad_uses_copper_instead_of_its_bounding_box():
    land = CopperPolygon("SIG", "Top", ((0, 0), (1, 0), (0, 1)))
    pad = Pad("J1", "1", "SIG", "Top", 0.5, 0.5, 1, 1, copper_polygons=(land,))
    board = BoardGeometry("land", pads=[pad], traces=[line((0.1, 0.1), (0.9, 0.9))])
    report = analyze_route_style(board)
    assert [finding["xy_mm"] for finding in report["findings"]] == [[0.9, 0.9]]


def test_unassigned_contact_is_not_evidence_of_foreign_net():
    board = BoardGeometry(
        "unknown",
        traces=[line((-1, 0), (1, 0), net="")],
        pads=[
            Pad("C1", "1", "GND", "Top", 0, -1, 0.6, 0.6),
            Pad("C1", "2", "VDD", "Top", 0, 1, 0.6, 0.6),
        ],
    )
    assert analyze_route_style(board)["findings"] == []
