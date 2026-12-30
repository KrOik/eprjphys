"""Unit and regression tests for unified via layer span normalization and duplicate refdes diffing."""

from __future__ import annotations

import copy
import csv
import io
from pathlib import Path
from typing import Any

import pytest

from eprjphys.adapters import load_board
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    NetInfo,
    Pad,
    StackupLayer,
    Via,
)
from eprjphys.vcs.archive import extract_board_snapshot
from eprjphys.vcs.semantic_diff import (
    SCHEMA_SNAPSHOT_V1,
    compute_semantic_diff,
    normalize_via_layers,
    render_ecn_csv,
    render_ecn_markdown,
    snapshot_from_board_geometry,
    to_ai_summary,
)

pytestmark = pytest.mark.unit

_MINI_4LAYER_PATH = Path(__file__).resolve().parent / "fixtures" / "public" / "mini_4layer.eprj3"


def _four_layer_stackup() -> list[dict[str, Any]]:
    return [
        {"name": "TopLayer", "kind": "copper", "thickness_mm": 0.035, "copper_oz": 1.0, "er": None},
        {"name": "Prepreg_1", "kind": "dielectric", "thickness_mm": 0.2, "copper_oz": None, "er": 4.2},
        {"name": "Inner1_GND", "kind": "copper", "thickness_mm": 0.018, "copper_oz": 0.5, "er": None},
        {"name": "Core_1", "kind": "dielectric", "thickness_mm": 1.0, "copper_oz": None, "er": 4.4},
        {"name": "Inner2_PWR", "kind": "copper", "thickness_mm": 0.018, "copper_oz": 0.5, "er": None},
        {"name": "Prepreg_2", "kind": "dielectric", "thickness_mm": 0.2, "copper_oz": None, "er": 4.2},
        {"name": "BottomLayer", "kind": "copper", "thickness_mm": 0.035, "copper_oz": 1.0, "er": None},
    ]


def _make_duplicate_r1_snapshot() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_SNAPSHOT_V1,
        "source_path": "dup_refdes.epro2",
        "board_meta": {"name": "dup_refdes", "layer_count": 2, "width_mm": 60.0, "height_mm": 40.0},
        "stackup": [
            {"name": "TopLayer", "kind": "copper", "thickness_mm": 0.035, "copper_oz": 1.0},
            {"name": "Core", "kind": "dielectric", "thickness_mm": 1.5, "er": 4.4},
            {"name": "BottomLayer", "kind": "copper", "thickness_mm": 0.035, "copper_oz": 1.0},
        ],
        "bom": [
            {
                "refdes": "R1",
                "value": "10k",
                "footprint": "R0603",
                "part_class": "Resistor",
                "lcsc_part": "C25804",
                "manufacturer": "YAGEO",
                "mpn": "RC0603FR-0710KL",
                "dnp": False,
                "x_mm": 10.0,
                "y_mm": 10.0,
                "rotation_deg": 0.0,
                "layer": "TopLayer",
            },
            {
                "refdes": "R1",
                "value": "10k",
                "footprint": "R0603",
                "part_class": "Resistor",
                "lcsc_part": "C25804",
                "manufacturer": "YAGEO",
                "mpn": "RC0603FR-0710KL",
                "dnp": False,
                "x_mm": 40.0,
                "y_mm": 20.0,
                "rotation_deg": 0.0,
                "layer": "TopLayer",
            },
        ],
        "netlist": {
            "NET_A": ["R1.1"],
            "NET_B": ["R1.1"],
            "GND": ["R1.2"],
        },
        "geometry": {
            "outline": [[[0.0, 0.0], [60.0, 0.0], [60.0, 40.0], [0.0, 40.0]]],
            "traces": [],
            "vias": [],
            "pads": [
                {
                    "id": "R1.1#1",
                    "refdes": "R1",
                    "pin": "1",
                    "net": "NET_A",
                    "layer": "TopLayer",
                    "x_mm": 9.2,
                    "y_mm": 10.0,
                    "w_mm": 0.8,
                    "h_mm": 0.9,
                },
                {
                    "id": "R1.2#1",
                    "refdes": "R1",
                    "pin": "2",
                    "net": "GND",
                    "layer": "TopLayer",
                    "x_mm": 10.8,
                    "y_mm": 10.0,
                    "w_mm": 0.8,
                    "h_mm": 0.9,
                },
                {
                    "id": "R1.1#2",
                    "refdes": "R1",
                    "pin": "1",
                    "net": "NET_B",
                    "layer": "TopLayer",
                    "x_mm": 39.2,
                    "y_mm": 20.0,
                    "w_mm": 0.8,
                    "h_mm": 0.9,
                },
                {
                    "id": "R1.2#2",
                    "refdes": "R1",
                    "pin": "2",
                    "net": "GND",
                    "layer": "TopLayer",
                    "x_mm": 40.8,
                    "y_mm": 20.0,
                    "w_mm": 0.8,
                    "h_mm": 0.9,
                },
            ],
            "pours": [],
            "keepouts": [],
        },
    }


def test_four_layer_archive_and_live_snapshots_have_identical_via_spans_and_zero_diff() -> None:
    assert _MINI_4LAYER_PATH.is_dir()
    board = load_board(_MINI_4LAYER_PATH)
    arch_snap = extract_board_snapshot(_MINI_4LAYER_PATH)
    live_snap = snapshot_from_board_geometry(board, source_path=str(_MINI_4LAYER_PATH))

    arch_vias = arch_snap["geometry"]["vias"]
    live_vias = live_snap["geometry"]["vias"]
    assert len(arch_vias) > 0
    assert len(arch_vias) == len(live_vias)
    assert [v["layers"] for v in arch_vias] == [v["layers"] for v in live_vias]
    assert all(len(v["layers"]) == 4 for v in live_vias)

    diff = compute_semantic_diff(arch_snap, live_snap)
    multi = diff["layer_diff"].get("Multi-Layer", {})
    vias_modified = len((multi.get("vias") or {}).get("modified") or [])
    assert vias_modified == 0
    assert diff["summary"]["total_changes"] == 0
    assert diff["summary"]["unchanged_canonical"] is True
    assert diff["ecn_items"] == []


def test_four_layer_kicad_through_blind_buried_vias_consistent_across_snapshots(
    tmp_path: Path,
) -> None:
    pcb_text = """(kicad_pcb (version 20240108) (generator "eprjphys_via_span_test")
  (general (thickness 1.6))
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
      (layer "dielectric 1" (type "prepreg") (thickness 0.2) (material "FR4") (epsilon_r 4.2))
      (layer "In1.Cu" (type "copper") (thickness 0.018))
      (layer "dielectric 2" (type "core") (thickness 1.0) (material "FR4") (epsilon_r 4.4))
      (layer "In2.Cu" (type "copper") (thickness 0.018))
      (layer "dielectric 3" (type "prepreg") (thickness 0.2) (material "FR4") (epsilon_r 4.2))
      (layer "B.Cu" (type "copper") (thickness 0.035))
    )
  )
  (net 0 "")
  (net 1 "VDD")
  (gr_rect (start 0 0) (end 20 20) (layer "Edge.Cuts"))
  (via (at 5 5) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1))
  (via blind (at 10 5) (size 0.5) (drill 0.2) (layers "F.Cu" "In1.Cu") (net 1))
  (via blind (at 15 5) (size 0.5) (drill 0.2) (layers "In1.Cu" "In2.Cu") (net 1))
)
"""
    pcb_path = tmp_path / "four_layer.kicad_pcb"
    pcb_path.write_text(pcb_text, encoding="utf-8")

    board = load_board(pcb_path)
    arch_snap = extract_board_snapshot(pcb_path)
    live_snap = snapshot_from_board_geometry(board, source_path=str(pcb_path))

    arch_layers = sorted(v["layers"] for v in arch_snap["geometry"]["vias"])
    live_layers = sorted(v["layers"] for v in live_snap["geometry"]["vias"])
    assert arch_layers == live_layers
    assert ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"] in live_layers
    assert ["F.Cu", "In1.Cu"] in live_layers
    assert ["In1.Cu", "In2.Cu"] in live_layers

    diff = compute_semantic_diff(arch_snap, live_snap)
    assert diff["summary"]["total_changes"] == 0
    assert diff["summary"]["unchanged_canonical"] is True
    assert diff["ecn_items"] == []


def test_legacy_two_endpoint_via_snapshot_compatible_with_full_span_snapshot() -> None:
    legacy_snap = {
        "schema_version": SCHEMA_SNAPSHOT_V1,
        "board_meta": {"name": "legacy_4l", "layer_count": 4, "width_mm": 30.0, "height_mm": 30.0},
        "stackup": _four_layer_stackup(),
        "bom": [],
        "netlist": {},
        "geometry": {
            "outline": [[[0.0, 0.0], [30.0, 0.0], [30.0, 30.0], [0.0, 30.0]]],
            "traces": [],
            "vias": [
                {
                    "id": "V00001",
                    "net": "VDD_3V3",
                    "x_mm": 10.0,
                    "y_mm": 10.0,
                    "drill_mm": 0.3,
                    "outer_mm": 0.6,
                    "layers": ["TopLayer", "BottomLayer"],
                },
                {
                    "id": "V00002",
                    "net": "GND",
                    "x_mm": 15.0,
                    "y_mm": 10.0,
                    "drill_mm": 0.25,
                    "outer_mm": 0.5,
                    "layers": ["BottomLayer", "TopLayer"],
                },
            ],
            "pads": [],
            "pours": [],
            "keepouts": [],
        },
    }
    new_snap = copy.deepcopy(legacy_snap)
    for via in new_snap["geometry"]["vias"]:
        via["layers"] = ["TopLayer", "Inner1_GND", "Inner2_PWR", "BottomLayer"]

    diff = compute_semantic_diff(legacy_snap, new_snap)
    multi = diff["layer_diff"].get("Multi-Layer", {})
    assert len((multi.get("vias") or {}).get("modified") or []) == 0
    assert diff["summary"]["total_changes"] == 0
    assert diff["summary"]["unchanged_canonical"] is True
    assert diff["ecn_items"] == []

    # Changing a via from through-hole to blind must still report layers_changed.
    blind_snap = copy.deepcopy(new_snap)
    blind_snap["geometry"]["vias"][0]["layers"] = ["TopLayer", "Inner1_GND"]
    diff_blind = compute_semantic_diff(legacy_snap, blind_snap)
    mods = diff_blind["layer_diff"]["Multi-Layer"]["vias"]["modified"]
    assert len(mods) == 1
    assert "layers_changed" in mods[0]["changes"]


def test_normalize_via_layers_missing_or_incomplete_stackup_fallback_is_safe() -> None:
    assert normalize_via_layers(
        start_layer="BottomLayer",
        end_layer="TopLayer",
        copper_order=[],
    ) == ["BottomLayer", "TopLayer"]
    assert normalize_via_layers(
        layers=["TopLayer", "UnknownInner", "TopLayer", "", None],
        copper_order=["TopLayer", "BottomLayer"],
    ) == ["TopLayer", "UnknownInner"]
    assert normalize_via_layers(layers=None, start_layer=None, end_layer=None) == []

    # Diffing snapshots without stackup must not raise.
    snap_no_stack = {
        "schema_version": SCHEMA_SNAPSHOT_V1,
        "board_meta": {"name": "no_stack"},
        "bom": [],
        "netlist": {},
        "geometry": {
            "outline": [],
            "traces": [],
            "vias": [
                {
                    "id": "V1",
                    "net": "GND",
                    "x_mm": 5.0,
                    "y_mm": 5.0,
                    "drill_mm": 0.3,
                    "outer_mm": 0.6,
                    "layers": ["TopLayer", "BottomLayer"],
                }
            ],
            "pads": [],
            "pours": [],
            "keepouts": [],
        },
    }
    diff = compute_semantic_diff(snap_no_stack, copy.deepcopy(snap_no_stack))
    assert diff["summary"]["total_changes"] == 0


def test_duplicate_refdes_modify_first_instance_detected_with_independent_bbox_and_diagnostic() -> None:
    base = _make_duplicate_r1_snapshot()
    head = copy.deepcopy(base)

    # Modify ONLY the first R1 (index 0); leave second R1 at (40, 20) untouched.
    head["bom"][0]["value"] = "4.7k"
    head["bom"][0]["dnp"] = True
    head["bom"][0]["x_mm"] = 12.0
    head["bom"][0]["layer"] = "BottomLayer"

    diff = compute_semantic_diff(base, head)

    # Independent per-instance bounding boxes in base_geometry (not merged across x=10 and x=40).
    base_r1s = [c for c in diff["base_geometry"]["components"] if c["refdes"] == "R1"]
    assert len(base_r1s) == 2
    assert base_r1s[0]["bbox_mm"][2] < 15.0
    assert base_r1s[1]["bbox_mm"][0] > 35.0

    # BOM modification detected on first R1 with auxiliary instance_location.
    assert diff["summary"]["bom_modified"] == 1
    assert diff["summary"]["bom_added"] == 0
    assert diff["summary"]["bom_removed"] == 0
    mod = diff["bom_diff"]["modified"][0]
    assert mod["refdes"] == "R1"
    assert mod["fields"]["value"] == {"base": "10k", "head": "4.7k"}
    assert mod["fields"]["dnp"] == {"base": False, "head": True}
    assert "instance_location" in mod
    assert mod["bbox_mm"][2] < 20.0

    # Placement move + side flip detected on first R1.
    assert diff["summary"]["placement_moved"] == 1
    mv = diff["placement_diff"][0]
    assert mv["refdes"] == "R1"
    assert mv["dx_mm"] == 2.0
    assert mv["dy_mm"] == 0.0
    assert mv["distance_mm"] == 2.0
    assert mv["side_flipped"] is True
    assert mv["base_layer"] == "TopLayer"
    assert mv["head_layer"] == "BottomLayer"
    assert "instance_location" in mv

    # Placement ECN carries first R1's coordinates (not the second R1 at 40,20).
    placement_ecns = [e for e in diff["ecn_items"] if e["category"] == "placement"]
    assert len(placement_ecns) == 1
    assert placement_ecns[0]["base_value"] == "TopLayer@(10.0,10.0)"
    assert placement_ecns[0]["head_value"] == "BottomLayer@(12.0,10.0)"

    # Explicit duplicate refdes diagnostic ECN is emitted.
    diag_ecns = [e for e in diff["ecn_items"] if e["category"] == "diagnostic"]
    assert len(diag_ecns) == 1
    assert diag_ecns[0]["severity"] == "high"
    assert diag_ecns[0]["refdes"] == "R1"
    assert "base=2" in diag_ecns[0]["title"]
    assert "head=2" in diag_ecns[0]["title"]
    assert "TopLayer@(10.0,10.0)" in diag_ecns[0]["detail"]
    assert "TopLayer@(40.0,20.0)" in diag_ecns[0]["detail"]

    # Downstream renderers all work cleanly.
    md = render_ecn_markdown(diff)
    assert "Duplicate refdes detected: R1" in md
    assert "BOM modified: R1" in md

    csv_text = render_ecn_csv(diff)
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    assert len(rows) == len(diff["ecn_items"])
    assert any(r["category"] == "diagnostic" and r["refdes"] == "R1" for r in rows)

    ai = to_ai_summary(diff)
    assert ai["category_counts"].get("diagnostic") == 1
    assert ai["bom_diff"]["modified"][0]["refdes"] == "R1"
    assert "instance_location" in ai["bom_diff"]["modified"][0]


def test_duplicate_refdes_delete_first_instance_detected() -> None:
    base = _make_duplicate_r1_snapshot()
    head = copy.deepcopy(base)

    # Delete ONLY the first R1 (index 0); leave second R1 untouched.
    head["bom"].pop(0)

    diff = compute_semantic_diff(base, head)

    assert diff["summary"]["bom_removed"] == 1
    assert diff["summary"]["bom_added"] == 0
    assert diff["summary"]["bom_modified"] == 0
    assert diff["summary"]["placement_moved"] == 0

    removed = diff["bom_diff"]["removed"][0]
    assert removed["refdes"] == "R1"
    assert removed["x_mm"] == 10.0
    assert removed["y_mm"] == 10.0
    assert removed["instance_location"] == "TopLayer@(10.0,10.0)"
    assert removed["bbox_mm"][2] < 15.0

    bom_ecns = [e for e in diff["ecn_items"] if e["category"] == "bom"]
    assert len(bom_ecns) == 1
    assert "TopLayer@(10.0,10.0)" in bom_ecns[0]["detail"]

    diag_ecns = [e for e in diff["ecn_items"] if e["category"] == "diagnostic"]
    assert len(diag_ecns) == 1
    assert "base=2, head=1" in diag_ecns[0]["title"]


def test_duplicate_refdes_same_pin_different_nets_reassignment_and_disconnect_detected() -> None:
    base = _make_duplicate_r1_snapshot()

    # Case 1: Reassign first R1.1 from NET_A -> NET_C while second R1.1 remains on NET_B.
    head_reassign = copy.deepcopy(base)
    del head_reassign["netlist"]["NET_A"]
    head_reassign["netlist"]["NET_C"] = ["R1.1"]
    head_reassign["geometry"]["pads"][0]["net"] = "NET_C"

    diff_reassign = compute_semantic_diff(base, head_reassign)
    reassignments = diff_reassign["netlist_diff"]["pin_reassignments"]
    assert len(reassignments) == 1
    assert reassignments[0]["pin_ref"] == "R1.1"
    assert reassignments[0]["base_net"] == "NET_A"
    assert reassignments[0]["head_net"] == "NET_C"

    # Case 2: Disconnect first R1.1 from NET_A while second R1.1 remains on NET_B.
    head_disconnect = copy.deepcopy(base)
    head_disconnect["netlist"]["NET_A"] = []
    head_disconnect["geometry"]["pads"][0]["net"] = ""

    diff_disconnect = compute_semantic_diff(base, head_disconnect)
    disconnections = diff_disconnect["netlist_diff"]["pin_reassignments"]
    assert len(disconnections) == 1
    assert disconnections[0]["pin_ref"] == "R1.1"
    assert disconnections[0]["base_net"] == "NET_A"
    assert disconnections[0]["head_net"] is None


def test_board_geometry_four_layer_vias_snapshot_expands_full_span() -> None:
    board = BoardGeometry(
        name="synthetic_4l",
        source_eda="jlc-eprj3",
        stackup=[
            StackupLayer(name="TopLayer", index=0, kind="copper", thickness_m=35e-6),
            StackupLayer(name="Prepreg1", index=1, kind="dielectric", thickness_m=0.2e-3),
            StackupLayer(name="Inner1_GND", index=2, kind="copper", thickness_m=18e-6),
            StackupLayer(name="Core1", index=3, kind="dielectric", thickness_m=1.0e-3),
            StackupLayer(name="Inner2_PWR", index=4, kind="copper", thickness_m=18e-6),
            StackupLayer(name="Prepreg2", index=5, kind="dielectric", thickness_m=0.2e-3),
            StackupLayer(name="BottomLayer", index=6, kind="copper", thickness_m=35e-6),
        ],
        nets={"VDD_3V3": NetInfo(name="VDD_3V3", is_power=True)},
        components=[
            Component(
                refdes="C1",
                component_id="c1",
                layer="TopLayer",
                x_mm=5.0,
                y_mm=5.0,
                angle_deg=0.0,
                footprint="C0402",
                value="100nF",
            )
        ],
        pads=[Pad("C1", "1", "VDD_3V3", "TopLayer", 4.5, 5.0, 0.5, 0.5)],
        traces=[],
        vias=[
            Via("VDD_3V3", 10.0, 10.0, 0.3, 0.6, "TopLayer", "BottomLayer"),
            Via("VDD_3V3", 12.0, 10.0, 0.2, 0.45, "TopLayer", "Inner1_GND"),
        ],
        pours=[],
        keepouts=[],
        outline=BoardOutline(
            exterior_mm=((0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (0.0, 20.0)),
        ),
    )
    snap = snapshot_from_board_geometry(board)
    by_x = {v["x_mm"]: v["layers"] for v in snap["geometry"]["vias"]}
    assert by_x[10.0] == ["TopLayer", "Inner1_GND", "Inner2_PWR", "BottomLayer"]
    assert by_x[12.0] == ["TopLayer", "Inner1_GND"]
