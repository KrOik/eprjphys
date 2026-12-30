"""Unit and regression tests for stackup semantic diff ordering and duplicate layer names."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from eprjphys.vcs.semantic_diff import compute_semantic_diff

pytestmark = pytest.mark.unit


def _make_snapshot(stackup: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "schema_version": "eprjphys/vcs-snapshot/v1",
        "board_meta": {
            "name": "stackup_test_board",
            "layer_count": sum(1 for layer in stackup if layer.get("kind") == "copper"),
            "bbox_mm": [0.0, 0.0, 50.0, 40.0],
            "width_mm": 50.0,
            "height_mm": 40.0,
        },
        "bom": [],
        "netlist": {},
        "stackup": stackup,
        "geometry": {
            "outline": [[[0.0, 0.0], [50.0, 0.0], [50.0, 40.0], [0.0, 40.0]]],
            "traces": [],
            "vias": [],
            "pads": [],
            "pours": [],
            "keepouts": [],
        },
    }


def _four_layer_named_stackup() -> list[dict[str, Any]]:
    return [
        {"name": "TopLayer", "kind": "copper", "thickness_mm": 0.035, "copper_oz": 1.0},
        {"name": "Prepreg_1", "kind": "dielectric", "thickness_mm": 0.2, "er": 4.2},
        {"name": "Inner1_GND", "kind": "copper", "thickness_mm": 0.018, "copper_oz": 0.5},
        {"name": "Core_1", "kind": "dielectric", "thickness_mm": 1.0, "er": 4.4},
        {"name": "Inner2_SIG", "kind": "copper", "thickness_mm": 0.018, "copper_oz": 0.5},
        {"name": "Prepreg_2", "kind": "dielectric", "thickness_mm": 0.2, "er": 4.2},
        {"name": "BottomLayer", "kind": "copper", "thickness_mm": 0.035, "copper_oz": 1.0},
    ]


def _duplicate_fr4_stackup() -> list[dict[str, Any]]:
    return [
        {"name": "TopLayer", "kind": "copper", "thickness_mm": 0.035, "copper_oz": 1.0},
        {"name": "FR4", "kind": "dielectric", "thickness_mm": 0.2, "er": 4.4},
        {"name": "Inner1_GND", "kind": "copper", "thickness_mm": 0.018, "copper_oz": 0.5},
        {"name": "FR4", "kind": "dielectric", "thickness_mm": 1.0, "er": 4.4},
        {"name": "Inner2_PWR", "kind": "copper", "thickness_mm": 0.018, "copper_oz": 0.5},
        {"name": "FR4", "kind": "dielectric", "thickness_mm": 0.2, "er": 4.4},
        {"name": "BottomLayer", "kind": "copper", "thickness_mm": 0.035, "copper_oz": 1.0},
    ]


def test_reorder_four_layer_inner_layers_detected_and_emits_critical_ecn() -> None:
    base = _make_snapshot(_four_layer_named_stackup())
    head_stack = copy.deepcopy(base["stackup"])
    # Swap (Prepreg_1, Inner1_GND) at [1, 2] with (Core_1, Inner2_SIG) at [3, 4]
    head_stack[1], head_stack[2], head_stack[3], head_stack[4] = (
        head_stack[3],
        head_stack[4],
        head_stack[1],
        head_stack[2],
    )
    head = _make_snapshot(head_stack)

    diff = compute_semantic_diff(base, head)
    sdiff = diff["stackup_diff"]

    assert sdiff["changed"] is True
    assert sdiff["added_layers"] == []
    assert sdiff["removed_layers"] == []

    mod_by_name = {entry["name"]: entry for entry in sdiff["modified_layers"]}
    assert set(mod_by_name) == {"Prepreg_1", "Inner1_GND", "Core_1", "Inner2_SIG"}
    assert mod_by_name["Core_1"]["fields"] == {"index": {"base": 3, "head": 1}}
    assert mod_by_name["Inner2_SIG"]["fields"] == {"index": {"base": 4, "head": 2}}
    assert mod_by_name["Prepreg_1"]["fields"] == {"index": {"base": 1, "head": 3}}
    assert mod_by_name["Inner1_GND"]["fields"] == {"index": {"base": 2, "head": 4}}

    assert diff["summary"]["total_changes"] == 4
    stackup_ecns = [e for e in diff["ecn_items"] if e["category"] == "stackup"]
    assert len(stackup_ecns) == 4
    assert all(e["severity"] == "critical" for e in stackup_ecns)


def test_modify_first_duplicate_fr4_layer_detected() -> None:
    base = _make_snapshot(_duplicate_fr4_stackup())
    head_stack = copy.deepcopy(base["stackup"])
    # Modify the FIRST FR4 dielectric (index 1), leaving later FR4 layers untouched
    head_stack[1]["thickness_mm"] = 0.35
    head_stack[1]["er"] = 4.1
    head = _make_snapshot(head_stack)

    diff = compute_semantic_diff(base, head)
    sdiff = diff["stackup_diff"]

    assert sdiff["changed"] is True
    assert sdiff["added_layers"] == []
    assert sdiff["removed_layers"] == []
    assert len(sdiff["modified_layers"]) == 1

    mod = sdiff["modified_layers"][0]
    assert mod["name"] == "FR4"
    assert mod["index"] == 1
    assert mod["fields"] == {
        "thickness_mm": {"base": 0.2, "head": 0.35},
        "er": {"base": 4.4, "head": 4.1},
    }

    assert diff["summary"]["total_changes"] == 1
    stackup_ecns = [e for e in diff["ecn_items"] if e["category"] == "stackup"]
    assert len(stackup_ecns) == 1
    assert stackup_ecns[0]["severity"] == "critical"
    assert stackup_ecns[0]["layer"] == "FR4"


def test_add_and_remove_duplicate_dielectric_layer() -> None:
    base = _make_snapshot(_duplicate_fr4_stackup())

    # Add a 4th FR4 layer at the end before BottomLayer
    head_added_stack = copy.deepcopy(base["stackup"])
    head_added_stack.insert(
        6,
        {"name": "FR4", "kind": "dielectric", "thickness_mm": 0.15, "er": 4.3},
    )
    diff_add = compute_semantic_diff(base, _make_snapshot(head_added_stack))
    sdiff_add = diff_add["stackup_diff"]
    assert sdiff_add["changed"] is True
    assert len(sdiff_add["added_layers"]) == 1
    assert sdiff_add["added_layers"][0]["name"] == "FR4"
    assert sdiff_add["added_layers"][0]["thickness_mm"] == 0.15
    assert sdiff_add["removed_layers"] == []
    assert sdiff_add["modified_layers"] == []
    assert any(
        e["category"] == "stackup" and e["severity"] == "critical"
        for e in diff_add["ecn_items"]
    )

    # Remove the 3rd FR4 layer (index 5)
    head_removed_stack = copy.deepcopy(base["stackup"])
    head_removed_stack.pop(5)
    diff_rem = compute_semantic_diff(base, _make_snapshot(head_removed_stack))
    sdiff_rem = diff_rem["stackup_diff"]
    assert sdiff_rem["changed"] is True
    assert sdiff_rem["added_layers"] == []
    assert len(sdiff_rem["removed_layers"]) == 1
    assert sdiff_rem["removed_layers"][0]["name"] == "FR4"
    assert sdiff_rem["modified_layers"] == []
    assert any(
        e["category"] == "stackup" and e["severity"] == "critical"
        for e in diff_rem["ecn_items"]
    )


def test_middle_insertion_and_deletion_do_not_flag_shifted_surviving_layers() -> None:
    base = _make_snapshot(_four_layer_named_stackup())

    # Insert a new layer in the middle; subsequent layers shift index but preserve relative order
    inserted_stack = copy.deepcopy(base["stackup"])
    inserted_stack.insert(
        2,
        {"name": "SolderMask_Mid", "kind": "dielectric", "thickness_mm": 0.05, "er": 3.5},
    )
    diff_ins = compute_semantic_diff(base, _make_snapshot(inserted_stack))
    assert diff_ins["stackup_diff"]["changed"] is True
    assert [lyr["name"] for lyr in diff_ins["stackup_diff"]["added_layers"]] == ["SolderMask_Mid"]
    assert diff_ins["stackup_diff"]["removed_layers"] == []
    assert diff_ins["stackup_diff"]["modified_layers"] == []

    # Delete a layer in the middle; subsequent layers shift index but preserve relative order
    deleted_stack = copy.deepcopy(base["stackup"])
    deleted_stack.pop(3)  # Remove Core_1
    diff_del = compute_semantic_diff(base, _make_snapshot(deleted_stack))
    assert diff_del["stackup_diff"]["changed"] is True
    assert diff_del["stackup_diff"]["added_layers"] == []
    assert [lyr["name"] for lyr in diff_del["stackup_diff"]["removed_layers"]] == ["Core_1"]
    assert diff_del["stackup_diff"]["modified_layers"] == []


def test_identical_stackup_with_duplicates_has_zero_false_positives() -> None:
    base = _make_snapshot(_duplicate_fr4_stackup())
    head = copy.deepcopy(base)

    diff = compute_semantic_diff(base, head)
    assert diff["stackup_diff"]["changed"] is False
    assert diff["stackup_diff"]["added_layers"] == []
    assert diff["stackup_diff"]["removed_layers"] == []
    assert diff["stackup_diff"]["modified_layers"] == []
    assert diff["summary"]["total_changes"] == 0
    assert diff["ecn_items"] == []


def test_empty_stackup_and_blank_layer_names_handled_safely() -> None:
    empty_base = _make_snapshot([])
    empty_head = _make_snapshot([])
    diff_empty = compute_semantic_diff(empty_base, empty_head)
    assert diff_empty["stackup_diff"]["changed"] is False
    assert diff_empty["summary"]["total_changes"] == 0

    blank_base = _make_snapshot(
        [
            {"name": "", "kind": "dielectric", "thickness_mm": 0.1},
            {"name": "   ", "kind": "dielectric", "thickness_mm": 0.2},
            {"name": "TopLayer", "kind": "copper", "thickness_mm": 0.035},
        ]
    )
    blank_head = _make_snapshot(
        [
            {"name": "TopLayer", "kind": "copper", "thickness_mm": 0.035},
            {"name": "", "kind": "dielectric", "thickness_mm": 0.5},
        ]
    )
    diff_blank = compute_semantic_diff(blank_base, blank_head)
    assert diff_blank["stackup_diff"]["changed"] is False
    assert diff_blank["summary"]["total_changes"] == 0
