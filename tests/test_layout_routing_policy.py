"""The generic copy and local fanout paths cannot substitute for differential tools."""

import json
from dataclasses import replace

import pytest

from conftest import open_mcp_session
from eprjphys.adapters.jlc_layout_copy import _copper
from eprjphys.cli.main import main
from eprjphys.core.ir import BoardGeometry, NetInfo, TraceSegment
from eprjphys.core.net_classification import paired_routing_nets
from eprjphys.mcp.schemas.remedy import RemedyAnchorsRequest, RemedyMeanderRequest
from eprjphys.services.route_dispatch import prepare_execution
from eprjphys.solvers.connection_patterns import bind_pattern
from eprjphys.solvers.diff_geometry_rules import (
    _check_xtal_proximity,
    detect_flow_through_esd_pairs,
)
from test_connection_patterns import _board


@pytest.mark.parametrize(
    "pair",
    [
        ("OTG1_D+", "OTG1_D-"),
        ("USB_DP", "USB_DM"),
        ("DP", "DM"),
        ("MDI_TP_P0", "MDI_TN_P0"),
        ("MDI_RP_P0", "MDI_RN_P0"),
        ("485A", "485B"),
        ("RS485_A", "RS485_B"),
        ("CAN1H", "CAN1L"),
        ("DPU", "DMU"),
        ("pcie_txp0", "pcie_txn0"),
    ],
)
def test_no_shortcuts_for_paired_nets(pair):
    a, b = pair
    board = _board(
        [
            ("J1", 3, "Header", [("1", a, 3), ("2", b, 5)]),
            ("U1", 11, "MCU", [("1", a, 3), ("2", b, 5)]),
        ]
    )
    assert paired_routing_nets(board) == set(pair)
    for pin, net in zip(("1", "2"), pair, strict=True):
        pins = [f"J1.{pin}", f"U1.{pin}"]
        req = {"kind": "link", "pins": pins, "width_mm": 0.25}
        preview = bind_pattern(board, req)["preview"]
        assert preview["status"] == "blocked" and not preview["lines"]
        assert preview["reasons"] == ["paired_signal_use_patch_plan_route"]
        for kind, row in (
            ("lines", dict(net=net, layer="F.Cu", width_mm=0.2, points_mm=[[3, 3], [11, 3]])),
            ("fills", dict(net=net, layer="F.Cu", points_mm=[[3, 3], [11, 3], [11, 4]])),
            ("vias", dict(net=net, x_mm=5, y_mm=4, diameter_mm=0.6, hole_mm=0.3)),
        ):
            with pytest.raises(ValueError, match="plan-route.*plan-length-match"):
                _copper(board, {kind: [row]})


def test_battery_terminals_drives_and_stereo_channels_are_not_length_groups():
    names = "PB+ PB- B+ B- P+ P- BAT+ BAT- AUDIO_L AUDIO_R GH1A GH1B EN_A EN_B CAN_STB 3V3 GND"
    board = BoardGeometry("audio", nets={n: NetInfo(n) for n in names.split()})
    assert not paired_routing_nets(board)


@pytest.mark.parametrize("writer", ["panel", "gateway"])
@pytest.mark.parametrize(
    "status,passed", [("blocked", True), ("planned", False), ("planned", True)]
)
def test_blocked_execution_never_claims_ready_routing(writer, status, passed):
    out = dict(
        status=status,
        rule_check_passed=passed,
        rule_check_findings=[dict(rule_id="SI_XTAL_PROXIMITY", blocking=True)]
        if not passed
        else [],
        patches=[] if passed else [{"params": {}}],
    )
    assert not prepare_execution(out, {"writer": writer}, "c_x", "abc")
    assert out["status"] == "blocked" and not out["rule_check_passed"]
    assert out["execution"]["state"] == "blocked" and not out.get("patches")
    assert out["execution"]["reason"] == out["blocked_reason"]
    if not passed:
        assert out["blocked_reason"] == "SI_XTAL_PROXIMITY"


def test_xtal_pin_is_not_an_oscillator_body_or_a_movable_pin_pitch():
    board = _board([("U1", 5, "MCU", [("1", "OSC_IN", 4), ("2", "USB_DP", 4.9)])])

    def check():
        return _check_xtal_proximity(
            board, {"USB_DP"}, xtal_clearance_mm=1.5, net_filter={"USB_DP"}
        )[0]

    assert not check()
    board.traces = [TraceSegment("USB_DP", "F.Cu", (5, 4.9), (7, 4.9), 0.2)]
    (row,) = check()
    assert row.blocking and row.details["source_kind"] == "xtal_pad"
    assert row.details["source_pin"] == "U1.1" and row.details["source_net"] == "OSC_IN"
    assert row.measured == pytest.approx(0.5)
    assert "器件 U1" not in row.message
    board.traces.clear()
    board.pads[1] = replace(board.pads[1], refdes="U2")
    assert check()[0].details["victim_refdes"] == "U2"


def test_tied_transceiver_control_pins_cannot_waive_external_copper():
    board = _board(
        [
            (
                "U3",
                4,
                "MAX3485ESA-MS",
                [
                    ("1", "RX", 1),
                    ("2", "485EN", 2),
                    ("3", "485EN", 3),
                    ("4", "TX", 4),
                    ("5", "GND", 5),
                    ("6", "485A", 6),
                    ("7", "485B", 7),
                    ("8", "VCC", 8),
                ],
            )
        ]
    )
    assert not detect_flow_through_esd_pairs(board)
    board.components[0] = replace(board.components[0], value="", footprint="SO-8")
    assert not detect_flow_through_esd_pairs(board)


def test_planner_payloads_require_complete_unbranched_physical_paths():
    board = _board(
        [
            ("J1", 3, "Header", [("1", "USB_DP", 3), ("2", "USB_DM", 5)]),
            ("U1", 11, "MCU", [("7", "USB_DP", 3), ("6", "USB_DM", 5)]),
        ]
    )
    request = dict(kind="differential", pins=["J1.1", "U1.7", "J1.2", "U1.6"])

    def handoff():
        return bind_pattern(board, request)["cases"][0]["planner"]

    initial = handoff()
    assert initial["reason"] == "verify_both_trunks_before_matching"
    assert "length_match" not in initial
    assert initial["route"]["tool"] == "eprjphys_patch_plan_route"
    route = RemedyAnchorsRequest(board_path="board.epro2", **initial["route"]["arguments"])
    assert route.spans[0].start_endpoint == "J1.1,J1.2"
    assert route.spans[0].end_endpoint == "U1.7,U1.6"
    assert route.spans[0].pair == "USB_DP/USB_DM"
    assert route.spans[0].nets == ["USB_DP", "USB_DM"]
    assert route.spans[0].constraints.tune_allowed is False
    board.traces = [TraceSegment("USB_DP", "F.Cu", (3, 3), (11, 3), 0.25)]
    assert "length_match" not in handoff()
    board.traces.append(TraceSegment("USB_DM", "F.Cu", (3, 5), (11, 5), 0.25))
    proposal = handoff()["length_match"]
    assert proposal["tool"] == "eprjphys_patch_plan_length_match"
    assert "target_delta_mm" not in proposal["arguments"]
    match = RemedyMeanderRequest(board_path="board.epro2", **proposal["arguments"])
    assert match.style == "arc" and match.nets == ["USB_DP", "USB_DM"]
    board.pads.append(replace(board.pads[0], pin="8", y_mm=6))
    assert handoff()["reason"] == "verify_both_trunks_before_matching"
    board.pads[-1] = replace(board.pads[0], pin="8", x_mm=6)
    assert handoff()["reason"] == "resolve_branches_before_matching"
    assert "length_match" not in handoff()


@pytest.mark.integration
@pytest.mark.anyio
async def test_dynamic_mcp_uses_the_planner_advertised_by_the_binding(tmp_path):
    from test_meander_planner import _make_synthetic_kicad_4layer_diff_project

    pcb, _ = _make_synthetic_kicad_4layer_diff_project(tmp_path)
    before = pcb.read_bytes()
    recipe = tmp_path / "pair.json"
    recipe.write_text(
        json.dumps(dict(kind="differential", pins=["U1.1", "U2.1", "U1.2", "U2.2"])),
        encoding="utf8",
    )
    async with open_mcp_session(dynamic_toolsets=True) as (client, _):
        result = await client.call_tool(
            "eprjphys_kit_read",
            dict(
                name="eprjphys_board_patterns",
                arguments=dict(board_path=str(pcb), recipe_path=str(recipe)),
            ),
        )
        assert not result.is_error, result.content
        planner = result.structured_content["cases"][0]["planner"]
        for name in ["route", "length_match"]:
            call = planner[name]
            response = await client.call_tool(
                call["call_via"],
                dict(name=call["tool"], arguments=dict(board_path=str(pcb), **call["arguments"])),
            )
            assert not response.is_error, response.content
            output = response.structured_content
            if name == "route":
                assert output["execution"]["committed"] is False
            else:
                assert output["status"] == "planned" and output["rule_check_passed"]
                assert output["before_delta_mm"] > 0 and output["after_delta_mm"] == 0
                assert output["patch_refs"]
            assert pcb.read_bytes() == before


@pytest.mark.parametrize(
    "domain,tool",
    [
        ("patch", "plan-route"),
        ("patch", "plan-length-match"),
        ("workbench", "apply-route"),
        ("workbench", "apply-length-match"),
    ],
)
def test_planner_cli_help_accepts_literal_percentages(domain, tool, capsys):
    with pytest.raises(SystemExit) as exc:
        main([domain, tool, "--help"])
    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    if tool.endswith("-route"):
        assert "Zdiff tolerance (%)." in help_text
    assert "--style" in help_text
