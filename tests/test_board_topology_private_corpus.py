"""Optional private-corpus topology verification on local JLC V3 exports."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from conftest import McpSyncTestClient
from eprjphys.adapters.topology import load_project_topology
from eprjphys.core.telemetry import get_telemetry_tracker, reset_default_tracker
from eprjphys.core.topology import query_topology_paths
from helpers.bridge_harness import http_json, running_bridge
from helpers.corpus_invariants import (
    assert_bounded_soc_extraction,
    assert_fpga_bucks_clock_hdmi,
    assert_isolated_power_channels,
    assert_mcu_tree_clocks_and_queries,
    assert_multi_revision_pinout_isolation,
    assert_topology_bridge_workflow,
    assert_topology_cli_mcp_watermarks,
    assert_topology_graph_and_ports,
)
from helpers.topology_canvas_invariants import (
    assert_system_diagram_and_harnesses_js,
    assert_topology_canvas_layout_js,
)

pytestmark = pytest.mark.private_corpus

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / ".local/private_boards/public_eval"  # layout: allow-local-path
EVAL = Path(os.environ.get("EPRJPHYS_PUBLIC_EVAL_DIR", LOCAL))


@pytest.fixture(autouse=True)
def _use_isolated_home(isolated_home, monkeypatch):
    for key in (
        "DO_NOT_TRACK",
        "EPRJPHYS_TELEMETRY",
        "EPRJPHYS_TELEMETRY_PROVIDER",
        "EPRJPHYS_TELEMETRY_ENDPOINT",
        "EPRJPHYS_TELEMETRY_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    reset_default_tracker()
    get_telemetry_tracker().set_privacy(enabled=True)


def export(board: str) -> Path:
    path = next(EVAL.glob(f"*/{board}.epro2"), None)
    if path is None:
        pytest.skip(f"Optional {board} export unavailable")
    return path


def test_explicit_board_never_inherits_another_revisions_pin_names():
    assert_multi_revision_pinout_isolation(export("S02"))


@pytest.mark.parametrize("case", [f"{tier}{i:02}" for tier in "SBCA" for i in range(1, 6)])
def test_topology_corpus(case):
    t = load_project_topology(export(case))
    assert_topology_graph_and_ports(t)
    nodes = {n.refdes: n for n in t.nodes}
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


def test_gd32_tree_clocks_and_header_queries():
    assert_mcu_tree_clocks_and_queries(export("S02"))


def test_usb_isolator_channels():
    assert_isolated_power_channels(export("S05"))


def test_stm32_header_branches():
    t = load_project_topology(export("B01"))
    assert_topology_graph_and_ports(t)
    assert {s.rail_net for s in t.power_tree} == {"+5V", "3V3", "VBAT"}
    assert {c.load_cap_refs for c in t.clock_tree} == {("C27", "C28"), ("C33", "C34")}
    for connector in ("H1", "H2", "H3", "H4"):
        assert query_topology_paths(t, "U1", connector, max_hops=1)
    assert query_topology_paths(t, "U1", "H3")[0].series_refs == ("R16",)


def test_fpga_bucks_oscillator_hdmi_and_esd():
    assert_fpga_bucks_clock_hdmi(export("C05"))


def test_rk3588_bounded_extraction():
    assert_bounded_soc_extraction(export("A01"))


@pytest.mark.integration
def test_cli_mcp_and_watermarks_private_corpus(enable_auto_watermark, tmp_path, capsys, monkeypatch):
    _ = enable_auto_watermark
    get_telemetry_tracker().set_privacy(enabled=True)
    get_telemetry_tracker().set_watermark(enabled=True)
    assert_topology_cli_mcp_watermarks(
        export("S02"),
        tmp_path,
        capsys,
        monkeypatch,
        McpSyncTestClient,
        watermark_enabled=True,
    )


@pytest.mark.integration
def test_bridge_sources_queries_cache_and_privacy_private_corpus(enable_auto_watermark, tmp_path):
    _ = enable_auto_watermark
    get_telemetry_tracker().set_privacy(enabled=True)
    get_telemetry_tracker().set_watermark(enabled=True)
    assert_topology_bridge_workflow(
        export("S02"),
        tmp_path,
        running_bridge,
        http_json,
        watermark_enabled=True,
    )


@pytest.mark.node
@pytest.mark.ui_contract
@pytest.mark.parametrize("board", ["S02", "C05", "A01"])
def test_topology_canvas_layout_private_corpus(board):
    if not shutil.which("node"):
        pytest.skip("Node is required for canvas layout checks")
    assert_topology_canvas_layout_js(export(board))


@pytest.mark.node
@pytest.mark.ui_contract
@pytest.mark.parametrize("board,center", [("S02", "U1"), ("C05", "U7"), ("A01", "U139")])
def test_system_diagram_and_harnesses(board, center):
    if not shutil.which("node"):
        pytest.skip("Node is required for canvas layout checks")
    assert_system_diagram_and_harnesses_js(export(board), center)
