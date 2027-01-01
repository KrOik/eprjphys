import base64
import io
import zipfile

import numpy as np
import pytest

from _demo_board_helpers import demo_board_path, find_usb_diff_pair
from eprjphys.adapters import load_board
from eprjphys.core.intent import PowerIntent, draft_power_intent_from_board
from eprjphys.core.interface_profiles import GENERIC
from eprjphys.core.touchstone import parse_touchstone
from eprjphys.solvers.board_studies import run_study
from eprjphys.solvers.si_channel import lane_scattering
from eprjphys.solvers.si_export import export_bus, touchstone
from eprjphys.solvers.si_route import build_lane

DEMO = demo_board_path()


@pytest.mark.parametrize("version", ["1.1", "2.0"])
def test_bus_and_spice(version):
    board = load_board(DEMO)
    usb_dp, usb_dm = find_usb_diff_pair(board)
    lanes = [build_lane(board, [usb_dp, usb_dm]), build_lane(board, usb_dp)]
    f = np.linspace(0, 25e9, 257)
    bundle = export_bus(lanes, [GENERIC] * 2, f, version=version)
    assert max(row["max_error_db"] for row in bundle["fidelity"]) < 0.2
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(bundle["zip_base64"]))) as z:
        bus = z.read("bus.lib")
        assert b".subckt bus p1 p2 p3 p4 p5 p6" in bus
        assert b"X1 p1 p2 p3 p4 ch1_lane" in bus and b"X2 p5 p6 ch2_lane" in bus
        assert b".subckt cell" not in bus
        assert b".subckt lane" in z.read("lane1/lane.lib")
        assert b".tran" in z.read("lane2/ngspice_eye.cir")
        assert b".ac" in z.read("lane1/xyce_ac.cir")
        for path, n in [("bus.s6p", 6), ("lane1/channel.s4p", 4), ("lane2/channel.s2p", 2)]:
            freq, s = parse_touchstone(z.read(path).decode(), n, scattering_ref=50)
            np.testing.assert_allclose(freq, f)
            expected = lane_scattering(f, lanes[1 if n == 2 else 0])
            np.testing.assert_allclose(s[:, : min(n, 4), : min(n, 4)], expected, atol=1e-10)


def test_external_through_and_cable():
    f = np.linspace(0, 5e9, 65)
    board = load_board(DEMO)
    usb_dp, _ = find_usb_diff_pair(board)
    lane = build_lane(board, usb_dp)
    network = touchstone(f, np.tile([[0, 1], [1, 0]], (len(f), 1, 1)), ["a", "b"])
    expected = lane_scattering(f, lane)
    actual = lane_scattering(f, lane, connector_ends=[dict(touchstone=network), dict(loss_db=3)])
    np.testing.assert_allclose(abs(actual[:, 1, 0]), abs(expected[:, 1, 0]) * 10 ** (-3 / 20))


@pytest.mark.parametrize(
    ("requested", "expected"), [(None, 45), (50, 50), (75, 75), (75.123456789, 75.123456789)]
)
def test_usb_reference_report_matches_touchstone(requested, expected):
    board = load_board(DEMO)
    usb_dp, usb_dm = find_usb_diff_pair(board)
    config = {"nets": [usb_dp, usb_dm], "points": 33, "f_max_hz": 1e9}
    if requested is not None:
        config["ref"] = requested
    result = run_study(board, PowerIntent(), "netlist", config=config)
    assert result["reference_impedance_ohm"] == expected
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(result["zip_base64"]))) as archive:
        for name in ("lane1/channel.s4p", "lane1/mixed.s4p"):
            lines = archive.read(name).decode().splitlines()
            header = next(line for line in lines if line.startswith("#"))
            assert float(header.split()[-1]) == expected


def test_series_resistance_parsing_and_missing_value_fallback():
    from dataclasses import replace

    from eprjphys.core.ir import Component
    from eprjphys.solvers.si_route import parse_series_resistance_ohm

    # Robust parsing from value & attributes (including IEC notation, omega, descriptions)
    def mk(ref, value="", attrs=None):
        return Component(
            ref, ref, "TopLayer", 0.0, 0.0, footprint="R0402", value=value, attributes=attrs or {}
        )

    assert parse_series_resistance_ohm(mk("R19", "22R")) == (22.0, False)
    assert parse_series_resistance_ohm(mk("R19", "22Ω")) == (22.0, False)
    assert parse_series_resistance_ohm(mk("R19", "RES 33R 1% 0402")) == (33.0, False)
    assert parse_series_resistance_ohm(mk("R19", "4K7")) == (4700.0, False)
    assert parse_series_resistance_ohm(mk("R19", "0R")) == (0.0, False)
    assert parse_series_resistance_ohm(mk("R19", "0402")) == (
        22.0,
        True,
    )  # package code not mistaken for 402 ohm
    assert parse_series_resistance_ohm(
        mk("R19", "", {"Description": "Thick Film 27Ω 1% 0402"})
    ) == (27.0, False)
    assert parse_series_resistance_ohm(mk("R19", "", {"Resistance": "51"})) == (51.0, False)
    # Missing value falls back cleanly with assumed=True and respects overrides
    assert parse_series_resistance_ohm(mk("R19", ""), default_ohm=33.0) == (33.0, True)
    assert parse_series_resistance_ohm(mk("R19", ""), overrides={"R19": 15.0}) == (15.0, False)

    # End-to-end: insert a blank-value series resistor R19 inline at the far endpoint of the
    # active USB D+ net and verify channel + netlist succeed.
    from eprjphys.core.ir import NetInfo, Pad, TraceSegment

    board = load_board(DEMO)
    usb_dp, _ = find_usb_diff_pair(board)
    base_lane = build_lane(board, usb_dp)
    end_pt = base_lane.route[-1]["point_mm"]
    end_layer = base_lane.route[-1]["layer"]
    end_ref = base_lane.route[-1]["refdes"]
    series_net = f"{usb_dp}_SERIES"
    far_pt = (end_pt[0] + 2.0, end_pt[1])

    new_pads = []
    for p in board.pads:
        if p.net == usb_dp and p.refdes == end_ref:
            new_pads.append(replace(p, net=series_net, x_mm=far_pt[0], y_mm=far_pt[1]))
        else:
            new_pads.append(p)
    new_pads.extend(
        [
            Pad("R19", "1", usb_dp, end_layer, end_pt[0], end_pt[1], 0.6, 0.6),
            Pad("R19", "2", series_net, end_layer, end_pt[0], end_pt[1], 0.6, 0.6),
        ]
    )
    new_traces = [
        *board.traces,
        TraceSegment(
            net=series_net,
            layer=end_layer,
            start_mm=end_pt,
            end_mm=far_pt,
            width_mm=0.25,
        ),
    ]
    new_components = [*board.components, mk("R19", "")]
    new_nets = dict(board.nets)
    new_nets[series_net] = NetInfo(name=series_net)
    board_missing_r = replace(
        board,
        traces=new_traces,
        pads=new_pads,
        components=new_components,
        nets=new_nets,
    )

    lane = build_lane(board_missing_r, usb_dp)
    assert "assumed_series_resistance:R19=22ohm" in lane.warnings

    intent = draft_power_intent_from_board(board_missing_r)
    ch = run_study(board_missing_r, intent, "channel", {"nets": [usb_dp]})
    assert len(ch["lanes"]) == 1
    assert "assumed_series_resistance:R19=22ohm" in ch["lanes"][0]["warnings"]

    nl = run_study(
        board_missing_r,
        intent,
        "netlist",
        {"nets": [usb_dp], "default_series_resistance_ohm": 33.0},
    )
    assert nl["zip_base64"]
    assert "assumed_series_resistance:R19=33ohm" in nl["warnings"]
