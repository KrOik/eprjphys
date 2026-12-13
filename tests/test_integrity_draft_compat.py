"""Regression tests for draft PowerIntent compatibility and auto-selection in PI zprofile."""

from __future__ import annotations

import numpy as np
import pytest

from eprjphys.core.intent import PowerIntent, PowerRailIntent, draft_power_intent_from_board
from eprjphys.core.ir import BoardGeometry, Component, Pad, StackupLayer, TraceSegment
from eprjphys.pipeline import run_integrity
from eprjphys.solvers.integrity import _draft
from eprjphys.solvers.power_tree import tree_entries


def _make_two_layer_pullup_board() -> BoardGeometry:
    """Build a synthetic 2-layer board with U1 (source), U2 (grounded IC), and R1 (pull-up)."""
    board = BoardGeometry(
        "draft_compat_coupon",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("Core", 1, "dielectric", 0.2e-3, permittivity=4.4),
            StackupLayer("Bottom", 2, "copper", 35e-6),
        ],
        components=[
            Component("U1", "LDO_3V3", "SOT-23", "Top", 1.0, 1.0),
            Component("R1", "10k", "R0402", "Top", 5.0, 1.0),
            Component("C1", "100nF", "C0402", "Top", 8.0, 1.0),
            Component("U2", "MCU", "QFN-32", "Top", 10.0, 1.0),
        ],
    )
    # +3V3 rail on Top connecting U1.1, R1.1, C1.1, U2.1
    board.traces.append(TraceSegment("+3V3", "Top", (1.0, 0.0), (10.0, 0.0), 0.6))
    board.pads.extend(
        [
            Pad("U1", "1", "+3V3", "Top", 1.0, 0.0, 0.6, 0.6),
            Pad("R1", "1", "+3V3", "Top", 5.0, 0.0, 0.5, 0.5),
            Pad("C1", "1", "+3V3", "Top", 8.0, 0.0, 0.5, 0.5),
            Pad("U2", "1", "+3V3", "Top", 10.0, 0.0, 0.6, 0.6),
        ]
    )
    # R1.2 goes to a signal net (no GND pad on R1!)
    board.traces.append(TraceSegment("I2C_SDA", "Top", (5.0, 2.0), (10.0, 2.0), 0.25))
    board.pads.extend(
        [
            Pad("R1", "2", "I2C_SDA", "Top", 5.0, 2.0, 0.5, 0.5),
            Pad("U2", "3", "I2C_SDA", "Top", 10.0, 2.0, 0.5, 0.5),
        ]
    )
    # GND return on Bottom connecting U1.2, C1.2, U2.2
    board.traces.append(TraceSegment("GND", "Bottom", (1.0, 0.0), (10.0, 0.0), 1.2))
    board.pads.extend(
        [
            Pad("U1", "2", "GND", "Bottom", 1.0, 0.0, 0.6, 0.6),
            Pad("C1", "2", "GND", "Bottom", 8.0, 0.0, 0.5, 0.5),
            Pad("U2", "2", "GND", "Bottom", 10.0, 0.0, 0.6, 0.6),
        ]
    )
    return board


def test_unconfirmed_draft_intent_current_fallback_and_grounded_filter() -> None:
    board = _make_two_layer_pullup_board()
    intent = PowerIntent(
        ground_nets=["GND"],
        rails=[
            PowerRailIntent(
                net="+3V3",
                nominal_voltage_v=3.3,
                max_current_a=None,
                source_refs=["U1"],
                load_refs=["U2", "R1"],
                confirmed=False,
            )
        ],
    )

    res = run_integrity(
        board,
        "zprofile",
        intent=intent,
        config={"current_a": 1.0, "points_per_decade": 10},
    )

    assert res["ok"] is True
    assert any(
        "草稿电源轨 +3V3 未指定负载电流" in w and "1 A" in w for w in res["warnings"]
    ), res["warnings"]
    assert res["dc"]["ideal_return"] is False
    assert len(res["profiles"]) == 1
    profile = res["profiles"][0]
    assert profile["net"] == "+3V3"
    assert profile["refdes"] == "U2"
    z_ohm = np.asarray(profile["z_ohm"], dtype=float)
    assert z_ohm.size > 0
    assert np.all(np.isfinite(z_ohm)) and np.all(z_ohm > 0.0)

    # Direct board-drafted intent (from draft_power_intent_from_board) also runs cleanly:
    # Add connector J1 at x=-2.0 mm so source_pool[:2] = ["J1", "U1"], load_refs = ["R1", "U2"].
    board.pads.extend(
        [
            Pad("J1", "1", "+3V3", "Top", -2.0, 0.0, 0.6, 0.6),
            Pad("J1", "2", "GND", "Bottom", -2.0, 0.0, 0.6, 0.6),
        ]
    )
    board.traces.append(TraceSegment("+3V3", "Top", (-2.0, 0.0), (1.0, 0.0), 0.6))
    board.traces.append(TraceSegment("GND", "Bottom", (-2.0, 0.0), (1.0, 0.0), 1.2))
    auto_draft = draft_power_intent_from_board(board)
    assert set(auto_draft.rails[0].load_refs) == {"R1", "U2"}
    assert auto_draft.rails[0].max_current_a is None
    res_auto = run_integrity(
        board,
        "zprofile",
        intent=auto_draft,
        config={"current_a": 0.75, "points_per_decade": 10},
    )
    assert res_auto["ok"] is True
    assert any("0.75 A" in w for w in res_auto["warnings"])
    assert len(res_auto["profiles"]) == 1
    assert res_auto["profiles"][0]["refdes"] == "U2"


def test_confirmed_rail_without_current_still_raises_value_error() -> None:
    board = _make_two_layer_pullup_board()
    confirmed_intent = PowerIntent(
        ground_nets=["GND"],
        rails=[
            PowerRailIntent(
                net="+3V3",
                nominal_voltage_v=3.3,
                max_current_a=None,
                source_refs=["U1"],
                load_refs=["U2"],
                confirmed=True,
            )
        ],
    )

    with pytest.raises(ValueError, match="total_current_a"):
        tree_entries(board, confirmed_intent, unconfirmed_current_a=1.0)

    with pytest.raises(ValueError, match="total_current_a"):
        run_integrity(
            board,
            "zprofile",
            intent=confirmed_intent,
            config={"current_a": 1.0, "points_per_decade": 10},
        )


def test_draft_auto_selection_prefers_ground_connected_ic_over_series_resistor() -> None:
    board = _make_two_layer_pullup_board()
    selected = _draft(board, {})
    assert len(selected.regulators) == 1
    assert len(selected.loads) == 1
    assert selected.regulators[0].output_net == "+3V3"
    assert selected.regulators[0].refdes == "U1"
    assert selected.loads[0].refdes == "U2"

    # Also verify cross-rail preference: +1V8 (alphabetically first) only has an ungrounded
    # pull-up resistor R2, whereas +3V3 has grounded source U1 and grounded IC load U2.
    board.traces.append(TraceSegment("+1V8", "Top", (1.0, 4.0), (5.0, 4.0), 0.5))
    board.pads.extend(
        [
            Pad("J1", "1", "+1V8", "Top", 1.0, 4.0, 0.6, 0.6),
            Pad("J1", "2", "GND", "Bottom", 1.0, 4.0, 0.6, 0.6),
            Pad("R2", "1", "+1V8", "Top", 5.0, 4.0, 0.5, 0.5),
            Pad("R2", "2", "pullup_sig", "Top", 5.0, 5.0, 0.5, 0.5),
        ]
    )
    selected_multi = _draft(board, {})
    assert selected_multi.regulators[0].output_net == "+3V3"
    assert selected_multi.regulators[0].refdes == "U1"
    assert selected_multi.loads[0].refdes == "U2"
