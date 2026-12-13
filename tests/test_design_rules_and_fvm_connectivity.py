"""Tests for JLC design-rule parsing, DRC-aware stitching, and FVM thin-trace connectivity."""

from __future__ import annotations

import pytest

from eprjphys.adapters.jlc_eprj3 import _parse_board_design_rules
from eprjphys.core.ir import (
    BoardDesignRules,
    BoardGeometry,
    BoardOutline,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.patching.stitch_planner import plan_four_step_stitch, resolve_stitch_rules
from eprjphys.pipeline import build_recommended_rules, run_board_analysis


def test_parse_jlc_board_design_rules() -> None:
    records = {
        '["RULE","RADIUS","viaSize"]': {
            "ruleState": "DEFAULT",
            "ruleContext": {
                "unit": "mm",
                "minRadius": 9.8425,
                "defRadius": 12.0079,
                "minInner": 5.9055,
                "defInner": 6.0039,
            },
        },
        '["RULE","SAFE","copperThickness1oz"]': {
            "ruleState": "DEFAULT",
            "ruleContext": {
                "safeSpacing": [
                    {"layerId": 1, "isOpen": True, "content": [[4.0157], [5.9843, 5.9843]]}
                ]
            },
        },
        '["RULE","OTHER","otherClearance"]': {
            "ruleState": "DEFAULT",
            "ruleContext": {"holeClearance": 11.811},
        },
        '["RULE","TRACK","copperThickness1oz"]': {
            "ruleState": "DEFAULT",
            "ruleContext": {
                "track": {"isOpen": True, "content": [{"layerId": 1, "stroMin": 5, "stroDef": 10}]}
            },
        },
    }
    rules = _parse_board_design_rules(records)
    assert rules is not None
    assert rules.min_via_drill_mm == pytest.approx(0.3, abs=0.002)
    assert rules.default_via_drill_mm == pytest.approx(0.305, abs=0.002)
    assert rules.min_via_pad_mm == pytest.approx(0.5, abs=0.002)
    assert rules.default_via_pad_mm == pytest.approx(0.61, abs=0.002)
    assert rules.min_clearance_mm == pytest.approx(0.152, abs=0.002)
    assert rules.hole_clearance_mm == pytest.approx(0.3, abs=0.002)
    assert rules.min_trace_width_mm == pytest.approx(0.127, abs=0.002)
    assert rules.default_trace_width_mm == pytest.approx(0.254, abs=0.002)


def test_resolve_stitch_rules_forbids_undersized_vias() -> None:
    board = BoardGeometry(
        name="jlc_2layer",
        design_rules=BoardDesignRules(
            min_via_drill_mm=0.30,
            default_via_drill_mm=0.305,
            min_via_pad_mm=0.50,
            default_via_pad_mm=0.61,
            min_clearance_mm=0.152,
            hole_clearance_mm=0.30,
            source="jlc_rule",
        ),
    )
    sizes, clearance, hole_clr, meta = resolve_stitch_rules(board)
    assert all(pad >= 0.50 - 1e-6 and drill >= 0.30 - 1e-6 for pad, drill in sizes)
    assert (0.45, 0.25) not in sizes
    assert clearance >= 0.152 - 1e-6
    assert hole_clr == pytest.approx(0.30)
    assert meta["source"] == "jlc_rule"


def test_stitch_plan_respects_board_design_rules_and_recommended_rules() -> None:
    rect = ((0.0, 0.0), (12.0, 0.0), (12.0, 12.0), (0.0, 12.0))
    board = BoardGeometry(
        name="rules_test",
        stackup=[
            StackupLayer("Top Layer", 0, "copper", 35e-6, layer_id=1),
            StackupLayer("Core", 1, "dielectric", 1.5e-3, permittivity=4.5),
            StackupLayer("Bottom Layer", 2, "copper", 35e-6, layer_id=2),
        ],
        nets={"GND": NetInfo("GND", is_ground=True), "VCC_5V": NetInfo("VCC_5V", is_power=True)},
        polygons=[
            CopperPolygon("GND", "Top Layer", rect),
            CopperPolygon("GND", "Bottom Layer", rect),
        ],
        traces=[TraceSegment("VCC_5V", "Top Layer", (1.0, 6.0), (11.0, 6.0), 0.254)],
        outline=BoardOutline(rect),
        design_rules=BoardDesignRules(
            min_via_drill_mm=0.30,
            default_via_drill_mm=0.305,
            min_via_pad_mm=0.50,
            default_via_pad_mm=0.61,
            min_clearance_mm=0.152,
            hole_clearance_mm=0.30,
            min_trace_width_mm=0.127,
            source="jlc_rule",
        ),
    )
    plan = plan_four_step_stitch(board, steps=("ground",), ground_mm=4.0)
    assert plan.patches
    for patch in plan.patches:
        assert patch.params["drill_mm"] >= 0.30 - 1e-6
        assert patch.params["pad_mm"] >= 0.50 - 1e-6
    assert plan.effective_rules["hole_clearance_mm"] == pytest.approx(0.30)

    rec = build_recommended_rules(board, target_net="VCC_5V", current_a=1.5, max_drop_mv=18.0)
    assert rec["board_defaults"]["min_via_drill_mm"] == pytest.approx(0.30)
    assert rec["net_rules"][0]["net"] == "VCC_5V"
    assert rec["net_rules"][0]["recommended_min_width_mm"] >= 0.6


def test_fvm_thin_trace_bypassing_foreign_via_stays_connected_on_coarse_grid() -> None:
    """A 0.254mm trace clearing a foreign via antipad must not be severed on a 0.5mm grid."""
    board = BoardGeometry(
        name="thin_trace_bypass",
        stackup=[
            StackupLayer("Top Layer", 0, "copper", 35e-6, layer_id=1),
            StackupLayer("Core", 1, "dielectric", 1.5e-3, permittivity=4.5),
            StackupLayer("Bottom Layer", 2, "copper", 35e-6, layer_id=2),
        ],
        nets={
            "VCC": NetInfo("VCC", is_power=True),
            "GND": NetInfo("GND", is_ground=True),
        },
        traces=[TraceSegment("VCC", "Top Layer", (1.0, 5.0), (11.0, 5.0), 0.254)],
        # Foreign via 0.45mm away from trace centerline (pad=0.6mm -> antipad radius=0.45mm?
        # Place at y=5.55 so distance=0.55mm clears both trace and antipad geometrically,
        # yet shares the 0.5mm FVM grid row with the trace!)
        vias=[Via("GND", 6.0, 5.55, 0.30, 0.60, "Top Layer", "Bottom Layer")],
        pads=[
            Pad("J1", "1", "VCC", "Top Layer", 1.0, 5.0, 0.8, 0.8),
            Pad("U1", "1", "VCC", "Top Layer", 11.0, 5.0, 0.8, 0.8),
        ],
        outline=BoardOutline(((0.0, 0.0), (12.0, 0.0), (12.0, 10.0), (0.0, 10.0))),
    )
    bundle = run_board_analysis(
        board,
        net="VCC",
        source_refs=["J1"],
        sink_refs=["U1"],
        voltage_v=5.0,
        current_a=0.5,
        dx_mm=0.5,
        skip_return_path=True,
    )
    assert bundle.ir_result.max_ir_drop_v > 0.0
    assert not bundle.ir_result.skipped_sinks
