"""Unassigned copper must never be treated as an electrical net."""

import json
import os
import re
from pathlib import Path

import pytest
from shapely.geometry import Point

from eprjphys.core.intent import draft_power_intent_from_board
from eprjphys.core.ir import (
    BoardGeometry,
    Component,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.net_classification import (
    are_same_assigned_net,
    classify_high_speed_net_name,
    is_unassigned_net_name,
    summarize_unassigned_copper,
)
from eprjphys.patching.generator import (
    IrDropHotspot,
    OverloadedViaSpec,
    ThermalHotspot,
    _BoardSpatialIndex,
    generate_additive_patches,
)
from eprjphys.pipeline import (
    load_board_cached,
    resolve_rail_inputs,
    run_board_analysis,
    run_validate,
)
from eprjphys.server.http_bridge import BoardCache, _inspect_board_bytes
from eprjphys.solvers.dc_ir_25d import solve_dc_ir_from_board
from eprjphys.solvers.dc_ir_core import CachedDCIRModel
from eprjphys.solvers.field_whatif import ReturnStudy
from eprjphys.solvers.gnd_return import GndReturnScanConfig, solve_gnd_return_noise_scan
from eprjphys.solvers.impedance import (
    detect_differential_pairs,
    detect_topology_diff_pairs,
    infer_target_diff_impedance_ohm,
    scan_board_impedance,
)
from eprjphys.solvers.mesh_25d import BoardDiscretization, build_board_layer_specs
from eprjphys.solvers.return_geometry import is_high_speed_net


def board_with_tracks(names):
    return BoardGeometry(
        "sample",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("FR4", 1, "dielectric", 1.5e-3, permittivity=4.2),
            StackupLayer("Bottom", 2, "copper", 35e-6),
        ],
        traces=[
            TraceSegment(n, "Top", (0, i * 0.3), (10, i * 0.3), 0.2) for i, n in enumerate(names)
        ],
        nets={n: NetInfo(n) for n in names if n},
    )


@pytest.mark.parametrize("name", ["", "  ", "No Net", "NO_NET", "nonet", "unconnected-(U1-Pad1)"])
def test_unassigned_targets(name):
    board = board_with_tracks([name])
    assert is_unassigned_net_name(None)
    assert not are_same_assigned_net(name, name)
    imp_report = scan_board_impedance(board, nets=[name])
    assert not imp_report.scanned_nets
    assert imp_report.passed is False
    cfg = GndReturnScanConfig(gnd_net=name)
    for call in (
        lambda: solve_dc_ir_from_board(board, name),
        lambda: CachedDCIRModel.from_board(board, name),
        lambda: build_board_layer_specs(board, name),
        lambda: BoardDiscretization(board, 0.25).copper(name),
        lambda: ReturnStudy(board, 1e6, cfg),
        lambda: solve_gnd_return_noise_scan(board, cfg),
        lambda: resolve_rail_inputs(board, net=name),
    ):
        with pytest.raises(ValueError, match="assigned PCB"):
            call()


def test_unassigned_primitives_never_get_same_net_clearance():
    board = board_with_tracks([""])
    board.pads = [Pad("J1", "1", "", "Top", 2, 3, 1, 1)]
    board.vias = [Via("", 2, 6, 0.2, 0.4, "Top", "Bottom")]
    board.polygons = [CopperPolygon("", "Top", ((1, 8), (3, 8), (3, 10), (1, 10)))]
    index = _BoardSpatialIndex(board)
    for target in ("", "VCC_33"):
        for y in (0, 3, 6):
            assert index.intersects_foreign_non_poly("Top", target, Point(2, y).buffer(0.1))
        assert index.intersects_foreign_polygon("Top", target, Point(2, 9).buffer(0.1))
    result = generate_additive_patches(
        board, overloaded_vias=[OverloadedViaSpec("", 2, 6, "Top", "Bottom", 2, 1.5)]
    )
    assert not result.patches


def test_named_rail_isolated_and_patch_blocked(enable_trace_widening):
    rail = "VCC_33"
    board = board_with_tracks([])
    board.traces = [TraceSegment(rail, "Top", (0, 0), (10, 0), 1)]
    board.pads = [Pad(ref, "1", rail, "Top", x, 0, 1, 1) for ref, x in [("J1", 0), ("U1", 10)]]
    board.nets = {rail: NetInfo(rail, is_power=True), "GND": NetInfo("GND", is_ground=True)}

    def solve():
        return run_board_analysis(
            board,
            net=rail,
            source_refs=["J1"],
            sink_refs=["U1"],
            current_a=1,
            dx_mm=0.25,
            skip_return_path=True,
        ).ir_result

    clean = solve()
    hotspot = IrDropHotspot(rail, "Top", 5, 0, 100, suggested_width_mm=1.5)
    assert generate_additive_patches(board, ir_hotspots=[hotspot]).patches
    board.traces.extend(TraceSegment("", "Top", (i / 4, -2), (i / 4, 2), 0.4) for i in range(1, 40))
    board.pads.append(Pad("U2", "1", "", "Top", 5, 0, 1, 1))
    board.vias.append(Via("", 5, 1, 0.2, 0.4, "Top", "Bottom"))
    assert [r.net for r in draft_power_intent_from_board(board).rails] == [rail]
    result = solve()
    assert result.balance.passed
    assert result.max_ir_drop_v == pytest.approx(clean.max_ir_drop_v)
    patches = generate_additive_patches(
        board,
        ir_hotspots=[hotspot, IrDropHotspot("", "Top", 5, 0, 100)],
        thermal_hotspots=[ThermalHotspot("Top", 5, 0, 95, refdes="U2")],
    )
    assert not patches.patches
    assert any(d.blocking_reason == "unassigned_net" for d in patches.downgrade_advice)


@pytest.mark.parametrize(
    ("empty", "named", "warn"),
    [(9, 0, False), (10, 0, True), (19, 1, False), (20, 60, True), (20, 61, False), (0, 1, False)],
)
def test_warning_threshold(empty, named, warn):
    summary = summarize_unassigned_copper(board_with_tracks([""] * empty + ["CLK"] * named))
    assert summary.is_mostly_unassigned is warn


@pytest.mark.integration
def test_kicad_diagnostics(tmp_path):
    path = tmp_path / "sample.kicad_pcb"
    segment = '(segment (start 1 2) (end 4 2) (width 0.3) (layer "F.Cu") (net 0))'
    path.write_text(
        "(kicad_pcb (version 20240108) (generator pcbnew) "
        '(layers (0 "F.Cu" signal) (31 "B.Cu" signal)) (net 0 "") '
        '(net 1 "/sheet/CLK_OE") (net 2 "/sheet/FOO_EN_P") (net 3 "/sheet/FOO_EN_N") '
        + segment * 20
        + ")"
    )
    board = load_board_cached(path)
    assert not board.nets["/sheet/CLK_OE"].is_high_speed
    assert board.nets["/sheet/FOO_EN_N"].is_high_speed
    assert run_validate(path)["unassigned_traces"] == 20
    assert any("20/20" in w for w in board.parse_warnings)
    imp_report = scan_board_impedance(board)
    assert imp_report.scanned_nets == []
    assert imp_report.passed is False
    assert "网表同步提示" in imp_report.note
    payload = _inspect_board_bytes(BoardCache(), path.read_bytes(), path.name)
    assert payload["board_summary"]["counts"]["unassigned_traces"] == 20


SLOW = [
    "P0_L_G-",
    "P7_L_Y-",
    "P3_L_G+",
    "P3_L_G-",
    "PHY0_LED1",
    "PHY0_LED2",
    "MIPI_DSI_VCC_LED+",
    "MIPI_DSI_VCC_LED-",
    "HDMI1_TX_SCL_PORT",
    "HDMI1_TX_SDA_PORT",
    "RX_CEC_PORT",
    "RX_SCL_PORT",
    "CLK_OE",
    "CLK_PDN",
    "DDR3_CK_EN",
    "GMAC0_RSTN",
    "FUSB302_INT",
    "HDMITX_HPDIN",
    "HDMITX_HPDIN/HDMITX_SBDN",
    "HDMI-5V",
    "HDMI-CEC",
    "HDMI-SCL",
    "HDMI-SDA",
    "USB_5V",
    "DS1_VBUS_EN_N",
    "IS_+",
    "IS_-",
    "CS+",
    "CS-",
    "IA+",
    "IA-",
    "SENSE+",
    "SENSE-",
]


def test_filter_even_stale_flags_and_parallel_connector_pins():
    board = board_with_tracks(SLOW)
    board.nets = {n: NetInfo(n, is_high_speed=True) for n in SLOW}
    assert not any(is_high_speed_net(n, board) for n in SLOW)
    assert not detect_differential_pairs(SLOW)
    assert scan_board_impedance(board, nets=["IA+", "IA-"]).diff_pair_checks
    pair = ["HDMI1_TX0P_PORT", "HDMI1_TX0N_PORT"]
    board = board_with_tracks(pair + SLOW)
    board.components = [Component("USB5", "1", "Top", 0, 0, value="HDMI ESD")]
    board.pads = [
        Pad("USB5", str(i), t.net, "Top", 0, 0, 0.2, 0.2) for i, t in enumerate(board.traces)
    ]
    discovered = detect_topology_diff_pairs(board, {t.net: [t] for t in board.traces}, set())
    assert [{p, n} for _, p, n in discovered] == [set(pair)]
    assert infer_target_diff_impedance_ohm("USB5_USB", *pair, board=board) == 100
    assert scan_board_impedance(board).scanned_nets == sorted(pair)


def test_true_signals_and_port_suffixes():
    pairs = [
        ("HDMI0_TX0P_PORT", "HDMI0_TX0N_PORT"),
        ("DDR_CH0_CLKP_A", "DDR_CH0_CLKN_A"),
        ("UD+_UP", "UD-_UP"),
        ("AP_0", "AN_0"),
        ("MDIP0_PHY0", "MDIN0_PHY0"),
        ("FOO_EN_P", "FOO_EN_N"),
        ("USB_D+", "USB_D-"),
        ("ADCA_IN+", "ADCA_IN-"),
    ]
    names = {n for pair in pairs for n in pair}
    assert {(p, n) for _, p, n in detect_differential_pairs(sorted(names))} == set(pairs)
    assert not detect_differential_pairs(["AP_0", "AN_1"])
    for n in names | {"RGMII_RXD0", "DDR3_A10", "EMMC-CLK", "MIPI_CLK_P"}:
        assert classify_high_speed_net_name(n, board_net_names=names), n


@pytest.mark.private_corpus
@pytest.mark.skipif(not os.getenv("EPRJPHYS_EVAL_MANIFEST"), reason="Optional board corpus")
def test_eval_manifest():
    path = Path(os.environ["EPRJPHYS_EVAL_MANIFEST"])
    tiers = json.loads(path.read_text(encoding="utf-8-sig"))["tiers"]
    files = {
        r["id"]: path.parent / r["file"] for rows in tiers.values() for r in rows if r.get("file")
    }
    for key in ("C03", "C04", "A01", "A02"):
        board = load_board_cached(files[key])
        report = scan_board_impedance(board, top_n=10000)
        assert set(report.scanned_nets).isdisjoint(SLOW)
        assert not any(
            re.search(r"LED|^P\d+_L_[GYRO]|(?:^|[_-])(?:SCL|SDA|CEC|HPDIN)(?:$|[_/-])", n)
            for n in report.scanned_nets
        )
        positives = {p.pos_net for p in report.diff_pair_checks}
        if key == "C04":
            assert "AP_0" in positives
        if key == "A02":
            assert {"HDMI_TX0P", "MIPI_DPHY_DSI_TX_CLKP"} <= positives
        if key == "C03":
            assert "1230/1375" in report.note and not report.scanned_nets
        else:
            assert report.diff_pair_checks
        if key == "A01":
            hdmi = [p for p in report.diff_pair_checks if p.pos_net.startswith("HDMI")]
            assert any(p.pos_net == "HDMI0_TX0P_PORT" for p in hdmi)
            assert all(p.target_z_diff_ohm == 100 for p in hdmi)
