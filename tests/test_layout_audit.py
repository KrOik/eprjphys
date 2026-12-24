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


def test_audit_forwards_high_current_path_nets_to_route_quality(monkeypatch):
    from eprjphys.solvers import route_quality

    seen = {}
    orig = route_quality.evaluate

    def spy(ctx, *args, power_nets=None, **kwargs):
        seen["power_nets"] = set(power_nets or ())
        if "power_nets" in __import__("inspect").signature(orig).parameters:
            return orig(ctx, *args, power_nets=power_nets, **kwargs)
        return orig(ctx, *args, **kwargs)

    monkeypatch.setattr(route_quality, "evaluate", spy)
    b = fixture()
    b.pads.extend(
        [
            Pad("J1", "1", "RAIL_A", "top", 0, 6, 1.5, 1.5),
            Pad("J2", "1", "RAIL_A", "top", 5, 6, 1.5, 1.5),
            Pad("J1", "2", "SIG_S", "top", 0, 8, 0.5, 0.5),
            Pad("J2", "2", "SIG_S", "top", 5, 8, 0.5, 0.5),
        ]
    )
    b.traces.extend(
        [
            TraceSegment("RAIL_A", "top", (0, 6), (5, 6), 1.0),
            TraceSegment("SIG_S", "top", (0, 8), (5, 8), 0.2),
        ]
    )
    res = audit(b, paths=[("J1.1", "J2.1", 2.5), ("J1.2", "J2.2", 0.4)])
    assert seen["power_nets"] == {"RAIL_A"}
    assert "decap_escape" in res


def test_ampacity_span_metric_and_compare_direction():
    bodies = {"L9": sh.box(10, 10, 11, 11)}

    def make_board(x2):
        b = fixture()
        b.pads.extend(
            [
                Pad("J10", "1", "BUS_A", "top", 0.0, 8.0, 2.0, 2.0),
                Pad("J11", "1", "BUS_A", "top", x2, 8.0, 2.0, 2.0),
            ]
        )
        b.traces.append(TraceSegment("BUS_A", "top", (0.0, 8.0), (x2, 8.0), 2.0))
        return b

    key = "ampacity_span/J10.1->J11.1"
    base = audit(make_board(8.0), bodies=bodies, paths=[("J10.1", "J11.1", 2.0)])
    assert base["metrics"][key] == pytest.approx(6.0, abs=1e-3)
    assert not base["findings"]
    assert not base["unknown"]

    # Stretching high-current series spacing is flagged as a metric regression without hard blocks.
    stretched = audit(
        make_board(12.0), bodies=bodies, paths=[("J10.1", "J11.1", 2.0)], baseline=base
    )
    assert stretched["metrics"][key] == pytest.approx(10.0, abs=1e-3)
    assert not stretched["findings"]
    assert stretched["comparison"]["decision"] == "keep_baseline"
    assert {"metric": key, "before": 6.0, "after": 10.0} in stretched["comparison"]["regressed"]
    assert not stretched["comparison"]["improved"]

    # Shortening high-current series spacing is detected as an improvement.
    compact = audit(
        make_board(5.0), bodies=bodies, paths=[("J10.1", "J11.1", 2.0)], baseline=base
    )
    assert compact["metrics"][key] == pytest.approx(3.0, abs=1e-3)
    assert not compact["findings"]
    assert compact["comparison"]["decision"] == "prefer_candidate"
    assert {"metric": key, "before": 6.0, "after": 3.0} in compact["comparison"]["improved"]
    assert not compact["comparison"]["regressed"]


def test_diff_geometry_scope_isolation_on_power_isolation_and_bga_decap_boards():
    stackup = [
        StackupLayer("F.Cu", 0, "copper", 35e-6),
        StackupLayer("In1.Cu", 1, "copper", 35e-6),
        StackupLayer("B.Cu", 2, "copper", 35e-6),
    ]

    # 1) Pure high-current power board with 90-deg corners and BAT+/BAT- polar rails
    pwr_board = BoardGeometry("high_current_pwr", stackup=stackup)
    pwr_board.components = [
        Component("J1", "conn", "F.Cu", 0, 0),
        Component("J2", "conn", "F.Cu", 12, 4),
    ]
    pwr_board.pads = [
        Pad("J1", "1", "BAT+", "F.Cu", 0, 0, 2.0, 2.0),
        Pad("J1", "2", "BAT-", "F.Cu", 0, 3, 2.0, 2.0),
        Pad("J2", "1", "BAT+", "F.Cu", 12, 4, 2.0, 2.0),
        Pad("J2", "2", "BAT-", "F.Cu", 12, 7, 2.0, 2.0),
    ]
    # Deliberate 90-deg corners on power traces -> MUST NOT trigger diff_geometry!
    pwr_board.traces = [
        TraceSegment("BAT+", "F.Cu", (0, 0), (12, 0), 2.0),
        TraceSegment("BAT+", "F.Cu", (12, 0), (12, 4), 2.0),
        TraceSegment("BAT-", "F.Cu", (0, 3), (12, 3), 2.0),
        TraceSegment("BAT-", "F.Cu", (12, 3), (12, 7), 2.0),
    ]
    res_pwr = audit(pwr_board, paths=[("J1.1", "J2.1", 5.0)])
    assert res_pwr["diff_geometry"]["pairs_checked"] == 0
    assert res_pwr["diff_geometry"]["passed"] is True
    assert res_pwr["diff_geometry"]["findings"] == []
    assert "diff_geometry/blocking" not in res_pwr["metrics"]
    assert "diff_geometry/warnings" not in res_pwr["metrics"]
    assert not any("diff_geometry" in f for f in res_pwr["functional_findings"])

    # 2) Isolated primary/secondary power board with 90-deg bends
    iso_board = BoardGeometry("isolated_psu", stackup=stackup)
    iso_board.components = [
        Component(
            "U1",
            "iso",
            "F.Cu",
            5,
            0,
            value="ISO_DCDC",
            pin_functions={"1": "VIN", "2": "GND_IN", "3": "VOUT", "4": "GND_OUT"},
        ),
        Component("C1", "cap", "F.Cu", 1, 2, value="1u"),
        Component("C2", "cap", "F.Cu", 9, 2, value="1u"),
    ]
    iso_board.pads = [
        Pad("U1", "1", "PRI_V", "F.Cu", 2, 0, 0.5, 0.5),
        Pad("U1", "2", "EARTH", "F.Cu", 2, 1, 0.5, 0.5),
        Pad("C1", "1", "PRI_V", "F.Cu", 1, 2, 0.5, 0.5),
        Pad("C1", "2", "EARTH", "F.Cu", 1, 3, 0.5, 0.5),
        Pad("U1", "3", "SEC_V", "F.Cu", 8, 0, 0.5, 0.5),
        Pad("U1", "4", "GND", "F.Cu", 8, 1, 0.5, 0.5),
        Pad("C2", "1", "SEC_V", "F.Cu", 9, 2, 0.5, 0.5),
        Pad("C2", "2", "GND", "F.Cu", 9, 3, 0.5, 0.5),
    ]
    iso_board.traces = [
        TraceSegment("PRI_V", "F.Cu", (2, 0), (1, 0), 0.4),
        TraceSegment("PRI_V", "F.Cu", (1, 0), (1, 2), 0.4),
        TraceSegment("EARTH", "F.Cu", (2, 1), (1, 1), 0.4),
        TraceSegment("EARTH", "F.Cu", (1, 1), (1, 3), 0.4),
        TraceSegment("SEC_V", "F.Cu", (8, 0), (9, 0), 0.4),
        TraceSegment("SEC_V", "F.Cu", (9, 0), (9, 2), 0.4),
        TraceSegment("GND", "F.Cu", (8, 1), (9, 1), 0.4),
        TraceSegment("GND", "F.Cu", (9, 1), (9, 3), 0.4),
    ]
    res_iso = audit(iso_board)
    assert res_iso["diff_geometry"]["pairs_checked"] == 0
    assert res_iso["diff_geometry"]["passed"] is True
    assert "diff_geometry/blocking" not in res_iso["metrics"]
    assert not any("diff_geometry" in f for f in res_iso["functional_findings"])

    # 3) BGA decoupling board with 90-deg short decoupling traces
    decap_board = BoardGeometry("bga_decap", stackup=stackup)
    decap_board.components = [
        Component("U1", "BGA", "F.Cu", 5, 5, pin_functions={"A1": "VDD", "A2": "GND"}),
        Component("C1", "C_0402", "B.Cu", 8, 5, value="100n"),
    ]
    decap_board.pads = [
        Pad("U1", "A1", "VDD_CORE", "F.Cu", 5, 5, 0.4, 0.4),
        Pad("U1", "A2", "GND", "F.Cu", 6, 5, 0.4, 0.4),
        Pad("C1", "1", "VDD_CORE", "B.Cu", 7.4, 5, 0.6, 0.6),
        Pad("C1", "2", "GND", "B.Cu", 8.6, 5, 0.6, 0.6),
    ]
    decap_board.traces = [
        TraceSegment("VDD_CORE", "B.Cu", (7.4, 5.0), (7.4, 6.0), 0.2),
        TraceSegment("VDD_CORE", "B.Cu", (7.4, 6.0), (6.5, 6.0), 0.2),
        TraceSegment("GND", "B.Cu", (8.6, 5.0), (9.4, 5.0), 0.2),
    ]
    res_decap = audit(decap_board)
    assert res_decap["diff_geometry"]["pairs_checked"] == 0
    assert res_decap["diff_geometry"]["passed"] is True
    assert "diff_geometry/blocking" not in res_decap["metrics"]
    assert not any("diff_geometry" in f for f in res_decap["functional_findings"])

    # 4) Explicit --trunk on a non-power signal net with 45-deg sawtooth IS checked & blocks,
    #    while --trunk on a power rail is excluded from diff_geometry scope.
    sig_board = BoardGeometry("explicit_hs_trunk", stackup=stackup)
    sig_board.components = [
        Component("U1", "drv", "F.Cu", 0, 0),
        Component("U2", "rcv", "F.Cu", 15, 0),
    ]
    sig_board.pads = [
        Pad("U1", "1", "BUS_CLK", "F.Cu", 0, 0, 0.3, 0.3),
        Pad("U2", "1", "BUS_CLK", "F.Cu", 15, 0, 0.3, 0.3),
        Pad("U1", "2", "VDD_3V3", "F.Cu", 0, 4, 0.6, 0.6),
        Pad("U2", "2", "VDD_3V3", "F.Cu", 15, 4, 0.6, 0.6),
    ]
    sig_board.traces = [
        TraceSegment("BUS_CLK", "F.Cu", (0, 0), (5, 0), 0.2),
        TraceSegment("BUS_CLK", "F.Cu", (5, 0), (5.6, 0.6), 0.2),
        TraceSegment("BUS_CLK", "F.Cu", (5.6, 0.6), (6.2, 0), 0.2),
        TraceSegment("BUS_CLK", "F.Cu", (6.2, 0), (6.8, 0.6), 0.2),
        TraceSegment("BUS_CLK", "F.Cu", (6.8, 0.6), (7.4, 0), 0.2),
        TraceSegment("BUS_CLK", "F.Cu", (7.4, 0), (15, 0), 0.2),
        TraceSegment("VDD_3V3", "F.Cu", (0, 4), (7, 4), 0.6),
        TraceSegment("VDD_3V3", "F.Cu", (7, 4), (7, 5), 0.6),
        TraceSegment("VDD_3V3", "F.Cu", (7, 5), (15, 5), 0.6),
        TraceSegment("VDD_3V3", "F.Cu", (15, 5), (15, 4), 0.6),
    ]
    res_pwr_trunk = audit(sig_board, routing={"trunks": [("U1.2", "U2.2")]})
    assert res_pwr_trunk["diff_geometry"]["pairs_checked"] == 0
    assert "diff_geometry/blocking" not in res_pwr_trunk["metrics"]

    res_sig_trunk = audit(sig_board, routing={"trunks": [("U1.1", "U2.1")]})
    assert res_sig_trunk["diff_geometry"]["passed"] is False
    assert res_sig_trunk["metrics"]["diff_geometry/blocking"] >= 1
    assert any(
        f.startswith("route_limit/diff_geometry/SI_MEANDER_GEOMETRY/")
        for f in res_sig_trunk["functional_findings"]
    )

    # Replacing sawtooth with straight trunk improves diff_geometry/blocking in compare()
    clean_sig = replace(
        sig_board,
        traces=[
            TraceSegment("BUS_CLK", "F.Cu", (0, 0), (15, 0), 0.2),
            *[t for t in sig_board.traces if t.net == "VDD_3V3"],
        ],
    )
    res_clean = audit(clean_sig, routing={"trunks": [("U1.1", "U2.1")]}, baseline=res_sig_trunk)
    assert res_clean["diff_geometry"]["passed"] is True
    assert any(m["metric"] == "diff_geometry/blocking" for m in res_clean["comparison"]["improved"])
