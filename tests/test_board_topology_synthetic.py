"""Public CI topology, watermark, and Node canvas suites using synthetic ``.epro2`` fixtures."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from conftest import McpSyncTestClient
from eprjphys.core.telemetry import get_telemetry_tracker, reset_default_tracker
from helpers.bridge_harness import http_json, running_bridge
from helpers.corpus_invariants import (
    assert_bounded_soc_extraction,
    assert_fpga_bucks_clock_hdmi,
    assert_isolated_power_channels,
    assert_mcu_tree_clocks_and_queries,
    assert_multi_revision_pinout_isolation,
    assert_topology_bridge_workflow,
    assert_topology_cli_mcp_watermarks,
)
from helpers.topology_canvas_invariants import (
    assert_system_diagram_and_harnesses_js,
    assert_topology_canvas_layout_js,
)


def _enable_privacy_with_clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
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


@pytest.mark.unit
def test_synthetic_multi_revision_pinout_isolation(synthetic_multi_rev_mcu_board: Path) -> None:
    assert_multi_revision_pinout_isolation(synthetic_multi_rev_mcu_board)


@pytest.mark.unit
def test_synthetic_mcu_tree_clocks_and_header_queries(synthetic_multi_rev_mcu_board: Path) -> None:
    assert_mcu_tree_clocks_and_queries(synthetic_multi_rev_mcu_board)


@pytest.mark.unit
def test_synthetic_isolated_power_channels(synthetic_isolated_power_board: Path) -> None:
    assert_isolated_power_channels(synthetic_isolated_power_board)


@pytest.mark.unit
def test_synthetic_fpga_bucks_oscillator_hdmi_and_esd(synthetic_fpga_buck_hdmi_board: Path) -> None:
    assert_fpga_bucks_clock_hdmi(synthetic_fpga_buck_hdmi_board)


@pytest.mark.unit
def test_synthetic_scaled_soc_bounded_extraction(synthetic_scaled_soc_board: Path) -> None:
    assert_bounded_soc_extraction(synthetic_scaled_soc_board)


@pytest.mark.integration
def test_synthetic_cli_mcp_default_off_watermarks(
    synthetic_multi_rev_mcu_board: Path,
    isolated_home: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ = isolated_home
    _enable_privacy_with_clean_env(monkeypatch)
    assert_topology_cli_mcp_watermarks(
        synthetic_multi_rev_mcu_board,
        tmp_path,
        capsys,
        monkeypatch,
        McpSyncTestClient,
        watermark_enabled=False,
    )


@pytest.mark.integration
def test_synthetic_cli_mcp_opt_in_watermarks(
    synthetic_multi_rev_mcu_board: Path,
    enable_auto_watermark: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ = enable_auto_watermark
    _enable_privacy_with_clean_env(monkeypatch)
    get_telemetry_tracker().set_watermark(enabled=True)
    assert_topology_cli_mcp_watermarks(
        synthetic_multi_rev_mcu_board,
        tmp_path,
        capsys,
        monkeypatch,
        McpSyncTestClient,
        watermark_enabled=True,
    )


@pytest.mark.integration
def test_synthetic_bridge_default_off_and_opt_in_watermarks(
    synthetic_multi_rev_mcu_board: Path,
    isolated_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ = isolated_home
    _enable_privacy_with_clean_env(monkeypatch)
    assert_topology_bridge_workflow(
        synthetic_multi_rev_mcu_board,
        tmp_path / "off",
        running_bridge,
        http_json,
        watermark_enabled=False,
    )
    get_telemetry_tracker().set_watermark(enabled=True)
    assert_topology_bridge_workflow(
        synthetic_multi_rev_mcu_board,
        tmp_path / "on",
        running_bridge,
        http_json,
        watermark_enabled=True,
    )


@pytest.mark.node
@pytest.mark.ui_contract
@pytest.mark.parametrize("archetype", ["mcu", "fpga", "soc"])
def test_synthetic_topology_canvas_layout(
    archetype: str,
    synthetic_multi_rev_mcu_board: Path,
    synthetic_fpga_buck_hdmi_board: Path,
    synthetic_scaled_soc_board: Path,
) -> None:
    if not shutil.which("node"):
        pytest.skip("Node is required for canvas layout checks")
    boards = {
        "mcu": synthetic_multi_rev_mcu_board,
        "fpga": synthetic_fpga_buck_hdmi_board,
        "soc": synthetic_scaled_soc_board,
    }
    assert_topology_canvas_layout_js(boards[archetype])


@pytest.mark.node
@pytest.mark.ui_contract
@pytest.mark.parametrize(
    ("archetype", "center"),
    [("mcu", "U1"), ("fpga", "U7"), ("soc", "U139")],
)
def test_synthetic_system_diagram_and_harnesses(
    archetype: str,
    center: str,
    synthetic_multi_rev_mcu_board: Path,
    synthetic_fpga_buck_hdmi_board: Path,
    synthetic_scaled_soc_board: Path,
) -> None:
    if not shutil.which("node"):
        pytest.skip("Node is required for canvas layout checks")
    boards = {
        "mcu": synthetic_multi_rev_mcu_board,
        "fpga": synthetic_fpga_buck_hdmi_board,
        "soc": synthetic_scaled_soc_board,
    }
    assert_system_diagram_and_harnesses_js(boards[archetype], center)
