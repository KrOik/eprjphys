"""Unit tests for JLC EDA (.eprj3 / .epro2) board parser and board power-intent drafting."""

from __future__ import annotations

import json
import math
import zipfile
from pathlib import Path

import pytest
from shapely.geometry import Point, Polygon

from eprjphys.adapters.jlc_eprj3 import _tessellate_arc_mm, load_jlc_board
from eprjphys.core.intent import draft_power_intent_from_board
from eprjphys.core.units import MIL_TO_MM, oz_to_m
from eprjphys.report.board_view import build_pcb_scene
from eprjphys.solvers.plugin_contract import board_geometry_from_dict, board_geometry_to_dict

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "public"
MINI_EPRJ3 = FIXTURES_DIR / "mini_4layer.eprj3"
MINI_EPRO2 = FIXTURES_DIR / "mini_2layer.epro2"


def _record(kind: str, rid: str | list, payload: dict) -> str:
    header = {"type": kind, "id": json.dumps(rid) if isinstance(rid, list) else rid}
    return f"{json.dumps(header)}||{json.dumps(payload)}|\n"


def test_standalone_library_does_not_consume_a_pcb_ordinal():
    from eprjphys.adapters.jlc_eprj3 import _scan_jlc_pcb_stream

    def scan(*lines):
        return list(_scan_jlc_pcb_stream([s.encode() for s in lines], None, standalone=True))

    lib = _record("DOCHEAD", "lib", {"docType": "FOOTPRINT", "uuid": "fp"})
    board = _record("DOCHEAD", "b", {"docType": "PCB", "uuid": "alpha"})
    other = _record("DOCHEAD", "c", {"docType": "PCB", "uuid": "beta"})
    pad = _record("PAD", "p", {"num": 1})
    docs = scan(lib, pad, board, lib, other, board)
    assert [(d.ordinal, d.document_uuid) for d in docs] == [(1, "alpha"), (2, "beta")]
    assert len(scan(pad, lib)) == len(scan(pad)) == 1
    assert scan(lib, pad) == []


def test_load_eprj3_directory_full_geometry() -> None:
    board = load_jlc_board(MINI_EPRJ3)

    assert board.name == "mini_4layer_board"
    # Stackup strictly ordered by LAYER_PHYS.zIndex (NOT alphabetically: Inner10 before Inner2!).
    copper = board.copper_layers()
    assert [layer.name for layer in copper] == [
        "TopLayer",
        "Inner10_GND",
        "Inner2_PWR",
        "BottomLayer",
    ]
    assert [layer.index for layer in board.ordered_stackup()] == [1, 2, 3, 4, 5, 6, 7]

    # LAYER_PHYS thickness=1.378 mil (~35 um) and thickness=0 fallback -> 0.5 oz inner copper.
    assert math.isclose(copper[0].thickness_m, 1.378 * MIL_TO_MM * 1e-3, rel_tol=1e-6)
    assert math.isclose(copper[1].thickness_m, oz_to_m(0.5), rel_tol=1e-9)
    assert math.isclose(copper[2].thickness_m, 0.689 * MIL_TO_MM * 1e-3, rel_tol=1e-6)

    # Board outline: 2000 x 1000 mil = 50.8 x 25.4 mm.
    assert board.outline is not None
    bbox = board.bounding_box_mm()
    assert bbox is not None
    assert math.isclose(bbox[0], 0.0, abs_tol=1e-6)
    assert math.isclose(bbox[1], 0.0, abs_tol=1e-6)
    assert math.isclose(bbox[2], 2000.0 * MIL_TO_MM, abs_tol=1e-6)
    assert math.isclose(bbox[3], 1000.0 * MIL_TO_MM, abs_tol=1e-6)

    # Last-writer-wins: l1 updated from 20 mil to 40 mil; DELETED_NET & l_del removed by tombstone.
    assert "DELETED_NET" not in board.nets
    pwr_traces = board.traces_on_net("+3V3_A")
    assert len(pwr_traces) == 1
    assert math.isclose(pwr_traces[0].width_mm, 40.0 * MIL_TO_MM, rel_tol=1e-9)
    assert math.isclose(pwr_traces[0].start_mm[0], 100.0 * MIL_TO_MM, rel_tol=1e-9)
    assert math.isclose(pwr_traces[0].end_mm[0], 1100.0 * MIL_TO_MM, rel_tol=1e-9)

    # POURED (10-mil units) joined to POUR parent net="PGND", layer="Inner10_GND" with 1 hole
    # plus thermal-relief spoke emitted as a TraceSegment!
    gnd_polys = board.polygons_on_layer("Inner10_GND", net="PGND")
    assert len(gnd_polys) == 1
    assert len(gnd_polys[0].holes_mm) == 1
    ext_xs = [pt[0] for pt in gnd_polys[0].exterior_mm]
    ext_ys = [pt[1] for pt in gnd_polys[0].exterior_mm]
    assert math.isclose(max(ext_xs) - min(ext_xs), 2000.0 * MIL_TO_MM, rel_tol=1e-6)
    assert math.isclose(max(ext_ys) - min(ext_ys), 1000.0 * MIL_TO_MM, rel_tol=1e-6)

    # Thermal relief spoke (fill=False, strokeWidth=2 in 10-mil units = 20 mil = 0.508 mm).
    gnd_spokes = [t for t in board.traces_on_net("PGND") if t.layer == "Inner10_GND"]
    assert len(gnd_spokes) == 1
    assert math.isclose(gnd_spokes[0].width_mm, 20.0 * MIL_TO_MM, rel_tol=1e-6)

    # FILL solid copper on Inner2_PWR.
    fill_polys = board.polygons_on_layer("Inner2_PWR", net="VDD_CPU_L")
    assert len(fill_polys) == 1

    # REGION keepout with canonical layer name & prohibit_types.
    assert len(board.keepouts) == 1
    assert board.keepouts[0].layer == "TopLayer"
    assert board.keepouts[0].prohibit_types == ("COPPER", "TRACK")

    # Plated THT pads (p2 on U1 and J1) generate synthetic Vias; NPTH (p3) does NOT!
    tht_vias = [v for v in board.vias if v.is_tht_pad]
    std_vias = [v for v in board.vias if not v.is_tht_pad]
    assert len(std_vias) == 1
    assert std_vias[0].start_layer == "TopLayer"
    assert std_vias[0].end_layer == "BottomLayer"
    assert math.isclose(std_vias[0].drill_mm, 8.0 * MIL_TO_MM, rel_tol=1e-9)
    assert math.isclose(std_vias[0].pad_mm, 14.0 * MIL_TO_MM, rel_tol=1e-9)
    assert len(tht_vias) == 2
    assert sorted(v.net for v in tht_vias) == ["PGND", "VDD_CPU_L"]

    # Verify Top (CCW 90 deg) and Bottom (flipY then CCW 0 deg) pad coordinate transforms.
    u1_p1 = next(p for p in board.pads if p.refdes == "U1" and p.pin == "1")
    # U1 at (500, 500) angle=90, pad local (100, 50) -> (500 - 50, 500 + 100) = (450, 600) mil
    assert math.isclose(u1_p1.x_mm, 450.0 * MIL_TO_MM, abs_tol=1e-6)
    assert math.isclose(u1_p1.y_mm, 600.0 * MIL_TO_MM, abs_tol=1e-6)
    assert u1_p1.layer == "TopLayer"

    j1_p1 = next(p for p in board.pads if p.refdes == "J1" and p.pin == "1")
    # J1 on Bottom at (1000, 500) angle=0, pad local (100, 50) -> flipY (100, -50) -> (1100, 450)
    assert math.isclose(j1_p1.x_mm, 1100.0 * MIL_TO_MM, abs_tol=1e-6)
    assert math.isclose(j1_p1.y_mm, 450.0 * MIL_TO_MM, abs_tol=1e-6)
    assert j1_p1.layer == "BottomLayer"


def test_load_epro2_archive_and_dochead_filtering() -> None:
    board = load_jlc_board(MINI_EPRO2)

    assert board.name == "mini_2layer_demo"
    # SYMBOL section's WRONG_SCH_NET must be ignored!
    assert "WRONG_SCH_NET" not in board.nets
    assert [layer.name for layer in board.copper_layers()] == ["Top Layer", "Bottom Layer"]
    assert len(board.traces_on_net("VCCA_1V8_S0")) == 1
    assert len(board.polygons_on_layer("Bottom Layer", net="GND")) == 1
    assert len(board.pads) == 4


def test_footprint_canvas_origin_aligns_rotated_pads_with_board_copper(tmp_path: Path) -> None:
    records = [
        _record("DOCHEAD", "", {"docType": "FOOTPRINT", "uuid": "fp"}),
        _record("META", "META", {"title": "Custom footprint"}),
        _record("PAD", "p1", {
            "num": "1", "centerX": 0, "centerY": 6.5, "layerId": 1, "padAngle": -90,
            "defaultPad": {"padType": "RECT", "width": 25.5906, "height": 23.622},
        }),
        _record("PAD", "p2", {
            "num": "2", "centerX": 33.4646, "centerY": 10.5, "layerId": 1, "padAngle": -90,
            "defaultPad": {"padType": "RECT", "width": 25.5906, "height": 23.622},
        }),
        _record("PAD", "p3", {
            "num": "3", "centerX": 19, "centerY": 23, "layerId": 1,
            "defaultPad": {
                "padType": "POLYGON", "path": [16.7323, 20.5, "L", 24.7323, 20.5, 16.7323, 28.5],
            },
        }),
        _record("PAD", "p4", {
            "num": "4", "centerX": 16.7323, "centerY": 49, "layerId": 12,
            "relativeAngle": 90, "plated": False,
            "defaultPad": {"padType": "OVAL", "width": 16, "height": 30},
            "hole": {"holeType": "SLOT", "width": 24, "height": 8},
        }),
        _record("POLY", "silk", {
            "layerId": 3, "width": 3,
            "path": [16.7323, 6.5, "L", 16.7323, 46.5, 36.7323, 46.5],
        }),
        _record("CANVAS", "CANVAS", {"originX": 16.7323, "originY": 6.5, "unit": "mil"}),
        _record("DOCHEAD", "", {"docType": "PCB"}),
        _record("CANVAS", "CANVAS", {"originX": -120, "originY": 220}),
        _record("LINE", "track", {
            "layerId": 1, "netName": "+3V3", "width": 6.2,
            "startX": 496, "startY": 316.7323, "endX": 450, "endY": 316.7323,
        }),
    ]
    for comp_id, layer_id, x in (("C1", 1, 500), ("C4", 2, 600)):
        records.append(_record("COMPONENT", comp_id, {
            "x": x, "y": 300, "angle": 90, "layerId": layer_id,
        }))
        records.append(_record("ATTR", f"{comp_id}-fp", {
            "parentId": comp_id, "key": "Footprint", "value": "fp",
        }))
        for pin, net in (("1", "GND"), ("2", "+3V3"), ("3", "GND"), ("4", "")):
            records.append(_record("PAD_NET", ["PAD_NET", comp_id, pin, f"p{pin}"], {
                "padNet": net,
            }))
    archive = tmp_path / "offset.epro2"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("project.epru", "".join(records))

    board = load_jlc_board(archive)
    pads = {(p.refdes, p.pin): p for p in board.pads}
    trace = board.traces_on_net("+3V3")[0]
    top = pads["C1", "2"]
    assert top.layer == trace.layer == "Top Layer"
    assert (top.x_mm, top.y_mm) == pytest.approx(trace.start_mm)
    assert (top.width_mm, top.height_mm) == pytest.approx((25.5906 * MIL_TO_MM, 23.622 * MIL_TO_MM))
    bottom = pads["C4", "2"]
    assert bottom.layer == "Bottom Layer"
    assert (bottom.x_mm, bottom.y_mm) == pytest.approx((604 * MIL_TO_MM, 316.7323 * MIL_TO_MM))
    assert board.components[0].y_mm == pytest.approx(300 * MIL_TO_MM)
    assert {comp.footprint_name for comp in board.components} == {"Custom footprint"}
    for comp, expected_x in zip(board.components, (460, 640), strict=True):
        (graphic,) = comp.footprint_graphics
        assert graphic.layer == comp.layer
        (path,) = graphic.paths_mm
        assert len(path) == 3
        assert path[-1] == pytest.approx((expected_x * MIL_TO_MM, 320 * MIL_TO_MM))
    custom = Polygon(pads["C1", "3"].copper_polygons[0].exterior_mm)
    assert custom.bounds == pytest.approx(tuple(v * MIL_TO_MM for v in (478, 300, 486, 308)))
    slot = Polygon(pads["C1", "4"].drill_outline_mm)
    x0, y0, x1, y1 = slot.bounds
    assert (x1 - x0, y1 - y0) == pytest.approx((24 * MIL_TO_MM, 8 * MIL_TO_MM))
    restored = board_geometry_from_dict(board_geometry_to_dict(board))
    assert restored.pads == board.pads
    assert restored.components == board.components
    scene = build_pcb_scene(board)
    rendered_pad = next(p for p in scene["pads"] if p["ref"] == "C1" and p["pin"] == "2")
    rendered_trace = scene["traces"][0]
    assert (rendered_pad["x"], rendered_pad["y"]) == (rendered_trace["x1"], rendered_trace["y1"])
    assert len(rendered_pad["copper"][0]["ext"]) == 5
    assert scene["components"][0]["graphics"][0]["paths"][0][-1] == [11.684, 8.128]


def test_arc_tessellation_quarter_circle_ccw_and_cw() -> None:
    # CCW +90 deg from (10, 0) to (0, 10) -> centered at (0, 0), midpoint at (7.071, 7.071)
    ccw = _tessellate_arc_mm((10.0, 0.0), (0.0, 10.0), angle_deg=90.0, max_chord_error_mm=0.05)
    assert ccw[-1] == (0.0, 10.0)
    mid_ccw = ccw[len(ccw) // 2 - 1]
    assert mid_ccw[0] > 5.0 and mid_ccw[1] > 5.0
    for x, y in ccw:
        assert math.isclose(math.hypot(x, y), 10.0, abs_tol=1e-6)

    # CW -90 deg from (0, 10) to (10, 0) -> centered at (0, 0), sweeps same Q1 arc backwards!
    cw = _tessellate_arc_mm((0.0, 10.0), (10.0, 0.0), angle_deg=-90.0, max_chord_error_mm=0.05)
    assert cw[-1] == (10.0, 0.0)
    mid_cw = cw[len(cw) // 2 - 1]
    assert mid_cw[0] > 5.0 and mid_cw[1] > 5.0
    for x, y in cw:
        assert math.isclose(math.hypot(x, y), 10.0, abs_tol=1e-6)


def test_native_plane_fill_teardrop_and_segmented_outline(tmp_path: Path) -> None:
    rows = []
    for lid, name, kind in ((1, "Top", "TOP"), (15, "VCC", "PLANE"), (16, "Signal", "SIGNAL")):
        rows.append(_record("LAYER", ["LAYER", lid], {
            "layerName": name, "layerType": kind, "activeColor": "#008000",
        }))
    rows.append(_record("LAYER_FILL", ["LAYER_FILL", 15], {"fill": [{
        "netName": "+3V3",
        "path": [
            [50, 100, "ARC", 1800, 150, 100, "ARC", 1800, 50, 100],
            ["R", 80, 120, 40, 40],
            ["R", 95, 105, 10, 10],
        ],
    }]}))
    for lid, net in ((1, "SELF_BOOT0"), (15, ""), (16, "")):
        rows.append(_record("LINE", f"line{lid}", {
            "layerId": lid, "netName": net, "width": 6.2,
            "startX": 20, "startY": 20, "endX": 60, "endY": 20,
        }))
    rows.append(_record("TEARDROP", "td", {
        "layerId": 1, "netName": "SELF_BOOT0", "path": [20, 17, "L", 10, 10, 10, 30, 20, 23],
    }))
    for idx, path in enumerate((
        [0, 0, "L", 200, 0], [200, 0, "L", 200, 200],
        [200, 200, "L", 0, 200], [0, 199.997, "L", 0, 0],
        ["CIRCLE", 25, 25, 5],
    )):
        rows.append(_record("POLY", f"edge{idx}", {"layerId": 11, "path": path}))
    epcb = tmp_path / "native.epcb2"
    epcb.write_text("".join(rows), encoding="utf-8")

    board = load_jlc_board(epcb)
    assert board.bounding_box_mm() == pytest.approx((0, 0, 5.08, 5.08))
    assert board.outline is not None and len(board.outline.cutouts_mm) == 1
    plane = board.polygons_on_layer("VCC", net="+3V3")
    assert sorted(len(poly.holes_mm) for poly in plane) == [0, 1]
    shapes = [Polygon(poly.exterior_mm, poly.holes_mm) for poly in plane]
    assert all(shape.is_valid for shape in shapes)
    assert any(shape.covers(Point(100 * MIL_TO_MM, 140 * MIL_TO_MM)) for shape in shapes)
    assert not any(shape.covers(Point(100 * MIL_TO_MM, 113 * MIL_TO_MM)) for shape in shapes)
    assert any(shape.covers(Point(100 * MIL_TO_MM, 100 * MIL_TO_MM)) for shape in shapes)
    assert len(board.polygons_on_layer("Top", net="SELF_BOOT0")) == 1

    scene = build_pcb_scene(board)
    assert next(layer for layer in scene["layers"] if layer["name"] == "VCC")["color"] == "#008000"
    assert {trace["layer"] for trace in scene["traces"]} == {"Top", "Signal"}
    trace = next(trace for trace in scene["traces"] if trace["net"] == "SELF_BOOT0")
    assert trace["w"] == pytest.approx(6.2 * MIL_TO_MM)


def test_security_and_validation_guards(tmp_path: Path) -> None:
    # 1. Zip-slip archive rejection
    bad_zip = tmp_path / "zipslip.epro2"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../evil.epru", '{"type":"DOCHEAD"}||{"docType":"PCB"}|\n')
    with pytest.raises(ValueError, match="Zip-slip"):
        load_jlc_board(bad_zip)

    # 2. Schematic-only archive rejection (no PCB DOCHEAD)
    sch_only = tmp_path / "sch_only.epro2"
    with zipfile.ZipFile(sch_only, "w") as zf:
        zf.writestr("proj.epru", '{"type":"DOCHEAD"}||{"docType":"SCH"}|\n')
    with pytest.raises(ValueError, match="No PCB document section"):
        load_jlc_board(sch_only)

    # 3. Duplicate copper layer name rejection
    dup_epcb = tmp_path / "dup.epcb2"
    dup_epcb.write_text(
        '{"type":"DOCHEAD"}||{"docType":"PCB"}|\n'
        '{"type":"LAYER","id":"[\\"LAYER\\",1]"}||{"layerId":1,"layerType":"TOP","layerName":"Same","use":true}|\n'
        '{"type":"LAYER","id":"[\\"LAYER\\",2]"}||{"layerId":2,"layerType":"BOTTOM","layerName":"Same","use":true}|\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Duplicate copper layer name"):
        load_jlc_board(dup_epcb)


def test_draft_power_intent_from_board() -> None:
    board4 = load_jlc_board(MINI_EPRJ3)
    intent4 = draft_power_intent_from_board(board4)

    assert intent4.ground_nets == ["PGND"]
    rails_by_name = {r.net: r for r in intent4.rails}
    assert sorted(rails_by_name) == ["+3V3_A", "VDD_CPU_L"]
    assert all(not r.confirmed for r in intent4.rails)
    assert intent4.unconfirmed_count() == 2

    rail_3v3 = rails_by_name["+3V3_A"]
    assert rail_3v3.nominal_voltage_v == 3.3
    assert rail_3v3.decoupling_cap_refs == ["C1"]
    assert "J1" in rail_3v3.source_refs
    assert "U1" in rail_3v3.source_refs
    assert "R1" in rail_3v3.load_refs
    assert "C1" not in rail_3v3.load_refs

    rail_cpu = rails_by_name["VDD_CPU_L"]
    assert rail_cpu.nominal_voltage_v is None

    # Verify .epro2 voltage parsing avoids false-positive on VDD_CPU_BIG1_S0
    board2 = load_jlc_board(MINI_EPRO2)
    intent2 = draft_power_intent_from_board(board2)
    assert intent2.ground_nets == ["GND"]
    rails2 = {r.net: r for r in intent2.rails}
    assert rails2["VCCA_1V8_S0"].nominal_voltage_v == 1.8
    assert rails2["VCCA_1V8_S0"].source_refs == ["L1"]
    assert rails2["VCCA_1V8_S0"].decoupling_cap_refs == ["C1"]
    assert rails2["VDD_CPU_BIG1_S0"].nominal_voltage_v is None
    assert all(not r.confirmed for r in intent2.rails)


def test_jlc_schematic_wire_tombstone_and_malformed_record_degradation(tmp_path: Path) -> None:
    from eprjphys.adapters.jlc_schematic import extract_project_pinout

    # Build a minimal .epro2 with 1 symbol (2 pins), 1 SCH_PAGE sheet, 2 wires (one later
    # deleted via null-payload tombstone), and 1 malformed JSON record line.
    lines = [
        '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_u1"}|',
        '{"type":"PART","ticket":2,"id":"U1_PART.1"}||{"title":"U1_SYM"}|',
        '{"type":"PIN","ticket":3,"id":"p1"}||'
        '{"partId":"U1_PART.1","x":0,"y":0,"length":10,"rotation":0}|',
        '{"type":"ATTR","ticket":4,"id":"a1"}||'
        '{"partId":"U1_PART.1","parentId":"p1","key":"Pin Number","value":"1"}|',
        '{"type":"ATTR","ticket":5,"id":"a2"}||'
        '{"partId":"U1_PART.1","parentId":"p1","key":"Pin Name","value":"VCC"}|',
        '{"type":"PIN","ticket":6,"id":"p2"}||'
        '{"partId":"U1_PART.1","x":0,"y":20,"length":10,"rotation":0}|',
        '{"type":"ATTR","ticket":7,"id":"a3"}||'
        '{"partId":"U1_PART.1","parentId":"p2","key":"Pin Number","value":"2"}|',
        '{"type":"ATTR","ticket":8,"id":"a4"}||'
        '{"partId":"U1_PART.1","parentId":"p2","key":"Pin Name","value":"SIG"}|',
        '{"type":"DOCHEAD","ticket":9}||{"docType":"SCH_PAGE","uuid":"sch_1"}|',
        '{"type":"META","ticket":10,"id":"m1"}||{"title":"Main"}|',
        '{"type":"COMPONENT","ticket":11,"id":"c1"}||{"partId":"U1_PART.1","x":100,"y":100,"rotation":0}|',
        '{"type":"ATTR","ticket":12,"id":"ca1"}||{"parentId":"c1","key":"Designator","value":"U1"}|',
        '{"type":"WIRE","ticket":13,"id":"w_keep"}||{"dots":[100,100,150,100],"net":"VDD_3V3"}|',
        # Wire bridging pin 1 (100,100) to pin 2 (100,120) — then tombstoned!
        '{"type":"WIRE","ticket":14,"id":"w_deleted"}||{"dots":[100,100,100,120]}|',
        '{"type":"WIRE","ticket":15,"id":"w_deleted"}|||',
        # Malformed future record should degrade gracefully with warning, not crash.
        '{"type":"WIRE","ticket":16,"id":"w_bad"}||{not-valid-json|',
    ]
    archive = tmp_path / "tombstone_sch.epro2"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("project.json", "{corrupt-project-index")
        zf.writestr("proj.epru", "\n".join(lines) + "\n")

    pinout = extract_project_pinout(archive)
    by_pin = {
        (comp.designator, pin.pin_number): pin.net
        for comp in pinout.components
        for pin in comp.pins
    }
    assert by_pin[("U1", "1")] == "VDD_3V3"
    # Pin 2 must NOT be shorted onto VDD_3V3 because w_deleted was tombstoned.
    assert by_pin[("U1", "2")] == ""
    assert any("project.json" in w for w in pinout.parse_warnings)


@pytest.mark.parametrize("local", ["1", "pid0123456789abcdef"])
def test_schematic_units_resolve_by_owner_without_cross_symbol_pins(local: str) -> None:
    from eprjphys.adapters.jlc_schematic import extract_project_pinout

    rows = [
        _record("DOCHEAD", "", {"docType": "SYMBOL", "uuid": "dual"}),
        _record("PART", local, {}),
        _record("PIN", "p1", {"partId": local, "number": "1", "x": 0, "y": 0}),
        _record("PART", "B", {}),
        _record("PIN", "p2", {"partId": "B", "number": "2", "x": 0, "y": 0}),
        _record("DOCHEAD", "", {"docType": "SYMBOL", "uuid": "other"}),
        _record("PART", local, {}),
        _record("PIN", "p3", {"partId": local, "number": "3", "x": 0, "y": 0}),
        _record("DOCHEAD", "", {"docType": "SCH_PAGE", "uuid": "sheet"}),
        _record("COMPONENT", "a", {"partId": local, "symbol": "dual", "designator": "U1"}),
        _record("COMPONENT", "b", {"partId": "B", "device": "dev", "designator": "U1", "x": 50}),
        _record(
            "COMPONENT", "c", {"partId": local, "symbol": "other", "designator": "U2", "x": 100}
        ),
        _record("COMPONENT", "d", {"partId": local, "designator": "U3", "x": 150}),
        _record("WIRE", "wa", {"dots": [0, 0, 10, 0], "net": "A"}),
        _record("WIRE", "wb", {"dots": [50, 0, 60, 0], "net": "B"}),
        _record("WIRE", "wc", {"dots": [100, 0, 110, 0], "net": "C"}),
        _record("DOCHEAD", "", {"docType": "DEVICE", "uuid": "dev"}),
        _record("META", "m", {"symbol": "dual"}),
    ]
    netlist = extract_project_pinout(
        "".join(rows).encode(), filename="units.esch2", include_pcb_parity=False
    )
    assert {(p.designator, p.pin_number, p.net) for p in netlist.iter_pins()} == {
        ("U1", "1", "A"),
        ("U1", "2", "B"),
        ("U2", "3", "C"),
    }


@pytest.mark.parametrize(
    ("angle", "mirror", "gate", "source", "drain"),
    [
        (90, True, (100, 125), (80, 100), (120, 100)),
        (270, True, (100, 75), (120, 100), (80, 100)),
        (90, False, (100, 125), (120, 100), (80, 100)),
        (0, True, (125, 100), (100, 120), (100, 80)),
        (180, True, (75, 100), (100, 80), (100, 120)),
    ],
)
def test_sheet_mirror_after_rotation_matches_wires_and_layout(angle, mirror, gate, source, drain):
    from eprjphys.adapters.jlc_schematic import (
        extract_project_pinout,
        extract_schematic_layout_snapshot,
    )

    rows = [
        _record("DOCHEAD", "", {"docType": "SYMBOL", "uuid": "fet"}),
        _record("PIN", "g", {"number": "1", "x": -25, "y": 0}),
        _record("PIN", "s", {"number": "2", "x": 0, "y": 20}),
        _record("PIN", "d", {"number": "3", "x": 0, "y": -20}),
        _record("DOCHEAD", "", {"docType": "SCH_PAGE", "uuid": "page"}),
        _record(
            "COMPONENT",
            "fet1",
            {
                "symbol": "fet",
                "designator": "Q1",
                "rotation": angle,
                "isMirror": mirror,
                "x": 100,
                "y": 100,
            },
        ),
    ]
    tips = {"1": gate, "2": source, "3": drain}
    for (number, (x, y)), net in zip(tips.items(), ("G", "S", "D"), strict=True):
        rows.append(_record("WIRE", f"w{number}", {"dots": [x, y, x + 10, y], "net": net}))
    data = "".join(rows).encode()
    n = extract_project_pinout(data, filename="mirror.esch2", include_pcb_parity=False)
    assert {p.pin_number: p.net for p in n.iter_pins()} == {"1": "G", "2": "S", "3": "D"}
    layout = extract_schematic_layout_snapshot(data, filename="mirror.esch2")
    assert {p.pin_number for p in layout.pins} == tips.keys()
    for p in layout.pins:
        assert (p.x_sheet, p.y_sheet) == pytest.approx(tips[p.pin_number])


@pytest.mark.parametrize("doc_type", [2, 22])
def test_only_explicit_short_joins_remote_labels(doc_type: int) -> None:
    from eprjphys.adapters.jlc_schematic import extract_project_pinout

    rows = [
        _record("DOCHEAD", "", {"docType": "SYMBOL", "uuid": "link"}),
        _record("META", "m", {"title": "Short-Symbol", "docType": doc_type}),
        _record("PIN", "a", {"number": "1", "x": 0, "y": 0}),
        _record("PIN", "b", {"number": "2", "x": 20, "y": 0}),
        _record("DOCHEAD", "", {"docType": "SYMBOL", "uuid": "probe"}),
        _record("PIN", "p", {"number": "1", "x": 0, "y": 0}),
        _record("DOCHEAD", "", {"docType": "SCH_PAGE", "uuid": "page"}),
        _record("COMPONENT", "link1", {"symbol": "link"}),
        _record("COMPONENT", "a", {"symbol": "probe", "designator": "T1", "x": 100}),
        _record("COMPONENT", "b", {"symbol": "probe", "designator": "T2", "x": 200}),
        _record("WIRE", "wl", {"net": "GND", "dots": [-10, 0, 0, 0]}),
        _record("WIRE", "wr", {"net": "GNDX", "dots": [20, 0, 30, 0]}),
        _record("WIRE", "wa", {"net": "GND", "dots": [100, 0, 110, 0]}),
        _record("WIRE", "wb", {"net": "GNDX", "dots": [200, 0, 210, 0]}),
    ]
    n = extract_project_pinout(
        "".join(rows).encode(), filename="short.esch2", include_pcb_parity=False
    )
    assert {p.designator: p.net for p in n.iter_pins()} == {
        "T1": "GND",
        "T2": "GND" if doc_type == 22 else "GNDX",
    }
    assert any("link1 joins GND / GNDX" in w for w in n.parse_warnings) == (doc_type == 22)


@pytest.mark.parametrize("live", [True, False])
def test_grouped_lines_require_live_parent_even_if_wire_comes_later(live: bool) -> None:
    from eprjphys.adapters.jlc_schematic import extract_project_pinout

    rows = [
        _record("DOCHEAD", "", {"docType": "SYMBOL", "uuid": "probe"}),
        _record("PIN", "p", {"number": "1", "x": 0, "y": 0}),
        _record("DOCHEAD", "", {"docType": "SCH_PAGE", "uuid": "page"}),
        _record("COMPONENT", "a", {"symbol": "probe", "designator": "T1"}),
        _record("COMPONENT", "b", {"symbol": "probe", "designator": "T2", "x": 30}),
    ]
    for i, group in enumerate(("left", "bridge", "right")):
        rows.append(
            _record("LINE", str(i), {"lineGroup": group, "dots": [10 * i, 0, 10 * i + 10, 0]})
        )
    rows.extend([_record("WIRE", "left", {"net": "SIG"}), _record("WIRE", "right", {"zIndex": 1})])
    if live:
        rows.append(_record("WIRE", "bridge", {"zIndex": 2}))
    n = extract_project_pinout(
        "".join(rows).encode(), filename="lines.esch2", include_pcb_parity=False
    )
    assert {p.designator: p.net for p in n.iter_pins()} == {
        "T1": "SIG",
        "T2": "SIG" if live else "",
    }
    assert any("bridge" in w for w in n.parse_warnings) == (not live)


def test_jlc_bom_crlf_snapped_arc_outline_and_protel2_footprint_key(tmp_path: Path) -> None:
    from eprjphys.adapters.jlc_schematic import (
        extract_pinout_from_eda_netlist,
        extract_project_pinout,
        parse_protel2_netlist_pins,
    )
    from eprjphys.adapters.pcb_documents import pcb_documents

    # 1. UTF-8 BOM + CRLF .epcb2 with a rounded corner outline whose arc start point
    #    drifts by ~0.2 mil (~5 um) so `_recover_snapped_outline` must preserve `(sx, sy)`.
    rows = [
        '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","uuid":"pcb-bom-1"}|',
        '{"type":"META","ticket":2,"id":"m1"}||{"title":"BomBoard"}|',
        '{"type":"LINE","ticket":3,"id":"o1"}||'
        '{"layerId":11,"startX":0,"startY":0,"endX":900,"endY":0,"width":5}|',
        # 100-mil radius quarter-circle arc from (900.2, 0) to (1000, 100) (+90 deg CCW)
        '{"type":"ARC","ticket":4,"id":"o2"}||'
        '{"layerId":11,"startX":900.2,"startY":0,"endX":1000,"endY":100,"angle":90,"width":5}|',
        '{"type":"LINE","ticket":5,"id":"o3"}||'
        '{"layerId":11,"startX":1000,"startY":100,"endX":1000,"endY":500,"width":5}|',
        '{"type":"LINE","ticket":6,"id":"o4"}||'
        '{"layerId":11,"startX":1000,"startY":500,"endX":0,"endY":500,"width":5}|',
        '{"type":"LINE","ticket":7,"id":"o5"}||'
        '{"layerId":11,"startX":0,"startY":500,"endX":0,"endY":0,"width":5}|',
        '{"type":"LINE","ticket":8,"id":"t1"}||'
        '{"layerId":1,"netName":"VDD","startX":100,"startY":100,"endX":400,"endY":100,"width":10}|',
    ]
    bom_epcb = tmp_path / "bom_arc.epcb2"
    bom_epcb.write_bytes(b"\xef\xbb\xbf" + ("\r\n".join(rows) + "\r\n").encode("utf-8"))

    docs = pcb_documents(bom_epcb)
    assert len(docs) == 1
    assert docs[0].document_uuid == "pcb-bom-1"
    assert docs[0].title == "BomBoard"

    board = load_jlc_board(bom_epcb)
    assert board.name == "BomBoard"
    assert board.outline is not None
    outline_poly = Polygon(board.outline.exterior_mm)
    # 1000 x 500 mil minus one 100-mil corner fillet: (500000 - (10000 - pi*2500)) * MIL_TO_MM^2
    expected_area_mm2 = (500_000.0 - (10_000.0 - 0.25 * math.pi * 10_000.0)) * (MIL_TO_MM**2)
    assert math.isclose(outline_poly.area, expected_area_mm2, rel_tol=0.02)

    # 2. NaN arc angle must not turn into a bogus 360-deg sweep.
    assert _tessellate_arc_mm((0.0, 0.0), (10.0, 0.0), float("nan")) == [(10.0, 0.0)]

    # 3. Protel2 block starting with FOOTPRINT key (previously broken by `" FOOTPRINT"` typo).
    protel = (
        "PROTEL NETLIST 2.0\n[\nFOOTPRINT\nC0402\nDESIGNATOR\nC7\n"
        "PARTTYPE\n100nF\n]\n(\nGND\nC7-1\n)\n"
    )
    pins, meta = parse_protel2_netlist_pins(protel)
    assert len(pins) == 1
    assert pins[0].designator == "C7"
    assert pins[0].footprint == "C0402"
    assert pins[0].value == "100nF"
    assert meta["C7"]["footprint"] == "C0402"

    # 4. UTF-8 BOM on EDA JSON netlist string, bytes, and .json file.
    nl_json = json.dumps({"primitive_pins": [{"designator": "R1", "pin": "1", "net": "VCC"}]})
    assert len(extract_pinout_from_eda_netlist("\ufeff" + nl_json).components) == 1
    assert len(extract_project_pinout(b"\xef\xbb\xbf" + nl_json.encode("utf-8")).components) == 1
    nl_file = tmp_path / "bom_netlist.json"
    nl_file.write_bytes(b"\xef\xbb\xbf" + nl_json.encode("utf-8"))
    assert len(extract_project_pinout(nl_file).components) == 1


def test_schematic_snap_enforces_euclidean_distance() -> None:
    from eprjphys.adapters.jlc_schematic import extract_project_pinout

    # Two pins 4.214 units apart (e.g. (0.01, 0.01) vs (2.99, 2.99), diagonal ~4.214)
    # previously fell into adjacent 3x3 buckets and were silently shorted.
    # Also test fine-grid adjacent pins at 1.6 and 2.5 units (> 1.5), and valid snaps <= 1.5.
    rows = [
        _record("DOCHEAD", "", {"docType": "SYMBOL", "uuid": "pin1"}),
        _record("PIN", "p1", {"number": "1", "x": 0, "y": 0}),
        _record("DOCHEAD", "", {"docType": "SCH_PAGE", "uuid": "sheet"}),
        # Case A: 4.214 units apart -> must remain isolated (VCC_12V vs GND)
        _record("COMPONENT", "c_vcc", {"symbol": "pin1", "designator": "J1", "x": 0.01, "y": 0.01}),
        _record("COMPONENT", "c_gnd", {"symbol": "pin1", "designator": "J2", "x": 2.99, "y": 2.99}),
        _record("NET_LABEL", "l_vcc", {"x": 0.01, "y": 0.01, "name": "VCC_12V"}),
        _record("NET_LABEL", "l_gnd", {"x": 2.99, "y": 2.99, "name": "GND"}),
        # Case B: Fine-grid adjacent pins 1.6 units apart (> _SNAP_TOLERANCE=1.5) -> isolated
        _record("COMPONENT", "c_fg1", {"symbol": "pin1", "designator": "R1", "x": 50.0, "y": 0.0}),
        _record("COMPONENT", "c_fg2", {"symbol": "pin1", "designator": "R2", "x": 51.6, "y": 0.0}),
        _record("NET_LABEL", "l_fg1", {"x": 50.0, "y": 0.0, "name": "SIG_A"}),
        _record("NET_LABEL", "l_fg2", {"x": 51.6, "y": 0.0, "name": "SIG_B"}),
        # Case C: Within _SNAP_TOLERANCE (1.5 units exact & 1.49 diagonal) -> must snap
        _record(
            "COMPONENT", "c_ok1", {"symbol": "pin1", "designator": "R3", "x": 100.75, "y": 0.0}
        ),
        _record("NET_LABEL", "l_ok1", {"x": 102.25, "y": 0.0, "name": "SNAP_EXACT"}),
        _record("COMPONENT", "c_ok2", {"symbol": "pin1", "designator": "R4", "x": 120.0, "y": 0.0}),
        _record("NET_LABEL", "l_ok2", {"x": 121.0, "y": 1.0, "name": "SNAP_DIAG"}),
    ]
    netlist = extract_project_pinout(
        "".join(rows).encode(), filename="snap_dist.esch2", include_pcb_parity=False
    )
    by_ref = {p.designator: p.net for p in netlist.iter_pins()}
    assert by_ref == {
        "J1": "VCC_12V",
        "J2": "GND",
        "R1": "SIG_A",
        "R2": "SIG_B",
        "R3": "SNAP_EXACT",
        "R4": "SNAP_DIAG",
    }


def test_schematic_mid_segment_t_junctions_and_crossing_isolation() -> None:
    from eprjphys.adapters.jlc_schematic import extract_project_pinout

    rows = [
        _record("DOCHEAD", "", {"docType": "SYMBOL", "uuid": "pin1"}),
        _record("PIN", "p1", {"number": "1", "x": 0, "y": 0}),
        _record("DOCHEAD", "", {"docType": "SCH_PAGE", "uuid": "sheet"}),
        # 1. Horizontal wire (0, 0) -> (100, 0) with:
        #    - mid-segment floating NET_LABEL at (25, 0)
        #    - mid-segment component pin R2.1 at (50, 0)
        #    - mid-segment branch wire (75, 0) -> (75, 40) feeding R3.1
        _record("WIRE", "w_h", {"dots": [0, 0, 100, 0]}),
        _record("NET_LABEL", "l_h", {"x": 25, "y": 0, "name": "BUS_H"}),
        _record("COMPONENT", "c_r2", {"symbol": "pin1", "designator": "R2", "x": 50, "y": 0}),
        _record("WIRE", "w_h_branch", {"dots": [75, 0, 75, 40]}),
        _record("COMPONENT", "c_r3", {"symbol": "pin1", "designator": "R3", "x": 75, "y": 40}),
        # 2. Vertical wire (200, 0) -> (200, 100) with mid-segment pin R4.1 at (200, 50)
        #    and mid-segment label at (200, 20)
        _record("WIRE", "w_v", {"dots": [200, 0, 200, 100]}),
        _record("NET_LABEL", "l_v", {"x": 200, "y": 20, "name": "BUS_V"}),
        _record("COMPONENT", "c_r4", {"symbol": "pin1", "designator": "R4", "x": 200, "y": 50}),
        # 3. Diagonal wire (300, 0) -> (400, 100) with mid-segment pin R5.1 at (350, 50)
        #    and branch wire (370, 70) -> (420, 70) feeding R6.1
        _record("WIRE", "w_d", {"dots": [300, 0, 400, 100], "net": "BUS_D"}),
        _record("COMPONENT", "c_r5", {"symbol": "pin1", "designator": "R5", "x": 350, "y": 50}),
        _record("WIRE", "w_d_branch", {"dots": [370, 70, 420, 70]}),
        _record("COMPONENT", "c_r6", {"symbol": "pin1", "designator": "R6", "x": 420, "y": 70}),
        # 4. Zero-length degenerate wire segment must not cause division by zero
        _record("WIRE", "w_deg", {"dots": [500, 0, 500, 0], "net": "DEG_NET"}),
        _record("COMPONENT", "c_r7", {"symbol": "pin1", "designator": "R7", "x": 500, "y": 0}),
        # 5. Crossing wires without junction at (650, 0) must stay isolated
        _record("WIRE", "w_cross_h", {"dots": [600, 0, 700, 0], "net": "CROSS_H"}),
        _record("WIRE", "w_cross_v", {"dots": [650, -50, 650, 50], "net": "CROSS_V"}),
        _record("COMPONENT", "c_xh", {"symbol": "pin1", "designator": "U1", "x": 600, "y": 0}),
        _record("COMPONENT", "c_xv", {"symbol": "pin1", "designator": "U2", "x": 650, "y": 50}),
    ]
    netlist = extract_project_pinout(
        "".join(rows).encode(), filename="tjunction.esch2", include_pcb_parity=False
    )
    by_ref = {p.designator: p.net for p in netlist.iter_pins()}
    assert by_ref == {
        "R2": "BUS_H",
        "R3": "BUS_H",
        "R4": "BUS_V",
        "R5": "BUS_D",
        "R6": "BUS_D",
        "R7": "DEG_NET",
        "U1": "CROSS_H",
        "U2": "CROSS_V",
    }


def test_parse_record_and_schematic_support_trailing_fields() -> None:
    from eprjphys.adapters.jlc_records import parse_record
    from eprjphys.adapters.jlc_schematic import extract_project_pinout

    wire_line = b'{"type":"WIRE","id":"w1"}||{"dots":[0,0,50,0]}|extra\n'
    label_line = b'{"type":"NET_LABEL","id":"l1"}||{"x":50,"y":0,"name":"VCC_3V3"}|extra\n'
    assert parse_record(wire_line, frozenset({"WIRE"})) == ("WIRE", "w1", {"dots": [0, 0, 50, 0]})
    assert parse_record(label_line, frozenset({"NET_LABEL"})) == (
        "NET_LABEL",
        "l1",
        {"x": 50, "y": 0, "name": "VCC_3V3"},
    )

    rows = [
        _record("DOCHEAD", "", {"docType": "SYMBOL", "uuid": "res"}),
        _record("PIN", "p1", {"number": "1", "x": 0, "y": 0}),
        '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"page1"}|extra\n',
        _record("COMPONENT", "c1", {"symbol": "res", "designator": "R1", "x": 0, "y": 0}),
        wire_line.decode("utf-8"),
        label_line.decode("utf-8"),
    ]
    netlist = extract_project_pinout(
        "".join(rows).encode("utf-8"), filename="trailing.esch2", include_pcb_parity=False
    )
    by_pin = {(p.designator, p.pin_number): p.net for p in netlist.iter_pins()}
    assert by_pin == {("R1", "1"): "VCC_3V3"}
    assert netlist.parse_warnings == ()


def test_schematic_malformed_record_lines_emit_aggregated_warnings() -> None:
    from eprjphys.adapters.jlc_records import parse_record_checked
    from eprjphys.adapters.jlc_schematic import extract_project_pinout

    _, err_delim = parse_record_checked(b"not-a-valid-record\n", frozenset({"WIRE"}))
    assert err_delim is not None and err_delim.code == "missing_delimiter"
    _, err_hdr = parse_record_checked(b'{"type":"WIRE", broken||{"dots":[0,0]}|\n', frozenset({"WIRE"}))
    assert err_hdr is not None and err_hdr.code == "invalid_header"
    _, err_pay = parse_record_checked(b'{"type":"WIRE","id":"w1"}||{"dots":[0,0\n', frozenset({"WIRE"}))
    assert err_pay is not None and err_pay.code == "invalid_payload"
    _, err_nonobj = parse_record_checked(b'{"type":"WIRE","id":"w2"}||[1,2,3]|\n', frozenset({"WIRE"}))
    assert err_nonobj is not None and err_nonobj.code == "non_object_payload"

    rows = [
        _record("DOCHEAD", "", {"docType": "SYMBOL", "uuid": "res"}),
        _record("PIN", "p1", {"number": "1", "x": 0, "y": 0}),
        _record("DOCHEAD", "", {"docType": "SCH_PAGE", "uuid": "page1"}),
        _record("COMPONENT", "c1", {"symbol": "res", "designator": "R1", "x": 0, "y": 0}),
        "missing-delimiter-line-5\n",
        "missing-delimiter-line-6\n",
        '{"type":"WIRE", broken||{"dots":[0,0,10,0]}|\n',
        '{"type":"WIRE","id":"w_trunc"}||{"dots":[0,0,10\n',
        '{"type":"NET_LABEL","id":"l_arr"}||["not-an-object"]|\n',
    ]
    netlist = extract_project_pinout(
        "".join(rows).encode("utf-8"), filename="damaged.esch2", include_pcb_parity=False
    )
    warns = netlist.parse_warnings
    assert len(warns) == 4
    assert any(
        "Skipped 2" in w and "damaged.esch2 line 5" in w and "missing '||'" in w for w in warns
    )
    assert any(
        "Skipped 1" in w and "damaged.esch2 line 7" in w and "invalid record header" in w
        for w in warns
    )
    assert any(
        "Skipped 1" in w and "damaged.esch2 line 8" in w and "WIRE 'w_trunc'" in w
        and "invalid record payload" in w
        for w in warns
    )
    assert any(
        "Skipped 1" in w and "damaged.esch2 line 9" in w and "NET_LABEL 'l_arr'" in w
        and "expected a JSON object" in w
        for w in warns
    )


def test_schematic_blank_lines_and_unwanted_records_remain_silent() -> None:
    from eprjphys.adapters.jlc_records import parse_record_checked
    from eprjphys.adapters.jlc_schematic import extract_project_pinout

    assert parse_record_checked(b"   \r\n", frozenset({"WIRE"})) == (None, None)
    assert parse_record_checked(b"\xef\xbb\xbf  \n", frozenset({"WIRE"})) == (None, None)
    assert parse_record_checked(
        b'{"type":"FONTSTYLE","id":"fs1"}||{"name":"default"}|\n', frozenset({"WIRE"})
    ) == (None, None)

    rows = [
        "\n",
        "   \r\n",
        _record("DOCHEAD", "", {"docType": "SYMBOL", "uuid": "res"}),
        _record("FONTSTYLE", "fs1", {"name": "default"}),
        _record("PIN", "p1", {"number": "1", "x": 0, "y": 0}),
        "",
        _record("DOCHEAD", "", {"docType": "SCH_PAGE", "uuid": "page1"}),
        _record("LINESTYLE", "ls1", {"width": 1}),
        _record("COMPONENT", "c1", {"symbol": "res", "designator": "R1", "x": 0, "y": 0}),
        _record("WIRE", "w1", {"dots": [0, 0, 10, 0], "net": "SIG_OK"}),
        "   \n",
    ]
    netlist = extract_project_pinout(
        "".join(rows).encode("utf-8"), filename="clean_skips.esch2", include_pcb_parity=False
    )
    by_pin = {(p.designator, p.pin_number): p.net for p in netlist.iter_pins()}
    assert by_pin == {("R1", "1"): "SIG_OK"}
    assert netlist.parse_warnings == ()


@pytest.mark.parametrize(
    ("bad_dochead", "expected_reason"),
    [
        (
            '{"type":"DOCHEAD","ticket":99}||{"docType":"SCH_PAGE","uuid":"page2"\n',
            "invalid record payload",
        ),
        (
            '{"type":"DOCHEAD", broken||{"docType":"SCH_PAGE","uuid":"page2"}|\n',
            "invalid record header",
        ),
        (
            '{"type":"DOCHEAD"}{"docType":"SCH_PAGE","uuid":"page2"}|\n',
            "missing '||'",
        ),
    ],
)
def test_corrupted_dochead_isolates_subsequent_primitives_and_warns(
    bad_dochead: str, expected_reason: str
) -> None:
    from eprjphys.adapters.jlc_schematic import extract_project_pinout

    rows = [
        _record("DOCHEAD", "", {"docType": "SYMBOL", "uuid": "res"}),
        _record("PIN", "p1", {"number": "1", "x": 0, "y": 0}),
        _record("DOCHEAD", "", {"docType": "SCH_PAGE", "uuid": "page1"}),
        _record("META", "m1", {"title": "Page1"}),
        _record("COMPONENT", "c1", {"symbol": "res", "designator": "R1", "x": 0, "y": 0}),
        _record("WIRE", "w1", {"dots": [0, 0, 20, 0], "net": "NET_P1"}),
        # Corrupted DOCHEAD for a second page: must reset page state and emit warning.
        bad_dochead,
        # Primitives belonging to the corrupted page must NOT leak into Page1.
        _record("COMPONENT", "c2", {"symbol": "res", "designator": "R2", "x": 0, "y": 0}),
        _record("WIRE", "w2", {"dots": [0, 0, 20, 0], "net": "LEAKED_NET"}),
        # A subsequent valid page should still parse normally.
        _record("DOCHEAD", "", {"docType": "SCH_PAGE", "uuid": "page3"}),
        _record("META", "m3", {"title": "Page3"}),
        _record("COMPONENT", "c3", {"symbol": "res", "designator": "R3", "x": 0, "y": 0}),
        _record("WIRE", "w3", {"dots": [0, 0, 20, 0], "net": "NET_P3"}),
    ]
    netlist = extract_project_pinout(
        "".join(rows).encode("utf-8"), filename="bad_dochead.esch2", include_pcb_parity=False
    )
    by_pin = {(p.designator, p.pin_number): p.net for p in netlist.iter_pins()}
    assert by_pin == {("R1", "1"): "NET_P1", ("R3", "1"): "NET_P3"}
    assert "R2" not in {p.designator for p in netlist.iter_pins()}
    assert any(
        "DOCHEAD" in w and "bad_dochead.esch2 line 7" in w and expected_reason in w
        for w in netlist.parse_warnings
    )


def _tombstone(kind: str, rid: str) -> str:
    return f"{json.dumps({'type': kind, 'id': rid})}|||\n"


def test_schematic_wire_overwrite_replaces_segments_and_updates_net() -> None:
    from eprjphys.adapters.jlc_schematic import (
        extract_project_pinout,
        extract_schematic_layout_snapshot,
    )

    rows = [
        _record("DOCHEAD", "", {"docType": "SYMBOL", "uuid": "pin1"}),
        _record("PIN", "p1", {"number": "1", "x": 0, "y": 0}),
        _record("DOCHEAD", "", {"docType": "SCH_PAGE", "uuid": "sheet"}),
        _record("COMPONENT", "c_r1", {"symbol": "pin1", "designator": "R1", "x": 0, "y": 0}),
        _record("COMPONENT", "c_r2", {"symbol": "pin1", "designator": "R2", "x": 50, "y": 0}),
        _record("COMPONENT", "c_r3", {"symbol": "pin1", "designator": "R3", "x": 200, "y": 0}),
        _record("COMPONENT", "c_r4", {"symbol": "pin1", "designator": "R4", "x": 250, "y": 0}),
        _record("COMPONENT", "c_r5", {"symbol": "pin1", "designator": "R5", "x": 400, "y": 0}),
        # Initial wire e_w1 connects R1.1 <-> R2.1 with NET_OLD
        _record("WIRE", "e_w1", {"dots": [0, 0, 50, 0], "net": "NET_OLD"}),
        # Append-log update: e_w1 moved to connect R3.1 <-> R4.1 with NET_NEW
        _record("WIRE", "e_w1", {"dots": [200, 0, 250, 0], "net": "NET_NEW"}),
        # Wire e_w2 initially named STALE_WNET, then updated with cleared net name
        _record("WIRE", "e_w2", {"dots": [400, 0, 420, 0], "net": "STALE_WNET"}),
        _record("WIRE", "e_w2", {"dots": [400, 0, 420, 0]}),
    ]
    data = "".join(rows).encode()
    netlist = extract_project_pinout(data, filename="wire_overwrite.esch2", include_pcb_parity=False)
    by_pin = {(p.designator, p.pin_number): p.net for p in netlist.iter_pins()}
    assert by_pin[("R1", "1")] == ""
    assert by_pin[("R2", "1")] == ""
    assert by_pin[("R3", "1")] == "NET_NEW"
    assert by_pin[("R4", "1")] == "NET_NEW"
    assert by_pin[("R5", "1")] == ""

    layout = extract_schematic_layout_snapshot(data, filename="wire_overwrite.esch2")
    w1_segs = [w for w in layout.wires if w.wire_id == "e_w1"]
    assert len(w1_segs) == 1
    assert w1_segs[0].start == (200.0, 0.0)
    assert w1_segs[0].end == (250.0, 0.0)


def test_schematic_net_label_tombstone_and_rename() -> None:
    from eprjphys.adapters.jlc_schematic import (
        extract_project_pinout,
        extract_schematic_layout_snapshot,
    )

    rows = [
        _record("DOCHEAD", "", {"docType": "SYMBOL", "uuid": "u3"}),
        _record("PIN", "p1", {"number": "1", "x": 0, "y": 0}),
        _record("PIN", "p2", {"number": "2", "x": 0, "y": 20}),
        _record("PIN", "p3", {"number": "3", "x": 0, "y": 40}),
        _record("DOCHEAD", "", {"docType": "SCH_PAGE", "uuid": "sheet"}),
        _record("COMPONENT", "c_u1", {"symbol": "u3", "designator": "U1", "x": 100, "y": 100}),
        _record("NET_LABEL", "e_nl1", {"x": 100, "y": 100, "name": "DELETED_NET"}),
        _record("NET_LABEL", "e_nl2", {"x": 100, "y": 120, "name": "STALE_NAME"}),
        _record("NET_LABEL", "e_nl3", {"x": 100, "y": 140, "name": "CLEARED_NAME"}),
        # Tombstone e_nl1, rename e_nl2 in place, clear e_nl3 text
        _tombstone("NET_LABEL", "e_nl1"),
        _record("NET_LABEL", "e_nl2", {"x": 100, "y": 120, "name": "FRESH_NAME"}),
        _record("NET_LABEL", "e_nl3", {"x": 100, "y": 140, "name": ""}),
    ]
    data = "".join(rows).encode()
    netlist = extract_project_pinout(data, filename="label_edit.esch2", include_pcb_parity=False)
    by_pin = {(p.designator, p.pin_number): p.net for p in netlist.iter_pins()}
    assert by_pin[("U1", "1")] == ""
    assert by_pin[("U1", "2")] == "FRESH_NAME"
    assert by_pin[("U1", "3")] == ""

    layout = extract_schematic_layout_snapshot(data, filename="label_edit.esch2")
    assert [lbl.text for lbl in layout.labels] == ["FRESH_NAME"]


def test_schematic_no_connect_tombstone_and_move() -> None:
    from eprjphys.adapters.jlc_schematic import extract_project_pinout

    rows = [
        _record("DOCHEAD", "", {"docType": "SYMBOL", "uuid": "u3"}),
        _record("PIN", "p1", {"number": "1", "x": 0, "y": 0}),
        _record("PIN", "p2", {"number": "2", "x": 0, "y": 20}),
        _record("PIN", "p3", {"number": "3", "x": 0, "y": 40}),
        _record("DOCHEAD", "", {"docType": "SCH_PAGE", "uuid": "sheet"}),
        _record("COMPONENT", "c_u2", {"symbol": "u3", "designator": "U2", "x": 100, "y": 100}),
        _record("NO_CONNECT", "e_nc1", {"x": 100, "y": 100}),
        _record("NO_CONNECT", "e_nc2", {"x": 100, "y": 120}),
        # Delete e_nc1 and move e_nc2 from pin 2 to pin 3
        _tombstone("NO_CONNECT", "e_nc1"),
        _record("NO_CONNECT", "e_nc2", {"x": 100, "y": 140}),
    ]
    netlist = extract_project_pinout(
        "".join(rows).encode(), filename="nc_edit.esch2", include_pcb_parity=False
    )
    by_pin = {(p.designator, p.pin_number): p.no_connect for p in netlist.iter_pins()}
    assert by_pin[("U2", "1")] is False
    assert by_pin[("U2", "2")] is False
    assert by_pin[("U2", "3")] is True


def test_schematic_attr_overwrite_reuse_grouped_lines_and_idless_compat() -> None:
    from eprjphys.adapters.jlc_schematic import extract_project_pinout

    rows = [
        _record("DOCHEAD", "", {"docType": "SYMBOL", "uuid": "pin1"}),
        _record("PIN", "p1", {"number": "1", "x": 0, "y": 0}),
        _record("DOCHEAD", "", {"docType": "SCH_PAGE", "uuid": "sheet"}),
        # 1. ATTR overwrite and tombstone + rid reuse
        _record("COMPONENT", "c_u1", {"symbol": "pin1", "x": 0, "y": 0}),
        _record("ATTR", "a_des", {"parentId": "c_u1", "key": "Designator", "value": "U_OLD"}),
        _record("ATTR", "a_des", {"parentId": "c_u1", "key": "Designator", "value": "U1"}),
        _record("ATTR", "a_val", {"parentId": "c_u1", "key": "Value", "value": "OLD_VAL"}),
        _tombstone("ATTR", "a_val"),
        _record("ATTR", "a_val", {"parentId": "c_u1", "key": "Value", "value": "REUSED_VAL"}),
        # Wire net ATTR with (x, y) updated to new name & location
        _record("COMPONENT", "c_p1", {"symbol": "pin1", "designator": "P1", "x": 0, "y": 50}),
        _record("COMPONENT", "c_p2", {"symbol": "pin1", "designator": "P2", "x": 20, "y": 50}),
        _record("WIRE", "w_a", {"dots": [20, 50, 40, 50]}),
        _record(
            "ATTR",
            "a_net",
            {"parentId": "w_a", "key": "NET", "value": "OLD_ATTR_NET", "x": 0, "y": 50},
        ),
        _record(
            "ATTR",
            "a_net",
            {"parentId": "w_a", "key": "NET", "value": "NEW_ATTR_NET", "x": 20, "y": 50},
        ),
        # 2. Grouped LINE: multiple distinct rids share lineGroup "g1";
        #    update l_seg1 and tombstone l_seg2 while keeping l_seg1 & l_seg3 live.
        _record("COMPONENT", "c_g1", {"symbol": "pin1", "designator": "G1", "x": 100, "y": 0}),
        _record("COMPONENT", "c_g2", {"symbol": "pin1", "designator": "G2", "x": 120, "y": 0}),
        _record("COMPONENT", "c_g3", {"symbol": "pin1", "designator": "G3", "x": 140, "y": 0}),
        _record("COMPONENT", "c_g4", {"symbol": "pin1", "designator": "G4", "x": 100, "y": 40}),
        _record("WIRE", "g1", {"net": "GRP_NET"}),
        # l_seg1 starts on G4 (100,40)->(120,40), then moves to G1 (100,0)->(110,0)
        _record("LINE", "l_seg1", {"lineGroup": "g1", "startX": 100, "startY": 40, "endX": 120, "endY": 40}),
        _record("LINE", "l_seg1", {"lineGroup": "g1", "startX": 100, "startY": 0, "endX": 110, "endY": 0}),
        # l_seg2 connects G2 (120,0)->(130,0), then is tombstoned
        _record("LINE", "l_seg2", {"lineGroup": "g1", "startX": 120, "startY": 0, "endX": 130, "endY": 0}),
        _tombstone("LINE", "l_seg2"),
        # l_seg3 connects G3 (140,0)->(150,0)
        _record("LINE", "l_seg3", {"lineGroup": "g1", "startX": 140, "startY": 0, "endX": 150, "endY": 0}),
        # 3. Legacy ID-less records (rid="") must not overwrite each other
        _record("COMPONENT", "c_l1", {"symbol": "pin1", "designator": "L1", "x": 200, "y": 0}),
        _record("COMPONENT", "c_l2", {"symbol": "pin1", "designator": "L2", "x": 220, "y": 0}),
        _record("COMPONENT", "c_l3", {"symbol": "pin1", "designator": "L3", "x": 240, "y": 0}),
        _record("COMPONENT", "c_l4", {"symbol": "pin1", "designator": "L4", "x": 260, "y": 0}),
        _record("NET_LABEL", "", {"x": 200, "y": 0, "name": "ANON_A"}),
        _record("NET_LABEL", "", {"x": 220, "y": 0, "name": "ANON_B"}),
        _record("NO_CONNECT", "", {"x": 240, "y": 0}),
        _record("NO_CONNECT", "", {"x": 260, "y": 0}),
    ]
    netlist = extract_project_pinout(
        "".join(rows).encode(), filename="attr_line_compat.esch2", include_pcb_parity=False
    )
    by_ref = {p.designator: p for p in netlist.iter_pins()}
    assert "U_OLD" not in by_ref
    assert by_ref["U1"].value == "REUSED_VAL"
    assert by_ref["P1"].net == ""
    assert by_ref["P2"].net == "NEW_ATTR_NET"
    assert by_ref["G1"].net == "GRP_NET"
    assert by_ref["G2"].net == ""
    assert by_ref["G3"].net == "GRP_NET"
    assert by_ref["G4"].net == ""
    assert by_ref["L1"].net == "ANON_A"
    assert by_ref["L2"].net == "ANON_B"
    assert by_ref["L3"].no_connect is True
    assert by_ref["L4"].no_connect is True
