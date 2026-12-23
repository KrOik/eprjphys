"""Synthetic trace trees, differential paths and multilayer power networks."""

from dataclasses import replace

import pytest

from eprjphys.core.ir import (
    BoardGeometry,
    Component,
    CopperPolygon,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.solvers.ampacity import screen_board
from eprjphys.solvers.layout_audit import audit, compare
from eprjphys.solvers.layout_gate import _issues
from eprjphys.solvers.layout_model import LayoutContext
from eprjphys.solvers.route_quality import evaluate


def fixture():
    b = BoardGeometry(
        "synthetic",
        stackup=[StackupLayer(n, i, "copper", 35e-6) for i, n in enumerate(("A", "B", "C"))],
    )
    b.components = [Component(r, "d", "A", x, 0) for r, x in [("U10", 0), ("U11", 12)]]
    for i, (net, y) in enumerate([("DATA_P", 0), ("DATA_N", 0.5)]):
        b.pads.extend(
            Pad(r, str(i), net, "A", x, y, 0.25, 0.25) for r, x in [("U10", 0), ("U11", 12)]
        )
        b.traces.append(TraceSegment(net, "A", (0, y), (12, y), 0.2))
    return b


def quality(b, **kw):
    return evaluate(LayoutContext(b), **kw)


def test_true_pair_matching_and_determinism():
    b = fixture()
    d = quality(b)
    assert d["pairs"][0]["status"] == "pass"
    assert d["pairs"][0]["legs"][0]["coupled_mm"] == 12
    b.traces.reverse()
    b.pads.reverse()
    assert d == quality(b)


def test_midspan_tee_and_near_axis():
    b = fixture()
    b.pads.append(Pad("R8", "1", "DATA_P", "A", 6, -3, 0.4, 0.4))
    b.components.append(Component("R8", "R", "A", 6, -3, value="20"))
    b.traces.append(TraceSegment("DATA_P", "A", (6, -3), (6, -0.015), 0.2))
    d = quality(b, stub=0.5)
    t = next(r for r in d["trunks"] if r["net"] == "DATA_P")
    assert t["branches"][0]["stub_mm"] == pytest.approx(3)
    assert t["length_mm"] == 12
    assert t["status"] == "review"
    assert d["pairs"][0]["skew_mm"] == 0
    assert not t["dangling"]


def test_ambiguous_and_explicit_trunk():
    b = fixture()
    b.components.append(Component("U12", "receiver", "A", 2, 0.5))
    b.pads.append(Pad("U12", "2", "GND", "A", 2, 1, 0.3, 0.3))
    b.pads.append(Pad("U12", "1", "DATA_N", "A", 2, 0.5, 0.3, 0.3))
    assert quality(b)["pairs"][0]["status"] == "unchecked"
    d = quality(b, trunks=[("U10.1", "U11.1")])
    assert d["pairs"][0]["status"] == "pass"
    assert d["trunks"][0]["max_stub_mm"] == 0
    with pytest.raises(ValueError):
        quality(b, trunks=[("U10.0", "U11.1")])


def test_pair_separation_guard_and_regression():
    b = fixture()
    opts = dict(unpaired=0.6, gap=0.3)
    base = audit(b, routing=opts)
    b.traces.pop()
    points = [(0, 0.5), (4, 0.5), (5, 1.5), (7, 1.5), (8, 0.5), (12, 0.5)]
    b.traces.extend(
        TraceSegment("DATA_N", "A", x, y, 0.2) for x, y in zip(points, points[1:], strict=False)
    )
    report = audit(b, routing=opts)
    assert report["route_quality"]["pairs"][0]["legs"][1]["longest_uncoupled_mm"] > 4
    assert compare(base, report)["regressed"]
    assert any(i.startswith("route_limit/") for i in report["functional_findings"])
    with pytest.raises(ValueError):
        compare(base, audit(b, routing={"gap": 0.8}))
    with pytest.raises(ValueError):
        quality(b, unpaired=float("nan"))


def test_ground_window_and_full_width():
    b = fixture()
    b.traces.append(TraceSegment("other", "C", (6, -2), (6, 2), 0.3))
    b.polygons = [CopperPolygon("GND", "B", ((0, -2), (12, -2), (12, 2), (0, 2)))]
    assert all(c["status"] == "covered" for c in quality(b)["crossings"])
    b.polygons[0] = replace(
        b.polygons[0], holes_mm=(((6.08, 0.01), (6.12, 0.01), (6.12, 0.04), (6.08, 0.04)),)
    )
    rows = quality(b)["crossings"]
    assert len(rows) == 2
    assert sum(c["uncovered_mm2"] for c in rows) == pytest.approx(0.0012)


def test_explicit_return_projection_and_limit():
    b = fixture()
    b.pads.extend(
        Pad(r, "9", "sense_return", "C", x, -2, 0.25, 0.25) for r, x in [("U10", 0), ("U11", 12)]
    )
    b.traces.append(TraceSegment("sense_return", "C", (0, -2), (12, -2), 0.2))
    r = quality(b, returns=[("DATA_P", "sense_return")], return_gap=1)["returns"][0]
    assert r["status"] == "review"
    assert r["max_gap_mm"] == pytest.approx(2, abs=0.002)
    assert r["witness_mm"]


def test_explicit_limits_cannot_be_waived():
    data = {
        "assembly": {"findings": [], "unknown": []},
        "copper_loops": {"findings": [], "unknown": []},
        "native_drc": {"failure": "test"},
        "ampacity": None,
        "functional_findings": ["route_limit/test"],
        "functional_unknown": [],
    }
    assert ("layout", "blocked", "route_limit/test") in list(_issues(data))


def test_gate_driver_detection_uses_pins_and_source_connection():
    b = fixture()
    b.components = [
        Component("Q47", "device", "A", 8, 0, pin_functions={"1": "G", "2": "S", "3": "D"}),
        Component("U73", "driver", "A", 0, 0, pin_functions={"1": "OUT", "2": "RTN", "3": "VCC"}),
    ]
    b.pads = [
        Pad(ref, str(i + 1), net, "A", x, i, 0.3, 0.3)
        for ref, x, third in [("Q47", 8, "load"), ("U73", 0, "VCC")]
        for i, net in enumerate(("pulse", "float", third))
    ]
    b.traces = [TraceSegment(n, "A", (0, y), (8, y), 0.3) for n, y in (("pulse", 0), ("float", 1))]
    (r,) = quality(b)["returns"]
    assert r["reference"] == "float" and r["switch"] == "Q47"
    assert r["max_gap_mm"] == pytest.approx(1, abs=0.002)
    b.traces.pop()
    (r,) = quality(b)["returns"]
    assert r["status"] == "unchecked"


def test_polarity_from_pin_names_with_anonymous_nets():
    b = fixture()
    b.components = [replace(c, pin_functions={"0": "TXP", "1": "TXN"}) for c in b.components]
    b.pads = [replace(p, net="anonymous" + p.pin) for p in b.pads]
    b.traces = [replace(t, net="anonymous" + str(i)) for i, t in enumerate(b.traces)]
    (row,) = quality(b)["pairs"]
    assert row["nets"] == ["anonymous0", "anonymous1"]
    assert row["status"] == "pass"


def test_route_headroom_does_not_credit_disconnected_reference_plane():
    b = fixture()
    b.traces.append(TraceSegment("clock", "C", (4, -1), (4, 1), 0.15))
    b.polygons = [CopperPolygon("GND", "C", ((0, -2), (12, -2), (12, 2), (0, 2)))]
    rows = quality(b)["crossings"]
    assert len(rows) == 2 and all(r["uncovered_mm2"] > 0 for r in rows)


def test_main_trace_to_via_branch_records_one_physical_hop():
    b = fixture()
    b.components.append(Component("R38", "R", "C", 3, -2, value="75"))
    b.pads.append(Pad("R38", "1", "DATA_P", "C", 3, -2, 0.25, 0.25))
    b.vias = [Via("DATA_P", 3, 0, 0.3, 0.6, "A", "C")]
    b.traces.append(TraceSegment("DATA_P", "C", (3, 0), (3, -2), 0.2))
    d = quality(b)
    t = next(r for r in d["trunks"] if r["net"] == "DATA_P")
    (branch,) = t["branches"]
    assert branch["layer_changes"] == 1
    assert branch["planar_mm"] == pytest.approx(2)
    assert branch["stub_mm"] > branch["planar_mm"]
    b.vias[0] = replace(b.vias[0], end_layer="B")
    t = next(r for r in quality(b)["trunks"] if r["net"] == "DATA_P")
    assert t["status"] == "unchecked"


def rails():
    b = fixture()
    b.pads = [
        Pad(r, "1", "wire", "A", x, 0, 2, 2, drill_mm=0.5) for r, x in [("K1", 0), ("K2", 12)]
    ]
    b.traces = [TraceSegment("wire", layer, (0, 0), (12, 0), 0.8) for layer in ["A", "C"]]
    return b


def power(b, **kw):
    return screen_board(b, paths=[("K1.1", "K2.1", 4)], **kw)["paths"][0]


def test_copper_layers_are_not_duplicates_or_automatic_waivers():
    b = rails()
    r = power(b)
    assert r["status"] == "fail"
    m = r["multilayer"]
    assert len(m["branches"]) == 2
    assert m["ideal_sum_a"] == pytest.approx(2 * r["capacity_a"], abs=0.001)
    b.traces.append(b.traces[-1])
    assert power(b)["multilayer"] == m
    assert power(b, layer_um={"C": 55})["multilayer"]["ideal_sum_a"] > m["ideal_sum_a"]
    with pytest.raises(ValueError):
        power(b, layer_um={"Z": 35})


def test_exclude_disconnected_bottom():
    b = rails()
    b.traces[-1] = replace(b.traces[-1], end_mm=(8, 0))
    assert len(power(b)["multilayer"]["branches"]) == 1


def test_barrel_witness_respects_span_and_plating():
    b = rails()
    b.pads = [
        replace(p, drill_mm=0, layer=layer) for p, layer in zip(b.pads, ["A", "C"], strict=True)
    ]
    b.traces = [replace(b.traces[0], end_mm=(6, 0)), replace(b.traces[1], start_mm=(6, 0))]
    b.vias = [Via("wire", 6, 0, 0.3, 0.65, "A", "B")]
    assert power(b)["multilayer"]["status"] == "unknown"
    b.vias = [replace(b.vias[0], end_layer="C")]
    r = power(b)
    assert r["status"] == "unknown"
    v = r["multilayer"]
    assert len(v["spans"]) == 2 and len(v["barrels"]) == 1
    assert v["witness_limit_a"] <= v["barrels"][0]["proxy_a"] + 0.00001
    assert power(b, plating_um=8)["multilayer"]["witness_limit_a"] < v["witness_limit_a"]
    b.vias = [replace(b.vias[0], plating_m=0)]
    assert power(b)["multilayer"]["status"] == "unknown"
