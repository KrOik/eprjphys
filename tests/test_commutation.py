"""Switching-loop trials use arbitrary references, geometries and nets."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
import shapely as sh

from eprjphys.core.ir import BoardGeometry, BoardOutline, KeepoutRegion, Pad
from eprjphys.solvers.assembly_check import check_assembly, read_root
from eprjphys.solvers.commutation import _leg, _trials, optimize
from eprjphys.solvers.layout_gate import _issues


def setup_parts():
    a = Pad("X", "out", "pulse", "F.Cu", 0, 0, 1, 1)
    b = replace(a, refdes="Y", x_mm=9)
    board = BoardGeometry(
        "lab", pads=[a, b], outline=BoardOutline(((-12, -12), (12, -12), (12, 12), (-12, 12)))
    )
    placements = {
        p.refdes: dict(
            anchor=(p.x_mm, 0),
            angle=0,
            locked=p is a,
            shapes={("F", k): sh.box(p.x_mm - 1, -1, p.x_mm + 1, 1) for k in ["fab", "courtyard"]},
        )
        for p in (a, b)
    }
    return board, placements, a, b


@pytest.mark.parametrize(
    ("value", "state"), [(9, "pass"), (10.8, "pass"), (10.81, "blocked"), (None, "unchecked")]
)
def test_detour_budget_and_missing_route(value, state):
    _, _, a, b = setup_parts()
    atlas = SimpleNamespace(
        route_exact=lambda *_: SimpleNamespace(length=value, hops=0) if value else None
    )
    assert _leg(atlas, "switch", a, b)["status"] == state
    assert _leg(atlas, "switch", a, replace(b, layer="B.Cu"))["status"] == "unchecked"


def test_trials_enforce_locks_keepouts_and_board():
    board, places, a, b = setup_parts()
    board.keepouts = [
        KeepoutRegion(
            "F.Cu", ((0, -12), (12, -12), (12, 12), (0, 12)), prohibit_types=("FOOTPRINTS",)
        )
    ]
    result = _trials(board, places, a, b, None, {})
    assert result["candidates"] and result["conflicts"][0]["locked"]
    for row in result["candidates"]:
        assert row["x_mm"] < -1 and row["dominant"]
        assert max(abs(row["x_mm"]), abs(row["y_mm"])) <= 11
    places["Y"]["locked"] = True
    assert not _trials(board, places, a, b, None, {})["candidates"]


def test_shorter_gap_cannot_hide_longer_return():
    board, places, a, b = setup_parts()
    # The second terminal already points toward its peer. No rotation
    # can recover the distance lost by moving the first terminal inward.
    peer = (replace(b, x_mm=10), replace(a, x_mm=11))
    result = _trials(board, places, a, b, peer, {})
    assert result["candidates"] and not any(c["dominant"] for c in result["candidates"])


def test_three_legs_and_nonwaivable_spacing():
    board, places, a, b = setup_parts()
    x = replace(a, pin="s", net="supply", y_mm=1)
    y = replace(x, refdes="Z", y_mm=2)
    p = replace(b, pin="g", net="ret", y_mm=1)
    q = replace(y, pin="g", net="ret", y_mm=3)
    stage = SimpleNamespace(ref="X", high_side="X", src="supply", ground_in="ret")
    ctx = SimpleNamespace(
        board=board,
        stages={"X": stage},
        pads_for=lambda ref, net: [p if ref == "Y" else q],
        copper=SimpleNamespace(
            route_exact=lambda u, v: SimpleNamespace(
                hops=0, length=sh.Point(u.x_mm, u.y_mm).distance(sh.Point(v.x_mm, v.y_mm))
            )
        ),
    )
    pairs = {("commutation", "X.out", "Y.out"): (a, b), ("input_bypass", "X.s", "Z.s"): (x, y)}
    loop = optimize(ctx, pairs, places, {})["loops"][0]
    assert loop["complete"] and len(loop["legs"]) == 3
    assert loop["legs"][0]["avoidable_spacing"] and loop["legs"][0]["status"] == "blocked"
    empty = dict(unknown=[], findings=[])
    issues = list(
        _issues(
            dict(
                assembly=empty,
                copper_loops=empty,
                native_drc={"failure": "mock"},
                ampacity=None,
                functional_findings=["critical_loop/switch/X.out/Y.out"],
                functional_unknown=[],
            )
        )
    )
    assert ("layout", "blocked", "critical_loop/switch/X.out/Y.out") in issues


def test_native_lock_and_back_face_anchor(tmp_path):
    board = tmp_path / "sample.kicad_pcb"
    board.write_text("""(kicad_pcb (footprint "pkg" (layer "B.Cu") (locked yes) (at 12 7 90)
        (property "Reference" "Y") (fp_rect (start -1 -2) (end 1 2) (layer "B.Fab"))
        (fp_rect (start -2 -3) (end 2 3) (layer "B.CrtYd"))))""")
    places = {}
    check_assembly(read_root(board), placement=places)
    assert places["Y"]["locked"] and places["Y"]["anchor"] == (12, -7)
    assert places["Y"]["shapes"]["B", "courtyard"].bounds == pytest.approx((9, -9, 15, -5))
