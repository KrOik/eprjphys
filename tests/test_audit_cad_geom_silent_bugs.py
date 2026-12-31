"""Regression tests for CAD parsing, stackup mapping, passive values, and PDN import."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest
from shapely.geometry import Polygon

from eprjphys.adapters.jlc_eprj3 import load_jlc_board
from eprjphys.adapters.kicad_pcb import load_kicad_board
from eprjphys.adapters.pdn_importers import hydrate_texts
from eprjphys.core.intent import draft_power_intent_from_board
from eprjphys.core.ir import BoardGeometry, Component, Pad, StackupLayer, TraceSegment
from eprjphys.core.passive_fields import (
    capacitor_fields,
    inductor_fields,
    quantity,
    reactive,
    resistance,
)
from eprjphys.core.spice_passive import number as spice_number
from eprjphys.core.spice_passive import parse_spice
from eprjphys.core.stackup_presets import detect_stackup_preset, get_stackup_preset
from eprjphys.core.units import MM_TO_METERS
from eprjphys.server.thermal_study import thermal_trial
from eprjphys.solvers import solve_dc_ir_from_board
from eprjphys.solvers.copper_dfm import run_copper_dfm
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.padcheck_2d import run_padcheck


def _jlc_rec(rtype: str, rid: str, payload: dict[str, object]) -> str:
    hdr = json.dumps({"type": rtype, "id": rid}, separators=(",", ":"))
    pl = json.dumps(payload, separators=(",", ":"))
    return f"{hdr}||{pl}|"


@pytest.mark.parametrize("shape", ["oval", "rect"])
def test_bug1_elongated_tht_pads_do_not_guillotine_inner_power_plane_kicad(
    tmp_path: Path,
    shape: str,
) -> None:
    """2.54 mm pitch 1x3 oval THT header (3.0x1.5 mm land, 1.0 mm drill) must not sever In1.Cu."""
    pcb_text = """(kicad_pcb (version 20240108) (general (thickness 1.6))
      (layers
        (0 "F.Cu" signal)
        (1 "In1.Cu" signal)
        (2 "In2.Cu" signal)
        (31 "B.Cu" signal)
        (44 "Edge.Cuts" user)
      )
      (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts"))
      (net 1 "VDD")
      (net 2 "GND")
      (zone (net 1) (net_name "VDD") (layer "In1.Cu")
        (polygon (pts (xy 2 6.7) (xy 28 6.7) (xy 28 13.3) (xy 2 13.3)))
        (filled_polygon (layer "In1.Cu")
          (pts (xy 2 6.7) (xy 28 6.7) (xy 28 13.3) (xy 2 13.3))))
      (footprint "Connector_PinHeader_2.54mm:PinHeader_1x03" (layer "F.Cu") (at 15 7.46)
        (property "Reference" "J1") (property "Value" "Conn_01x03")
        (pad "1" thru_hole oval (at 0 0) (size 3.0 1.5) (drill 1.0)
          (layers "*.Cu" "*.Mask") (net 2 "GND"))
        (pad "2" thru_hole oval (at 0 2.54) (size 3.0 1.5) (drill 1.0)
          (layers "*.Cu" "*.Mask") (net 2 "GND"))
        (pad "3" thru_hole oval (at 0 5.08) (size 3.0 1.5) (drill 1.0)
          (layers "*.Cu" "*.Mask") (net 2 "GND"))
      )
      (footprint "Package:SRC" (layer "F.Cu") (at 4 10)
        (property "Reference" "U_SRC") (property "Value" "VRM")
        (pad "1" thru_hole circle (at 0 0) (size 1.6 1.6) (drill 0.8)
          (layers "*.Cu") (net 1 "VDD"))
      )
      (footprint "Package:DST" (layer "F.Cu") (at 26 10)
        (property "Reference" "U_DST") (property "Value" "LOAD")
        (pad "1" thru_hole circle (at 0 0) (size 1.6 1.6) (drill 0.8)
          (layers "*.Cu") (net 1 "VDD"))
      )
    )"""
    pcb_path = tmp_path / "tht_header.kicad_pcb"
    pcb_path.write_text(pcb_text.replace("thru_hole oval", f"thru_hole {shape}"), encoding="utf-8")
    board = load_kicad_board(pcb_path)

    gnd_tht_vias = [v for v in board.vias if v.net == "GND" and v.is_tht_pad]
    assert len(gnd_tht_vias) == 3
    for via in gnd_tht_vias:
        assert via.pad_mm == pytest.approx(1.5)

    res = solve_dc_ir_from_board(
        board,
        net="VDD",
        v_source=3.3,
        total_current_a=1.0,
        source_refs=["U_SRC"],
        sink_refs=["U_DST"],
        dx_mm=0.25,
        dy_mm=0.25,
    )
    assert 0.0 < res.max_ir_drop_v < 0.05


@pytest.mark.parametrize("shape", ["OVAL", "RECT"])
def test_bug1_elongated_tht_pads_do_not_guillotine_inner_power_plane_jlc(
    tmp_path: Path,
    shape: str,
) -> None:
    """JLC 120x60 mil oval THT pads on 100 mil pitch must preserve inner plane continuity."""
    lines = [
        _jlc_rec("DOCHEAD", "", {"docType": "FOOTPRINT", "uuid": "fp_hdr3"}),
        _jlc_rec("CANVAS", "c0", {"originX": 0, "originY": 0}),
        *[
            _jlc_rec(
                "PAD",
                f"p{i}",
                {
                    "num": str(i),
                    "layerId": 12,
                    "centerX": 0,
                    "centerY": (i - 2) * 100,
                    "plated": True,
                    "defaultPad": {"padType": shape, "width": 120, "height": 60},
                    "hole": {"holeType": "ROUND", "width": 40, "height": 40},
                },
            )
            for i in (1, 2, 3)
        ],
        _jlc_rec("DOCHEAD", "", {"docType": "FOOTPRINT", "uuid": "fp_pin1"}),
        _jlc_rec("CANVAS", "c1", {"originX": 0, "originY": 0}),
        _jlc_rec(
            "PAD",
            "ps",
            {
                "num": "1",
                "layerId": 12,
                "centerX": 0,
                "centerY": 0,
                "plated": True,
                "defaultPad": {"padType": "ROUND", "width": 60, "height": 60},
                "hole": {"holeType": "ROUND", "width": 30, "height": 30},
            },
        ),
        _jlc_rec("DOCHEAD", "", {"docType": "PCB"}),
        _jlc_rec("LAYER", '["LAYER",1]', {"layerId": 1, "layerType": "TOP", "layerName": "Top"}),
        _jlc_rec(
            "LAYER", '["LAYER",15]', {"layerId": 15, "layerType": "SIGNAL", "layerName": "In1"}
        ),
        _jlc_rec(
            "LAYER", '["LAYER",16]', {"layerId": 16, "layerType": "SIGNAL", "layerName": "In2"}
        ),
        _jlc_rec("LAYER", '["LAYER",2]', {"layerId": 2, "layerType": "BOTTOM", "layerName": "Bot"}),
        _jlc_rec("NET", '["NET","VDD"]', {}),
        _jlc_rec("NET", '["NET","GND"]', {}),
        _jlc_rec(
            "POLY",
            "out",
            {
                "polyType": "BOARD_OUTLINE",
                "layerId": 11,
                "path": [0, 0, 1200, 0, 1200, 800, 0, 800, 0, 0],
            },
        ),
        _jlc_rec(
            "FILL",
            "f_vdd",
            {
                "layerId": 15,
                "netName": "VDD",
                "path": [100, 270, 1100, 270, 1100, 530, 100, 530, 100, 270],
            },
        ),
        _jlc_rec(
            "COMPONENT",
            "J1",
            {"x": 600, "y": 400, "angle": 0, "layerId": 1, "attrs": {"Footprint": "fp_hdr3"}},
        ),
        *[
            _jlc_rec("PAD_NET", json.dumps(["PAD_NET", "J1", str(i), f"p{i}"]), {"padNet": "GND"})
            for i in (1, 2, 3)
        ],
        _jlc_rec(
            "COMPONENT",
            "U_SRC",
            {"x": 180, "y": 400, "angle": 0, "layerId": 1, "attrs": {"Footprint": "fp_pin1"}},
        ),
        _jlc_rec("PAD_NET", json.dumps(["PAD_NET", "U_SRC", "1", "ps"]), {"padNet": "VDD"}),
        _jlc_rec(
            "COMPONENT",
            "U_DST",
            {"x": 1020, "y": 400, "angle": 0, "layerId": 1, "attrs": {"Footprint": "fp_pin1"}},
        ),
        _jlc_rec("PAD_NET", json.dumps(["PAD_NET", "U_DST", "1", "ps"]), {"padNet": "VDD"}),
    ]
    epru = tmp_path / "header_4l.epcb2"
    epru.write_text("\n".join(lines) + "\n", encoding="utf-8")
    board = load_jlc_board(epru)

    gnd_vias = [v for v in board.vias if v.net == "GND" and v.is_tht_pad]
    assert len(gnd_vias) == 3
    for via in gnd_vias:
        assert via.pad_mm == pytest.approx(60 * 0.0254)

    res = solve_dc_ir_from_board(
        board,
        net="VDD",
        v_source=3.3,
        total_current_a=1.0,
        source_refs=["U_SRC"],
        sink_refs=["U_DST"],
        dx_mm=0.25,
        dy_mm=0.25,
    )
    assert 0.0 < res.max_ir_drop_v < 0.05


def test_bug2_eia_3digit_m_tolerance_capacitors_and_mpn_agreement() -> None:
    """EIA 3-digit codes ending in 'M' (±20%) must not inflate by 1e6x or veto valid MPNs."""
    assert reactive("103M") == pytest.approx(10e-9)
    assert reactive("104M") == pytest.approx(100e-9)
    assert reactive("105M") == pytest.approx(1e-6)
    assert reactive("226M") == pytest.approx(22e-6)
    assert reactive("476M") == pytest.approx(47e-6)
    # Lowercase 'm' or explicit 'mF'/'MF' still represents millifarads.
    assert reactive("104m") == pytest.approx(0.104)
    assert reactive("10m") == pytest.approx(0.01)
    assert reactive("10mF") == pytest.approx(0.01)
    assert reactive("10MF") == pytest.approx(0.01)

    c_22u = Component(
        refdes="C1",
        component_id="c1",
        layer="F.Cu",
        x_mm=0.0,
        y_mm=0.0,
        value="226M",
        footprint_name="C0603",
        attributes={"Manufacturer Part": "CL10A226MQ8NRNC"},
    )
    cf_22u = capacitor_fields(c_22u)
    assert cf_22u.nominal == pytest.approx(22e-6)
    assert cf_22u.rated == pytest.approx(6.3)
    assert cf_22u.dielectric == "X5R"
    assert cf_22u.tolerance_pct == pytest.approx(20.0)
    assert cf_22u.evidence != "conflicting_part_ignored"
    model_22u = cf_22u.model(3.3)
    assert model_22u is not None and model_22u["nominal_f"] == pytest.approx(22e-6)

    c_100n = Component(
        refdes="C2",
        component_id="c2",
        layer="F.Cu",
        x_mm=0.0,
        y_mm=0.0,
        value="104M",
        footprint_name="C0402",
        attributes={"MPN": "GRM155R71H104ME14D"},
    )
    cf_100n = capacitor_fields(c_100n)
    assert cf_100n.nominal == pytest.approx(100e-9)
    assert cf_100n.rated == pytest.approx(50.0)
    assert cf_100n.dielectric == "X7R"
    assert cf_100n.model(3.3) is not None


def test_bug3_blind_buried_and_microvias_do_not_collide_with_backside_pads(
    tmp_path: Path,
) -> None:
    """Blind/buried/microvias in KiCad & JLC must carry true hole_type and not hit B.Cu pads."""
    kicad_text = """(kicad_pcb (version 20240108) (general (thickness 1.6))
      (layers
        (0 "F.Cu" signal)
        (1 "In1.Cu" signal)
        (2 "In2.Cu" signal)
        (31 "B.Cu" signal)
        (44 "Edge.Cuts" user)
      )
      (gr_rect (start 0 0) (end 20 20) (layer "Edge.Cuts"))
      (net 1 "SIG_TOP")
      (net 2 "SIG_MID")
      (net 3 "SIG_BOT")
      (via blind (at 10 10) (size 0.5) (drill 0.25) (layers "F.Cu" "In1.Cu") (net 1))
      (via blind (at 14 10) (size 0.5) (drill 0.25) (layers "In1.Cu" "In2.Cu") (net 2))
      (via micro (at 6 10) (size 0.3) (drill 0.1) (layers "F.Cu" "In1.Cu") (net 1))
      (footprint "Pkg:BGA" (layer "B.Cu") (at 10 10)
        (property "Reference" "U2") (property "Value" "IC")
        (pad "1" smd circle (at 0 0) (size 0.6 0.6) (layers "B.Cu") (net 3 "SIG_BOT"))
      )
    )"""
    kpath = tmp_path / "hdi_blind.kicad_pcb"
    kpath.write_text(kicad_text, encoding="utf-8")
    kboard = load_kicad_board(kpath)

    by_x = {round(v.x_mm, 1): v for v in kboard.vias}
    assert by_x[10.0].hole_type == "blind"
    assert by_x[14.0].hole_type == "buried"
    assert by_x[6.0].hole_type == "microvia"
    assert by_x[6.0].plating_m == pytest.approx(12.0e-6)

    dfm_k = run_copper_dfm(kboard)
    assert not [f for f in dfm_k["findings"] if f["code"] == "D001"]
    pc_k = run_padcheck(kboard)
    assert pc_k["summary"]["errors"] == 0

    # JLC blind / buried / microvia parity
    jlc_lines = [
        _jlc_rec("DOCHEAD", "", {"docType": "FOOTPRINT", "uuid": "fp_smd"}),
        _jlc_rec("CANVAS", "c0", {"originX": 0, "originY": 0}),
        _jlc_rec(
            "PAD",
            "p1",
            {
                "num": "1",
                "layerId": 1,
                "centerX": 0,
                "centerY": 0,
                "plated": False,
                "defaultPad": {"padType": "ROUND", "width": 24, "height": 24},
            },
        ),
        _jlc_rec("DOCHEAD", "", {"docType": "PCB"}),
        _jlc_rec("LAYER", '["LAYER",1]', {"layerId": 1, "layerType": "TOP", "layerName": "Top"}),
        _jlc_rec(
            "LAYER", '["LAYER",15]', {"layerId": 15, "layerType": "SIGNAL", "layerName": "In1"}
        ),
        _jlc_rec(
            "LAYER", '["LAYER",16]', {"layerId": 16, "layerType": "SIGNAL", "layerName": "In2"}
        ),
        _jlc_rec("LAYER", '["LAYER",2]', {"layerId": 2, "layerType": "BOTTOM", "layerName": "Bot"}),
        _jlc_rec(
            "POLY",
            "out",
            {
                "polyType": "BOARD_OUTLINE",
                "layerId": 11,
                "path": [0, 0, 800, 0, 800, 800, 0, 800, 0, 0],
            },
        ),
        _jlc_rec(
            "VIA",
            "v_blind",
            {
                "viaType": "BLIND",
                "centerX": 400,
                "centerY": 400,
                "viaDiameter": 20,
                "holeDiameter": 10,
                "startLayerId": 1,
                "endLayerId": 15,
                "netName": "SIG_TOP",
            },
        ),
        _jlc_rec(
            "VIA",
            "v_buried",
            {
                "viaType": "BLIND",
                "centerX": 550,
                "centerY": 400,
                "viaDiameter": 20,
                "holeDiameter": 10,
                "startLayerId": 15,
                "endLayerId": 16,
                "netName": "SIG_MID",
            },
        ),
        _jlc_rec(
            "VIA",
            "v_micro",
            {
                "viaType": "BLIND",
                "centerX": 250,
                "centerY": 400,
                "viaDiameter": 12,
                "holeDiameter": 4,
                "startLayerId": 1,
                "endLayerId": 15,
                "netName": "SIG_TOP",
            },
        ),
        _jlc_rec(
            "COMPONENT",
            "U2",
            {"x": 400, "y": 400, "angle": 0, "layerId": 2, "attrs": {"Footprint": "fp_smd"}},
        ),
        _jlc_rec("PAD_NET", json.dumps(["PAD_NET", "U2", "1", "p1"]), {"padNet": "SIG_BOT"}),
    ]
    jpath = tmp_path / "hdi_blind.epcb2"
    jpath.write_text("\n".join(jlc_lines) + "\n", encoding="utf-8")
    jboard = load_jlc_board(jpath)

    vtypes = [v.hole_type for v in jboard.vias]
    assert vtypes == ["blind", "buried", "microvia"]
    assert jboard.vias[2].plating_m == pytest.approx(12.0e-6)
    assert not [f for f in run_copper_dfm(jboard)["findings"] if f["code"] == "D001"]
    assert run_padcheck(jboard)["summary"]["errors"] == 0


def test_bug4_decimal_resistors_without_omega_and_buck_feedback_divider() -> None:
    """Standard E96 decimal resistor values ('45.3k', '4.7k', '10k 1%') must parse cleanly."""
    assert resistance("4.7k") == pytest.approx(4700.0)
    assert resistance("45.3k") == pytest.approx(45300.0)
    assert resistance("10.5K") == pytest.approx(10500.0)
    assert resistance("1.2M") == pytest.approx(1.2e6)
    assert resistance("2.5m") == pytest.approx(2.5e-3)
    assert resistance("10k 1%") == pytest.approx(10000.0)
    assert resistance("45.3k ±1% 1/16W") == pytest.approx(45300.0)
    assert resistance("4R7 1%") == pytest.approx(4.7)
    assert resistance("0R01 1% 1W") == pytest.approx(0.01)
    assert resistance("4.7k/0402") == pytest.approx(4700.0)

    # End-to-end Buck Vout derivation with SY8113B (Vfb = 0.6 V) and R1="45.3k 1%", R2="10.0k 1%"
    board = BoardGeometry(
        name="buck-decimal-fb",
        stackup=[StackupLayer("Top", 1, "copper", 35e-6)],
    )
    rows = {"12V": 0.0, "SW": 1.0, "3V3": 2.0, "FB": 3.0, "GND": 4.0}

    def add_comp(ref: str, x: float, val: str, pins: list[tuple[str, str]], **attrs: str) -> None:
        pfn = {str(i): fn for i, (_, fn) in enumerate(pins, 1) if fn}
        board.components.append(
            Component(ref, ref, "Top", x, 0.0, value=val, pin_functions=pfn, attributes=attrs)
        )
        for i, (net, _) in enumerate(pins, 1):
            board.pads.append(Pad(ref, str(i), net, "Top", x, rows[net], 0.5, 0.5))

    add_comp("J1", 1.0, "DC-Jack", [("12V", "VIN"), ("GND", "GND")])
    add_comp(
        "U1",
        3.0,
        "SY8113B",
        [("12V", "IN"), ("SW", "LX"), ("GND", "GND"), ("FB", "FB")],
    )
    add_comp("L1", 5.0, "4.7uH", [("SW", ""), ("3V3", "")])
    add_comp("R1", 7.0, "45.3k 1%", [("3V3", ""), ("FB", "")])
    add_comp("R2", 8.0, "10.0k 1%", [("FB", ""), ("GND", "")])
    add_comp("U2", 10.0, "MCU", [("3V3", "VDD"), ("GND", "GND")], supply_current="100mA")
    for net, y in rows.items():
        board.traces.append(TraceSegment(net, "Top", (0.0, y), (12.0, y), 0.4))

    intent = draft_power_intent_from_board(board)
    buck = next(r for r in intent.regulators if r.refdes == "U1")
    assert buck.voltage_v == pytest.approx(0.6 * (1.0 + 45.3 / 10.0), rel=1e-3)


def test_bug5_single_layer_aluminum_mcpcb_stackup_retained_in_kicad_and_jlc(
    tmp_path: Path,
) -> None:
    """1-layer Aluminum MCPCB must keep dielectric + aluminum base in KiCad & JLC and run cool."""
    kicad_1l_alu = """(kicad_pcb (version 20240108) (general (thickness 1.6))
      (layers
        (0 "F.Cu" signal)
        (44 "Edge.Cuts" user)
      )
      (setup
        (stackup
          (layer "F.Cu" (type "copper") (thickness 0.035))
          (layer "dielectric 1" (type "dielectric") (thickness 0.10)
            (material "Aluminum Thermal Dielectric") (epsilon_r 4.2))
          (layer "dielectric 2" (type "core") (thickness 1.465)
            (material "Aluminum Base") (epsilon_r 1.0))
        )
      )
      (gr_rect (start 0 0) (end 30 30) (layer "Edge.Cuts"))
      (net 1 "LED_A")
      (net 2 "LED_K")
      (footprint "LED_SMD:LED_3535" (layer "F.Cu") (at 15 15)
        (property "Reference" "D1") (property "Value" "CREE_XPG")
        (pad "1" smd rect (at -1.0 0) (size 1.2 2.4) (layers "F.Cu") (net 1 "LED_A"))
        (pad "2" smd rect (at 1.0 0) (size 1.2 2.4) (layers "F.Cu") (net 2 "LED_K"))
      )
    )"""
    kpath = tmp_path / "mcpcb_1l.kicad_pcb"
    kpath.write_text(kicad_1l_alu, encoding="utf-8")
    kboard = load_kicad_board(kpath)

    assert len(kboard.stackup) == 3
    det_k = detect_stackup_preset(kboard)
    assert det_k.preset_id == "JLC011610-ALU"
    assert det_k.confidence >= 0.85

    # Compare direct thermal_trial on parsed 1L MCPCB against reference JLC011610-ALU stackup
    ref_preset = get_stackup_preset("JLC011610-ALU")
    ref_board = BoardGeometry(
        name="ref-alu",
        stackup=[
            StackupLayer(
                name="F.Cu" if lyr.kind == "copper" else lyr.name,
                index=lyr.index,
                kind=lyr.kind,
                thickness_m=lyr.thickness_m,
                material=lyr.material,
                permittivity=lyr.permittivity,
                thermal_k_xy_w_per_mk=lyr.thermal_k_xy_w_per_mk,
                thermal_k_z_w_per_mk=lyr.thermal_k_z_w_per_mk,
            )
            for lyr in ref_preset.layers
        ],
        components=list(kboard.components),
        pads=list(kboard.pads),
        outline=kboard.outline,
        nets=dict(kboard.nets),
    )
    payload = dict(dx_mm=1.0, devices=[dict(refdes="D1", dissipation_w=2.0)])
    th_parsed = thermal_trial(kboard, payload, lambda dx: BoardDiscretization(kboard, dx))
    th_ref = thermal_trial(ref_board, payload, lambda dx: BoardDiscretization(ref_board, dx))
    assert abs(th_parsed["peak_temp_c"] - th_ref["peak_temp_c"]) < 5.0
    assert th_parsed["peak_temp_c"] < 150.0  # Was 219.83 C when substrate was dropped

    # JLC 1-layer Aluminum MCPCB parity
    jlc_1l_lines = [
        _jlc_rec("META", "META", {"title": "Jlc1LAlu"}),
        _jlc_rec(
            "LAYER",
            '["LAYER",1]',
            {"layerId": 1, "layerType": "TOP", "layerName": "Top Layer", "use": True},
        ),
        _jlc_rec(
            "LAYER",
            '["LAYER",2]',
            {"layerId": 2, "layerType": "BOTTOM", "layerName": "Bottom Layer", "use": False},
        ),
        _jlc_rec(
            "LAYER_PHYS",
            '["LAYER_PHYS",5]',
            {"zIndex": 999, "thickness": 0.8, "material": "Top Solder Mask"},
        ),
        _jlc_rec(
            "LAYER_PHYS",
            '["LAYER_PHYS",1]',
            {"zIndex": 1000, "thickness": 1.378, "material": "Outer 1oz"},
        ),
        _jlc_rec(
            "LAYER_PHYS",
            '["LAYER_PHYS",361]',
            {
                "zIndex": 1001,
                "thickness": 3.937,
                "material": "Aluminum Thermal Dielectric",
                "permittivity": 4.2,
            },
        ),
        _jlc_rec(
            "LAYER_PHYS",
            '["LAYER_PHYS",362]',
            {"zIndex": 1002, "thickness": 57.677, "material": "Aluminum Base"},
        ),
        _jlc_rec(
            "POLY",
            "out",
            {
                "polyType": "BOARD_OUTLINE",
                "layerId": 11,
                "path": [0, 0, 1000, 0, 1000, 1000, 0, 1000, 0, 0],
            },
        ),
    ]
    jpath = tmp_path / "mcpcb_1l.epcb2"
    jpath.write_text("\n".join(jlc_1l_lines) + "\n", encoding="utf-8")
    jboard = load_jlc_board(jpath)
    assert [s.kind for s in jboard.stackup] == ["copper", "dielectric", "dielectric"]
    assert detect_stackup_preset(jboard).preset_id == "JLC011610-ALU"


def test_bug6_kicad_offset_drill_pad_aligns_pad_center_with_copper_land(tmp_path: Path) -> None:
    """KiCad `(drill d (offset ox oy))` shifts copper land while keeping drill at `(at px py)`."""
    pcb_text = """(kicad_pcb (version 20240108) (general (thickness 1.6))
      (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
      (gr_rect (start 0 0) (end 30 30) (layer "Edge.Cuts"))
      (net 1 "VCC")
      (footprint "Conn:OffsetPad" (layer "F.Cu") (at 10 20)
        (property "Reference" "J1") (property "Value" "Conn")
        (pad "1" thru_hole rect (at 0 0 0) (size 3.0 1.5) (drill 0.8 (offset 1.0 0.5))
          (layers "*.Cu" "*.Mask") (net 1 "VCC"))
      )
    )"""
    path = tmp_path / "offset_drill.kicad_pcb"
    path.write_text(pcb_text, encoding="utf-8")
    board = load_kicad_board(path)

    pad = board.pads[0]
    via = board.vias[0]
    copper_poly = Polygon(pad.copper_polygons[0].exterior_mm)
    drill_poly = Polygon(pad.drill_outline_mm)

    # Copper land center must equal Pad.(x_mm, y_mm) == (11.0, -20.5)
    assert (pad.x_mm, pad.y_mm) == pytest.approx((11.0, -20.5))
    assert (copper_poly.centroid.x, copper_poly.centroid.y) == pytest.approx(
        (11.0, -20.5), abs=1e-4
    )
    # Drill outline and synthetic barrel via stay at true drill coordinate (10.0, -20.0)
    assert (via.x_mm, via.y_mm) == pytest.approx((10.0, -20.0))
    assert (drill_poly.centroid.x, drill_poly.centroid.y) == pytest.approx((10.0, -20.0), abs=1e-4)


def test_bug7_pdn_importers_hydrate_texts_preserves_multichannel_links_and_multigroup_loads() -> (
    None
):
    """hydrate_texts must not overwrite dual net_a/net_b series links or multi-group IC loads."""
    doc_base = """
rails:
  - net: VDD_CORE
    nominal_voltage_v: 0.9
  - net: VDD_3V3
    nominal_voltage_v: 3.3
loads:
  - refdes: U1
    net: VDD_CORE
    ground_net: GND_A
    current_a: 2.0
  - refdes: U1
    net: VDD_CORE
    ground_net: GND_B
    current_a: 3.0
series_links:
  - refdes: RN1
    net_a: VDD_3V3
    net_b: VDD_PLL_A
    r_mohm: 100
  - refdes: RN1
    net_a: VDD_3V3
    net_b: VDD_PLL_B
    r_mohm: 100
  - refdes: FB1
    input_net: VDD_3V3
    output_net: AVDD_3V3
    resistance_ohm: 0.08
"""
    doc_overlay = """
series_links:
  - refdes: FB1
    net_a: VDD_3V3
    net_b: AVDD_3V3
    r_mohm: 35
"""
    intent = hydrate_texts([("base.yaml", doc_base), ("overlay.yaml", doc_overlay)])
    assert len(intent.loads) == 2
    assert sum(ld.current_a for ld in intent.loads) == pytest.approx(5.0)
    assert {ld.ground_net for ld in intent.loads} == {"GND_A", "GND_B"}

    rn_links = [s for s in intent.series_links if s.refdes == "RN1"]
    assert len(rn_links) == 2
    assert {s.output_net for s in rn_links} == {"VDD_PLL_A", "VDD_PLL_B"}

    fb_links = [s for s in intent.series_links if s.refdes == "FB1"]
    assert len(fb_links) == 1
    assert fb_links[0].resistance_ohm == pytest.approx(0.035)


def test_hydrate_overlay_updates_only_matching_pin_groups() -> None:
    def load(*pins: str, current: float) -> dict:
        return dict(
            refdes="U1",
            net="VDD",
            ground_net="GND",
            pin_groups=[dict(pins=[pin], ground_pins=["G1"], current_a=current) for pin in pins],
        )

    base = json.dumps(dict(loads=[load("A1", "A2", current=1.0), load("B1", current=3.0)]))
    overlay = json.dumps(dict(loads=[load("A2", "A1", current=2.0)]))
    intent = hydrate_texts([("base.json", base), ("overlay.json", overlay)])
    assert len(intent.loads) == 2
    assert {
        tuple(sorted(pg.pins[0] for pg in row.pin_groups)): row.current_a for row in intent.loads
    } == {("A1", "A2"): 4.0, ("B1",): 3.0}


def test_bug8_uppercase_unit_prefixes_and_spice_farad_vs_femto() -> None:
    """All-caps BOM attributes (25MOHM, 30MR, 500MA, 800MV) and SPICE 0.5F vs 100fF."""
    c_esr = Component(
        "C1",
        "c1",
        "F.Cu",
        0.0,
        0.0,
        value="10uF",
        footprint_name="C0805",
        attributes={"ESR": "25MOHM", "Rated Voltage": "16V", "Dielectric": "X5R"},
    )
    assert capacitor_fields(c_esr).esr == pytest.approx(0.025)

    l_dcr = Component(
        "L1",
        "l1",
        "F.Cu",
        0.0,
        0.0,
        value="2.2uH",
        footprint_name="IND-4020",
        attributes={"DCR": "30MOHM"},
    )
    ind = inductor_fields(l_dcr)
    assert ind is not None and ind.dcr_ohm == pytest.approx(0.030)

    assert resistance("30MR") == pytest.approx(0.030)
    assert resistance("25MOHM") == pytest.approx(0.025)
    assert resistance("10MΩ") == pytest.approx(10.0e6)
    assert resistance("10Mohm") == pytest.approx(10.0e6)
    assert quantity("500MA", "A") == pytest.approx(0.5)
    assert quantity("800MV", "V(?:DC)?") == pytest.approx(0.8)
    assert quantity("1.2MHz", "Hz") == pytest.approx(1.2e6)

    assert spice_number("1F") == pytest.approx(1.0)
    assert spice_number("0.5F") == pytest.approx(0.5)
    assert spice_number("100fF") == pytest.approx(100.0e-15, abs=0.0, rel=1e-12)
    assert spice_number("1f") == pytest.approx(1.0e-15, abs=0.0, rel=1e-12)

    net = parse_spice("C1 1 0 0.5F Rser=25m")
    z_1hz = net.impedance(np.array([1.0]))[0]
    assert z_1hz.real == pytest.approx(0.025)
    assert z_1hz.imag == pytest.approx(-1.0 / (2.0 * math.pi * 0.5))


def test_bug9_compound_unitless_reactive_value_strings() -> None:
    """Compound BOM values without trailing F/H ('100n/50V', '2u2 16V X5R', '2u2 3A') must parse."""
    c1 = capacitor_fields(
        Component("C1", "c1", "F.Cu", 0.0, 0.0, value="100n/50V", footprint="C0402")
    )
    assert c1.nominal == pytest.approx(100e-9)
    assert c1.rated == pytest.approx(50.0)

    c2 = capacitor_fields(
        Component("C2", "c2", "F.Cu", 0.0, 0.0, value="2u2 16V X5R", footprint="C0603")
    )
    assert c2.nominal == pytest.approx(2.2e-6)
    assert c2.rated == pytest.approx(16.0)
    assert c2.dielectric == "X5R"

    c3 = capacitor_fields(
        Component("C3", "c3", "F.Cu", 0.0, 0.0, value="4u7/16V", footprint="C0603")
    )
    assert c3.nominal == pytest.approx(4.7e-6)
    assert c3.rated == pytest.approx(16.0)

    c4 = capacitor_fields(
        Component("C4", "c4", "F.Cu", 0.0, 0.0, value="22p 50V", footprint="C0402")
    )
    assert c4.nominal == pytest.approx(22e-12)

    l1 = inductor_fields(
        Component("L1", "l1", "F.Cu", 0.0, 0.0, value="2u2 3A", footprint="IND-4020")
    )
    assert l1 is not None and l1.inductance_h == pytest.approx(2.2e-6)


def test_bug10_kicad_multi_sublayer_harmonic_permittivity_and_multiprepreg_preset_span(
    tmp_path: Path,
) -> None:
    """Multi-sublayer KiCad prepreg must combine Er via series harmonic mean and sum L1-L2 spans."""
    d1, er1, df1 = 0.0764, 3.91, 0.015
    d2, er2, df2 = 0.2104, 4.40, 0.020
    expected_d = d1 + d2
    inv_c1, inv_c2 = d1 / er1, d2 / er2
    expected_er = expected_d / (inv_c1 + inv_c2)
    expected_df = (inv_c1 * df1 + inv_c2 * df2) / (inv_c1 + inv_c2)

    pcb_text = f"""(kicad_pcb (version 20240108) (general (thickness 1.6))
      (layers
        (0 "F.Cu" signal)
        (1 "In1.Cu" signal)
        (2 "In2.Cu" signal)
        (31 "B.Cu" signal)
        (44 "Edge.Cuts" user)
      )
      (setup
        (stackup
          (layer "F.Cu" (type "copper") (thickness 0.035))
          (layer "dielectric 1" (type "prepreg")
            (thickness {d1} sublayer 1) (material "1080" sublayer 1)
            (epsilon_r {er1} sublayer 1) (loss_tangent {df1} sublayer 1)
            (thickness {d2} sublayer 2) (material "7628" sublayer 2)
            (epsilon_r {er2} sublayer 2) (loss_tangent {df2} sublayer 2)
          )
          (layer "In1.Cu" (type "copper") (thickness 0.0152))
          (layer "dielectric 2" (type "core") (thickness 1.00) (material "FR4")
            (epsilon_r 4.6) (loss_tangent 0.016))
          (layer "In2.Cu" (type "copper") (thickness 0.0152))
          (layer "dielectric 3" (type "prepreg")
            (thickness {d1} sublayer 1) (epsilon_r {er1} sublayer 1) (loss_tangent {df1} sublayer 1)
            (thickness {d2} sublayer 2) (epsilon_r {er2} sublayer 2) (loss_tangent {df2} sublayer 2)
          )
          (layer "B.Cu" (type "copper") (thickness 0.035))
        )
      )
      (gr_rect (start 0 0) (end 10 10) (layer "Edge.Cuts"))
    )"""
    path = tmp_path / "multisublayer.kicad_pcb"
    path.write_text(pcb_text, encoding="utf-8")
    board = load_kicad_board(path)

    diels = [s for s in board.stackup if s.kind == "dielectric"]
    assert len(diels) == 3
    assert diels[0].thickness_m == pytest.approx(expected_d * MM_TO_METERS)
    assert diels[0].permittivity == pytest.approx(expected_er, rel=1e-6)
    assert diels[0].loss_tangent == pytest.approx(expected_df, rel=1e-6)

    # Multi-ply stackup split into separate consecutive StackupLayer entries between L1 and L2
    split_4l = BoardGeometry(
        name="split-7628-equivalent",
        stackup=[
            StackupLayer("Top", 0, "copper", 0.035 * MM_TO_METERS),
            StackupLayer("PP1a", 1, "dielectric", 0.1052 * MM_TO_METERS, "PP", permittivity=4.4),
            StackupLayer("PP1b", 2, "dielectric", 0.1052 * MM_TO_METERS, "PP", permittivity=4.4),
            StackupLayer("In1", 3, "copper", 0.0152 * MM_TO_METERS),
            StackupLayer("Core", 4, "dielectric", 1.065 * MM_TO_METERS, "FR-4", permittivity=4.6),
            StackupLayer("In2", 5, "copper", 0.0152 * MM_TO_METERS),
            StackupLayer("PP2a", 6, "dielectric", 0.1052 * MM_TO_METERS, "PP", permittivity=4.4),
            StackupLayer("PP2b", 7, "dielectric", 0.1052 * MM_TO_METERS, "PP", permittivity=4.4),
            StackupLayer("Bot", 8, "copper", 0.035 * MM_TO_METERS),
        ],
    )
    det = detect_stackup_preset(split_4l)
    assert det.preset_id == "JLC04161H-7628"
