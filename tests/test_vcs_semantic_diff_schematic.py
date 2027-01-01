"""Unit and integration tests for semantic schematic diffing, ECN emission, and PCB cross-probing."""

from __future__ import annotations

import copy
import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    NetInfo,
    Pad,
    StackupLayer,
)
from eprjphys.core.schematic_ir import (
    SchematicLayoutSnapshot,
    SheetLabelBox,
    SheetPinTip,
    SheetSymbolBox,
)
from eprjphys.demo import demo_board_bytes
from eprjphys.server.bridge.vcs_helpers import _vcs_compute_diff_bundle
from eprjphys.vcs.semantic_diff import (
    SCHEMA_DIFF_V1,
    compute_semantic_diff,
    compute_semantic_diff_from_files,
    snapshot_from_board_geometry,
)

pytestmark = pytest.mark.unit


def _make_board() -> BoardGeometry:
    return BoardGeometry(
        name="power_ctrl",
        source_eda="jlc-eprj3",
        stackup=[
            StackupLayer(name="TopLayer", index=0, kind="copper", thickness_m=35e-6),
            StackupLayer(
                name="Core1",
                index=1,
                kind="dielectric",
                thickness_m=1.5e-3,
                material="FR4",
                permittivity=4.4,
            ),
            StackupLayer(name="BottomLayer", index=2, kind="copper", thickness_m=35e-6),
        ],
        nets={
            "+3V3_BUCK": NetInfo(name="+3V3_BUCK", is_power=True),
            "FB_OLD": NetInfo(name="FB_OLD"),
            "GND": NetInfo(name="GND", is_ground=True),
        },
        components=[
            Component(
                refdes="R14",
                component_id="cmp_r14",
                layer="TopLayer",
                x_mm=42.6,
                y_mm=18.4,
                angle_deg=0.0,
                footprint="R0603",
                value="10k",
                part_class="Resistor",
            ),
            Component(
                refdes="U1",
                component_id="cmp_u1",
                layer="TopLayer",
                x_mm=30.0,
                y_mm=20.0,
                angle_deg=0.0,
                footprint="QFN-16",
                value="TPS54302",
                part_class="IC",
            ),
            Component(
                refdes="C18",
                component_id="cmp_c18",
                layer="TopLayer",
                x_mm=46.0,
                y_mm=18.4,
                angle_deg=0.0,
                footprint="C0805",
                value="10uF",
                part_class="Capacitor",
            ),
        ],
        pads=[
            Pad("R14", "1", "+3V3_BUCK", "TopLayer", 42.0, 18.4, 0.8, 0.9),
            Pad("R14", "2", "GND", "TopLayer", 43.2, 18.4, 0.8, 0.9),
            Pad("U1", "4", "+3V3_BUCK", "TopLayer", 31.0, 20.5, 0.5, 0.5),
            Pad("C18", "1", "+3V3_BUCK", "TopLayer", 45.4, 18.4, 1.0, 1.2),
            Pad("C18", "2", "GND", "TopLayer", 46.6, 18.4, 1.0, 1.2),
        ],
        traces=[],
        vias=[],
        pours=[],
        keepouts=[],
        outline=BoardOutline(
            exterior_mm=((0.0, 0.0), (80.0, 0.0), (80.0, 50.0), (0.0, 50.0)),
        ),
    )


def _make_base_schematic() -> SchematicLayoutSnapshot:
    return SchematicLayoutSnapshot(
        name="power_ctrl",
        pages=["Power_Supply", "MCU_Core"],
        symbols=[
            SheetSymbolBox(
                refdes="R14",
                page_name="Power_Supply",
                origin_x=100.0,
                origin_y=200.0,
                bbox_sheet=(90.0, 190.0, 110.0, 210.0),
                rotation_deg=0.0,
                device_title="RES_0603",
                value="10k",
            ),
            SheetSymbolBox(
                refdes="U1",
                page_name="Power_Supply",
                origin_x=200.0,
                origin_y=200.0,
                bbox_sheet=(180.0, 180.0, 220.0, 220.0),
                rotation_deg=0.0,
                device_title="TPS54302",
                value="TPS54302",
                part_unit="1",
            ),
            SheetSymbolBox(
                refdes="U1",
                page_name="MCU_Core",
                origin_x=300.0,
                origin_y=200.0,
                bbox_sheet=(280.0, 180.0, 320.0, 220.0),
                rotation_deg=0.0,
                device_title="TPS54302",
                value="TPS54302",
                part_unit="2",
            ),
            SheetSymbolBox(
                refdes="GND",
                page_name="Power_Supply",
                origin_x=100.0,
                origin_y=150.0,
                bbox_sheet=(95.0, 145.0, 105.0, 155.0),
                is_power_flag=True,
                value="GND",
            ),
        ],
        pins=[
            SheetPinTip("U1", "4", 210.0, 200.0, pin_name="FB", net="FB_OLD", page_name="Power_Supply"),
            SheetPinTip("U1", "5", 210.0, 210.0, pin_name="EN", net="", no_connect=False, page_name="Power_Supply"),
        ],
        labels=[
            SheetLabelBox(
                "MCU_Core", "DEBUG_TX", 50.0, 50.0, (45.0, 45.0, 65.0, 55.0), kind="label", net="DEBUG_TX"
            ),
            SheetLabelBox(
                "Power_Supply",
                "+3V3_BUCK",
                120.0,
                200.0,
                (115.0, 195.0, 140.0, 205.0),
                kind="port",
                net="+3V3_BUCK",
            ),
        ],
    )


def _jlc_line(head: dict[str, Any], body: dict[str, Any]) -> str:
    return f"{json.dumps(head, separators=(',', ':'))}||{json.dumps(body, separators=(',', ':'))}|"


def _write_epro2_with_schematic(
    dest: Path,
    *,
    resistor_value: str,
    pin_net_label: str,
    include_extra_label: bool = False,
) -> None:
    """Create a real `.epro2` ZIP containing a valid demo `.epcb2` plus `.esym2` & `.esch2` sheets."""
    demo_zip = zipfile.ZipFile(io.BytesIO(demo_board_bytes()), "r")
    epru_member = next(i for i in demo_zip.infolist() if i.filename.lower().endswith(".epru"))
    epcb_bytes = demo_zip.read(epru_member.filename)
    demo_zip.close()

    sym_lines = [
        _jlc_line({"type": "DOCHEAD", "id": "sym_res"}, {"docType": "SYMBOL", "uuid": "sym_res"}),
        _jlc_line({"type": "META", "id": "m1"}, {"title": "RES_0603"}),
        _jlc_line({"type": "PART", "id": "RES.1"}, {"title": "RES_0603"}),
        _jlc_line({"type": "PIN", "id": "p1"}, {"partId": "RES.1", "x": 0, "y": 0, "length": 10, "rotation": 0}),
        _jlc_line(
            {"type": "ATTR", "id": "a1"},
            {"partId": "RES.1", "parentId": "p1", "key": "Pin Number", "value": "1"},
        ),
        _jlc_line({"type": "PIN", "id": "p2"}, {"partId": "RES.1", "x": 20, "y": 0, "length": 10, "rotation": 180}),
        _jlc_line(
            {"type": "ATTR", "id": "a2"},
            {"partId": "RES.1", "parentId": "p2", "key": "Pin Number", "value": "2"},
        ),
    ]
    sch_lines = [
        _jlc_line({"type": "DOCHEAD", "id": "sch_p1"}, {"docType": "SCH_PAGE", "uuid": "sch_p1"}),
        _jlc_line({"type": "META", "id": "pm1"}, {"title": "Power_Supply"}),
        _jlc_line({"type": "COMPONENT", "id": "c1"}, {"partId": "RES.1", "x": 100, "y": 100, "rotation": 0}),
        _jlc_line({"type": "ATTR", "id": "ca1"}, {"parentId": "c1", "key": "Designator", "value": "R1"}),
        _jlc_line({"type": "ATTR", "id": "ca2"}, {"parentId": "c1", "key": "Value", "value": resistor_value}),
        _jlc_line({"type": "WIRE", "id": "w1"}, {"dots": [100, 100, 60, 100], "net": pin_net_label}),
        _jlc_line({"type": "ATTR", "id": "nl1"}, {"parentId": "w1", "key": "NAME", "value": pin_net_label}),
    ]
    if include_extra_label:
        sch_lines.append(
            _jlc_line({"type": "WIRE", "id": "w2"}, {"dots": [120, 100, 160, 100], "net": "EXTRA_SIG"})
        )
        sch_lines.append(
            _jlc_line({"type": "ATTR", "id": "nl2"}, {"parentId": "w2", "key": "NAME", "value": "EXTRA_SIG"})
        )

    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("PCB/board.epcb2", epcb_bytes)
        zf.writestr("SYMBOL/sym_res.esym2", "\n".join(sym_lines) + "\n")
        zf.writestr("SHEET/power_supply.esch2", "\n".join(sch_lines) + "\n")


def test_schematic_diff_symbols_pins_labels_nc_and_pcb_match() -> None:
    board = _make_board()
    base_sch = _make_base_schematic()
    head_sch = SchematicLayoutSnapshot(
        name="power_ctrl",
        pages=["Power_Supply", "MCU_Core"],
        symbols=[
            # R14 value modified
            SheetSymbolBox(
                refdes="R14",
                page_name="Power_Supply",
                origin_x=100.0,
                origin_y=200.0,
                bbox_sheet=(90.0, 190.0, 110.0, 210.0),
                rotation_deg=0.0,
                device_title="RES_0603",
                value="4.7k",
            ),
            # U1.1 and U1.2 unchanged
            SheetSymbolBox(
                refdes="U1",
                page_name="Power_Supply",
                origin_x=200.0,
                origin_y=200.0,
                bbox_sheet=(180.0, 180.0, 220.0, 220.0),
                rotation_deg=0.0,
                device_title="TPS54302",
                value="TPS54302",
                part_unit="1",
            ),
            SheetSymbolBox(
                refdes="U1",
                page_name="MCU_Core",
                origin_x=300.0,
                origin_y=200.0,
                bbox_sheet=(280.0, 180.0, 320.0, 220.0),
                rotation_deg=0.0,
                device_title="TPS54302",
                value="TPS54302",
                part_unit="2",
            ),
            # C18 added (matched on PCB)
            SheetSymbolBox(
                refdes="C18",
                page_name="Power_Supply",
                origin_x=150.0,
                origin_y=200.0,
                bbox_sheet=(140.0, 190.0, 160.0, 210.0),
                rotation_deg=0.0,
                device_title="CAP_0805",
                value="10uF",
            ),
            # DNP1 added (unplaced on PCB)
            SheetSymbolBox(
                refdes="TP99",
                page_name="MCU_Core",
                origin_x=350.0,
                origin_y=220.0,
                bbox_sheet=(345.0, 215.0, 355.0, 225.0),
                rotation_deg=0.0,
                device_title="TESTPOINT",
                value="DNP",
            ),
            SheetSymbolBox(
                refdes="GND",
                page_name="Power_Supply",
                origin_x=100.0,
                origin_y=150.0,
                bbox_sheet=(95.0, 145.0, 105.0, 155.0),
                is_power_flag=True,
                value="GND",
            ),
        ],
        pins=[
            # U1.Pin4 reassigned FB_OLD -> +3V3_BUCK
            SheetPinTip("U1", "4", 210.0, 200.0, pin_name="FB", net="+3V3_BUCK", page_name="Power_Supply"),
            # U1.Pin5 no-connect marker added
            SheetPinTip("U1", "5", 210.0, 210.0, pin_name="EN", net="", no_connect=True, page_name="Power_Supply"),
        ],
        labels=[
            # DEBUG_TX removed from MCU_Core
            SheetLabelBox(
                "Power_Supply",
                "+3V3_BUCK",
                120.0,
                200.0,
                (115.0, 195.0, 140.0, 205.0),
                kind="port",
                net="+3V3_BUCK",
            ),
        ],
    )

    base_snap = snapshot_from_board_geometry(board, schematic=base_sch)
    head_snap = snapshot_from_board_geometry(board, schematic=head_sch)
    diff = compute_semantic_diff(base_snap, head_snap)

    assert diff["schema_version"] == SCHEMA_DIFF_V1
    sd = diff["schematic_diff"]
    assert sd["available"] is True
    assert sd["status"] == "available"
    assert sd["summary"]["total_changes"] == 6
    assert diff["summary"]["schematic_changes"] == 6
    assert diff["summary"]["unchanged_canonical"] is False

    by_entity = {(i["sheet_name"], i["entity"], i["change_type"]): i for i in sd["items"]}

    r14 = by_entity[("Power_Supply", "R14", "value_modified")]
    assert r14["base_value"] == "10k"
    assert r14["head_value"] == "4.7k"
    assert r14["pcb_match"]["matched"] is True
    assert r14["pcb_match"]["refdes"] == "R14"
    assert r14["pcb_match"]["bbox_mm"] is not None
    assert r14["ecn_id"] is not None

    u1_pin = by_entity[("Power_Supply", "U1.Pin4", "pin_net_reassigned")]
    assert u1_pin["base_value"] == "FB_OLD"
    assert u1_pin["head_value"] == "+3V3_BUCK"
    assert u1_pin["severity"] == "critical"
    assert u1_pin["pcb_match"]["matched"] is True
    assert u1_pin["pcb_match"]["refdes"] == "U1"

    u1_nc = by_entity[("Power_Supply", "U1.Pin5", "no_connect_added")]
    assert u1_nc["head_value"] == "NC"

    c18 = by_entity[("Power_Supply", "C18", "symbol_added")]
    assert c18["pcb_match"]["matched"] is True

    tp99 = by_entity[("MCU_Core", "TP99", "symbol_added")]
    assert tp99["pcb_match"]["matched"] is False
    assert tp99["pcb_match"]["label"] == "Unplaced"
    assert tp99["pcb_match"]["bbox_mm"] is None

    lbl = by_entity[("MCU_Core", "NET_LABEL", "label_removed")]
    assert lbl["base_value"] == "DEBUG_TX"
    assert lbl["pcb_match"]["matched"] is False

    # Verify schematic-origin ECNs carry sheet_name and resolved bbox_mm
    sch_ecns = [e for e in diff["ecn_items"] if e["category"] == "schematic"]
    assert len(sch_ecns) == 6
    r14_ecn = next(e for e in sch_ecns if e["id"] == r14["ecn_id"])
    assert r14_ecn["sheet_name"] == "Power_Supply"
    assert r14_ecn["bbox_mm"] == r14["pcb_match"]["bbox_mm"]


def test_reordered_schematic_records_produce_zero_false_positives() -> None:
    board = _make_board()
    base_sch = _make_base_schematic()
    # Reverse every list order to simulate reordered .esch2 records
    reordered_sch = SchematicLayoutSnapshot(
        name=base_sch.name,
        pages=list(reversed(base_sch.pages)),
        symbols=list(reversed(base_sch.symbols)),
        pins=list(reversed(base_sch.pins)),
        labels=list(reversed(base_sch.labels)),
    )

    base_snap = snapshot_from_board_geometry(board, schematic=base_sch)
    head_snap = snapshot_from_board_geometry(board, schematic=reordered_sch)
    diff = compute_semantic_diff(base_snap, head_snap)

    assert diff["schematic_diff"]["available"] is True
    assert diff["schematic_diff"]["summary"]["total_changes"] == 0
    assert diff["summary"]["schematic_changes"] == 0
    assert diff["summary"]["unchanged_canonical"] is True


def test_pcb_only_snapshots_degrade_gracefully_without_schematic() -> None:
    board = _make_board()
    base_snap = snapshot_from_board_geometry(board)
    head_snap = copy.deepcopy(base_snap)
    diff = compute_semantic_diff(base_snap, head_snap)

    assert diff["schematic_diff"]["available"] is False
    assert diff["schematic_diff"]["status"] == "unavailable"
    assert diff["schematic_diff"]["items"] == []
    assert diff["summary"]["schematic_changes"] == 0
    assert diff["summary"]["unchanged_canonical"] is True


def test_end_to_end_epro2_archive_and_bridge_diff(tmp_path: Path) -> None:
    base_epro2 = tmp_path / "rev_a.epro2"
    head_epro2 = tmp_path / "rev_b.epro2"
    _write_epro2_with_schematic(base_epro2, resistor_value="10k", pin_net_label="NET_A")
    _write_epro2_with_schematic(
        head_epro2,
        resistor_value="4.7k",
        pin_net_label="NET_B",
        include_extra_label=True,
    )

    # Identical archive comparison stays unchanged_canonical
    same_diff = compute_semantic_diff_from_files(base_epro2, base_epro2)
    assert same_diff["schematic_diff"]["available"] is True
    assert same_diff["schematic_diff"]["summary"]["total_changes"] == 0
    assert same_diff["summary"]["unchanged_canonical"] is True

    # Edited archive comparison detects value change, pin reassignment, and label changes
    diff = compute_semantic_diff_from_files(base_epro2, head_epro2)
    sd = diff["schematic_diff"]
    assert sd["available"] is True
    assert sd["summary"]["total_changes"] >= 2
    assert any(i["entity"] == "R1" and i["change_type"] == "value_modified" for i in sd["items"])
    assert any(i["change_type"] == "pin_net_reassigned" for i in sd["items"])

    # Bridge helper produces the same schematic_diff payload
    bundle_diff, _ = _vcs_compute_diff_bundle(
        {"base_path": str(base_epro2), "head_path": str(head_epro2)}
    )
    assert bundle_diff["schematic_diff"]["available"] is True
    assert bundle_diff["schematic_diff"]["summary"]["total_changes"] == sd["summary"]["total_changes"]
