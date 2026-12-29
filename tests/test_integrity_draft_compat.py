"""Regression tests for draft PowerIntent compatibility and auto-selection in PI zprofile."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from eprjphys.core import commutation
from eprjphys.core.intent import (
    LoadGroupIntent,
    PowerIntent,
    PowerRailIntent,
    RegulatorIntent,
    draft_power_intent_from_board,
)
from eprjphys.core.ir import BoardGeometry, Component, Pad, StackupLayer, TraceSegment
from eprjphys.pipeline import run_integrity
from eprjphys.report.summary import translate_bridge_error
from eprjphys.solvers.integrity import _draft
from eprjphys.solvers.mesh_25d import GridLimitError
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
    assert any("草稿电源轨 +3V3 未指定负载电流" in w and "1 A" in w for w in res["warnings"]), res[
        "warnings"
    ]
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


@pytest.fixture
def probe_case():
    board = _make_two_layer_pullup_board()
    intent = PowerIntent(
        ground_nets=["GND"],
        regulators=[RegulatorIntent("U1", "+3V3", 3.3)],
        loads=[LoadGroupIntent("U2", "+3V3", 0.1)],
        analysis={"inference": {"method": "auto_power_v1", "primary_probe": ["+3V3", "U2"]}},
    )
    config = dict(
        net="+3V3",
        source_ref="U1",
        load_ref="U2",
        step_a=0.01,
        slew_a_per_us=1,
        dx_mm=0.25,
        points_per_decade=6,
        anchors_per_decade=1,
    )
    return board, intent, config


def test_disconnected_draft_branches_leave_healthy_probe_and_dc_bias(probe_case):
    board, intent, cfg = probe_case
    board.pads.extend(
        [
            Pad("LED1", "1", "LED_ANODE", "Top", 3.0, 4.0, 0.6, 0.6),
            Pad("U3", "1", "+3V3", "Top", 5.0, 4.0, 0.6, 0.6),
            Pad("U4", "1", "+3V3", "Top", 3.0, 0.0, 0.6, 0.6),
            Pad("U4", "2", "GND", "Bottom", 3.0, 0.0, 0.6, 0.6),
        ]
    )
    # LED1 sits downstream of a resistor and has no direct supply contact.
    # R1 lacks a return pad. U3 has a same-name supply pad on an isolated island.
    intent.loads.extend(LoadGroupIntent(ref, "+3V3", 0.02) for ref in ("LED1", "R1", "U3", "U4"))
    result = run_integrity(board, "zprofile", intent=intent, config=cfg)
    assert result["status"] == "INCOMPLETE"
    assert not result["metrics"]
    assert result["dc"]["ideal_return"] is False
    assert {(row["refdes"], row["path"]) for row in result["dc"]["excluded_loads"]} == {
        ("LED1", "supply"),
        ("R1", "return"),
        ("U3", "supply"),
    }
    assert {row["refdes"] for row in result["dc"]["loads"]} == {"U2", "U4"}
    assert any("禁止用于签核" in warning for warning in result["warnings"])
    assert any("已排除 3 个" in warning for warning in result["warnings"])
    (profile,) = result["profiles"]
    assert (profile["source_ref"], profile["refdes"], profile["ground_net"]) == ("U1", "U2", "GND")
    assert (profile["load_current_a"], profile["step_a"]) == (0.1, 0.01)
    assert set(profile["missing_inputs"]) == {"dc_accuracy_pct_or_v", "total_tolerance"}
    assert len(profile["z_ohm"]) == 43
    assert np.all(np.isfinite(profile["z_ohm"]))
    assert len(intent.loads) == 5 and all(load.load_step is None for load in intent.loads)


@pytest.mark.parametrize("probe,confirmed", [("R1", False), ("U2", True)])
def test_requested_or_confirmed_disconnected_load_cannot_be_excluded(probe_case, probe, confirmed):
    board, intent, cfg = probe_case
    intent.loads.append(LoadGroupIntent("R1", "+3V3", 0.001, confirmed=confirmed))
    result = run_integrity(board, "zprofile", intent=intent, config={**cfg, "load_ref": probe})
    assert result["status"] == "DISCONNECTED"
    assert not result["profiles"]
    (failure,) = result["dc"]["loads"]
    assert (failure["refdes"], failure["path"], failure["terminal_net"]) == ("R1", "return", "GND")


def test_confirmed_mask_study_and_ideal_return_preview_have_different_scope(probe_case):
    board, intent, cfg = probe_case
    intent.loads[0].confirmed = intent.regulators[0].confirmed = True
    cfg.pop("step_a")
    cfg["mask"] = [[100, 1e4]]
    valid = run_integrity(board, "zprofile", intent=intent, config=cfg)
    assert valid["status"] == "PASS"
    assert valid["dc"]["regulators"][0]["role_label_zh"] == "等效供电边界"
    assert valid["metrics"]["pdn_worst_z_margin_db"] > 0
    assert "missing_inputs" not in valid["profiles"][0]
    trial = run_integrity(board, "zprofile", intent=intent, config={**cfg, "ideal_return": True})
    assert trial["status"] == "INCOMPLETE"
    assert not trial["metrics"]
    assert any("理想回流" in warning for warning in trial["warnings"])


def test_confirmed_ldo_without_operating_limits_cannot_pass(probe_case):
    board, intent, cfg = probe_case
    board.pads.extend(
        [
            Pad("J1", "1", "5V", "Top", 1.0, 3.0, 0.6, 0.6),
            Pad("U1", "3", "5V", "Top", 3.0, 3.0, 0.6, 0.6),
            Pad("J1", "2", "GND", "Bottom", 4.0, 0.0, 0.6, 0.6),
        ]
    )
    board.traces.append(TraceSegment("5V", "Top", (1.0, 3.0), (3.0, 3.0), 0.6))
    intent.loads[0].confirmed = True
    intent.regulators = [
        RegulatorIntent("J1", "5V", 5, confirmed=True),
        RegulatorIntent("U1", "+3V3", 3.3, kind="ldo", input_net="5V", confirmed=True),
    ]
    cfg.pop("step_a")
    cfg["mask"] = [[100, 1e4]]
    trial = run_integrity(board, "zprofile", intent=intent, config=cfg)
    assert trial["status"] == "INCOMPLETE"
    assert not trial["metrics"]
    assert any("U1 缺少输入电压范围" in warning for warning in trial["warnings"])
    intent.regulators[1].dropout_v = 0.2
    assert run_integrity(board, "zprofile", intent=intent, config=cfg)["status"] == "PASS"


def test_margins_skip_unrelated_inferred_switcher_only(probe_case):
    board, intent, cfg = probe_case
    stale = {"net": "SW_OTHER", "ripple_net": "5V", "ripple_ref": "LED1"}
    intent.analysis["switchers"] = [stale]
    result = run_integrity(board, "margins", intent=intent, config=cfg)
    assert result["profiles"] and result["status"] == "INCOMPLETE"
    assert any("没有与目标负载匹配" in warning for warning in result["warnings"])
    with pytest.raises(ValueError):
        run_integrity(board, "margins", intent=intent, config={**cfg, "switchers": [stale]})


def test_pi_grid_limit_and_stale_loop_have_distinct_recovery():
    grid = translate_bridge_error(GridLimitError.for_shape(12, 173, 242, 500000), status=400)
    stale = translate_bridge_error(ValueError("disconnected or stale hot loop U1"), status=400)
    assert grid["error_code"] == "GRID_LIMIT_EXCEEDED"
    assert all(term in grid["user_message"] for term in ("502392", "500000", "增大网格步长"))
    assert stale["error_code"] == "STALE_HOT_LOOP"
    assert "重新识别" in stale["user_message"] and "网格" not in stale["user_message"]


@pytest.mark.parametrize("field", ["source_ref", "load_ref"])
def test_pi_mismatched_probe_does_not_silently_solve_other_path(probe_case, field):
    board, intent, cfg = probe_case
    with pytest.raises(ValueError, match="No matching") as error:
        run_integrity(board, "zprofile", intent=intent, config={**cfg, field: "U99"})
    assert translate_bridge_error(error.value, status=400)["error_code"] == "PI_PROBE_MISMATCH"


def test_commutation_routes_replay_with_only_closed_capacitors(monkeypatch):
    board = _make_two_layer_pullup_board()
    # C2 is close to the source but has no ground pad. Including it changes
    # the clipped routing region even for the working capacitor C1.
    board.pads.append(Pad("C2", "1", "+3V3", "Top", -5.0, 0.0, 0.5, 0.5))
    stage = SimpleNamespace(
        kind="buck",
        high_side="U1",
        low_side="U1",
        src="+3V3",
        dst="OUT",
        terminal="L1",
        ground_in="GND",
    )
    rails = [dict(net="+3V3", decoupling_cap_refs=["C1", "C2"])]

    class RegionPath:
        def __init__(self, board, net, refs):
            self.net = net
            self.refs = refs

        def route(self, a, b):
            if self.net == "GND" and "C2" in (a, b):
                return None
            return dict(net=self.net, length_mm=len(self.refs), via_count=0)

    monkeypatch.setattr(commutation, "CopperPaths", RegionPath)
    legs, _ = commutation.commutation_paths(board, stage, rails, {})
    assert [(leg["branch"], leg["length_mm"], leg["weight"]) for leg in legs] == [
        ("C1", 2, 1.0),
        ("C1", 2, 1.0),
    ]
