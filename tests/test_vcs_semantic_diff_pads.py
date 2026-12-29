"""Unit and regression tests for pad drill, plating, copper_polygons diffing and pad ECNs."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.unit

import copy
from typing import Any

from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
)
from eprjphys.vcs.semantic_diff import (
    SCHEMA_SNAPSHOT_V1,
    compute_semantic_diff,
    snapshot_from_board_geometry,
)
from eprjphys.vcs.semantic_diff_geometry import _normalize_pad
from eprjphys.vcs.semantic_diff_match import _pad_exact_key


def _make_board_with_pads(pads: list[Pad], *, name: str = "pad_board") -> BoardGeometry:
    return BoardGeometry(
        name=name,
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
            "VDD_3V3": NetInfo(name="VDD_3V3", is_power=True),
            "SIG_IO": NetInfo(name="SIG_IO"),
        },
        components=[
            Component(
                refdes="J1",
                component_id="cmp_j1",
                layer="TopLayer",
                x_mm=10.0,
                y_mm=10.0,
                angle_deg=0.0,
                footprint="HDR-1x2",
                value="CONN",
                part_class="Connector",
            ),
        ],
        pads=pads,
        traces=[],
        vias=[],
        pours=[],
        keepouts=[],
        outline=BoardOutline(
            exterior_mm=((0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (0.0, 20.0)),
        ),
    )


def _make_snapshot_with_pad(pad_dict: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_SNAPSHOT_V1,
        "source_path": "board.epro2",
        "board_meta": {"name": "board", "width_mm": 20.0, "height_mm": 20.0},
        "stackup": [{"name": "TopLayer", "kind": "copper", "thickness_mm": 0.035}],
        "bom": [
            {
                "refdes": "J1",
                "value": "CONN",
                "footprint": "HDR-1x2",
                "part_class": "Connector",
                "x_mm": 10.0,
                "y_mm": 10.0,
                "rotation_deg": 0.0,
                "layer": "TopLayer",
            }
        ],
        "netlist": {pad_dict["net"]: [f"{pad_dict['refdes']}.{pad_dict['pin']}"]}
        if pad_dict.get("net")
        else {},
        "geometry": {
            "outline": [[[0.0, 0.0], [20.0, 0.0], [20.0, 20.0], [0.0, 20.0]]],
            "traces": [],
            "vias": [],
            "pads": [pad_dict],
            "pours": [],
            "keepouts": [],
        },
    }


def test_repro1_through_hole_drill_change_detected_with_high_ecn() -> None:
    base_board = _make_board_with_pads(
        [
            Pad(
                "J1",
                "1",
                "SIG_IO",
                "Multi-Layer",
                10.0,
                10.0,
                1.8,
                1.8,
                drill_mm=0.8,
                plated=True,
            )
        ]
    )
    head_board = _make_board_with_pads(
        [
            Pad(
                "J1",
                "1",
                "SIG_IO",
                "Multi-Layer",
                10.0,
                10.0,
                1.8,
                1.8,
                drill_mm=1.2,
                plated=True,
            )
        ]
    )
    diff = compute_semantic_diff(
        snapshot_from_board_geometry(base_board),
        snapshot_from_board_geometry(head_board),
    )

    assert diff["summary"]["geometry_modified"] == 1
    assert diff["summary"]["total_changes"] >= 1
    mods = diff["layer_diff"]["Multi-Layer"]["pads"]["modified"]
    assert len(mods) == 1
    assert "drill:0.8->1.2mm" in mods[0]["changes"]

    pad_ecns = [e for e in diff["ecn_items"] if e["category"] == "pad"]
    assert len(pad_ecns) == 1
    ecn = pad_ecns[0]
    assert ecn["severity"] == "high"
    assert ecn["refdes"] == "J1"
    assert ecn["net"] == "SIG_IO"
    assert ecn["layer"] == "Multi-Layer"
    assert ecn["bbox_mm"] == [9.1, 9.1, 10.9, 10.9]
    assert "drill=0.8mm" in str(ecn["base_value"])
    assert "drill=1.2mm" in str(ecn["head_value"])
    assert diff["summary"]["risk_counts"]["high"] >= 1


def test_repro2_plated_pth_to_npth_toggle_detected_with_high_ecn() -> None:
    base_board = _make_board_with_pads(
        [
            Pad(
                "J1",
                "1",
                "SIG_IO",
                "Multi-Layer",
                10.0,
                10.0,
                1.8,
                1.8,
                drill_mm=1.0,
                plated=True,
            )
        ]
    )
    head_board = _make_board_with_pads(
        [
            Pad(
                "J1",
                "1",
                "SIG_IO",
                "Multi-Layer",
                10.0,
                10.0,
                1.8,
                1.8,
                drill_mm=1.0,
                plated=False,
            )
        ]
    )
    diff = compute_semantic_diff(
        snapshot_from_board_geometry(base_board),
        snapshot_from_board_geometry(head_board),
    )

    assert diff["summary"]["geometry_modified"] == 1
    assert diff["summary"]["total_changes"] >= 1
    mods = diff["layer_diff"]["Multi-Layer"]["pads"]["modified"]
    assert len(mods) == 1
    assert "plated:True->False" in mods[0]["changes"]

    pad_ecns = [e for e in diff["ecn_items"] if e["category"] == "pad"]
    assert len(pad_ecns) == 1
    ecn = pad_ecns[0]
    assert ecn["severity"] == "high"
    assert "PTH" in str(ecn["base_value"])
    assert "NPTH" in str(ecn["head_value"])
    assert diff["summary"]["risk_counts"]["high"] >= 1


def test_repro3_same_bbox_custom_copper_polygon_shape_and_hole_modified() -> None:
    # 2x2 mm bounding box centered at (10, 10): [9, 9] .. [11, 11]
    square_ring = ((9.0, 9.0), (11.0, 9.0), (11.0, 11.0), (9.0, 11.0))
    l_shape_ring = (
        (9.0, 9.0),
        (11.0, 9.0),
        (11.0, 10.0),
        (10.0, 10.0),
        (10.0, 11.0),
        (9.0, 11.0),
    )
    base_board = _make_board_with_pads(
        [
            Pad(
                "J1",
                "1",
                "SIG_IO",
                "TopLayer",
                10.0,
                10.0,
                2.0,
                2.0,
                copper_polygons=(CopperPolygon("SIG_IO", "TopLayer", square_ring),),
            )
        ]
    )
    head_board = _make_board_with_pads(
        [
            Pad(
                "J1",
                "1",
                "SIG_IO",
                "TopLayer",
                10.0,
                10.0,
                2.0,
                2.0,
                copper_polygons=(CopperPolygon("SIG_IO", "TopLayer", l_shape_ring),),
            )
        ]
    )
    diff = compute_semantic_diff(
        snapshot_from_board_geometry(base_board),
        snapshot_from_board_geometry(head_board),
    )

    assert diff["summary"]["geometry_modified"] == 1
    assert diff["summary"]["total_changes"] >= 1
    mods = diff["layer_diff"]["TopLayer"]["pads"]["modified"]
    assert len(mods) == 1
    assert mods[0]["changes"] == ["shape_modified"]

    pad_ecns = [e for e in diff["ecn_items"] if e["category"] == "pad"]
    assert len(pad_ecns) == 1
    assert pad_ecns[0]["severity"] == "medium"
    assert pad_ecns[0]["refdes"] == "J1"
    assert pad_ecns[0]["net"] == "SIG_IO"
    assert diff["summary"]["risk_counts"]["medium"] >= 1

    # Hole modification inside identical exterior ring must also be detected.
    hole_a = ((9.5, 9.5), (10.0, 9.5), (10.0, 10.0), (9.5, 10.0))
    hole_b = ((9.5, 9.5), (10.5, 9.5), (10.5, 10.5), (9.5, 10.5))
    snap_hole_a = snapshot_from_board_geometry(
        _make_board_with_pads(
            [
                Pad(
                    "J1",
                    "1",
                    "SIG_IO",
                    "TopLayer",
                    10.0,
                    10.0,
                    2.0,
                    2.0,
                    copper_polygons=(CopperPolygon("SIG_IO", "TopLayer", square_ring, (hole_a,)),),
                )
            ]
        )
    )
    snap_hole_b = snapshot_from_board_geometry(
        _make_board_with_pads(
            [
                Pad(
                    "J1",
                    "1",
                    "SIG_IO",
                    "TopLayer",
                    10.0,
                    10.0,
                    2.0,
                    2.0,
                    copper_polygons=(CopperPolygon("SIG_IO", "TopLayer", square_ring, (hole_b,)),),
                )
            ]
        )
    )
    hole_diff = compute_semantic_diff(snap_hole_a, snap_hole_b)
    assert hole_diff["summary"]["geometry_modified"] == 1
    assert hole_diff["layer_diff"]["TopLayer"]["pads"]["modified"][0]["changes"] == [
        "shape_modified"
    ]
    assert len([e for e in hole_diff["ecn_items"] if e["category"] == "pad"]) == 1


def test_repro4_pad_size_change_emits_ecn_and_nonzero_risk_counts() -> None:
    base_board = _make_board_with_pads(
        [Pad("J1", "1", "SIG_IO", "TopLayer", 10.0, 10.0, 1.6, 1.6)]
    )
    head_board = _make_board_with_pads(
        [Pad("J1", "1", "SIG_IO", "TopLayer", 10.0, 10.0, 2.4, 2.4)]
    )
    diff = compute_semantic_diff(
        snapshot_from_board_geometry(base_board),
        snapshot_from_board_geometry(head_board),
    )

    assert diff["summary"]["geometry_modified"] == 1
    mods = diff["layer_diff"]["TopLayer"]["pads"]["modified"]
    assert len(mods) == 1
    assert "size:1.6x1.6->2.4x2.4mm" in mods[0]["changes"]

    pad_ecns = [e for e in diff["ecn_items"] if e["category"] == "pad"]
    assert len(pad_ecns) == 1
    assert pad_ecns[0]["severity"] == "medium"
    assert pad_ecns[0]["base_value"] == "1.6x1.6mm"
    assert pad_ecns[0]["head_value"] == "2.4x2.4mm"
    assert sum(diff["summary"]["risk_counts"].values()) >= 1
    assert diff["summary"]["risk_counts"]["medium"] == 1


def test_copper_polygon_vertex_rotation_and_winding_reversal_zero_false_positives() -> None:
    l_ring = [
        [9.0, 9.0],
        [11.0, 9.0],
        [11.0, 10.0],
        [10.0, 10.0],
        [10.0, 11.0],
        [9.0, 11.0],
    ]
    hole_ring = [[9.2, 9.2], [9.8, 9.2], [9.8, 9.8], [9.2, 9.8]]

    base_pad = {
        "id": "J1.1",
        "refdes": "J1",
        "pin": "1",
        "net": "SIG_IO",
        "layer": "TopLayer",
        "x_mm": 10.0,
        "y_mm": 10.0,
        "w_mm": 2.0,
        "h_mm": 2.0,
        "drill_mm": 0.0,
        "plated": True,
        "copper_polygons": [{"points": l_ring, "holes": [hole_ring]}],
    }
    # Rotate exterior by 2 vertices, close seam explicitly, reverse hole winding and rotate by 1.
    rotated_ext = l_ring[2:] + l_ring[:2] + [l_ring[2]]
    reversed_hole = list(reversed(hole_ring))
    rotated_rev_hole = reversed_hole[1:] + reversed_hole[:1]
    head_pad = copy.deepcopy(base_pad)
    head_pad["copper_polygons"] = [{"points": rotated_ext, "holes": [rotated_rev_hole]}]

    diff = compute_semantic_diff(
        _make_snapshot_with_pad(base_pad),
        _make_snapshot_with_pad(head_pad),
    )
    assert diff["summary"]["total_changes"] == 0
    assert diff["summary"]["geometry_modified"] == 0
    assert diff["ecn_items"] == []
    assert _pad_exact_key(_normalize_pad(base_pad)) == _pad_exact_key(_normalize_pad(head_pad))


def test_historical_snapshot_missing_pad_fields_defaults_without_false_positives() -> None:
    legacy_pad = {
        "id": "J1.1",
        "refdes": "J1",
        "pin": "1",
        "net": "VDD_3V3",
        "layer": "TopLayer",
        "x_mm": 10.0,
        "y_mm": 10.0,
        "w_mm": 1.2,
        "h_mm": 1.2,
    }
    modern_pad = {
        **legacy_pad,
        "drill_mm": 0.0,
        "plated": True,
        "copper_polygons": [],
    }
    norm_legacy = _normalize_pad(legacy_pad)
    assert norm_legacy["drill_mm"] == 0.0
    assert norm_legacy["plated"] is True
    assert norm_legacy["copper_polygons"] == []

    diff = compute_semantic_diff(
        _make_snapshot_with_pad(legacy_pad),
        _make_snapshot_with_pad(modern_pad),
    )
    assert diff["summary"]["total_changes"] == 0
    assert diff["ecn_items"] == []


def test_pad_added_removed_and_critical_net_severity_classification() -> None:
    base_board = _make_board_with_pads(
        [
            Pad("J1", "1", "VDD_3V3", "TopLayer", 10.0, 10.0, 1.0, 1.0),
            Pad("J1", "2", "SIG_IO", "TopLayer", 12.0, 10.0, 1.0, 1.0),
        ]
    )
    head_board = _make_board_with_pads(
        [
            # J1.1 (critical net VDD_3V3) removed; J1.2 resized; J1.3 added on SIG_IO
            Pad("J1", "2", "SIG_IO", "TopLayer", 12.0, 10.0, 1.4, 1.4),
            Pad("J1", "3", "SIG_IO", "TopLayer", 14.0, 10.0, 1.0, 1.0),
        ]
    )
    diff = compute_semantic_diff(
        snapshot_from_board_geometry(base_board),
        snapshot_from_board_geometry(head_board),
    )

    pad_ecns = [e for e in diff["ecn_items"] if e["category"] == "pad"]
    assert len(pad_ecns) == 3

    by_title = {e["title"]: e for e in pad_ecns}
    removed_ecn = by_title["Pad removed: J1.1 (TopLayer)"]
    assert removed_ecn["severity"] == "high"
    assert removed_ecn["net"] == "VDD_3V3"
    assert removed_ecn["refdes"] == "J1"
    assert removed_ecn["head_value"] is None

    modified_ecn = by_title["Pad modified: J1.2 (TopLayer)"]
    assert modified_ecn["severity"] == "medium"
    assert modified_ecn["net"] == "SIG_IO"

    added_ecn = by_title["Pad added: J1.3 (TopLayer)"]
    assert added_ecn["severity"] == "medium"
    assert added_ecn["net"] == "SIG_IO"
    assert added_ecn["base_value"] is None
