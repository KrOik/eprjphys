"""Deterministic tests for declarative_assertions (R001-R104, I001-I008)
and electrical_audit (E001-E008, W001-W003, netcheck, L001-L010, audit bundle).
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    Model3DBinding,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
)
from eprjphys.core.schematic_ir import (
    SchematicLayoutSnapshot,
    SheetFrameBox,
    SheetLabelBox,
    SheetPinTip,
    SheetSymbolBox,
    SheetTextBox,
    SheetWireSegment,
)
from eprjphys.solvers.declarative_assertions import (
    SCOPE_NOTE,
    evaluate_design_intent,
    evaluate_placement_review,
    run_declarative_assertions,
)
from eprjphys.solvers.electrical_audit import (
    AUDIT_BUNDLE_SCHEMA,
    build_netlist_audit_bundle,
    run_electrical_audit,
    run_netcheck,
    run_schematic_erc,
    run_schematic_layout_lint,
)

# ---------------------------------------------------------------------------
# Helpers to build synthetic deterministic boards & schematics
# ---------------------------------------------------------------------------


def _make_sample_board() -> BoardGeometry:
    outline = BoardOutline(exterior_mm=((0.0, 0.0), (50.0, 0.0), (50.0, 30.0), (0.0, 30.0)))
    stackup = [
        StackupLayer(name="TopLayer", index=0, kind="copper", thickness_m=35e-6),
        StackupLayer(name="BottomLayer", index=1, kind="copper", thickness_m=35e-6),
    ]
    components = [
        Component(
            refdes="J1",
            component_id="c_j1",
            layer="TopLayer",
            x_mm=2.0,
            y_mm=15.0,
            angle_deg=90.0,
            footprint="USB-C",
            model_3d=Model3DBinding(uuid="3d-j1", title="USB-C"),
        ),
        Component(
            refdes="U1",
            component_id="c_u1",
            layer="TopLayer",
            x_mm=20.0,
            y_mm=15.0,
            angle_deg=0.0,
            footprint="QFN-16",
        ),
        Component(
            refdes="C1",
            component_id="c_c1",
            layer="TopLayer",
            x_mm=23.0,
            y_mm=15.0,
            angle_deg=0.0,
            footprint="0603",
            value="100nF",
        ),
        Component(
            refdes="R1",
            component_id="c_r1",
            layer="TopLayer",
            x_mm=10.0,
            y_mm=5.0,
            angle_deg=0.0,
            footprint="0603",
            value="30k",
        ),
        Component(
            refdes="R2",
            component_id="c_r2",
            layer="TopLayer",
            x_mm=15.0,
            y_mm=5.0,
            angle_deg=0.0,
            footprint="0603",
            value="10k",
        ),
        Component(
            refdes="R3",
            component_id="c_r3",
            layer="TopLayer",
            x_mm=20.0,
            y_mm=5.0,
            angle_deg=0.0,
            footprint="0603",
            value="4k7",
        ),
        Component(
            refdes="D1",
            component_id="c_d1",
            layer="TopLayer",
            x_mm=30.0,
            y_mm=10.0,
            angle_deg=0.0,
            footprint="SOD-323",
            value="TVS5V",
        ),
        Component(
            refdes="D2",
            component_id="c_d2",
            layer="TopLayer",
            x_mm=35.0,
            y_mm=10.0,
            angle_deg=0.0,
            footprint="0603",
            value="LED_GREEN",
        ),
    ]
    pads = [
        # J1 edge connector pads near left edge (x=1.0..3.0)
        Pad("J1", "1", "VBUS", "TopLayer", 1.5, 14.0, 1.0, 1.0),
        Pad("J1", "2", "GND", "TopLayer", 1.5, 16.0, 1.0, 1.0),
        Pad("J1", "3", "USB_DP", "TopLayer", 2.5, 14.5, 0.5, 0.5),
        Pad("J1", "4", "USB_DM", "TopLayer", 2.5, 15.5, 0.5, 0.5),
        # U1 pads including pin 5 at (21.0, 15.0)
        Pad("U1", "1", "3V3", "TopLayer", 19.0, 15.0, 0.8, 0.8),
        Pad("U1", "2", "GND", "TopLayer", 20.0, 14.0, 0.8, 0.8),
        Pad("U1", "3", "USB_DP", "TopLayer", 19.0, 14.5, 0.5, 0.5),
        Pad("U1", "4", "USB_DM", "TopLayer", 19.0, 15.5, 0.5, 0.5),
        Pad("U1", "5", "3V3", "TopLayer", 21.0, 15.0, 1.0, 1.0),
        # C1 decoupling cap on 3V3 -> GND, pad 1 at (23.0, 15.0) width 2.0 height 0.6
        Pad("C1", "1", "3V3", "TopLayer", 23.0, 15.0, 2.0, 0.6),
        Pad("C1", "2", "GND", "TopLayer", 24.5, 15.0, 0.8, 0.6),
        # Divider R1 (3V3 -> FB) & R2 (FB -> GND)
        Pad("R1", "1", "3V3", "TopLayer", 9.5, 5.0, 0.8, 0.8),
        Pad("R1", "2", "FB", "TopLayer", 10.5, 5.0, 0.8, 0.8),
        Pad("R2", "1", "FB", "TopLayer", 14.5, 5.0, 0.8, 0.8),
        Pad("R2", "2", "GND", "TopLayer", 15.5, 5.0, 0.8, 0.8),
        # R3 pull-up (4k7)
        Pad("R3", "1", "3V3", "TopLayer", 19.5, 5.0, 0.8, 0.8),
        Pad("R3", "2", "EN", "TopLayer", 20.5, 5.0, 0.8, 0.8),
        # D1 shunt TVS: pin 1 (+) on GND, pin 2 on VBUS -> exempt when role="shunt"
        Pad("D1", "1", "GND", "TopLayer", 29.5, 10.0, 0.8, 0.8),
        Pad("D1", "2", "VBUS", "TopLayer", 30.5, 10.0, 0.8, 0.8),
        # D2 reversed LED: pin 1 (+) on GND -> should trigger I001
        Pad("D2", "1", "GND", "TopLayer", 34.5, 10.0, 0.8, 0.8),
        Pad("D2", "2", "3V3", "TopLayer", 35.5, 10.0, 0.8, 0.8),
    ]
    traces = [
        # USB_DP length = 16.5 mm, USB_DM length = 16.5 mm (matched)
        TraceSegment("USB_DP", "TopLayer", (2.5, 14.5), (19.0, 14.5), 0.2),
        TraceSegment("USB_DM", "TopLayer", (2.5, 15.5), (19.0, 15.5), 0.2),
        # Length group nets: CLK=10.0 mm, DATA0=10.1 mm, DATA1=11.0 mm
        TraceSegment("CLK", "TopLayer", (0.0, 20.0), (10.0, 20.0), 0.15),
        TraceSegment("DATA0", "TopLayer", (0.0, 21.0), (10.1, 21.0), 0.15),
        TraceSegment("DATA1", "TopLayer", (0.0, 22.0), (11.0, 22.0), 0.15),
    ]
    nets = {
        "GND": NetInfo("GND", is_ground=True),
        "3V3": NetInfo("3V3", is_power=True),
        "VBUS": NetInfo("VBUS", is_power=True),
        "FB": NetInfo("FB"),
        "EN": NetInfo("EN"),
        "USB_DP": NetInfo("USB_DP", is_high_speed=True),
        "USB_DM": NetInfo("USB_DM", is_high_speed=True),
        "CLK": NetInfo("CLK"),
        "DATA0": NetInfo("DATA0"),
        "DATA1": NetInfo("DATA1"),
        "UNROUTED_NET": NetInfo("UNROUTED_NET"),
    }
    return BoardGeometry(
        name="sample_board",
        stackup=stackup,
        nets=nets,
        traces=traces,
        pads=pads,
        components=components,
        outline=outline,
    )


def _make_clean_schematic() -> SchematicLayoutSnapshot:
    return SchematicLayoutSnapshot(
        name="clean_sch",
        pages=["Main"],
        frames=[SheetFrameBox(page_name="Main", bbox_sheet=(0.0, 0.0, 1000.0, 800.0))],
        symbols=[
            SheetSymbolBox(
                refdes="U1",
                page_name="Main",
                origin_x=100.0,
                origin_y=100.0,
                bbox_sheet=(80.0, 80.0, 140.0, 140.0),
                value="MCU",
            ),
            SheetSymbolBox(
                refdes="R1",
                page_name="Main",
                origin_x=220.0,
                origin_y=100.0,
                bbox_sheet=(200.0, 90.0, 240.0, 110.0),
                value="10k",
            ),
        ],
        pins=[
            SheetPinTip(
                "U1",
                "1",
                140.0,
                100.0,
                pin_name="TX",
                electrical_type="output",
                net="SIG",
                page_name="Main",
            ),
            SheetPinTip(
                "U1",
                "2",
                140.0,
                120.0,
                pin_name="GND",
                electrical_type="power_in",
                net="GND",
                page_name="Main",
            ),
            SheetPinTip(
                "R1",
                "1",
                200.0,
                100.0,
                pin_name="1",
                electrical_type="passive",
                net="SIG",
                page_name="Main",
            ),
            SheetPinTip(
                "R1",
                "2",
                240.0,
                100.0,
                pin_name="2",
                electrical_type="passive",
                net="GND",
                page_name="Main",
            ),
        ],
        wires=[
            SheetWireSegment("Main", (140.0, 100.0), (200.0, 100.0), net="SIG", wire_id="w1"),
            SheetWireSegment("Main", (140.0, 120.0), (240.0, 120.0), net="GND", wire_id="w2"),
            SheetWireSegment("Main", (240.0, 120.0), (240.0, 100.0), net="GND", wire_id="w3"),
        ],
        labels=[
            SheetLabelBox(
                "Main", "SIG", 170.0, 100.0, (165.0, 95.0, 185.0, 105.0), kind="label", net="SIG"
            ),
        ],
    )


# ---------------------------------------------------------------------------
# 1. Architecture Guardrail: zero adapters imports in solvers
# ---------------------------------------------------------------------------


def test_solvers_never_import_adapters() -> None:
    root = Path(__file__).resolve().parents[1] / "src" / "eprjphys" / "solvers"
    for fname in ("declarative_assertions.py", "electrical_audit.py"):
        tree = ast.parse((root / fname).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "adapters" not in alias.name
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert "adapters" not in node.module


# ---------------------------------------------------------------------------
# 2. Declarative Placement & Routing Assertions (R001-R006, R101-R104)
# ---------------------------------------------------------------------------


def test_placement_review_design_json_and_iron_rule_skipped() -> None:
    board = _make_sample_board()
    design_json = {
        "pcb": {
            "review": {
                "rows": [
                    # Pass: R1, R2, R3 all at y=5.0, x=10, 15, 20 (pitch 5.0 mm = 196.85 mil)
                    {
                        "name": "resistor_row",
                        "refs": ["R1", "R2", "R3"],
                        "axis": "x",
                        "toleranceMil": 10,
                        "equalPitch": True,
                        "pitchToleranceMil": 10,
                    },
                    # Missing tolerance -> MUST be skipped, never silently passed!
                    {
                        "name": "missing_tol_row",
                        "refs": ["R1", "R2"],
                    },
                ],
                "fixed": [
                    # Pass: J1 at (2.0, 15.0, 90.0)
                    {
                        "ref": "J1",
                        "pose": [2.0, 15.0, 90.0],
                        "toleranceMil": 5,
                        "angleToleranceDeg": 1.0,
                    },
                    # Missing tolerance -> MUST be skipped
                    {"ref": "U1", "pose": [20.0, 15.0, 0.0]},
                ],
                "services": [
                    # C1 pad 1 at (23.0, 15.0) w=2.0 -> left edge x=22.0;
                    # U1.5 at (21.0, 15.0) w=1.0 -> right edge x=21.5 -> gap = 0.5 mm (~19.7 mil)
                    {"from": "C1", "to": "U1.5", "maxDistanceMil": 30},
                    # Missing tolerance -> MUST be skipped
                    {"from": "C1", "to": "U1"},
                ],
                "edges": [
                    # J1 left pad x=1.0..2.0 -> left inset = 1.0 mm (~39.4 mil)
                    {"ref": "J1", "edge": "left", "maxInsetMil": 60},
                    # Missing tolerance -> MUST be skipped
                    {"ref": "J1", "edge": "right"},
                ],
                "lengthGroups": [
                    # CLK=10.0, DATA0=10.1 -> spread 0.1 mm (~3.9 mil) <= 10 mil
                    {"name": "bus_ok", "nets": ["CLK", "DATA0"], "toleranceMil": 10},
                    # Missing tolerance -> MUST be skipped
                    {"name": "bus_no_tol", "nets": ["CLK", "DATA1"]},
                ],
                "pairs": [
                    {"name": "USB", "p": "USB_DP", "n": "USB_DM", "maxSkewMil": 5},
                    # Missing skew tolerance -> MUST be skipped
                    {"name": "USB_NO_TOL", "p": "USB_DP", "n": "USB_DM"},
                ],
            }
        }
    }

    res = run_declarative_assertions(board, design=design_json)
    assert res.passed is True
    assert res.error_count == 0
    assert res.checked_count >= 7
    assert "eprjphys signal impedance" in res.scope
    assert res.scope == SCOPE_NOTE

    skipped_sections = {s.section for s in res.skipped}
    assert skipped_sections == {"rows", "fixed", "services", "edges", "lengthGroups", "pairMaxSkew"}
    assert len(res.skipped) == 6


def test_placement_review_failures_r001_to_r104_and_rotated_pad_distance() -> None:
    board = _make_sample_board()
    # Rotate C1 by 90 deg so its pad (w=2.0, h=0.6) becomes vertical (w=0.6, h=2.0).
    # C1 left edge moves from x=22.0 to x=22.7 -> gap to U1.5 (x=21.5) becomes 1.2 mm!
    board.components[2] = Component(
        refdes="C1",
        component_id="c_c1",
        layer="TopLayer",
        x_mm=23.0,
        y_mm=15.0,
        angle_deg=90.0,
        footprint="0603",
        value="100nF",
    )
    # Shift R3 off-baseline and off-pitch
    board.components[5] = Component(
        refdes="R3",
        component_id="c_r3",
        layer="TopLayer",
        x_mm=22.0,
        y_mm=6.5,
        angle_deg=0.0,
        footprint="0603",
        value="4k7",
    )
    # Add extra trace to USB_DP to create 2.0 mm skew
    board.traces.append(TraceSegment("USB_DP", "TopLayer", (19.0, 14.5), (21.0, 14.5), 0.2))

    # eprjphys.yaml style placement_review (_mm aliases)
    yaml_review = {
        "rows": [
            {
                "name": "r_row",
                "refs": ["R1", "R2", "R3", "NO_SUCH_REF"],
                "axis": "x",
                "tolerance_mm": 0.2,
                "equal_pitch": True,
                "pitch_tolerance_mm": 0.2,
            }
        ],
        "fixed": [
            {"ref": "J1", "x_mm": 5.0, "y_mm": 15.0, "angle_deg": 0.0, "tolerance_mm": 0.1},
        ],
        "services": [
            # Rotated C1 pad edge distance is 1.2 mm > 0.8 mm limit -> R003!
            {"from": "C1", "to": "U1.5", "max_distance_mm": 0.8},
            # Unknown pin -> R005
            {"from": "C1", "to": "U1.99", "max_distance_mm": 1.0},
        ],
        "edges": [
            # J1 inset from right edge is ~47 mm > 2.0 mm -> R004
            {"ref": "J1", "edge": "right", "max_inset_mm": 2.0},
        ],
        "length_groups": [
            # CLK=10.0, DATA1=11.0 (R102), UNROUTED_NET (R103), GHOST_NET (R005)
            {
                "name": "spi_bus",
                "nets": ["CLK", "DATA1", "UNROUTED_NET", "GHOST_NET"],
                "tolerance_mm": 0.2,
            }
        ],
        "pair_max_skew_mm": 0.2,
        "pairs": [
            {"name": "USB", "p": "USB_DP", "n": "USB_DM"},  # skew 2.0 mm -> R101
            {"name": "UNROUTED_PAIR", "p": "USB_DP", "n": "UNROUTED_NET"},  # -> R104
        ],
    }

    res = evaluate_placement_review(board, yaml_review)
    codes = {f.code for f in res.findings}
    assert res.passed is False
    for expected in (
        "R001",
        "R002",
        "R003",
        "R004",
        "R005",
        "R006",
        "R101",
        "R102",
        "R103",
        "R104",
    ):
        assert expected in codes, f"Missing expected rule code {expected}; got {sorted(codes)}"

    # Confirm rotated C1 edge distance measurement is ~1.2 mm (not unrotated 0.5 mm)
    r003 = next(f for f in res.findings if f.code == "R003")
    assert r003.measured == pytest.approx(1.2, abs=1e-3)


# ---------------------------------------------------------------------------
# 3. Electrical Design Intent (I001-I008)
# ---------------------------------------------------------------------------


def test_design_intent_i001_to_i008_both_formats() -> None:
    board = _make_sample_board()

    # Official design.json format
    design_json = {
        "powers": ["3V3", "VBUS"],
        "groundNets": ["GND"],
        "parts": [
            # D1 has pin 1 (+) on GND, but role="shunt" -> MUST BE EXEMPT from I001!
            {"ref": "D1", "polarity": {"plus": "1"}, "role": "shunt"},
            # D2 has pin 1 (+) on GND, no shunt role -> MUST trigger I001!
            {"ref": "D2", "polarity": True},
            # U1 inline 5-pin IC without pinoutSource -> MUST trigger I007 warning!
            {"ref": "U1", "inline": True, "pins": ["1", "2", "3", "4", "5"]},
            # U2 inline 5-pin IC WITH pinoutSource -> no I007
            {
                "ref": "U2",
                "inline": True,
                "pins": ["1", "2", "3", "4", "5"],
                "pinoutSource": "TI TPS54302 datasheet Rev C p.4",
            },
        ],
        "expect": {
            # VBUS has no decoupling cap to GND (only 3V3 has C1) -> I002 on VBUS, pass on 3V3
            "decoupling": ["3V3", "VBUS"],
            "pairs": [
                {"name": "USB", "p": "USB_DP", "n": "USB_DM"},  # balanced (2 vs 2) -> pass + I006
                {"name": "BAD_PAIR", "p": "USB_DP", "n": "MISSING_N"},  # missing -> I003
            ],
            "valueRange": [
                # R3 is "4k7" (4700 Ohm): within [4k5, 5k1] -> pass!
                {"ref": "R3", "min": "4k5", "max": "5k1"},
                # R3 out of [10k, 20k] -> I004!
                {"ref": "R3", "min": "10k", "max": "20k"},
            ],
            "dividers": [
                # R1=30k, R2=10k -> ratio = 10/(30+10) = 0.25; vref=0.8V -> vout = 0.8*40/10 = 3.2V
                {
                    "top": "R1",
                    "bottom": "R2",
                    "in_net": "3V3",
                    "mid_net": "FB",
                    "ratio": 0.25,
                    "tolerance_pct": 1.0,
                    "vref": 0.8,
                    "vout": 3.2,
                },
                # Wrong target vout (5.0V vs actual 3.2V) -> I005!
                {
                    "top": "R1",
                    "bottom": "R2",
                    "vref": 0.8,
                    "vout": 5.0,
                    "tolerance_pct": 2.0,
                },
            ],
            "roles": [
                # U1.1 -> 3V3 (ok), U1.2 -> 3V3 (actually GND) -> I008
                {"role": "mcu", "ref": "U1", "pins": {"1": "3V3", "2": "3V3"}},
                # Missing component binding -> I008
                {"role": "flash", "ref": "U99", "pins": {"1": "3V3"}},
            ],
        },
    }

    res = evaluate_design_intent(board, design_json)
    codes = {f.code for f in res.findings}
    assert res.passed is False
    for expected in ("I001", "I002", "I003", "I004", "I005", "I006", "I007", "I008"):
        assert expected in codes, f"Missing expected intent code {expected}; got {sorted(codes)}"

    # Verify D1 (role="shunt") was exempted from I001, while D2 triggered I001
    i001_refs = {f.refdes for f in res.findings if f.code == "I001"}
    assert "D2" in i001_refs
    assert "D1" not in i001_refs

    # Verify I002 flagged VBUS but not 3V3
    i002_nets = {f.net for f in res.findings if f.code == "I002"}
    assert "VBUS" in i002_nets
    assert "3V3" not in i002_nets

    # Verify I007 flagged U1 (warning) and not U2
    i007 = [f for f in res.findings if f.code == "I007"]
    assert len(i007) == 1
    assert i007[0].refdes == "U1"
    assert i007[0].severity == "warning"

    # Verify I006 is info handoff note
    i006 = [f for f in res.findings if f.code == "I006"]
    assert len(i006) == 1
    assert i006[0].severity == "info"

    # Verify eprjphys.yaml design_intent format works identically for clean passing assertions
    yaml_res = run_declarative_assertions(
        board,
        design_intent={
            "polarity": [{"ref": "D1", "plus_pin": "1", "role": "shunt"}],
            "decoupling": [{"net": "3V3", "min_caps": 1}],
            "value_range": [{"ref": "R3", "min": "4k7", "max": "4k7"}],
            "divider": [
                {
                    "rt": "R1",
                    "rb": "R2",
                    "vref_v": 0.8,
                    "vout_v": 3.2,
                    "tolerance_pct": 1.0,
                }
            ],
        },
    )
    assert yaml_res.passed is True
    assert yaml_res.error_count == 0


# ---------------------------------------------------------------------------
# 4. Schematic ERC (E001-E008, W001-W003)
# ---------------------------------------------------------------------------


def test_schematic_erc_clean_passes() -> None:
    snap = _make_clean_schematic()
    erc = run_schematic_erc(snap)
    assert erc.passed is True
    assert erc.error_count == 0
    assert erc.warning_count == 0


def test_schematic_erc_all_codes_e001_to_e008_and_w001_to_w003() -> None:
    snap = SchematicLayoutSnapshot(
        name="buggy_sch",
        pages=["P1", "P2"],
        symbols=[
            SheetSymbolBox("U1", "P1", 100.0, 100.0, (80.0, 80.0, 120.0, 120.0), value="IC"),
            # E006: duplicate U1
            SheetSymbolBox("U1", "P1", 200.0, 100.0, (180.0, 80.0, 220.0, 120.0), value="IC"),
            # W002: passive R1 missing value
            SheetSymbolBox("R1", "P1", 300.0, 100.0, (290.0, 90.0, 310.0, 110.0), value=""),
            # W003: unannotated refdes
            SheetSymbolBox("R?", "P2", 100.0, 100.0, (90.0, 90.0, 110.0, 110.0), value="10k"),
        ],
        pins=[
            # E001: floating unconnected pin
            SheetPinTip(
                "U1",
                "1",
                80.0,
                90.0,
                pin_name="NC_FORGOT",
                electrical_type="input",
                net="",
                page_name="P1",
            ),
            # E002: VCC and GND pins on same component shorted on net SHORT_NET
            SheetPinTip(
                "U1",
                "2",
                80.0,
                100.0,
                pin_name="VCC",
                electrical_type="power_in",
                net="SHORT_NET",
                page_name="P1",
            ),
            SheetPinTip(
                "U1",
                "3",
                80.0,
                110.0,
                pin_name="GND",
                electrical_type="power_in",
                net="SHORT_NET",
                page_name="P1",
            ),
            # E003: output-to-output conflict
            SheetPinTip(
                "U1",
                "4",
                120.0,
                90.0,
                pin_name="OUTA",
                electrical_type="output",
                net="BUS_CONFLICT",
                page_name="P1",
            ),
            SheetPinTip(
                "U1",
                "5",
                120.0,
                100.0,
                pin_name="OUTB",
                electrical_type="output",
                net="BUS_CONFLICT",
                page_name="P1",
            ),
            # E004: undriven input-only net (2 inputs, no driver)
            SheetPinTip(
                "U1",
                "6",
                120.0,
                110.0,
                pin_name="IN1",
                electrical_type="input",
                net="IN_ONLY",
                page_name="P1",
            ),
            SheetPinTip(
                "U1",
                "7",
                120.0,
                120.0,
                pin_name="IN2",
                electrical_type="input",
                net="IN_ONLY",
                page_name="P1",
            ),
            # E005: NO_CONNECT pin still wired to net
            SheetPinTip(
                "U1",
                "8",
                120.0,
                130.0,
                pin_name="RSVD",
                electrical_type="passive",
                no_connect=True,
                net="SIG_CROSS",
                page_name="P1",
            ),
            # E007: single-pin dangling net
            SheetPinTip(
                "R1",
                "1",
                290.0,
                100.0,
                pin_name="1",
                electrical_type="passive",
                net="ORPHAN_NET",
                page_name="P1",
            ),
            # Cross-page net without port -> W003
            SheetPinTip(
                "R1",
                "2",
                310.0,
                100.0,
                pin_name="2",
                electrical_type="passive",
                net="SIG_CROSS",
                page_name="P1",
            ),
            SheetPinTip(
                "R?",
                "1",
                90.0,
                100.0,
                pin_name="1",
                electrical_type="passive",
                net="SIG_CROSS",
                page_name="P2",
            ),
            # Note: No GND net anywhere -> E008!
        ],
        wires=[],
        labels=[
            # W001: floating net label far from any wire or pin
            SheetLabelBox(
                "P1",
                "FLOATING_LBL",
                500.0,
                500.0,
                (495.0, 495.0, 520.0, 505.0),
                kind="label",
                net="FLOATING_LBL",
            ),
        ],
    )

    erc = run_schematic_erc(snap)
    codes = {f.code for f in erc.findings}
    assert erc.passed is False
    for expected in (
        "E001",
        "E002",
        "E003",
        "E004",
        "E005",
        "E006",
        "E007",
        "E008",
        "W001",
        "W002",
        "W003",
    ):
        assert expected in codes, f"Missing expected ERC code {expected}; got {sorted(codes)}"


# ---------------------------------------------------------------------------
# 5. Schematic <-> PCB Pin Parity Netcheck
# ---------------------------------------------------------------------------


def test_netcheck_all_parity_codes() -> None:
    sch = SchematicLayoutSnapshot(
        name="parity_sch",
        pages=["Main"],
        symbols=[
            SheetSymbolBox("U1", "Main", 100.0, 100.0, (80.0, 80.0, 120.0, 120.0)),
            SheetSymbolBox("R_MISSING_PCB", "Main", 200.0, 100.0, (190.0, 90.0, 210.0, 110.0)),
        ],
        pins=[
            SheetPinTip("U1", "1", 80.0, 90.0, net="3V3", page_name="Main"),  # matched
            SheetPinTip("U1", "2", 80.0, 100.0, net="GND", page_name="Main"),  # NET_MISMATCH
            SheetPinTip("U1", "3", 80.0, 110.0, net="SDA", page_name="Main"),  # NO_PAD
            SheetPinTip("U1", "4", 80.0, 120.0, net="SCL", page_name="Main"),  # PAD_NO_NET
            SheetPinTip(
                "U1", "5", 80.0, 130.0, net="", no_connect=True, page_name="Main"
            ),  # PAD_NET
            SheetPinTip(
                "U1", "6", 80.0, 140.0, net="", no_connect=False, page_name="Main"
            ),  # PIN_FLOATING
            SheetPinTip("R_MISSING_PCB", "1", 190.0, 100.0, net="3V3", page_name="Main"),
        ],
    )
    board = BoardGeometry(
        name="parity_pcb",
        components=[
            Component("U1", "c_u1", "TopLayer", 10.0, 10.0),
            Component("C_ORPHAN_PCB", "c_c1", "TopLayer", 20.0, 10.0),  # NO_SYMBOL
        ],
        pads=[
            Pad("U1", "1", "3V3", "TopLayer", 10.0, 10.0, 0.5, 0.5),
            Pad("U1", "2", "3V3", "TopLayer", 11.0, 10.0, 0.5, 0.5),  # NET_MISMATCH (sch=GND)
            Pad("U1", "4", "", "TopLayer", 12.0, 10.0, 0.5, 0.5),  # PAD_NO_NET
            Pad("U1", "5", "BAD_NC_NET", "TopLayer", 13.0, 10.0, 0.5, 0.5),  # PAD_NET
            Pad("U1", "6", "FLOAT_NET", "TopLayer", 14.0, 10.0, 0.5, 0.5),  # PIN_FLOATING
            Pad("U1", "99", "EXTRA_NET", "TopLayer", 15.0, 10.0, 0.5, 0.5),  # EXTRA_PAD
            Pad("C_ORPHAN_PCB", "1", "GND", "TopLayer", 20.0, 10.0, 0.5, 0.5),
        ],
    )

    nc = run_netcheck(sch, board)
    codes = {f.code for f in nc.findings}
    assert nc.passed is False
    assert nc.matched_pins == 1
    for expected in (
        "NO_FOOTPRINT",
        "NO_SYMBOL",
        "NO_PAD",
        "EXTRA_PAD",
        "PAD_NO_NET",
        "PIN_FLOATING",
        "PAD_NET",
        "NET_MISMATCH",
    ):
        assert expected in codes, f"Missing netcheck code {expected}; got {sorted(codes)}"


# ---------------------------------------------------------------------------
# 6. Schematic Layout Lint (L001-L010 + layout score)
# ---------------------------------------------------------------------------


def test_schematic_layout_lint_clean_scores_100() -> None:
    snap = _make_clean_schematic()
    lint = run_schematic_layout_lint(snap, min_score=80)
    assert lint.passed is True
    assert lint.score == 100
    assert lint.findings == []


def test_schematic_layout_lint_all_rules_l001_to_l010() -> None:
    snap = SchematicLayoutSnapshot(
        name="messy_sch",
        pages=["P1"],
        frames=[SheetFrameBox("P1", (0.0, 0.0, 500.0, 500.0), kind="frame")],
        symbols=[
            # L001: U1 and U2 overlap
            SheetSymbolBox("U1", "P1", 100.0, 100.0, (80.0, 80.0, 140.0, 140.0)),
            SheetSymbolBox("U2", "P1", 120.0, 100.0, (110.0, 80.0, 170.0, 140.0)),
            # L006: off-grid origin (202.3, 100.0) & L010: crowded (< 10 units from U4)
            SheetSymbolBox("U3", "P1", 202.3, 100.0, (200.0, 80.0, 240.0, 120.0)),
            SheetSymbolBox("U4", "P1", 265.0, 100.0, (245.0, 80.0, 285.0, 120.0)),
            # L007: outside frame (x=520..560)
            SheetSymbolBox("U5", "P1", 540.0, 100.0, (520.0, 80.0, 560.0, 120.0)),
        ],
        wires=[
            # L002: crosses straight through U1 body (60, 110) -> (160, 110)
            SheetWireSegment("P1", (60.0, 110.0), (160.0, 110.0), net="W_THRU"),
            # L005: diagonal wire
            SheetWireSegment("P1", (10.0, 10.0), (40.0, 40.0), net="W_DIAG"),
            # L008: zero-length wire + duplicate overlapping wire
            SheetWireSegment("P1", (10.0, 200.0), (10.0, 200.0), net="W_ZERO"),
            SheetWireSegment("P1", (10.0, 250.0), (100.0, 250.0), net="W_DUP1"),
            SheetWireSegment("P1", (50.0, 250.0), (120.0, 250.0), net="W_DUP2"),
            # L009: excessively long wire (> 800 units) & also triggers L007 outside frame
            SheetWireSegment("P1", (10.0, 300.0), (900.0, 300.0), net="W_LONG"),
        ],
        labels=[
            # L004: label overlapping U1 body; L003: overlapping text box
            SheetLabelBox("P1", "NET_A", 90.0, 90.0, (85.0, 85.0, 115.0, 105.0), kind="label"),
        ],
        texts=[
            SheetTextBox("P1", "NOTE_OVERLAP", (90.0, 90.0, 120.0, 110.0)),
        ],
    )

    lint = run_schematic_layout_lint(snap, min_score=80)
    codes = {f.code for f in lint.findings}
    assert lint.passed is False
    assert lint.score < 80
    for expected in (
        "L001",
        "L002",
        "L003",
        "L004",
        "L005",
        "L006",
        "L007",
        "L008",
        "L009",
        "L010",
    ):
        assert expected in codes, f"Missing layout lint code {expected}; got {sorted(codes)}"


# ---------------------------------------------------------------------------
# 7. Independent Netlist Audit Bundle (schema: "eprj3-netlist-audit/1")
# ---------------------------------------------------------------------------


def test_netlist_audit_bundle_and_orchestrator() -> None:
    board = _make_sample_board()
    sch = _make_clean_schematic()
    design_spec = {
        "name": "demo_ctrl",
        "powers": ["3V3", "VBUS"],
        "groundNets": ["GND"],
        "expect": {"decoupling": ["3V3"]},
    }

    audit = run_electrical_audit(sch, board, design=design_spec, include_audit_bundle=True)
    bundle = audit.audit_bundle
    assert bundle is not None
    assert bundle["schema"] == AUDIT_BUNDLE_SCHEMA == "eprj3-netlist-audit/1"

    for required_key in ("spec", "built", "mechanical", "rubric", "verdictSchema"):
        assert required_key in bundle

    assert bundle["spec"]["powers"] == ["3V3", "VBUS"]
    assert bundle["built"]["projectName"] == "clean_sch"
    assert "SIG" in bundle["built"]["netlist"]
    assert bundle["built"]["erc_summary"]["passed"] is True
    assert bundle["built"]["layout_lint_summary"]["score"] == 100
    assert bundle["mechanical"]["board_outline_mm"]["width_mm"] == pytest.approx(50.0)
    assert bundle["mechanical"]["layer_count"] == 2
    assert any(
        p["refdes"] == "J1" and p["has_3d_model"] is True
        for p in bundle["mechanical"]["placements"]
    )
    assert len(bundle["rubric"]) >= 5
    assert "verdict" in bundle["verdictSchema"]["properties"]

    # Standalone builder call also works with board-only
    board_only_bundle = build_netlist_audit_bundle(None, board, design=design_spec)
    assert board_only_bundle["schema"] == "eprj3-netlist-audit/1"
    assert "3V3" in board_only_bundle["built"]["netlist"]
