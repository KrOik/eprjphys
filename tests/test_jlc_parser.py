"""Unit tests for JLC EDA (.eprj3 / .epro2) board parser and board power-intent drafting."""

from __future__ import annotations

import math
import zipfile
from pathlib import Path

import pytest

from eprjphys.adapters.jlc_eprj3 import _tessellate_arc_mm, load_jlc_board
from eprjphys.core.intent import draft_power_intent_from_board
from eprjphys.core.units import MIL_TO_MM, oz_to_m

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "public"
MINI_EPRJ3 = FIXTURES_DIR / "mini_4layer.eprj3"
MINI_EPRO2 = FIXTURES_DIR / "mini_2layer.epro2"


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
