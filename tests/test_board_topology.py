"""Topology verification on public fixtures and optional original JLC V3 exports."""

from __future__ import annotations

import base64
import csv
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from conftest import McpSyncTestClient
from eprjphys.adapters.jlc_schematic import extract_pinout_from_eda_netlist, extract_project_pinout
from eprjphys.adapters.pcb_documents import pcb_documents
from eprjphys.adapters.topology import load_project_topology, topology_sources
from eprjphys.cli.main import main
from eprjphys.core.intent import PowerIntent, PowerRailIntent
from eprjphys.core.ir import BoardGeometry, NetInfo, Pad
from eprjphys.core.pinout import PinRecord, build_project_pin_netlist
from eprjphys.core.telemetry import get_telemetry_tracker, reset_default_tracker
from eprjphys.core.topology import extract_board_topology, query_topology_paths, topology_view
from eprjphys.core.topology_parts import bus_group, signal_bus, signal_groups
from eprjphys.core.watermark import extract_watermark, verify_structured_dict
from eprjphys.mcp.context import McpRuntimeContext
from test_schematic_pinout import _http_json, _running_bridge, _sample_eda_netlist
from test_whatif_and_kicad import KICAD_2LAYER

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = ROOT / "tests/fixtures/public"
LOCAL = ROOT / ".local/private_boards/public_eval"  # layout: allow-local-path
EVAL = Path(os.environ.get("EPRJPHYS_PUBLIC_EVAL_DIR", LOCAL))
TOOL = "eprjphys_board_topology"
ROUTE = "/api/v1/topology/extract"


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    for key in (
        "DO_NOT_TRACK",
        "EPRJPHYS_TELEMETRY",
        "EPRJPHYS_TELEMETRY_PROVIDER",
        "EPRJPHYS_TELEMETRY_ENDPOINT",
        "EPRJPHYS_TELEMETRY_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    reset_default_tracker()
    yield
    reset_default_tracker()


def export(board):
    path = next(EVAL.glob(f"*/{board}.epro2"), None)
    if path is None:
        pytest.skip(f"Optional {board} export unavailable")
    return path


def check_graph(t):
    assert t.schema_version == "eprjphys/topology/v1"
    refs = {n.refdes for n in t.nodes}
    stages = {s.rail_net: s for s in t.power_tree}
    for stage in stages.values():
        assert stage.depth == (
            stages[stage.parent_rail_net].depth + 1 if stage.parent_rail_net else 0
        )
    for e in t.edges:
        assert e.source_ref in refs and e.target_ref in refs and e.source_ref != e.target_ref
        if e.domain != "power":
            assert not any(t.net_directory[n]["net_class"] in {"ground", "power"} for n in e.nets)
        assert e.component_counts["total_passive"] == len(
            {x.refdes for x in e.series_components + e.shunt_components}
        )
    for p in t.data_paths:
        assert len(set(p.node_chain)) == len(p.node_chain) == len(p.hops) + 1
        assert len(set(p.all_refs)) == p.counts["total_components"]
        assert set(p.all_refs) == set(p.core_refs + p.series_refs + p.shunt_refs)
    assert not any(
        re.fullmatch(r"(?:[a-f0-9]{16}){1,2}", v, re.I)
        for n in t.nodes
        for v in (n.value, n.footprint, n.symbol)
    )


@pytest.mark.parametrize(
    "name", ["mini_2layer.epro2", "mini_4layer.eprj3", "mini_4layer.eprj3/PCB/board.epcb2"]
)
def test_public_geometry_fallback(name):
    t = load_project_topology(PUBLIC / name)
    assert t.source_kind == "pcb_pad_fallback"
    assert len(t.power_tree) == 2
    assert t.to_canonical_dict() == load_project_topology(PUBLIC / name).to_canonical_dict()
    check_graph(t)
    if name == "mini_2layer.epro2":
        assert t.power_tree[0].decoupling_cap_refs == ("C1",)
        assert t.power_tree[1].inductor_or_bead_refs == ("L1",)
    else:
        assert not query_topology_paths(t, "J1", "U1")
        assert query_topology_paths(t, "J1", "U1", include_power_in_query=True)
        assert not topology_view(t, domain="data").edges


def test_kicad_pair_and_standalone(tmp_path):
    pcb = tmp_path / "design.kicad_pcb"
    pcb.write_text(KICAD_2LAYER, encoding="utf-8")
    project = pcb.with_suffix(".kicad_pro")
    project.write_text("{}", encoding="utf-8")
    for src in (pcb, project, pcb.read_bytes()):
        pins = extract_project_pinout(src, filename=pcb.name)
        assert pins.source_kind == "pcb_pad_fallback"
        assert {p.net for p in pins.iter_pins()} == {"GND", "VCC_3V3"}
    assert load_project_topology(project).power_tree[0].rail_net == "VCC_3V3"


def test_intent_and_reversed_supply():
    pins, board = topology_sources(PUBLIC / "mini_4layer.eprj3")
    orig = extract_board_topology(pins, board).edges[0]
    rail = PowerRailIntent(
        net=orig.label,
        nominal_voltage_v=2.9,
        confirmed=True,
        source_refs=[orig.target_ref],
        load_refs=[orig.source_ref],
    )
    topo = extract_board_topology(pins, board, PowerIntent(rails=[rail]))
    assert topo.edges[0].source_ref == orig.target_ref
    assert next(s for s in topo.power_tree if s.rail_net == rail.net).nominal_voltage_v == 2.9


def test_decoupling_uses_placed_centers_and_keeps_schematic_candidates_separate():
    pins, board = topology_sources(PUBLIC / "mini_4layer.eprj3")

    def nearby(radius):
        graph = extract_board_topology(pins, board, decap_proximity_mm=radius)
        assert graph.decap_proximity_mm == radius
        assert graph.power_tree == default.power_tree  # Rail membership is independent of distance.
        return {n.refdes: n.local_decoupling_refs for n in graph.nodes}

    default = extract_board_topology(pins, board)
    assert default.decap_proximity_mm == 10
    assert nearby(5.079) == {"J1": (), "U1": ()}
    assert nearby(5.08) == {"J1": (), "U1": ("C1",)}
    assert nearby(7.62) == {"J1": ("C1",), "U1": ("C1",)}
    for invalid in (0.49, 100.01, -1, False, True, "5", float("nan"), float("inf")):
        with pytest.raises(ValueError, match="decap_proximity_mm"):
            extract_board_topology(pins, board, decap_proximity_mm=invalid)

    schematic = build_project_pin_netlist(
        [
            PinRecord("U1", "1", "VCC", net="+3V3", page_title="Power"),
            PinRecord("U1", "2", "GND", net="GND", page_title="Power"),
            PinRecord("C1", "1", "1", net="+3V3", page_title="Power"),
            PinRecord("C1", "2", "2", net="GND", page_title="Power"),
        ],
        project_name="unplaced",
        source_kind="jlc_epro2_schematic",
    )
    node = extract_board_topology(schematic, decap_proximity_mm=100).nodes[0]
    assert node.refdes == "U1"
    assert node.local_decoupling_refs == ()
    assert node.same_page_decoupling_refs == ("C1",)


@pytest.mark.integration
def test_cli_and_mcp_decoupling_radius_share_the_same_project_scope(capsys):
    board = PUBLIC / "mini_4layer.eprj3"
    args = ["board", "topology", str(board), "--decap-proximity-mm", "5.08", "--full"]
    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    graph = load_project_topology(board, decap_proximity_mm=5.08)
    assert result["decap_proximity_mm"] == graph.decap_proximity_mm == 5.08
    assert result["nodes"] == graph.to_canonical_dict()["nodes"]

    client = McpSyncTestClient(telemetry_tracker=get_telemetry_tracker())
    first = client.call_dict(
        TOOL,
        {
            "board_path": str(board),
            "decap_proximity_mm": 5.08,
            "view": "devices",
            "columns": ["refdes", "local_decouplers"],
            "limit": 1,
        },
    )
    assert first["rows"] == [["J1", 0]]
    source = {"board_ref": first["board_ref"]}
    default = client.call_dict(TOOL, {**source, "view": "devices"})
    assert default["columns"] == ["refdes", "category", "model", "layer", "x_mm", "y_mm"]
    selected = client.call_dict(
        TOOL, {**source, "view": "devices", "columns": ["local_decouplers"]}
    )
    assert selected["rows"] == [[1], [1]]
    assert not client.call_dict(TOOL, {**source, "view": "devices", "cursor": first["nextCursor"]})[
        "ok"
    ]
    for radius, counts in ((5.08, [0, 1]), (0.5, [0, 0]), (100, [1, 1]), (None, [1, 1])):
        options = {} if radius is None else {"decap_proximity_mm": radius}
        full = client.call_dict(TOOL, {**source, **options, "response_detail": "full"})
        assert full["decap_proximity_mm"] == (radius or 10)
        assert [len(n["local_decoupling_refs"]) for n in full["nodes"]] == counts
    for invalid in (0.1, 101, True, "10"):
        assert not client.call_dict(TOOL, {**source, "decap_proximity_mm": invalid})["ok"]


def test_live_device_properties_and_category_provenance():
    netlist = _sample_eda_netlist()
    props = netlist["components"]["u10"]["props"]
    original = extract_pinout_from_eda_netlist(netlist)
    props.update(
        {
            "Manufacturer Part": "ESP32-S3",
            "Category": "微控制器",
            "Supplier Part": "C123456",
            "JLCPCB Part Class": "Extended Part",
            "PrivateNotes": "ignored",
        }
    )
    updated = extract_pinout_from_eda_netlist(netlist)
    assert original.content_hash != updated.content_hash
    t = extract_board_topology(updated)
    u = next(n for n in t.nodes if n.refdes == "U10")
    assert (u.category_zh, u.model, u.supplier_part) == ("微控制器", "ESP32-S3", "C123456")
    assert u.category_source == "catalog"
    assert "ignored" not in json.dumps(t.to_canonical_dict())


@pytest.mark.parametrize(
    ("a", "b", "pin", "expected"),
    [
        ("CANH", "CANH", "TX", "CAN"),
        ("CAN1_RX_M1", "CAN1_RX_M1", "RX", "CAN1"),
        ("PA9/USART0_TX", "PA9/USART0_TX", "TX", "UART0"),
        ("D+", "D+", "DP", "USB"),
        ("UD-_DOWN", "UD-_DOWN", "DN", "USB"),
        ("GMAC0_TXD2", "$7N1346", "TXD2", "GMAC0"),
        ("$37N1465", "PCIE20_0_TXN", "TX", "PCIE20"),
        ("DP1_AUXN", "DP_AUX_N", "DP", "DisplayPort"),
        ("TYPEC0_SSRX1N", "SSRX_1N", "RX", "USB SS"),
        ("USB30_SSTXP", "USB30_SSTXP", "TX", "USB SS"),
        ("USB1_SBU2", "USB1_SBU2", "SBU2", "USB-C SBU"),
    ],
)
def test_signal_filters_use_both_sides_of_series_part(a, b, pin, expected):
    label = signal_bus(a, b, bus_group(a, pin, {}), bus_group(b, "", {}))
    assert label == expected
    assert ("D+/D-" in signal_groups(label, (a, b), {})) == (expected == "USB")


def _circuit(components):
    return build_project_pin_netlist(
        [
            PinRecord(ref, str(i), name, net=net)
            for ref, pins in components.items()
            for i, (name, net) in enumerate(pins, 1)
        ],
        project_name="indicators",
        source_kind="jlc_epro2_schematic",
    )


@pytest.mark.parametrize("high_side", [True, False])
def test_power_led_is_a_load_with_either_resistor_placement(high_side):
    rail, junction = "+3V3", "$2N2252"
    pins = _circuit(
        {
            "J1": [("1", rail), ("2", "GND")],
            "LED3": [
                ("A", junction if high_side else rail),
                ("K", "GND" if high_side else junction),
            ],
            "R1": [("1", junction), ("2", rail if high_side else "GND")],
            "U1": [("VCC", rail), ("PA9/USART1_TX", "UART1_TX"), ("GND", "GND")],
            "LED4": [("A", "$1N42"), ("K", "GND")],
            "R2": [("1", "$1N42"), ("2", "UART1_TX")],
        }
    )
    t = extract_board_topology(pins)
    check_graph(t)
    nodes = {n.refdes: n for n in t.nodes}
    lamp = nodes["LED3"]
    assert lamp.category_zh == "电源指示灯"
    assert {p.direction for p in lamp.power_ports} == {"power_in", "ground"}
    assert not (lamp.input_ports or lamp.output_ports or lamp.bidir_ports)
    assert t.net_directory[junction]["net_class"] == "auto_net"
    assert "LED3" in t.power_tree[0].load_refs
    (feed,) = [e for e in t.edges if "LED3" in {e.source_ref, e.target_ref}]
    assert (feed.domain, feed.source_ref, feed.label) == ("power", "J1", rail)
    assert feed.pin_pairs[0]["target_net"] == (junction if high_side else rail)
    assert [r.refdes for r in feed.series_components] == (["R1"] if high_side else [])
    assert not query_topology_paths(t, "U1", "LED3", domain="data")
    (serial,) = [e for e in t.edges if "UART" in e.signal_groups]
    assert (serial.source_ref, serial.target_ref, serial.label) == ("U1", "LED4", "UART1")
    assert serial.direction == "forward" and nodes["LED4"].category_zh == "指示灯"


def test_mux_control_lines_and_pmic_pullups_do_not_join_buses():
    pins = _circuit(
        {
            "U1": [
                ("PL7/S-JTAG-DI", "STATUS-LED"),
                ("PA8USART1_CKTIM1_CH1MCO", "FLA_CS"),
                ("PF4/SDC0-D3/UART0-RX", "SDC0-D3"),
                ("GPIO2", "PG_3V3"),
                ("GPIO3", "PCIE_CLKREQN"),
                ("GPIO4", "MIPI_CSI_PWREN_H"),
            ],
            "U2": [("ALDO3", "ALDO3"), ("ALDOIN", "VIN"), ("GND", "GND")],
            "LED1": [("A", "$1N42"), ("K", "GND")],
            "R1": [("1", "STATUS-LED"), ("2", "$1N42")],
            "R2": [("1", "FLA_CS"), ("2", "ALDO3")],
            "R3": [("1", "SDC0-D3"), ("2", "ALDO3")],
            "U3": [("CS#", "FLA_CS"), ("VCC", "ALDO3"), ("GND", "GND")],
            "J1": [
                ("1", "SDC0-D3"),
                ("2", "PG_3V3"),
                ("3", "PCIE_CLKREQN"),
                ("4", "MIPI_CSI_PWREN_H"),
            ],
        }
    )
    board = BoardGeometry("control", nets={"PG_3V3": NetInfo("PG_3V3", is_power=True)})
    topo = extract_board_topology(pins, board)
    data = {e.label: e for e in topo.edges if e.domain == "data"}
    assert set(data) == {
        "STATUS-LED",
        "FLA_CS",
        "SDMMC0",
        "PG_3V3",
        "PCIE_CLKREQN",
        "MIPI_CSI_PWREN_H",
    }
    assert data["STATUS-LED"].target_ref == "LED1"
    assert {x.refdes for x in data["FLA_CS"].shunt_components} == {"R2"}
    assert all("ALDO3" not in e.nets for e in data.values())
    assert next(s for s in topo.power_tree if s.rail_net == "ALDO3").feeder_ref == "U2"
    assert not topo.clock_tree
    intent = PowerIntent(rails=[PowerRailIntent(net="PG_3V3", confirmed=True)])
    assert (
        extract_board_topology(pins, board, intent).net_directory["PG_3V3"]["net_class"] == "power"
    )


def test_renumbered_controller_requires_unique_pin_correspondence():
    pins = _circuit({"U1": [(s, s) for s in ("GPIO1", "GPIO2", "GPIO3", "GPIO4", "GND")]})
    pads = [Pad("U2", p.pin_number, p.net, "Top", 0, 0, 1, 1) for p in pins.iter_pins()]
    board = BoardGeometry("renumbered", pads=pads)
    t = extract_board_topology(pins, board)
    assert [n.refdes for n in t.nodes] == ["U2"] and not t.edges
    board.pads.extend(Pad("U3", p.pin, p.net, "Top", 0, 0, 1, 1) for p in pads[:])
    assert {n.refdes for n in extract_board_topology(pins, board).nodes} == {"U1", "U2", "U3"}


@pytest.mark.private_corpus
def test_explicit_board_never_inherits_another_revisions_pin_names():
    path = export("S02")
    linked, standalone = pcb_documents(path)
    assert linked.document_uuid and standalone.document_uuid
    pins, board = topology_sources(path, document_uuid=standalone.document_uuid)
    assert pins.source_kind == "pcb_pad_fallback"
    assert board.name == standalone.title
    assert not any(p.pin_name for p in pins.iter_pins())
    with pytest.raises(ValueError, match="不匹配"):
        topology_sources(path, document_uuid="unknown")


def test_shared_led_pull_down_still_has_a_signal_driver():
    pins = _circuit(
        {
            "LED3": [("A", "+3V3"), ("K", "STATUS_LED")],
            "R1": [("1", "STATUS_LED"), ("2", "GND")],
            "U1": [("PA9/USART1_TX", "STATUS_LED"), ("GND", "GND")],
        }
    )
    t = extract_board_topology(pins)
    lamp = next(n for n in t.nodes if n.refdes == "LED3")
    assert lamp.category_zh == "指示灯" and lamp.input_ports[0].net == "STATUS_LED"
    (edge,) = t.edges
    assert (edge.source_ref, edge.target_ref, edge.label) == ("U1", "LED3", "STATUS_LED")
    assert edge.shunt_components[0].refdes == "R1"


@pytest.mark.private_corpus
@pytest.mark.parametrize("case", [f"{tier}{i:02}" for tier in "SBCA" for i in range(1, 6)])
def test_topology_corpus(case):
    t = load_project_topology(export(case))
    check_graph(t)
    nodes = {n.refdes: n for n in t.nodes}
    assert nodes and t.edges
    for e in t.edges:
        for ref, side in ((e.source_ref, "source"), (e.target_ref, "target")):
            n = nodes[ref]
            ports = n.input_ports + n.output_ports + n.bidir_ports + n.power_ports
            actual = {(p.pin_number, p.net) for p in ports}
            assert all((p[side + "_pin"], p[side + "_net"]) in actual for p in e.pin_pairs)
            if n.category_zh == "电源指示灯":
                assert e.domain == "power" and side == "target"
            if n.category_zh == "指示灯" and e.domain == "data":
                assert side == "target" and e.direction == "forward"
    if case == "S01":
        assert nodes["U1"].category_zh == "微控制器"
        assert nodes["LED1"].category_zh == "电源指示灯"
        assert nodes["LED3"].category_zh == "指示灯"
    if case == "B02":
        assert nodes["U1"].category_zh == "闪存"
    if case == "B04":
        assert nodes["U9"].category_zh == "CAN 收发器"
        assert nodes["LED1"].category_zh == "可寻址 RGB LED"
    if case == "C01":
        assert len([n for n in t.nodes if n.kind == "mcu_soc"]) == 1
        assert all("FLA_CS" not in e.nets for e in t.edges if "UART" in e.signal_groups)
    if case == "C02":
        assert nodes["U10"].category_zh == "闪存"
        assert len(nodes["U10"].power_ports) < 8
    if case == "C04":
        assert not any({"USB", "SPI"}.intersection(e.signal_groups) for e in t.edges)
        assert any("ETH" in e.signal_groups for e in t.edges)
    if case == "A03":
        assert t.net_directory["ALDO3"]["net_class"] == "power"
        assert {e.label for e in t.edges if e.target_ref in {"LEDPWR1", "LEDSTATUS1"}} == {
            "PWR-LED",
            "STATUS-LED",
        }
        assert all(
            "UART" not in e.signal_groups
            for e in t.edges
            if "CARD1" in (e.source_ref, e.target_ref)
        )
        assert not any("USB" in e.signal_groups and "SDQM0" in e.nets for e in t.edges)
    if case == "A04":
        assert nodes["U15"].kind == "mcu_soc"
        assert t.net_directory["PG_1V8"]["net_class"] == "signal"


@pytest.mark.private_corpus
def test_gd32_tree_clocks_and_header_queries():
    t = load_project_topology(export("S02"))
    check_graph(t)
    assert not {"3V3", "+5V"} & {n.refdes for n in t.nodes}
    nodes = {n.refdes: n for n in t.nodes}
    assert nodes["U1"].model == "GD32E230C8T6" and nodes["U1"].category_zh == "微控制器"
    assert nodes["U2"].category_zh == "USB 转串口"
    assert nodes["U2"].model == "CH340N" and nodes["U2"].supplier_part == "C2977777"
    assert t.power_tree[0].decoupling_cap_values["C1"][0] == "1uF"
    assert t.power_tree[1].decoupling_cap_values["C3"][0] == "100nF"
    usb = next(e for e in t.edges if "D+/D-" in e.signal_groups)
    assert set(usb.signal_groups) == {"USB", "D+/D-", "差分对"}
    assert all(not e.signal_groups for e in t.edges if e.domain != "data")
    root, rail = t.power_tree
    assert (root.rail_net, root.feeder_ref, root.decoupling_cap_refs) == (
        "+5V",
        "USB1",
        ("C1", "C2"),
    )
    assert "LDO1" in root.load_refs
    assert (rail.parent_rail_net, rail.feeder_ref, rail.rail_net, rail.nominal_voltage_v) == (
        "+5V",
        "LDO1",
        "3V3",
        3.3,
    )
    assert rail.load_refs == ("H2", "H3", "H4", "U1", "U2")
    assert rail.decoupling_cap_refs == ("C3", "C4", "C6", "C7", "C8", "C9", "C10", "C11", "C12")
    assert {c.source_ref: (c.source_value, c.load_cap_refs) for c in t.clock_tree} == {
        "X1": ("8MHz", ("C13", "C15")),
        "X2": ("32.768kHz", ("C14", "C16")),
    }
    assert all("U1" in c.primary_targets for c in t.clock_tree)
    for ref in ("H2", "H3", "H4"):
        assert ("USB1", "U2", "U1", ref) in [p.node_chain for p in t.data_paths]
    paths = query_topology_paths(t, "USB1", "H2")
    assert all(p.node_chain == ("USB1", "U2", "U1", "H2") for p in paths)
    assert paths[0].hops[0]["nets"] == ("USB_D+", "USB_D-")
    assert paths[0].hops[1]["nets"] == ("PA9/USART0_TX", "PA10/USART0_RX")
    assert {p.shunt_refs for p in paths} == {(), ("C5", "R4")}
    assert not query_topology_paths(t, "USB1", "H2", max_hops=2)
    assert query_topology_paths(t, "USB_D+", "H2", limit=1) == paths[:1]
    assert not query_topology_paths(t, "GND", "H2", include_power_in_query=True)
    assert not query_topology_paths(t, "3V3", "H2")
    assert topology_view(t, net_filter="NRST", from_ref="USB1", to_ref="H2").query_paths == (
        paths[1],
    )


@pytest.mark.private_corpus
def test_usb_isolator_channels():
    t = load_project_topology(export("S05"))
    check_graph(t)
    categories = {n.refdes: n.category_zh for n in t.nodes}
    assert categories["U3"] == "隔离电源" and categories["U4"] == "光耦"
    assert categories["U8"] == "理想二极管"
    assert [s.feeder_ref for s in t.power_tree] == ["USB1", "F1", "U8", "U3", "U9", "F2"]
    assert t.power_tree[3].parent_rail_net == "5V_UP" and t.power_tree[3].rail_net == "5V_DOWN"
    power = query_topology_paths(t, "USB1", "USB2", domain="power")[0]
    assert power.node_chain == ("USB1", "U8", "U3", "U9", "USB2")
    assert power.series_refs == ("F1", "F2")
    paths = query_topology_paths(t, "USB1", "USB2")
    assert [p.node_chain for p in paths] == [("USB1", "U1", u, "U2", "USB2") for u in ("U4", "U6")]
    assert {p.node_chain[2] for p in query_topology_paths(t, "USB2", "USB1")} == {"U5", "U7"}
    assert paths[0].series_refs == ("R3",) and paths[0].shunt_refs == ("C4", "R2")
    assert paths[0].counts["total_components"] == 8
    assert not query_topology_paths(t, "USB1", "USB2", pass_series=False)
    assert not query_topology_paths(t, "AGND", "U8", include_power_in_query=True)


@pytest.mark.private_corpus
def test_stm32_header_branches():
    t = load_project_topology(export("B01"))
    check_graph(t)
    assert {s.rail_net for s in t.power_tree} == {"+5V", "3V3", "VBAT"}
    assert {c.load_cap_refs for c in t.clock_tree} == {("C27", "C28"), ("C33", "C34")}
    for connector in ("H1", "H2", "H3", "H4"):
        assert query_topology_paths(t, "U1", connector, max_hops=1)
    assert query_topology_paths(t, "U1", "H3")[0].series_refs == ("R16",)


@pytest.mark.private_corpus
def test_fpga_bucks_oscillator_hdmi_and_esd():
    t = load_project_topology(export("C05"))
    check_graph(t)
    stages = {s.rail_net: s for s in t.power_tree}
    assert stages["VTT_DRAM"].feeder_ref == "U23"
    nodes = {n.refdes: n for n in t.nodes}
    assert nodes["U7"].category_zh == "FPGA" and nodes["U1"].category_zh == "微控制器"
    assert nodes["U31"].category_zh == "降压转换器" and nodes["U31"].model == "SY8113BADC"
    for rail, ref, ind in [("+1.0V", "U32", "L18"), ("+1.5V", "U31", "L17"), ("+3.3V", "U2", "L2")]:
        s = stages[rail]
        assert s.parent_rail_net == "+5V_IN" and s.feeder_ref == ref
        assert s.inductor_or_bead_refs == (ind,) and s.feeder_kind == "buck_boost"
    kinds = {n.refdes: n.kind for n in t.nodes}
    assert kinds["U20"] == kinds["USB3"] == "connector"
    assert not set(kinds) & {f"U{i}" for i in range(12, 19)}
    clock = query_topology_paths(t, "X3", "U7", domain="clock")[0]
    assert clock.series_refs == ("R17",)
    hdmi = next(e for e in t.edges if e.label == "HDMI" and "USB3" in (e.source_ref, e.target_ref))
    assert {x.refdes for x in hdmi.shunt_components} == {"D9", "D10"}
    assert {"HDMI_DATA2_P", "HDMI_DATA2_N"} <= set(hdmi.nets)
    assert len(hdmi.series_components) == 6


@pytest.mark.private_corpus
def test_rk3588_bounded_extraction():
    start = time.perf_counter()
    pins, board = topology_sources(export("A01"))
    t = extract_board_topology(pins, board)
    assert time.perf_counter() - start < 90
    assert len(t.power_tree) > 30 and len(t.nodes) > 100
    assert len(t.data_paths) <= 128
    assert {e.label for e in t.edges if "CAN" in e.signal_groups} == {"CAN0", "CAN1"}
    assert {e.label for e in t.edges if "UART" in e.signal_groups} == {"UART2"}
    dp = [e for e in t.edges if "D+/D-" in e.signal_groups]
    assert dp and all(not re.search("AUX|SSTX|SSRX|SBU", net) for e in dp for net in e.nets)
    check_graph(t)
    placements = {part.refdes: part for part in board.components}
    soc = placements["U139"]
    local = []
    for radius in (0.5, 10, 100):
        graph = (
            t if radius == 10 else extract_board_topology(pins, board, decap_proximity_mm=radius)
        )
        refs = next(n.local_decoupling_refs for n in graph.nodes if n.refdes == "U139")
        for ref in refs:
            cap = placements[ref]
            assert (cap.x_mm - soc.x_mm) ** 2 + (cap.y_mm - soc.y_mm) ** 2 <= radius**2
        local.append(set(refs))
    assert local[0] < local[1] < local[2]


@pytest.mark.integration
@pytest.mark.parametrize("real", [False, pytest.param(True, marks=pytest.mark.private_corpus)])
def test_cli_mcp_and_watermarks(real, tmp_path, capsys, monkeypatch):
    board = export("S02") if real else PUBLIC / "mini_4layer.eprj3"
    opts = dict(from_ref="USB1", to_ref="H2", net_filter="USB_D+") if real else dict(domain="power")
    outputs = [tmp_path / f"topology.{ext}" for ext in ("md", "csv", "json")]
    args = ["board", "topology", str(board), "--pretty"]
    for k, v in opts.items():
        args.extend(["--" + k.replace("_", "-").replace("net-filter", "net"), v])
    for path in outputs:
        args.extend(["--out-" + path.suffix[1:], str(path)])
    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    for path in outputs:
        assert extract_watermark(path).mac_valid is True
    sealed = json.loads(outputs[-1].read_text(encoding="utf-8"))
    assert verify_structured_dict(sealed)
    assert result["content_hash"] == sealed["content_hash"]
    with outputs[1].open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert rows and all(row["total_components"].isdigit() for row in rows)
    tracker = get_telemetry_tracker()
    client = McpSyncTestClient(telemetry_tracker=tracker)
    compact = client.call_dict(TOOL, {"board_path": str(board), **opts})
    assert compact["ok"] and re.fullmatch("c_[0-9a-f]{10}", compact["board_ref"])
    assert "nodes" not in compact and compact["summary"] == result["summary"]
    full = client.call_dict(
        TOOL, {"board_ref": compact["board_ref"], "response_detail": "full", **opts}
    )
    assert full["nodes"] == result["nodes"] and full["board_ref"] == compact["board_ref"]
    small_client = McpSyncTestClient(
        runtime=McpRuntimeContext(
            max_inline_chars=512,
            handles=client.runtime.handles,
            telemetry_tracker=tracker,
        )
    )
    small = small_client.call_dict(
        TOOL,
        {"board_ref": compact["board_ref"], "response_detail": "full"},
        resolve_spill=False,
    )
    assert small["truncated"] is True and small["artifact_id"].startswith("a_")
    sanity = client.call_dict("eprjphys_board_validate", {"board_ref": compact["board_ref"]})
    assert sanity["ok"] and sanity["board_ref"] == compact["board_ref"]
    if real:
        assert compact["device_index"]["U2"] == ["USB 转串口", "CH340N"]
        assert "CH340N" in outputs[0].read_text(encoding="utf-8")
        assert "CH340N" in rows[0]["devices"]
        assert compact["query_paths"][0]["node_chain"] == ["USB1", "U2", "U1", "H2"]
    spool = tracker.spool
    log = json.dumps(spool.read_recent_events())
    assert "cli.command" in log and TOOL in log
    for text in (str(board), board.name, "USB1", "USB_D+", "H2", compact["board_ref"]):
        assert text not in log
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    dnt_client = McpSyncTestClient(
        runtime=McpRuntimeContext(
            handles=client.runtime.handles,
            telemetry_tracker=get_telemetry_tracker(),
        )
    )
    assert dnt_client.call_dict(TOOL, {"board_ref": compact["board_ref"]})["ok"]
    assert log == json.dumps(spool.read_recent_events())


@pytest.mark.integration
def test_bridge_decoupling_radius_scopes_cached_graph_queries_and_exports(tmp_path):
    board = PUBLIC / "mini_4layer.eprj3/PCB/board.epcb2"
    with _running_bridge(tmp_path) as base:
        status, info = _http_json(
            base + "/api/v1/inspect",
            method="POST",
            body=board.read_bytes(),
            headers={"X-Filename": board.name},
        )
        assert status == 200

        def post(**kwargs):
            return _http_json(
                base + ROUTE, method="POST", body={"board_token": info["board_token"], **kwargs}
            )

        for invalid in (0.49, 100.01, "7", False, True, None):
            assert post(decap_proximity_mm=invalid)[0] == 400
        hashes = set()
        for radius, expected in ((10, ["C1"]), (0.5, []), (100, ["C1"])):
            status, graph = post(**({} if radius == 10 else {"decap_proximity_mm": radius}))
            assert status == 200 and not graph["cache_hit"]
            assert graph["decap_proximity_mm"] == radius
            hashes.add(graph["content_hash"])
            node = next(n for n in graph["nodes"] if n["refdes"] == "U1")
            assert node["local_decoupling_refs"] == expected
            status, query = post(
                from_ref="J1", to_ref="U1", query_only=True, decap_proximity_mm=float(radius)
            )
            assert status == 200 and query["cache_hit"]
            assert query["content_hash"] == graph["content_hash"]
            assert query["decap_proximity_mm"] == radius
        assert len(hashes) == 3
        status, report = post(decap_proximity_mm=0.5, export_format="json")
        assert status == 200 and report["cache_hit"]
        assert report["report"]["decap_proximity_mm"] == 0.5
        assert all(not n["local_decoupling_refs"] for n in report["report"]["nodes"])
        assert "≤ 0.5 mm" in post(decap_proximity_mm=0.5, export_format="md")[1]["report"]
        assert post()[1]["decap_proximity_mm"] == 10


@pytest.mark.integration
@pytest.mark.parametrize("real", [False, pytest.param(True, marks=pytest.mark.private_corpus)])
def test_bridge_sources_queries_cache_and_privacy(real, tmp_path):
    board = export("S02") if real else PUBLIC / "mini_2layer.epro2"
    raw = board.read_bytes()
    with _running_bridge(tmp_path) as base:
        status, inspect = _http_json(
            base + "/api/v1/inspect", method="POST", body=raw, headers={"X-Filename": board.name}
        )
        assert status == 200

        def post(**kwargs):
            return _http_json(base + ROUTE, method="POST", body=kwargs)

        token = inspect["board_token"]
        status, topo = post(board_token=token)
        assert status == 200 and not topo["cache_hit"]
        status, res = post(board_token=token, from_ref="USB1", to_ref="H2", query_only=True)
        assert status == 200 and res["cache_hit"] and "nodes" not in res
        if real:
            assert res["query_paths"][0]["node_chain"] == ["USB1", "U2", "U1", "H2"]
        for hops in (0, 9, False):
            assert post(board_token=token, max_hops=hops)[0] == 400
        assert post(board_token=token, domain="bad")[0] == 400
        assert post(board_token="unknown")[0] == 404
        status, offline = post(filename=board.name, content_base64=base64.b64encode(raw).decode())
        assert status == 200 and offline["summary"] == topo["summary"]
        assert post(board_token=token, export_format="json")[1]["report"]["integrity_seal"]
        if real:
            # Replay the actual project pins in the live-host primitive representation.
            pins = extract_project_pinout(board, include_pcb_parity=False)
            live = {"primitive_pins": [p.to_compact_dict() for p in pins.iter_pins()]}
            status, snapshot = post(board_token=token, eda_netlist=live)
            assert status == 200 and snapshot["source_kind"] == "jlc_eda_netlist"
            assert snapshot["cache_hit"] is False and snapshot["clock_tree"]
            u2 = next(n for n in snapshot["nodes"] if n["refdes"] == "U2")
            assert u2["model"] == "CH340N" and u2["category_zh"] == "USB 转串口"
    events = get_telemetry_tracker().spool.read_recent_events()
    calls = [e for e in events if ROUTE in str(e)]
    assert calls and "nodes_bucket" in json.dumps(calls)
    assert all(v not in json.dumps(calls) for v in ("USB1", "H2", board.name, token, "USB_D+"))


@pytest.mark.node
@pytest.mark.parametrize(
    "board",
    [
        "mini_4layer.eprj3",
        pytest.param("S02", marks=pytest.mark.private_corpus),
        pytest.param("C05", marks=pytest.mark.private_corpus),
        pytest.param("A01", marks=pytest.mark.private_corpus),
    ],
)
def test_topology_canvas_layout(board):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for canvas layout checks")
    t = load_project_topology(PUBLIC / board if "." in board else export(board))
    script = ROOT / "jlc-extension/iframe/src/js/topology_layout.js"
    checks = r"""
const assert = require('node:assert/strict');
const data = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const {nodes,edges} = data, route = data.data_paths[0]?.hops || [];
const onPath = new Set(route.flatMap(e => [e.source_ref,e.target_ref]));
for (const vertical of [false,true]) {
  for (const group of [false,true]) {
    const opts = {vertical,group,route};
    const {boxes,wires,width,height} = topologyLayout(nodes,edges,opts);
    assert.equal(boxes.reduce((n,b) => n+b.members.length,0),nodes.length);
    assert.equal(new Set(boxes.map(b => [b.x,b.y].join(':'))).size,boxes.length);
    assert.ok(boxes.every(b => b.x>=0 && b.y>=0 && b.x+b.w<=width && b.y+b.h<=height));
    for (const b of boxes.filter(b => b.members.length>1)) {
      assert.ok(b.members.every(n => !onPath.has(n.refdes)));
      const expanded = new Set([b.n.category_zh]);
      const open = topologyLayout(nodes,edges,{...opts,expanded});
      assert.ok(open.boxes.length>boxes.length);
    }
    if (!group) assert.equal(wires.flatMap(w => w.edges).length,edges.length);
    for (const w of wires) {
      for (let i=1;i<w.points.length;i++) {
        const [x,y] = w.points[i-1], [u,v] = w.points[i];
        assert.ok(x===u || y===v);
        for (const b of boxes) {
          assert.ok(Math.max(x,u)<=b.x || Math.min(x,u)>=b.x+b.w ||
                    Math.max(y,v)<=b.y || Math.min(y,v)>=b.y+b.h);
        }
      }
      if (w.onRoute) assert.equal(w.points.length,2);
      if (w.junctions?.length) assert.ok(w.net && w.out.wires.every(o => o.net===w.net));
      if (!group && w.bus) {
        const detail = topologyBusLayout(w);
        assert.equal(detail.wires.length,w.edges.flatMap(e => e.pin_pairs).length);
        assert.ok(detail.wires.every(line => line.label && line.points[0][1]===line.points[1][1]));
      }
    }
  }
}
"""
    subprocess.run(
        [node, "-e", script.read_text(encoding="utf-8") + checks],
        input=json.dumps(t.to_canonical_dict()),
        encoding="utf-8",
        check=True,
    )


@pytest.mark.node
def test_topology_styles_are_isolated_from_solver_rules_and_presets():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for design rule checks")
    js = ROOT / "jlc-extension/iframe/src/js"
    setup = """
const assert = require('node:assert/strict');
const store = new Map();
const window = {localStorage:{getItem:k => store.get(k), setItem:(k,v) => store.set(k,v)}};
const events = [];
const Bus = {emit(...args){events.push(args)}}, state = {};
const elements = {
  rulesModalBackdrop: {classList:{remove(){}}},
  rulesPresetSelect: {value:'standard_1oz'},
};
const $ = id => elements[id] || null, showBanner = () => {};
const ManifestRulesEditor = {gateLabel:'Gates',saveManifestIfDirty(){},saveIntentIfDirty(){}};
"""
    checks = """
(async () => {
const s = TopologyStyles;
const initial = JSON.stringify(s.presets), overrides = buildRuleOverridesPayload();
const draft = draftDesignRules.topologyStyle;
assert.equal(s.selected(draft), s.standard);
assert.deepEqual(Object.values(s.standard.lines).map(s.dash), [[],[8,4],[2,3]]);
assert.equal(s.border(s.standard.cards.io,false),'--border-control-hi');
assert.equal(s.border(s.standard.cards.chip,true),'--series-5');
assert.equal(s.contrast('#161616'),'white');
assert.equal(s.contrast('#F1F1F1'),'black');
for (const [i,p] of s.presets.entries()) {
  const copy = s.normalize({active:-i});
  assert.equal(s.selected(copy),p);
  s.editable(copy).cards.io.shape = 'none';
  assert.notEqual(s.selected(copy),p);
}
const edit = s.editable(draft);
edit.cards.io.shape = 'dot';
edit.cards.io.badge = '#9876AB';
edit.cards.io.border = 'badge';
edit.lines.data.pattern = 'dashdot';
edit.lines.data.width = 3;
assert.equal(s.border(edit.cards.io,false),'#9876AB');
assert.match(s.sample(edit.lines.data,20),/8 3 2 3/);
assert.equal(s.selected(getActiveDesignRules().topologyStyle), s.standard);
assert.ok(s.copy(draft,'夜间'));
assert.ok(!s.copy(draft,'夜间') && !s.copy(draft,'默认样式'));
s.editable(draft).cards.io.shape = 'square';
assert.equal(edit.cards.io.shape,'dot');
await applyDraftDesignRules(false);
assert.equal(getActiveDesignRules().rulerUnit,'mm');
draftDesignRules.rulerUnit = 'mil';
await applyDraftDesignRules(false);
assert.ok(events.some(([name,unit]) => name === 'pcb-ruler-unit' && unit === 'mil'));
assert.equal(loadStoredDesignRules().rulerUnit,'mil');
assert.equal(getActiveDesignRules().unit,'mm');
assert.ok(!state.rulesDirty);
assert.deepEqual(buildRuleOverridesPayload(), overrides);
assert.deepEqual(loadStoredDesignRules().topologyStyle,draft);
s.editable(draft).cards.io.shape = 'none';
closeDesignRulesModal();
assert.equal(s.current.cards.io.shape,'square');
changePhysicalPreset(DESIGN_RULE_PRESETS.high_current_2oz);
assert.equal(draftDesignRules.rulerUnit,'mil');
assert.equal(draftDesignRules.topologyStyle,draft);
assert.equal(JSON.stringify(s.presets),initial);
store.set(DESIGN_RULES_STORAGE_KEY,JSON.stringify({dropWarnPct:7}));
assert.equal(loadStoredDesignRules().dropWarnPct,7);
assert.equal(s.selected(loadStoredDesignRules().topologyStyle),s.standard);
const bad = s.normalize({active:2,profiles:[null,{name:'X',
  cards:{io:{border:'url(bad)',shape:'constructor',badge:'#12345x'}},
  lines:{clock:{color:'var(--unknown)',width:1000,pattern:'__proto__'}}}]});
assert.deepEqual(s.selected(bad).cards.io,s.standard.cards.io);
assert.deepEqual(s.selected(bad).lines.clock,s.standard.lines.clock);
})().catch(err => { console.error(err); process.exitCode = 1; });
"""
    subprocess.run(
        [node, "-"],
        input=setup
        + (js / "topology_styles.js").read_text(encoding="utf-8")
        + (js / "rules_config.js").read_text(encoding="utf-8")
        + checks,
        encoding="utf-8",
        check=True,
    )


@pytest.mark.node
@pytest.mark.private_corpus
@pytest.mark.parametrize("board,center", [("S02", "U1"), ("C05", "U7"), ("A01", "U139")])
def test_system_diagram_and_harnesses(board, center):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for canvas layout checks")
    data = load_project_topology(export(board)).to_canonical_dict()
    js = ROOT / "jlc-extension/iframe/src/js"
    checks = r"""
const assert = require('node:assert/strict');
const {nodes,edges} = data, roles = topologyRoles(nodes,edges);
assert.equal(roles.get(center).side,'center');
const catalog = topologyCatalog(data);
assert.equal(catalog.rails.size, data.power_tree.length);
assert.equal(catalog.dataIds.size, edges.filter(e => e.domain==='data').length);
if (center==='U139') {
  assert.ok(catalog.voltages.get('0.85 V').length>=2);
  assert.equal(catalog.signals.get('CAN').length,4);
  assert.equal(catalog.signals.get('UART').length,2);
}
if (center==='U1') {
  assert.equal(roles.get('USB1').side,'left');
  assert.equal(roles.get('H2').side,'right');
  assert.equal(roles.get('LDO1').side,'bottom');
  assert.equal(roles.get('X1').side,'top');
  assert.equal(topologyRoles(nodes,edges,'U2').get('U2').side,'center');
}
for (const group of [true,false]) {
  const {boxes,wires,strokes,width,height} = topologyBlockLayout(nodes,edges,{group,roles});
  const hub = boxes.find(b => b.hub);
  assert.equal(hub.n.refdes,center);
  assert.equal(hub.members.length,1);
  assert.ok(strokes.some(s => s.harness && s.edges.length>2));
  assert.deepEqual(new Set(strokes.flatMap(s => s.edges)),new Set(wires.flatMap(w => w.edges)));
  for (const b of boxes) {
    if (b.side==='bottom') assert.ok(b.y>hub.y);
    if (b.side==='top') assert.ok(b.y<hub.y);
    for (const ports of Object.values(b.ports)) {
      for (const d of ['data','power','clock']) {
        const bank=ports.filter(p => p.wire.domain===d);
        if (bank.length>2) assert.equal(new Set(bank.map(p => p.point.join(','))).size,1);
      }
    }
  }
  for (const s of strokes) {
    const [[x,y],[u,v]]=s.points;
    assert.ok(s.edges.every(e => e.domain===s.domain));
    assert.ok(x===u || y===v);
    assert.ok(s.points.every(([x,y]) => x>=0 && y>=0 && x<=width && y<=height));
    for (const b of boxes) {
      assert.ok(Math.max(x,u)<=b.x || Math.min(x,u)>=b.x+b.w ||
                Math.max(y,v)<=b.y || Math.min(y,v)>=b.y+b.h);
    }
  }
}
"""
    subprocess.run(
        [node, "-"],
        input=(js / "topology_blocks.js").read_text(encoding="utf-8")
        + (js / "topology_filters.js").read_text(encoding="utf-8")
        + f"\nconst data = {json.dumps(data)}, center = {json.dumps(center)};\n"
        + checks,
        encoding="utf-8",
        check=True,
    )


@pytest.mark.node
def test_canvas_selected_label_follows_pin_pairs_not_layout_side():
    if not (node := shutil.which("node")):
        pytest.skip("Node is required for card labels")
    source = ROOT / "jlc-extension/iframe/src/js/topology_graph.js"
    checks = """
const assert = require('node:assert/strict');
const n = {refdes:'LED3',category_zh:'电源指示灯',input_ports:[],output_ports:[],bidir_ports:[],
  power_ports:[{pin_number:'1',net:'+3V3',direction:'power_in'},
    {pin_number:'2',net:'$2N2252',direction:'ground'}]};
const edge = {edge_id:'tx',label:'UART',source_ref:'U1',target_ref:'J1',
  pin_pairs:[{source_pin:'3',target_pin:'1'}]};
const box = {n,incoming:[{edges:[edge]}],outgoing:[]};
assert.deepEqual(topologyPortColumns(box,new Set(['tx'])),[
  {title:'受电 1',name:'+3V3'}, {title:'回流 1',name:'$2N2252'}]);
box.n = {...n,refdes:'U1',category_zh:'微控制器',output_ports:[{pin_number:'3',net:'TX'}]};
assert.deepEqual(topologyPortColumns(box,new Set(['tx'])),[
  {title:'入 1',name:'+3V3'}, {title:'出/双 1',name:'UART'}]);
const directory = {
  '$2N2252':{pins:['LED3.2','R1.1'],net_class:'auto_net',shunt_refs:['R1']},
  GND:{pins:['R1.2','U1.7'],net_class:'ground',shunt_refs:[]}
};
const ground = topologyPinTraces({nodes:[n],edges:[],net_directory:directory});
const ret = topologyPortColumns({n},new Set(),ground)[1];
assert.equal(ret.name,'$2N2252');
assert.equal(ret.tooltip,'LED3.2 · $2N2252\\n↳ R1.1 — R1.2 · GND');
const chip = {...box.n,kind:'mcu_soc',power_ports:[],
  output_ports:[{pin_number:'3',pin_name:'PA4',net:'CTRL'}]};
for (const net of ['CTRL','$2N2252']) {
  const lamp = {...n,category_zh:'指示灯',power_ports:[n.power_ports[0]],
    input_ports:[{pin_number:'2',pin_name:'K',net}]};
  const control = {...edge,target_ref:'LED3',label:'GPIO',
    pin_pairs:[{source_pin:'3',source_net:'CTRL',target_pin:'2',target_net:net}],
    series_components:net==='CTRL'?[]:[{refdes:'R1',nets:[net,'CTRL']}]};
  const traces = topologyPinTraces({nodes:[lamp,chip],edges:[control]});
  const b = {n:lamp,incoming:[{edges:[control]}],outgoing:[]};
  const col = topologyPortColumns(b,new Set(['tx']),traces)[1];
  assert.equal(col.name,net==='CTRL'?'U1.3':net);
  assert.ok(col.tooltip.includes('U1.3 · PA4 · CTRL'));
  assert.equal(col.tooltip.includes('R1'),net!=='CTRL');
  assert.ok(traces.lines.get('tx')[0].includes('LED3.2 · K'));
}
"""
    subprocess.run(
        [node, "-"], input=source.read_text(encoding="utf-8") + checks, encoding="utf-8", check=True
    )


@pytest.mark.node
def test_iframe_graph_assembly():
    html = (ROOT / "jlc-extension/iframe/index.html").read_text(encoding="utf-8")
    assert all(
        x in html
        for x in (
            'data-tool-view="topology"',
            "topologyWorkbenchPanel",
            "TopologyWorkbench",
            "topoGraphCanvas",
            "topoCategory",
            "btnTopoDirectory",
            "topoTools",
            "topoMap",
            "btnTopoBox",
            "btnTopoFocus",
            "btnTopoInspector",
            "topoDisplayMenu",
            "topoLayoutMenu",
            "topoExportMenu",
            "topoLayers",
            "topoBlocks",
            "topoTypes",
            "btnTopoStyles",
            "rulesStyleProfile",
            "topoColorPicker",
            "topologyHarnesses",
            "EpWatermark.stampCanvasTile(mini)",
            "EpWatermark.stampCanvasTile(ctx)",
        )
    )
    if node := shutil.which("node"):
        script = html.split("<script>", 1)[1].rsplit("</script>", 1)[0]
        subprocess.run([node, "--check"], input=script, encoding="utf-8", check=True)


def test_sparse_live_power_pin_recovery_and_zero_ohm_feed():
    from dataclasses import replace

    from eprjphys.adapters.topology import merge_device_attributes

    rows = [
        PinRecord("U4", "1", "V_IN", net="+5V"),
        PinRecord("U4", "2", "V_OUT", net="+3V3"),
        PinRecord("U4", "3", "GND", net="GND"),
        PinRecord("R1", "1", net="+3V3", value="0R"),
        PinRecord("R1", "2", net="AVDD", value="0R"),
        PinRecord("U1", "1", "VDD", net="AVDD"),
        PinRecord("U1", "2", "EN", net="+3V3"),
        PinRecord("U1", "3", "GND", net="GND"),
    ]

    def netlist(records):
        return build_project_pin_netlist(
            records, project_name="test", source_kind="jlc_eda_netlist"
        )

    saved = netlist(rows)
    live = [replace(p, pin_name="") if p.designator == "U4" else p for p in rows]
    topology = extract_board_topology(merge_device_attributes(netlist(live), saved))
    rails = {s.rail_net: s for s in topology.power_tree}
    assert rails["+3V3"].feeder_ref == "U4"
    assert "U1" not in rails["+3V3"].load_refs
    assert rails["AVDD"].parent_rail_net == "+3V3"
    assert rails["AVDD"].load_refs == ("U1",)
    live[1] = replace(live[1], net="OTHER")
    stale = merge_device_attributes(netlist(live), saved)
    assert not any(p.pin_name for c in stale.components if c.designator == "U4" for p in c.pins)
