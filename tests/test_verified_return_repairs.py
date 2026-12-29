"""The ordinary auto-repair list must contain only independently useful vias."""

from dataclasses import replace

import pytest

from eprjphys.core.ir import (
    BoardDesignRules,
    BoardGeometry,
    BoardOutline,
    CopperPolygon,
    KeepoutRegion,
    StackupLayer,
    Via,
)
from eprjphys.patching.generator import (
    PatchConstraints,
    generate_additive_patches,
    verify_patch_clearance,
)
from eprjphys.patching.virtual_apply import apply_patches_to_geometry
from eprjphys.server.http_bridge import _reconstruct_return_path_crossings, _return_violations
from eprjphys.solvers.plugin_contract import serialize_solver_result
from eprjphys.solvers.return_geometry import ReturnPathIssueKind, scan_return_geometry


def _board(*xs):
    box = ((0, 0), (24, 0), (24, 12), (0, 12))
    layers = ("Top", "Bottom")
    return BoardGeometry(
        "returns",
        stackup=[StackupLayer(name, i, "copper", 35e-6) for i, name in enumerate(layers)],
        outline=BoardOutline(box),
        polygons=[CopperPolygon("GND", layer, box) for layer in layers],
        vias=[Via("USB_DP", x, 6, 0.3, 0.6, *layers) for x in xs],
    )


@pytest.mark.integration
def test_one_via_can_fix_two_transitions_but_not_an_adjacent_void():
    board = _board(5, 7, 17)
    cr = scan_return_geometry(board).crossings
    assert len(cr) == 3
    void = replace(cr[0], kind=ReturnPathIssueKind.ANTIPAD_VOID)
    crossings = [*cr, void]
    result = generate_additive_patches(board, return_path_crossings=crossings)
    assert len(result.patches) == 2
    assert len(result.patches[0].params["resolved_finding_ids"]) == 2
    assert set(result.return_fixes()) == {c.finding_id for c in cr}
    assert all(p.params["dual_layer_copper"] for p in result.patches)
    assert not result.downgrade_advice

    # Each action must work on the original board without any other selection.
    for patch in result.patches:
        trial, info = apply_patches_to_geometry(board, [patch])
        assert not info.skipped_patches and verify_patch_clearance(board, patch)[0]
        remaining = {c.finding_id for c in scan_return_geometry(trial).crossings}
        assert set(result.return_fixes()) - remaining == set(patch.params["resolved_finding_ids"])
    batch, _ = apply_patches_to_geometry(board, result.patches)
    assert not scan_return_geometry(batch).crossings
    assert len(board.vias) == 3

    # Even an identical centre and signal cannot link two different issue kinds.
    rows = _return_violations(crossings, result)
    assert rows[-1]["fix_patch_ids"] == []
    assert rows[-1]["stitch_via_mil"] is None
    assert not (rows[-1]["fix_suggestion"] or rows[-1]["fix_steps"])
    assert all(len(row["fix_patch_ids"]) == 1 for row in rows[:-1])
    worker = _reconstruct_return_path_crossings(serialize_solver_result(crossings))
    limited = generate_additive_patches(
        board,
        return_path_crossings=worker[::-1],
        constraints=PatchConstraints(max_patches_per_kind=1),
    )
    assert limited.patches == result.patches[:1]
    assert sum(bool(row["fix_patch_ids"]) for row in _return_violations(worker, limited)) == 2


@pytest.mark.integration
@pytest.mark.parametrize("case", ["single", "duplicate", "isolated", "keepout", "edge", "spacing"])
def test_blocked_or_ineffective_sites_have_no_action_or_fallback(case):
    board = _board(6)
    base_cr = scan_return_geometry(_board(6)).crossings
    cfg = PatchConstraints()
    if case == "single":
        board.polygons.pop(0)
    elif case == "duplicate":
        board.polygons[0] = board.polygons[1]
    elif case == "isolated":
        # Copper exists beyond the void but no path reaches the signal annulus.
        hole = ((2.0, 2.0), (10.0, 2.0), (10.0, 10.0), (2.0, 10.0))
        board.polygons[0] = replace(board.polygons[0], holes_mm=(hole,))
    elif case == "keepout":
        board.keepouts = [KeepoutRegion("ALL", board.outline.exterior_mm)]
    elif case == "edge":
        cfg = PatchConstraints(board_edge_clearance_mm=6.0)
    elif case == "spacing":
        board.design_rules = BoardDesignRules(hole_clearance_mm=3.5)
    cr = scan_return_geometry(board).crossings
    if case == "keepout":
        assert cr == []
        cr = base_cr
    else:
        assert len(cr) == 1
    result = generate_additive_patches(board, return_path_crossings=cr, constraints=cfg)
    assert not result.patches and not result.downgrade_advice
    (row,) = _return_violations(cr, result)
    assert not row["fix_native"] and row["fix_patch_ids"] == []
    assert row["stitch_via_mil"] is None
    assert row["fix_steps"] == [] and not row["fix_suggestion"]


def test_nearby_dual_contact_across_a_slot_cannot_fix_a_transition():
    board = _board(6)
    # Only the area to the right of the signal is available for placement.
    board.keepouts = [KeepoutRegion("ALL", ((0, 0), (6.65, 0), (6.65, 12), (0, 12)))]
    cr = scan_return_geometry(board).crossings
    (patch,) = generate_additive_patches(board, return_path_crossings=cr).patches
    assert 6.9 < patch.params["x_mm"] < 8.5

    # The same site still touches both layers, but the detour on Top is too long.
    slot = ((6.5, 2), (6.9, 2), (6.9, 10), (6.5, 10))
    board.polygons[0] = replace(board.polygons[0], holes_mm=(slot,))
    trial, _ = apply_patches_to_geometry(board, [patch])
    (remaining,) = scan_return_geometry(trial).crossings
    assert remaining.finding_id == cr[0].finding_id
    result = generate_additive_patches(board, return_path_crossings=cr)
    assert not result.patches and not result.downgrade_advice


def test_detector_limit_and_manufacturing_rules_are_respected():
    board = _board(6)
    board.design_rules = BoardDesignRules(
        min_via_pad_mm=0.72, min_via_drill_mm=0.36, min_clearance_mm=0.24
    )
    cr = scan_return_geometry(board, max_transition_via_dist_mm=0.3).crossings
    assert cr
    assert not generate_additive_patches(board, return_path_crossings=cr).patches
    normal = scan_return_geometry(board).crossings
    (patch,) = generate_additive_patches(board, return_path_crossings=normal).patches
    assert patch.params["pad_mm"] >= 0.72
    assert patch.params["drill_mm"] >= 0.36
    assert verify_patch_clearance(board, patch, PatchConstraints(clearance_mm=0.24))[0]
    # Replaying a stale finding against the repaired geometry is a no-op.
    after, _ = apply_patches_to_geometry(board, [patch])
    assert not generate_additive_patches(after, return_path_crossings=normal).patches


def test_ac_gain_on_a_split_is_not_a_geometry_repair():
    board = _board(6)
    (transition,) = scan_return_geometry(board).crossings
    # A successful impedance trial still leaves the missing reference footprint.
    field = {"status": "compared", "before": {"loop_mohm": 2}, "after": {"loop_mohm": 1}}
    split = replace(transition, kind=ReturnPathIssueKind.SPLIT_CROSSING, field_result=field)
    result = generate_additive_patches(board, return_path_crossings=[split])
    assert not result.patches and not result.downgrade_advice
    (row,) = result.compact_return_crossings([split])
    assert row["suggested_stitching_via_mm"] is None
    assert row["local_return"] == {"status": "baseline_only", "before": field["before"]}
    assert split.field_result["after"] == {"loop_mohm": 1}
