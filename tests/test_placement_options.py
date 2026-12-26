import json
from copy import deepcopy
from dataclasses import replace

import pytest

from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    KeepoutRegion,
    Pad,
    TraceSegment,
)
from eprjphys.services.layout_tools import read_placement_metadata
from eprjphys.solvers.placement_options import analyze_placement_options


def _board():
    return BoardGeometry(
        "turn",
        components=[
            Component("R1", "r", "F.Cu", 0, 0, 30),
            Component("U1", "u", "F.Cu", 0, 5),
        ],
        pads=[
            Pad("R1", "1", "a", "F.Cu", -1, 0, 0.4, 0.4),
            Pad("R1", "2", "b", "F.Cu", 1, 0, 0.4, 0.4),
            Pad("U1", "1", "a", "F.Cu", 4, 5, 0.4, 0.4),
            Pad("U1", "2", "b", "F.Cu", -4, 5, 0.4, 0.4),
        ],
        outline=BoardOutline(((-10, -10), (10, -10), (10, 10), (-10, 10))),
    )


def test_fixed_anchor_ranking_read_only():
    board = _board()
    original = deepcopy(board)
    result = analyze_placement_options(board, ref="R1")
    assert board == original
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    assert result["status"] == "review"
    assert result["locked"] is None and "lock_state" in result["unknowns"]
    assert result["suggested_rotate_deg"] == 180
    before, quarter, best, last = result["options"]
    assert [v["angle_deg"] for v in result["options"]] == [30, 120, 210, 300]
    assert before["crossings"] == 1 and best["crossings"] == 0
    assert before["backtrack_mm"] == 4 and best["backtrack_mm"] == 0
    assert before["length_mm"] > best["length_mm"]
    assert [link["facing"] for link in best["links"]] == ["toward", "toward"]
    assert quarter["pads"]["R1.1"] == [0, -1]
    assert last["pads"]["R1.1"] == [0, 1]


def test_ambiguous_net_requires_intent_even_with_unresolved_peer():
    board = _board()
    board.pads.append(Pad("J1", "1", "a", "F.Cu", -2, 0, 0.4, 0.4, is_placeholder=True))
    result = analyze_placement_options(board, ref="R1")
    assert result["status"] == "unresolved"
    assert result["suggested_rotate_deg"] is None
    assert result["endpoints"][0]["status"] == "ambiguous"
    assert result["endpoints"][0]["candidate_count"] == 2
    explicit = [dict(from_pad="R1.1", to_pad="U1.1")]
    resolved = analyze_placement_options(board, ref="R1", pairs=explicit)
    assert resolved["suggested_rotate_deg"] == 180
    assert [e["status"] for e in resolved["endpoints"]] == ["explicit", "unique"]
    for start, end in [("U1.1", "R1.1"), ("R1.1", "R1.2"), ("R1.1", "U1.2"), ("R1.1", "J1.1")]:
        with pytest.raises(ValueError):
            analyze_placement_options(board, ref="R1", pairs=[dict(from_pad=start, to_pad=end)])


def test_lock_outline_and_routed_copper():
    board = _board()
    board.outline = None
    result = analyze_placement_options(board, ref="R1", placement={"R1": {"locked": True}})
    assert "board_outline" in result["unknowns"]
    assert result["status"] == "blocked" and result["suggested_rotate_deg"] is None
    assert all("locked" in row["blockers"] for row in result["options"][1:])
    board.traces.append(TraceSegment("a", "F.Cu", (-1, 0), (-3, 0), 0.2))
    routed = analyze_placement_options(board, ref="R1")
    assert routed["suggested_rotate_deg"] == 0
    flip = routed["options"][2]
    assert flip["lost_contacts"][0]["kind"] == "track"
    assert flip["copper_flags"]["items"][0]["pad"] == "R1.2"
    assert set(flip["blockers"]) == {"lost_contact", "copper_conflict"}


def test_body_side_edge_and_gap():
    board = _board()
    board.outline = BoardOutline(((-10, -0.8), (10, -0.8), (10, 10), (-10, 10)))
    board.components.append(Component("D1", "d", "F.Cu", 0, 1))
    board.pads.append(Pad("D1", "1", "d", "F.Cu", 0, 1, 0.4, 0.4))
    row = analyze_placement_options(board, ref="R1")["options"][1]
    assert {"hull_overlap", "overhang", "copper_conflict"} <= set(row["blockers"])
    board.components[-1] = replace(board.components[-1], layer="B.Cu")
    board.pads[-1] = replace(board.pads[-1], layer="B.Cu")
    row = analyze_placement_options(board, ref="R1")["options"][1]
    assert row["blockers"] == ["overhang"]
    assert (
        "edge_gap"
        in analyze_placement_options(board, ref="R1", gap_mm=0.7)["options"][0]["blockers"]
    )


@pytest.mark.parametrize(
    ("kind", "body", "tracks"),
    [
        ("COPPER", False, False),
        ("FILL", False, False),
        ("TRACK", False, True),
        ("TRACKS", False, True),
        ("COMPONENT", True, False),
        ("FOOTPRINTS", True, False),
    ],
)
def test_keepout_intersection_depends_on_prohibited_object(kind, body, tracks):
    board = _board()
    bounds = ((-2, -2), (2, -2), (2, 2), (-2, 2))
    rule = KeepoutRegion("F.Cu", bounds, prohibit_types=(kind,))
    board.keepouts = [rule]
    assert rule.blocks_tracks == tracks
    report = analyze_placement_options(board, ref="R1")
    for option in report["options"]:
        assert option["keepouts"]["count"] == 1
        assert ("keepout" in option["blockers"]) == body


def test_selected_pcb_lock_and_pose(tmp_path):
    path = tmp_path / "two.epru"
    rows = []
    for name, locked in [("first", False), ("second", True)]:
        rows.extend(
            [
                ({"type": "DOCHEAD"}, {"docType": "PCB", "uuid": name}),
                ({"type": "COMPONENT", "id": "r"}, {"x": 0, "y": 0, "angle": 30, "locked": locked}),
            ]
        )
    path.write_text(
        "".join(f"{json.dumps(h)}||{json.dumps(b)}|\n" for h, b in rows), encoding="utf8"
    )
    board = _board()
    with pytest.raises(ValueError, match="pcb_index"):
        read_placement_metadata(path, board)
    assert read_placement_metadata(path, board, pcb_index=1)["R1"]["locked"] is False
    assert read_placement_metadata(path, board, pcb_index=2)["R1"]["locked"] is True
    board.components[0] = replace(board.components[0], x_mm=1)
    with pytest.raises(ValueError, match="differs"):
        read_placement_metadata(path, board, pcb_index=1)


def test_compare_at_target_center_without_self_collision():
    board = _board()
    board.outline = BoardOutline(((-10, 1), (10, 1), (10, 10), (-10, 10)))
    assert analyze_placement_options(board, ref="R1")["status"] == "blocked"
    shifted = analyze_placement_options(board, ref="R1", center_mm=(1, 3))
    assert shifted["saved_center_xy_mm"] == [0, 0]
    assert shifted["center_xy_mm"] == [1, 3]
    assert shifted["suggested_rotate_deg"] == 180
    assert shifted["options"][1]["pads"]["R1.1"] == [1, 2]
    locked = analyze_placement_options(
        board, ref="R1", center_mm=[1, 3], placement={"R1": {"locked": True}}
    )
    assert all("locked" in row["blockers"] for row in locked["options"])
    board.outline = None
    close = analyze_placement_options(board, ref="R1", center_mm=[0.05, 0])
    assert all(not row["blockers"] for row in close["options"])
    for bad in [[float("nan"), 0], [True, 0], [1], "00"]:
        with pytest.raises(ValueError, match="center_mm"):
            analyze_placement_options(board, ref="R1", center_mm=bad)
