import numpy as np
import pytest

from eprjphys.core.intent import (
    LoadGroupIntent as Load,
)
from eprjphys.core.intent import (
    PhasePinSpec,
    PinGroup,
    PowerIntent,
    PowerRailIntent,
    SeriesLinkIntent,
)
from eprjphys.core.intent import (
    RegulatorIntent as Reg,
)
from eprjphys.core.ir import BoardGeometry, Pad, StackupLayer, ThermalEdgeClamp, TraceSegment
from eprjphys.solvers.power_tree import solve_power_tree, tree_entries
from eprjphys.solvers.thermal_25d import ThermalLayerSpec, ThermalMaterialProps, solve_thermal_25d


def make_board(lines):
    board = BoardGeometry("coupon", stackup=[StackupLayer("Top", 0, "copper", 35e-6)])
    for y, (net, refs) in enumerate(lines.items()):
        board.traces.append(TraceSegment(net, "Top", (0, 2 * y), (10, 2 * y), 0.5))
        for j, (name, x) in enumerate(refs):
            board.pads.append(Pad(name, str(j + 1), net, "Top", x, 2 * y, 0.5, 0.5))
    return board


@pytest.mark.parametrize(
    ("confirmed", "fixed_currents", "expected"),
    [
        (False, {}, {"AUX": 1 / 3}),
        (True, {}, {"D": 2 / 3, "AUX": 1 / 3}),
        (False, {"D.2": 0.02}, {"D": 0.02, "AUX": 0.49}),
        (False, {"D": 0.03}, {"D": 0.03, "AUX": 0.97}),
    ],
)
def test_legacy_rail_does_not_repeat_converter_input(confirmed, fixed_currents, expected):
    board = make_board({"VIN": [("J", 0), ("D", 3), ("D", 3.5), ("AUX", 8)]})
    intent = PowerIntent(
        regulators=[Reg("J", "VIN", 5), Reg("D", "OUT", 3.3, "ldo", "VIN")],
        loads=[Load("U", "OUT", 0.035)],
        rails=[
            PowerRailIntent(
                "VIN",
                5,
                1.0,
                ["J"],
                ["D", "AUX"],
                confirmed=confirmed,
                sink_currents=fixed_currents,
            )
        ],
    )
    _, loads = tree_entries(board, intent)
    assert {load.refdes: load.current_a for load in loads if load.net == "VIN"} == pytest.approx(
        expected
    )
    assert [(load.refdes, load.current_a) for load in loads if load.net == "OUT"] == [("U", 0.035)]


def test_legacy_rail_with_only_converter_input_needs_no_fixed_current():
    intent = PowerIntent(
        regulators=[Reg("J", "VIN", 5), Reg("D", "OUT", 3.3, "ldo", "VIN")],
        loads=[Load("U", "OUT", 0.035)],
        rails=[PowerRailIntent("VIN", 5, source_refs=["J"], load_refs=["D"])],
    )
    _, loads = tree_entries(make_board({"VIN": [("J", 0), ("D", 10)]}), intent)
    assert [(load.refdes, load.net) for load in loads] == [("U", "OUT")]


@pytest.mark.parametrize("isolated", [False, True])
def test_converter_efficiency_and_isolation(isolated):
    g = "ISO" if isolated else "GND"
    primary = [("J", 0), ("B", 3)]
    secondary = [("B", 3), ("D", 6), ("U", 10)]
    board = make_board(
        {
            "VIN": [("J", 0), ("B", 3)],
            "VM": [("B", 3), ("D", 6)],
            "OUT": [("D", 6), ("U", 10)],
            "GND": primary if isolated else primary + secondary[1:],
        }
    )
    if isolated:
        board = make_board(
            {
                "VIN": [("J", 0), ("B", 3)],
                "VM": [("B", 3), ("D", 6)],
                "OUT": [("D", 6), ("U", 10)],
                "GND": primary,
                "ISO": secondary,
            }
        )
    intent = PowerIntent(
        regulators=[
            Reg("J", "VIN", 12),
            Reg(
                "B",
                "VM",
                3.3,
                "isolated" if isolated else "switcher",
                "VIN",
                output_ground_net=g,
                efficiency_pct=88,
            ),
            Reg(
                "D",
                "OUT",
                1.8,
                "ldo",
                "VM",
                input_ground_net=g,
                output_ground_net=g,
                quiescent_current_a=0.01,
            ),
        ],
        loads=[Load("U", "OUT", 0.5, g)],
    )
    dc = solve_power_tree(board, intent, dx_mm=0.25)[0]
    root, buck, ldo = dc["regulators"]
    assert ldo["input_current_a"] == pytest.approx(0.51)
    assert buck["input_voltage_v"] * buck["input_current_a"] * 0.88 == pytest.approx(
        buck["output_power_w"], abs=1e-8
    )
    assert root["output_power_w"] == pytest.approx(
        sum(r["loss_w"] for r in dc["regulators"])
        + dc["copper_loss_w"]
        + 0.5 * dc["loads"][0]["voltage_v"],
        abs=1e-8,
    )
    intent.regulators[1].input_range_v = [13, 16]
    assert (
        solve_power_tree(board, intent, dx_mm=0.25)[0]["loads"][0]["status"]
        == "VRM_OUT_OF_REGULATION"
    )


def test_sense_boost_groups_negative_and_multiphase():
    board = make_board({"V": [("J", 0), ("U", 4), ("U", 10)], "GND": [("J", 0), ("U", 10)]})
    reg = Reg("J", "V", 1.2, sense_pins=["U.3"], ground_sense_pins=["U.2"])
    intent = PowerIntent(
        regulators=[reg],
        loads=[Load("U", "V", pin_groups=[PinGroup(["2"], 0.25), PinGroup(["3"], 0.75)])],
    )
    rows = solve_power_tree(board, intent, dx_mm=0.25)[0]["loads"]
    assert rows[1]["voltage_v"] == pytest.approx(1.2, abs=1e-10)
    assert rows[0]["boost_mv"] > 0
    reg.voltage_v = -5
    reg.load_line_ohm = 0.01
    assert solve_power_tree(board, intent, dx_mm=0.25)[0]["loads"][1]["voltage_v"] == pytest.approx(
        -4.99
    )
    board = make_board({"V": [("J", 0), ("U", 5), ("L", 10)], "GND": [("J", 0), ("U", 5)]})
    intent = PowerIntent(
        regulators=[Reg("J", "V", 1.2, phases=[PhasePinSpec("J"), PhasePinSpec("L")])],
        loads=[Load("U", "V", 1)],
    )
    np.testing.assert_allclose(
        solve_power_tree(board, intent, dx_mm=0.25)[0]["regulators"][0]["phase_currents_a"],
        [0.5, 0.5],
        atol=1e-6,
    )


def test_diode_and_p1():
    board = make_board(
        {"V": [("J", 0), ("D", 5)], "V2": [("D", 5), ("U", 10)], "GND": [("J", 0), ("U", 10)]}
    )
    intent = PowerIntent(
        regulators=[Reg("J", "V", 5)],
        loads=[Load("U", "V2", 0.2)],
        series_links=[SeriesLinkIntent("D", "V", "V2", diode="junction")],
        models={"diodes": {"junction": {"is_a": 1e-10}}},
    )
    dc = solve_power_tree(board, intent, dx_mm=0.25)[0]
    assert 0.5 < dc["series"]["D"]["drop_v"] < 0.6
    pytest.importorskip("skfem")
    tri = solve_power_tree(board, intent, dx_mm=0.25, mesh_backend="tri_p1")[0]
    assert tri["loads"][0]["voltage_v"] == pytest.approx(dc["loads"][0]["voltage_v"], abs=0.003)


def test_clamps_and_airflow():
    heat = np.zeros((1, 4, 10))
    heat[0, 2, 5] = 1
    result = solve_thermal_25d(
        [ThermalLayerSpec("top", 35e-6, 1.0)],
        np.arange(10.0),
        np.arange(4.0),
        1,
        1,
        materials=ThermalMaterialProps(airflow_m_per_s=2, coating_top_m2k_per_w=0.001),
        edge_clamps=[ThermalEdgeClamp((0, 0), (0, 3), 0.5, 25)],
        joule_power_map_w=heat,
    )
    assert np.all(result.temperature_c[:, :, 0] == 25)
    assert result.clamp_heat_w[0] > 0.9
    assert result.heat_balance_error_w < 1e-8


def test_triangular_hole_and_bridge_variants():
    from eprjphys.solvers.pdn_network import IsolatedConverterSpec, SmpsSpec

    assert SmpsSpec("U", "V", 1, input_net="VIN").kind == "switcher"
    assert (
        IsolatedConverterSpec("U", "V", 1, input_net="VIN", output_ground_net="ISO").kind
        == "isolated"
    )
    pytest.importorskip("skfem")
    from shapely.geometry import box

    from eprjphys.core.ir import Via
    from eprjphys.solvers.fem_25d_tri import triangulate

    pts, k = triangulate(box(-2, -2, 2, 2), 0.4, [Via("V", 0, 0, 0.4, 0.8, "T", "B")])
    assert np.min(np.linalg.norm(pts, axis=1)) > 0.198
    assert np.max(abs(k @ np.ones(len(pts)))) < 1e-8
