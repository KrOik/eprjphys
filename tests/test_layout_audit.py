"""Geometry and regression checks with synthetic, non-benchmark circuitry."""

from dataclasses import replace

import pytest
import shapely as sh

from eprjphys.core.ir import (
    BoardGeometry,
    Component,
    CopperPolygon,
    Pad,
    StackupLayer,
    TraceSegment,
)
from eprjphys.solvers.layout_audit import _branch, audit, compare, fab_bodies
from eprjphys.solvers.layout_model import LayoutContext


def fixture():
    board = BoardGeometry(
        "instrument",
        stackup=[
            StackupLayer(name, i, "copper", 35e-6)
            for i, name in enumerate(("top", "inner", "bottom"))
        ],
    )
    board.components = [
        Component("U2", "a", "top", 0, 0, pin_functions={"1": "VREF"}),
        Component("C3", "b", "top", 6, 0, value="1n"),
        Component("C9", "c", "top", 3, 3, value="10n"),
        Component("L9", "d", "top", 3, 1, value="1uH"),
    ]
    board.pads = [
        Pad(ref, "1", net, "top", x, y, 0.5, 0.5)
        for ref, net, x, y in [
            ("U2", "anon", 0, 0),
            ("C3", "anon", 6, 0),
            ("C9", "anon", 3, 3),
            ("L9", "drive", 8, 2),
        ]
    ]
    board.pads.append(Pad("C3", "2", "GND", "top", 6, 1, 0.5, 0.5))
    board.pads.append(Pad("C9", "2", "GND", "top", 4, 3, 0.5, 0.5))
    board.pads.append(Pad("L9", "2", "out", "top", 9, 2, 0.5, 0.5))
    board.pads.append(Pad("U2", "2", "GND", "top", 0, 1, 0.5, 0.5))
    board.traces = [
        TraceSegment("anon", "top", (0, 0), (6, 0), 0.4),
        TraceSegment("anon", "top", (3, 0), (3, 3), 0.4),
    ]
    return board


def test_rotated_stroked_fabrication_outline(tmp_path):
    pcb = tmp_path / "sample.kicad_pcb"
    pcb.write_text("""(kicad_pcb
        (footprint "part" (layer "B.Cu") (at 13 7 90) (property "Reference" "T4")
         (fp_rect (start -2 -1) (end 2 1) (layer "B.Fab") (stroke (width 0.2)))
         (fp_rect (start -9 -9) (end 9 9) (layer "B.SilkS")))
        (footprint "open" (layer "F.Cu") (at 1 2) (property "Reference" "U4")
         (fp_line (start 0 0) (end 1 1) (layer "F.Fab"))))""")
    bodies = fab_bodies(pcb)
    assert set(bodies) == {"T4"}
    assert bodies["T4"].bounds == pytest.approx((11.9, -9.1, 14.1, -4.9))


def test_pin_semantics_and_split_tee_centerlines():
    board = fixture()
    result = audit(board)
    assert {(r["end"], r["trace_centerline_mm"]) for r in result["links"]} == {
        ("C3.1", 6.0),
        ("C9.1", 6.0),
    }
    assert "missing_body/L9" in result["unknown"]
    metal, complete = _branch(LayoutContext(board), board.pads[2])
    assert complete and metal["top"].bounds[0] > 2.5


def test_edge_overlap_and_shield_void():
    b = fixture()
    body = {"L9": sh.box(1, 0.17, 2, 1)}
    result = audit(b, bodies=body)
    assert result["overlaps"][0]["area_mm2"] == pytest.approx(0.03)
    assert result["findings"] == ["projection/signal:anon/L9/top"]
    b.traces = [replace(t, layer="bottom") for t in b.traces]
    b.pads = [replace(p, layer="bottom") if p.net == "anon" else p for p in b.pads]
    b.polygons = [CopperPolygon("GND", "inner", ((0, 0), (5, 0), (5, 2), (0, 2)))]
    result = audit(b, bodies=body)
    assert result["overlaps"][0]["shield"] == "inner"
    assert not result["findings"]
    b.polygons[0] = replace(
        b.polygons[0], holes_mm=(((1.4, 0.1), (1.5, 0.1), (1.5, 0.3), (1.4, 0.3)),)
    )
    assert audit(b, bodies=body)["overlaps"][0]["shield"] is None


def test_unrouted_is_not_an_improvement():
    b = fixture()
    baseline = audit(b)
    b.traces.pop()
    updated = audit(b, baseline=baseline)
    assert "unrouted/VREF/U2.1/C9.1" in updated["unknown"]
    assert updated["comparison"]["decision"] == "incomplete"
    with pytest.raises(ValueError, match="incompatible"):
        audit(b, rise_c=30, baseline=baseline)


def test_pareto_conflicts_and_direction():
    base = audit(fixture(), bodies={"L9": sh.box(10, 10, 11, 11)})
    base["metrics"] = {"length/a": 4, "margin/b": 2, "clearance/c": 0.3}

    def decision(**metrics):
        after = dict(base, metrics={**base["metrics"], **metrics})
        return compare(base, after)["decision"]

    assert decision(**{"length/a": 3, "margin/b": 2.5}) == "prefer_candidate"
    assert decision(**{"length/a": 3, "clearance/c": 0.2}) == "review_tradeoff"
    assert decision(**{"margin/b": 1}) == "keep_baseline"
    assert decision() == "equivalent"


def test_rotation_is_not_a_netlist_change():
    b = fixture()
    b.pads[0] = replace(b.pads[0], width_mm=0.7)
    baseline = audit(b)
    b.pads[0] = replace(b.pads[0], width_mm=0.5000000000000001, height_mm=0.7)
    assert audit(b, baseline=baseline)["comparison"]
    b.pads[0] = replace(b.pads[0], net="changed")
    with pytest.raises(ValueError, match="incompatible"):
        audit(b, baseline=baseline)
