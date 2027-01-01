"""End-to-end in-memory MCP v2 tests for `board`, `power`, and `signal`."""

import ast
import io
import json
import pathlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import anyio
import pytest
from mcp import ClientSession
from mcp.shared.memory import create_client_server_memory_streams

from eprjphys.mcp.context import PCB_PROBES_PROFILE, STANDARD_PROFILE, McpRuntimeContext
from eprjphys.mcp.routers.board import router as board_router
from eprjphys.mcp.routers.power import router as power_router
from eprjphys.mcp.routers.signal import router as signal_router
from eprjphys.mcp.toolsets import EprjPhysMcpServer, McpAppBuilder
from eprjphys.services.board_service import run_board_diff
from eprjphys.services.signal_service import run_impedance

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
DEMO_BOARD = REPO_ROOT / "src" / "eprjphys" / "demo" / "eprjphys_demo.epro2"
DEMO_INTENT = REPO_ROOT / "src" / "eprjphys" / "demo" / "power-intent.yaml"

EXPECTED_BOARD_TOOLS = {
    "eprjphys_board_validate",
    "eprjphys_board_readiness",
    "eprjphys_board_hazards",
    "eprjphys_board_diff",
    "eprjphys_board_topology",
    "eprjphys_board_pinout",
    "eprjphys_board_inspect",
    "eprjphys_board_ampacity",
    "eprjphys_board_layout_audit",
    "eprjphys_board_route_style",
    "eprjphys_board_placement_options",
    "eprjphys_board_layout_copy",
    "eprjphys_board_patterns",
}

EXPECTED_POWER_TOOLS = {
    "eprjphys_power_solve",
    "eprjphys_power_heatmap",
    "eprjphys_power_pdn_target",
    "eprjphys_power_pdn_impedance",
    "eprjphys_power_margins",
    "eprjphys_power_crosstalk",
    "eprjphys_power_scan",
    "eprjphys_power_via_study",
    "eprjphys_power_resistance",
    "eprjphys_power_thermal_catalog",
    "eprjphys_power_thermal_solve",
    "eprjphys_power_ac_loss",
    "eprjphys_power_probe_point",
    "eprjphys_power_line_profile",
    "eprjphys_power_cross_section",
    "eprjphys_power_via_3d",
    "eprjphys_power_thermal_volume",
    "eprjphys_power_step_contact",
}

EXPECTED_SIGNAL_TOOLS = {
    "eprjphys_signal_coverage",
    "eprjphys_signal_impedance_tolerance",
    "eprjphys_signal_waveform",
    "eprjphys_signal_crosstalk",
    "eprjphys_signal_exposure",
    "eprjphys_signal_tradeoff",
    "eprjphys_signal_netlist",
    "eprjphys_signal_impedance",
    "eprjphys_signal_return_study",
    "eprjphys_signal_ground_noise",
    "eprjphys_signal_ibis_boundary",
    "eprjphys_signal_foil_ac",
}

ALL_PHYS_TOOLS = EXPECTED_BOARD_TOOLS | EXPECTED_POWER_TOOLS | EXPECTED_SIGNAL_TOOLS


@asynccontextmanager
async def open_client_session(server: EprjPhysMcpServer) -> AsyncIterator[ClientSession]:
    """Connect an official `mcp.ClientSession` with strict result schema validation."""
    async with create_client_server_memory_streams() as (client_streams, server_streams):
        client_read, client_write = client_streams
        server_read, server_write = server_streams
        init_opts = server.create_initialization_options()

        async with anyio.create_task_group() as tg:
            tg.start_soon(server.run, server_read, server_write, init_opts, True)
            try:
                async with ClientSession(
                    client_read,
                    client_write,
                    validate_tool_results=True,
                ) as session:
                    await session.initialize()
                    yield session
            finally:
                await client_write.aclose()
                await server_write.aclose()


def _build_server(
    *,
    profile: str = STANDARD_PROFILE,
    bridge_server: Any = None,
) -> EprjPhysMcpServer:
    runtime = McpRuntimeContext(
        profile=profile,
        bridge_server=bridge_server,
        log_stream=io.StringIO(),
    )
    return (
        McpAppBuilder().include_routers([board_router, power_router, signal_router]).build(runtime)
    )


def test_cython_annotations_and_no_legacy_imports() -> None:
    """Verify zero `from __future__ import annotations` and zero legacy store/page imports."""
    owned_files = [
        REPO_ROOT / "src/eprjphys/services/__init__.py",
        REPO_ROOT / "src/eprjphys/services/board_service.py",
        REPO_ROOT / "src/eprjphys/services/layout_audit_service.py",
        REPO_ROOT / "src/eprjphys/services/power_service.py",
        REPO_ROOT / "src/eprjphys/services/signal_service.py",
        REPO_ROOT / "src/eprjphys/mcp/schemas/board.py",
        REPO_ROOT / "src/eprjphys/mcp/schemas/power.py",
        REPO_ROOT / "src/eprjphys/mcp/schemas/signal.py",
        REPO_ROOT / "src/eprjphys/mcp/routers/__init__.py",
        REPO_ROOT / "src/eprjphys/mcp/routers/board.py",
        REPO_ROOT / "src/eprjphys/mcp/routers/power.py",
        REPO_ROOT / "src/eprjphys/mcp/routers/signal.py",
    ]
    forbidden_modules = {
        "eprjphys.mcp.query_pages",
        "eprjphys.mcp.response_store",
        "eprjphys.mcp.pad_probes",
        "eprjphys.mcp.server",
    }

    for path in owned_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert not (
                    node.module == "__future__"
                    and any(alias.name == "annotations" for alias in node.names)
                ), f"Cython rule violated in {path}: must not import annotations from __future__"
                assert (node.module or "") not in forbidden_modules, (
                    f"Forbidden legacy import {node.module!r} in {path}"
                )
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name not in forbidden_modules, (
                        f"Forbidden legacy import {alias.name!r} in {path}"
                    )

    # Confirm CLI-compatible entry points exist directly on services.
    assert callable(run_impedance)
    assert callable(run_board_diff)


@pytest.mark.integration
@pytest.mark.anyio
async def test_all_phys_tools_register_schemas_annotations_and_pcb_probes_profile() -> None:
    assert {t.name for t in board_router.tools} == EXPECTED_BOARD_TOOLS
    assert {t.name for t in power_router.tools} == EXPECTED_POWER_TOOLS
    assert {t.name for t in signal_router.tools} == EXPECTED_SIGNAL_TOOLS

    standard_server = _build_server(profile=STANDARD_PROFILE)
    async with open_client_session(standard_server) as session:
        tools_res = await session.list_tools()
        by_name = {t.name: t for t in tools_res.tools}
        assert set(by_name.keys()) == ALL_PHYS_TOOLS

        for name, tool in by_name.items():
            assert tool.input_schema["type"] == "object"
            props = tool.input_schema.get("properties", {})
            if name == "eprjphys_board_inspect":
                assert "limit" in props and "page_size" not in props
            if name == "eprjphys_board_diff":
                assert {"before_board_ref", "before_board_token", "after_board_ref"} <= props.keys()
                assert not {"board_ref", "board_token"} & props.keys()
            assert "page_ref" not in props, f"Legacy page_ref leaked into {name}"
            assert tool.output_schema is not None
            assert tool.annotations is not None
            if name in {
                "eprjphys_power_heatmap", "eprjphys_board_pinout", "eprjphys_board_diff",
                "eprjphys_board_layout_copy",
            }:
                assert tool.annotations.read_only_hint is False
                assert tool.annotations.destructive_hint is (name == "eprjphys_power_heatmap")
            else:
                assert tool.annotations.read_only_hint is True
                assert tool.annotations.destructive_hint is False

        for paged_tool in (
            "eprjphys_board_topology",
            "eprjphys_board_pinout",
            "eprjphys_board_inspect",
        ):
            props = by_name[paged_tool].input_schema["properties"]
            assert "cursor" in props and "offset" in props and "limit" in props

    probes_server = _build_server(profile=PCB_PROBES_PROFILE)
    async with open_client_session(probes_server) as session:
        probes_res = await session.list_tools()
        assert {t.name for t in probes_res.tools} == {
            "eprjphys_board_inspect",
            "eprjphys_board_pinout",
            "eprjphys_power_resistance",
        }

        # Verify out_path is blocked in read-only pcb-probes profile.
        blocked = await session.call_tool(
            "eprjphys_board_pinout",
            {"board_path": str(DEMO_BOARD), "out_path": "blocked.json"},
        )
        assert blocked.is_error is True
        assert blocked.structured_content["error_code"] == "PROFILE_RESTRICTED"  # type: ignore[index]


@pytest.mark.integration
@pytest.mark.anyio
async def test_end_to_end_board_ref_flow_pagination_resources_and_probes(
    tmp_path: pathlib.Path,
) -> None:
    server = _build_server()
    progress_events: list[tuple[str, float, float | None, str | None]] = []

    def _make_progress_cb(label: str):
        async def _cb(progress: float, total: float | None, message: str | None) -> None:
            progress_events.append((label, progress, total, message))

        return _cb

    async with open_client_session(server) as session:
        # 1. Stackup presets listing mode on board_sanity.
        presets_res = await session.call_tool(
            "eprjphys_board_validate",
            {"list_stackup_presets": True, "layer_count": 4},
        )
        assert presets_res.is_error is False
        assert presets_res.structured_content["count"] >= 1  # type: ignore[index]

        # 2. Parse demo board -> mint board_ref -> populate eprjphys://boards/{board_ref}/...
        sanity_res = await session.call_tool(
            "eprjphys_board_validate",
            {"board_path": str(DEMO_BOARD)},
        )
        assert sanity_res.is_error is False
        sanity_sc = sanity_res.structured_content
        assert isinstance(sanity_sc, dict)
        assert sanity_sc["valid_parse"] is True
        board_ref = sanity_sc["board_ref"]
        assert isinstance(board_ref, str) and board_ref.startswith("c_")

        # 3. Read cached board summary and net slice via MCP Resources!
        summary_read = await session.read_resource(f"eprjphys://boards/{board_ref}/summary")
        summary_doc = json.loads(summary_read.contents[0].text)  # type: ignore[union-attr]
        assert summary_doc["board_ref"] == board_ref
        assert summary_doc["counts"]["pads"] > 0
        assert "3V3" in summary_doc["net_names_sample"]

        net_read = await session.read_resource(f"eprjphys://boards/{board_ref}/nets/3V3")
        net_doc = json.loads(net_read.contents[0].text)  # type: ignore[union-attr]
        assert net_doc["net_name"] == "3V3"
        assert net_doc["counts"]["pads"] >= 2

        # 4. board_neighborhood via board_ref: cursor pagination + local probe.
        pads_p1 = await session.call_tool(
            "eprjphys_board_inspect",
            {"board_ref": board_ref, "view": "pads", "nets": ["3V3"], "limit": 2},
        )
        assert pads_p1.is_error is False
        p1_sc = pads_p1.structured_content
        assert isinstance(p1_sc, dict)
        assert p1_sc["board_ref"] == board_ref
        assert len(p1_sc["rows"]) == 2
        next_cursor = p1_sc.get("nextCursor")
        assert isinstance(next_cursor, str) and next_cursor

        pads_p2 = await session.call_tool(
            "eprjphys_board_inspect",
            {
                "board_ref": board_ref,
                "view": "pads",
                "nets": ["3V3"],
                "limit": 2,
                "cursor": next_cursor,
            },
        )
        assert pads_p2.is_error is False
        p2_sc = pads_p2.structured_content
        assert isinstance(p2_sc, dict)
        assert p2_sc["page"]["offset"] == 2
        assert p2_sc["rows"] != p1_sc["rows"]

        # Extract two concrete REF.PIN labels on 3V3 for fixed-pad power_resistance!
        cols = p1_sc["columns"]
        pad_col_idx = cols.index("pad")
        pad_a = p1_sc["rows"][0][pad_col_idx]
        pad_b = p1_sc["rows"][1][pad_col_idx]

        # Local neighborhood measurement around U1 using board_ref.
        local_nb = await session.call_tool(
            "eprjphys_board_inspect",
            {"board_ref": board_ref, "refs": ["U1"], "radius_mm": 3.0},
        )
        assert local_nb.is_error is False
        assert local_nb.structured_content["board_ref"] == board_ref  # type: ignore[index]

        # 5. board_pinout via board_ref + cursor pagination.
        pin_p1 = await session.call_tool(
            "eprjphys_board_pinout",
            {"board_ref": board_ref, "view": "parts", "limit": 3},
        )
        assert pin_p1.is_error is False
        pin_p1_sc = pin_p1.structured_content
        assert isinstance(pin_p1_sc, dict)
        assert pin_p1_sc["board_ref"] == board_ref
        assert isinstance(pin_p1_sc.get("nextCursor"), str)

        pin_p2 = await session.call_tool(
            "eprjphys_board_pinout",
            {
                "board_ref": board_ref,
                "view": "parts",
                "limit": 3,
                "cursor": pin_p1_sc["nextCursor"],
            },
        )
        assert pin_p2.is_error is False
        assert pin_p2.structured_content["page"]["offset"] == 3  # type: ignore[index]

        # 6. board_topology via board_ref + cursor pagination.
        topo_p1 = await session.call_tool(
            "eprjphys_board_topology",
            {"board_ref": board_ref, "view": "devices", "limit": 3},
        )
        assert topo_p1.is_error is False
        topo_sc = topo_p1.structured_content
        assert isinstance(topo_sc, dict)
        assert topo_sc["board_ref"] == board_ref
        if topo_sc.get("nextCursor"):
            topo_p2 = await session.call_tool(
                "eprjphys_board_topology",
                {
                    "board_ref": board_ref,
                    "view": "devices",
                    "limit": 3,
                    "cursor": topo_sc["nextCursor"],
                },
            )
            assert topo_p2.is_error is False
            assert topo_p2.structured_content["page"]["offset"] == 3  # type: ignore[index]

        # 7. power_resistance via board_ref on discovered physical 3V3 pads.
        res_probe = await session.call_tool(
            "eprjphys_power_resistance",
            {
                "board_ref": board_ref,
                "pairs": [{"from_pad": pad_a, "to_pad": pad_b}],
                "dx_mm": 0.25,
            },
        )
        assert res_probe.is_error is False
        res_sc = res_probe.structured_content
        assert isinstance(res_sc, dict)
        assert res_sc["board_ref"] == board_ref
        res_rows = res_sc["baseline"]["results"]
        assert res_rows[0]["status"] == "solved"
        assert res_rows[0]["resistance_mohm"] > 0.0

        # 8. signal_impedance: standalone calculator + board scan via board_ref with progress!
        calc_imp = await session.call_tool(
            "eprjphys_signal_impedance",
            {"calc_width_mm": 0.2, "stackup_preset": "JLC04161H-7628"},
            progress_callback=_make_progress_cb("signal_impedance_calc"),
        )
        assert calc_imp.is_error is False
        assert calc_imp.structured_content["calculator_mode"] == "calculate"  # type: ignore[index]

        scan_imp = await session.call_tool(
            "eprjphys_signal_impedance",
            {"board_ref": board_ref, "limit": 10},
            progress_callback=_make_progress_cb("signal_impedance_scan"),
        )
        assert scan_imp.is_error is False
        assert scan_imp.structured_content["board_ref"] == board_ref  # type: ignore[index]

        # 9. power_solve, power_triage, power_heatmap, and board_contrast with progress!
        solve_res = await session.call_tool(
            "eprjphys_power_solve",
            {
                "board_ref": board_ref,
                "intent_path": str(DEMO_INTENT),
                "net": "3V3",
                "dx_mm": 0.8,
            },
            progress_callback=_make_progress_cb("power_solve"),
        )
        assert solve_res.is_error is False
        solve_sc = solve_res.structured_content
        assert isinstance(solve_sc, dict)
        if solve_sc.get("truncated") is True:
            assert solve_sc["summary"]["board_ref"] == board_ref
            solve_art = await session.read_resource(solve_sc["resource_uri"])
            solve_doc = json.loads(solve_art.contents[0].text)  # type: ignore[union-attr]
            assert solve_doc["target_net"] == "3V3"
            assert solve_doc["board_ref"] == board_ref
        else:
            assert solve_sc["target_net"] == "3V3"
            assert solve_sc["board_ref"] == board_ref

        triage_res = await session.call_tool(
            "eprjphys_power_scan",
            {
                "board_ref": board_ref,
                "intent_path": str(DEMO_INTENT),
                "dx_mm": 0.8,
                "max_rails": 4,
            },
            progress_callback=_make_progress_cb("power_triage"),
        )
        assert triage_res.is_error is False
        assert triage_res.structured_content["scanned_count"] >= 1  # type: ignore[index]

        heatmap_file = tmp_path / "demo_heatmap.html"
        heatmap_res = await session.call_tool(
            "eprjphys_power_heatmap",
            {
                "board_ref": board_ref,
                "intent_path": str(DEMO_INTENT),
                "net": "3V3",
                "dx_mm": 1.0,
                "output_html": str(heatmap_file),
            },
        )
        assert heatmap_res.is_error is False
        assert heatmap_file.is_file()

        md_file = tmp_path / "contrast.md"
        contrast_res = await session.call_tool(
            "eprjphys_board_diff",
            {
                "before_board_ref": board_ref,
                "after_board_ref": board_ref,
                "intent_path": str(DEMO_INTENT),
                "dx_mm": 1.0,
                "max_rails": 2,
                "out_markdown": str(md_file),
            },
            progress_callback=_make_progress_cb("board_contrast"),
        )
        assert contrast_res.is_error is False
        assert contrast_res.structured_content["mode"] == "board_comparison"  # type: ignore[index]
        assert contrast_res.structured_content["regressed"] is False  # type: ignore[index]
        assert md_file.is_file()

    reported_tools = {entry[0] for entry in progress_events}
    assert {
        "signal_impedance_scan",
        "power_solve",
        "power_triage",
        "board_contrast",
    }.issubset(reported_tools)


@pytest.mark.integration
@pytest.mark.anyio
async def test_remaining_board_power_signal_studies_and_error_handling() -> None:
    @dataclass
    class FakeBoardEntry:
        board_token: str
        managed_board_path: str

    @dataclass
    class FakeBoardCache:
        entries: dict[str, FakeBoardEntry] = field(default_factory=dict)

        def latest(self, *, board_token: str | None = None, **_kw: Any) -> FakeBoardEntry | None:
            return self.entries.get(board_token or "")

    @dataclass
    class FakeBridge:
        board_cache: FakeBoardCache = field(default_factory=FakeBoardCache)

    bridge = FakeBridge()
    bridge.board_cache.entries["tok_demo_sync"] = FakeBoardEntry(
        board_token="tok_demo_sync",
        managed_board_path=str(DEMO_BOARD),
    )

    server = _build_server(bridge_server=bridge)
    async with open_client_session(server) as session:
        from _demo_board_helpers import find_usb_diff_pair

        usb_pair = find_usb_diff_pair()
        # Resolve via board_token on board_readiness!
        readiness = await session.call_tool(
            "eprjphys_board_readiness",
            {"board_token": "tok_demo_sync", "intent_path": str(DEMO_INTENT)},
        )
        assert readiness.is_error is False
        assert "board_ref" in readiness.structured_content, list(readiness.structured_content)
        board_ref = readiness.structured_content["board_ref"]  # type: ignore[index]
        assert isinstance(board_ref, str) and board_ref.startswith("c_")

        diff = await session.call_tool(
            "eprjphys_board_diff",
            {
                "before_board_token": "tok_demo_sync",
                "after_board_ref": board_ref,
                "max_rails": 1,
                "dx_mm": 1.0,
            },
        )
        assert not diff.is_error, diff.structured_content
        for args, required, absent in (
            ({"after_board_ref": board_ref}, "before_board_token", "after_board_token"),
            ({"before_board_ref": board_ref}, "after_board_ref", "after_board_token"),
        ):
            missing = await session.call_tool("eprjphys_board_diff", args)
            assert missing.is_error and missing.structured_content
            message = missing.structured_content["message"]
            assert required in message and absent not in message
        for old in ({"board_ref": board_ref}, {"board_token": "tok_demo_sync"}):
            invalid = await session.call_tool(
                "eprjphys_board_diff", {**old, "after_board_ref": board_ref}
            )
            assert invalid.is_error and invalid.structured_content
            assert invalid.structured_content["error_code"] == "INVALID_ARGUMENT"

        # Smoke-test remaining board / power / signal study tools with board_ref.
        study_calls: list[tuple[str, dict[str, Any]]] = [
            ("eprjphys_board_hazards", {"board_ref": board_ref}),
            (
                "eprjphys_power_pdn_target",
                {"board_ref": board_ref, "intent_path": str(DEMO_INTENT)},
            ),
            (
                "eprjphys_power_pdn_impedance",
                {"board_ref": board_ref, "intent_path": str(DEMO_INTENT)},
            ),
            (
                "eprjphys_power_margins",
                {"board_ref": board_ref, "intent_path": str(DEMO_INTENT)},
            ),
            (
                "eprjphys_power_crosstalk",
                {"board_ref": board_ref, "intent_path": str(DEMO_INTENT)},
            ),
            (
                "eprjphys_power_via_study",
                {
                    "board_ref": board_ref,
                    "intent_path": str(DEMO_INTENT),
                    "config": {"net": "3V3", "dx_mm": 1.0},
                },
            ),
            ("eprjphys_signal_coverage", {"board_ref": board_ref, "pixel_mm": 1.0}),
            (
                "eprjphys_signal_impedance_tolerance",
                {"board_ref": board_ref, "nets": list(usb_pair)},
            ),
            ("eprjphys_signal_waveform", {"board_ref": board_ref, "nets": [usb_pair[0]]}),
            ("eprjphys_signal_crosstalk", {"board_ref": board_ref}),
            ("eprjphys_signal_exposure", {"board_ref": board_ref}),
            (
                "eprjphys_signal_tradeoff",
                {"board_ref": board_ref, "config": {"pair": list(usb_pair)}},
            ),
            ("eprjphys_signal_netlist", {"board_ref": board_ref, "nets": [usb_pair[0]]}),
            (
                "eprjphys_signal_return_study",
                {
                    "board_ref": board_ref,
                    "intent_path": str(DEMO_INTENT),
                    "config": {"dx_mm": 1.5, "frequency_hz": 10_000_000.0},
                },
            ),
            (
                "eprjphys_signal_ground_noise",
                {"board_ref": board_ref, "intent_path": str(DEMO_INTENT), "identify_only": True},
            ),
        ]
        for tool_name, args in study_calls:
            res = await session.call_tool(tool_name, args)
            assert res.is_error is False, (
                f"{tool_name} failed unexpectedly: {res.structured_content}"
            )
            sc = res.structured_content
            assert isinstance(sc, dict)
            if sc.get("truncated") is True:
                assert sc["summary"]["board_ref"] == board_ref
                art_read = await session.read_resource(sc["resource_uri"])
                art_doc = json.loads(art_read.contents[0].text)  # type: ignore[union-attr]
                assert art_doc["board_ref"] == board_ref
            else:
                assert sc["board_ref"] == board_ref

        # Error cases: unknown board_ref -> HANDLE_NOT_FOUND; legacy page_ref -> INVALID_ARGUMENT.
        bad_ref = await session.call_tool(
            "eprjphys_board_validate",
            {"board_ref": "c_0000000000"},
        )
        assert bad_ref.is_error is True
        assert bad_ref.structured_content["error_code"] == "HANDLE_NOT_FOUND"  # type: ignore[index]

        legacy_page_ref = await session.call_tool(
            "eprjphys_board_pinout",
            {"board_ref": board_ref, "page_ref": "q_1234567890"},
        )
        assert legacy_page_ref.is_error is True
        assert legacy_page_ref.structured_content["error_code"] == "INVALID_ARGUMENT"  # type: ignore[index]


@pytest.mark.integration
@pytest.mark.anyio
async def test_plugin_layout_native_image_and_numeric_positions():
    import base64
    import struct

    async with open_client_session(_build_server()) as session:
        sanity = await session.call_tool("eprjphys_board_validate", {"board_path": str(DEMO_BOARD)})
        assert not sanity.is_error
        data = sanity.structured_content
        assert data and data["valid_parse"]
        ref = data["board_ref"]
        assert [block.type for block in sanity.content] == ["text", "image"]
        assert len(data["layout"]["rows"]) <= 40
        numeric = await session.call_tool(
            "eprjphys_board_validate", {"board_ref": ref, "include_image": False}
        )
        assert not numeric.is_error and len(numeric.content) == 1
        assert "layout" not in numeric.structured_content

        name = "eprjphys_board_inspect"
        focus = await session.call_tool(
            name, {"board_ref": ref, "view": "layout", "refs": ["USB1"]}
        )
        assert not focus.is_error, focus.content[0]
        assert [block.type for block in focus.content] == ["text", "image"]
        assert focus.content[1].mime_type == "image/png"
        png = base64.b64decode(focus.content[1].data, validate=True)
        assert png.startswith(b"\x89PNG\r\n\x1a\n")
        layout = focus.structured_content["layout"]
        assert json.loads(focus.content[0].text)["layout"] == layout
        assert struct.unpack(">II", png[16:24]) == tuple(layout["size_px"])
        assert layout["rows"][0][:4] == ["USB1", 4.5999, 11.43, -90.0]
        assert all(p[0] == "USB1" for p in layout["pins"])
        assert len(layout["pins"]) > 0
        assert layout["layer"] == "Top Layer"
        assert "data:image" not in focus.content[0].text

        bottom = await session.call_tool(
            name, {"board_ref": ref, "view": "layout", "refs": ["LDO1"], "nets": ["3V3"]}
        )
        assert not bottom.is_error, bottom.content[0]
        assert bottom.structured_content["layout"]["layer"] == "Bottom Layer"
        assert bottom.structured_content["layout"]["rows"][0][0] == "LDO1"
        for bad in ({"refs": ["unknown_ref"]}, {"bbox_mm": [3, 2, 1, 0]}):
            result = await session.call_tool(name, {"board_ref": ref, "view": "layout", **bad})
            assert result.is_error and len(result.content) == 1


@pytest.mark.integration
@pytest.mark.anyio
async def test_sanity_retains_numeric_result_if_preview_unavailable(monkeypatch):
    from eprjphys.mcp import board_image

    def no_browser(_options):
        raise ValueError("No browser installed")

    monkeypatch.setattr(board_image, "_snapshot", no_browser)
    async with open_client_session(_build_server()) as session:
        result = await session.call_tool("eprjphys_board_validate", {"board_path": str(DEMO_BOARD)})
        assert not result.is_error and result.structured_content["valid_parse"]
        assert result.structured_content["layout_unavailable"]
        assert [block.type for block in result.content] == ["text"]


@pytest.mark.integration
@pytest.mark.anyio
async def test_board_ampacity_and_layout_audit_mcp_cli_parity(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from eprjphys.cli.main import main as cli_main

    pcb_rev1 = tmp_path / "power_rev1.kicad_pcb"
    pcb_rev1.write_text(
        """(kicad_pcb (version 20240108) (generator "eprjphys_test")
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (36 "B.Fab" user)
    (37 "F.Fab" user)
    (44 "Edge.Cuts" user)
    (46 "B.CrtYd" user)
    (47 "F.CrtYd" user)
  )
  (net 0 "")
  (net 1 "VIN")
  (net 2 "GND")
  (gr_rect (start 0 0) (end 30 20) (stroke (width 0.1)) (layer "Edge.Cuts"))
  (footprint "Connector:Conn_01x02" (layer "F.Cu") (at 5 10)
    (property "Reference" "J1")
    (property "Value" "Conn_01x02")
    (fp_rect (start -2 -2) (end 2 4) (layer "F.Fab") (stroke (width 0.1)))
    (fp_rect (start -2.5 -2.5) (end 2.5 4.5) (layer "F.CrtYd") (stroke (width 0.05)))
    (pad "1" smd rect (at 0 0) (size 2.0 2.0) (layers "F.Cu") (net 1 "VIN"))
    (pad "2" smd rect (at 0 3) (size 2.0 2.0) (layers "F.Cu") (net 2 "GND"))
  )
  (footprint "Connector:Conn_01x02" (layer "F.Cu") (at 20 10)
    (property "Reference" "J2")
    (property "Value" "Conn_01x02")
    (fp_rect (start -2 -2) (end 2 4) (layer "F.Fab") (stroke (width 0.1)))
    (fp_rect (start -2.5 -2.5) (end 2.5 4.5) (layer "F.CrtYd") (stroke (width 0.05)))
    (pad "1" smd rect (at 0 0) (size 2.0 2.0) (layers "F.Cu") (net 1 "VIN"))
    (pad "2" smd rect (at 0 3) (size 2.0 2.0) (layers "F.Cu") (net 2 "GND"))
  )
  (segment (start 5 10) (end 20 10) (width 0.35) (layer "F.Cu") (net 1))
  (segment (start 5 13) (end 20 13) (width 2.0) (layer "F.Cu") (net 2))
)
""",
        encoding="utf-8",
        newline="\n",
    )
    pcb_rev2 = tmp_path / "power_rev2.kicad_pcb"
    pcb_rev2.write_text(
        pcb_rev1.read_text(encoding="utf-8").replace("(width 0.35)", "(width 2.0)"),
        encoding="utf-8",
        newline="\n",
    )

    assert (
        cli_main(
            [
                "board",
                "ampacity",
                str(pcb_rev1),
                "--path",
                "J1.1",
                "J2.1",
                "3.0",
                "--local-heating",
                "--strict",
            ]
        )
        == 1
    )
    cli_amp = json.loads(capsys.readouterr().out)

    assert (
        cli_main(
            [
                "board",
                "layout-audit",
                str(pcb_rev1),
                "--path",
                "J1.1",
                "J2.1",
                "3.0",
                "--trunk",
                "J1.1",
                "J2.1",
                "--copper-um",
                "35",
                "--local-heating",
            ]
        )
        == 0
    )
    cli_audit1 = json.loads(capsys.readouterr().out)
    base_json = tmp_path / "baseline_audit.json"
    base_json.write_text(json.dumps(cli_audit1), encoding="utf-8")

    server = _build_server()
    async with open_client_session(server) as session:
        # 1. MCP ampacity matches CLI ampacity & enforces strict exit_code=1 on undersized trace.
        amp_fail = await session.call_tool(
            "eprjphys_board_ampacity",
            {
                "board_path": str(pcb_rev1),
                "paths": [["J1.1", "J2.1", 3.0]],
                "local_heating": True,
                "strict": True,
            },
        )
        assert not amp_fail.is_error
        sc_fail = amp_fail.structured_content
        assert sc_fail["status"] == cli_amp["status"] == "fail"
        assert sc_fail["exit_code"] == 1
        assert sc_fail["passed"] is False
        assert sc_fail["board_sha256"] == cli_amp["board_sha256"]
        assert sc_fail["paths"][0]["width_mm"] == pytest.approx(cli_amp["paths"][0]["width_mm"])
        assert sc_fail["board_ref"].startswith("c_")

        # Passing board with explicit copper_um returns status="pass", exit_code=0.
        amp_pass = await session.call_tool(
            "eprjphys_board_ampacity",
            {
                "board_path": str(pcb_rev2),
                "paths": [["J1.1", "J2.1", 3.0]],
                "copper_um": 35.0,
                "strict": True,
            },
        )
        assert not amp_pass.is_error
        assert amp_pass.structured_content["status"] == "pass"
        assert amp_pass.structured_content["exit_code"] == 0
        assert amp_pass.structured_content["passed"] is True
        rev2_ref = amp_pass.structured_content["board_ref"]

        # 2. MCP layout_audit matches CLI layout-audit, supports baseline JSON & gate mode.
        aud1 = await session.call_tool(
            "eprjphys_board_layout_audit",
            {
                "board_ref": sc_fail["board_ref"],
                "paths": [["J1.1", "J2.1", 3.0]],
                "trunks": [["J1.1", "J2.1"]],
                "copper_um": 35.0,
                "local_heating": True,
            },
        )
        assert not aud1.is_error
        assert aud1.structured_content["schema"] == cli_audit1["schema"]
        assert aud1.structured_content["board_sha256"] == cli_audit1["board_sha256"]
        assert aud1.structured_content["metrics"] == cli_audit1["metrics"]

        aud2 = await session.call_tool(
            "eprjphys_board_layout_audit",
            {
                "board_ref": rev2_ref,
                "paths": [["J1.1", "J2.1", 3.0]],
                "trunks": [["J1.1", "J2.1"]],
                "copper_um": 35.0,
                "local_heating": True,
                "baseline": str(base_json),
            },
        )
        assert not aud2.is_error
        assert aud2.structured_content["comparison"]["decision"] == "prefer_candidate"
        assert aud2.structured_content["selection"]["recommended_index"] == 0

        # resolutions_path without gate=True is rejected cleanly at validation.
        bad_gate = await session.call_tool(
            "eprjphys_board_layout_audit",
            {
                "board_ref": rev2_ref,
                "resolutions_path": str(tmp_path / "review.json"),
            },
        )
        assert bad_gate.is_error
        assert bad_gate.structured_content["error_code"] == "INVALID_ARGUMENT"

        # gate=True produces structured layout-gate verdict.
        gated = await session.call_tool(
            "eprjphys_board_layout_audit",
            {
                "board_ref": rev2_ref,
                "paths": [["J1.1", "J2.1", 3.0]],
                "gate": True,
            },
        )
        assert not gated.is_error
        assert gated.structured_content["gate"]["schema"] == "eprjphys.layout-gate.v1"


@pytest.mark.integration
@pytest.mark.anyio
async def test_ampacity_and_layout_audit_parity_uppercase_sheet_and_project_dir(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CLI and MCP share identical behavior for uppercase .KICAD_SCH sheets and project dirs."""
    from eprjphys.cli.main import main as cli_main

    # Guardrail: CLI and MCP transport adapters must not import private helpers.
    forbidden_private_imports = {"_resolve_source_path", "_positive", "_sheet_ratings"}
    for rel in (
        "src/eprjphys/cli/ampacity.py",
        "src/eprjphys/cli/layout_audit.py",
        "src/eprjphys/mcp/routers/board.py",
    ):
        tree = ast.parse((REPO_ROOT / rel).read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                imported = {alias.name for alias in node.names}
                assert not (imported & forbidden_private_imports), (
                    f"Private helper imported in {rel}: {imported & forbidden_private_imports}"
                )

    proj_dir = tmp_path / "kicad_project"
    proj_dir.mkdir()
    pcb = proj_dir / "power.kicad_pcb"
    pcb.write_text(
        """(kicad_pcb (version 20240108) (generator pcbnew)
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (setup
    (stackup
      (layer "F.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 1" (type "core") (thickness 1.5))
      (layer "B.Cu" (type "copper") (thickness 0.035))
    )
  )
  (net 0 "")
  (net 1 "VIN")
  (net 2 "VOUT")
  (net 3 "GND")
  (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts") (width 0.1))
  (footprint "Package_TO_SOT_SMD:SOT-23-5" (layer "F.Cu") (at 8 10)
    (property "Reference" "U7")
    (property "Value" "LDO")
    (fp_rect (start -2 -2) (end 2 2) (layer "F.Fab") (stroke (width 0.1)))
    (fp_rect (start -2.5 -2.5) (end 2.5 2.5) (layer "F.CrtYd") (stroke (width 0.05)))
    (pad "1" smd rect (at -1 0) (size 1.0 1.0) (layers "F.Cu") (net 1 "VIN") (pinfunction "VIN"))
    (pad "2" smd rect (at 1 0) (size 1.0 1.0) (layers "F.Cu") (net 2 "VOUT") (pinfunction "VOUT"))
    (pad "3" smd rect (at 0 1.5) (size 1.0 1.0) (layers "F.Cu") (net 3 "GND") (pinfunction "GND"))
  )
  (footprint "Capacitor_SMD:C_0805" (layer "F.Cu") (at 20 10)
    (property "Reference" "C22")
    (property "Value" "10u")
    (fp_rect (start -1.5 -1) (end 1.5 1) (layer "F.Fab") (stroke (width 0.1)))
    (fp_rect (start -2 -1.5) (end 2 1.5) (layer "F.CrtYd") (stroke (width 0.05)))
    (pad "1" smd rect (at -1 0) (size 1.0 1.0) (layers "F.Cu") (net 2 "VOUT"))
    (pad "2" smd rect (at 1 0) (size 1.0 1.0) (layers "F.Cu") (net 3 "GND"))
  )
  (segment (start 9 10) (end 19 10) (width 0.25) (layer "F.Cu") (net 2))
  (segment (start 8 11.5) (end 21 11.5) (width 1.5) (layer "F.Cu") (net 3))
  (segment (start 21 11.5) (end 21 10) (width 1.5) (layer "F.Cu") (net 3))
)
""",
        encoding="utf-8",
        newline="\n",
    )
    (proj_dir / "power.kicad_pro").write_text(
        json.dumps({"board": {"design_settings": {"rules": {"min_clearance": 0.2}}}}),
        encoding="utf-8",
    )
    (proj_dir / "SUPPLY.KICAD_SCH").write_text(
        """(kicad_sch
  (lib_symbols (symbol "Power:Reg" (property "Description" "3A LDO regulator")))
  (symbol (lib_id "Power:Reg") (property "Reference" "U7") (property "Value" "LDO")))""",
        encoding="utf-8",
    )

    # 1. Project directory + uppercase .KICAD_SCH sheet: CLI ampacity
    cli_amp_rc = cli_main(
        [
            "board",
            "ampacity",
            str(proj_dir),
            "--sheet",
            "SUPPLY.KICAD_SCH",
            "--copper-um",
            "35",
            "--strict",
        ]
    )
    cli_amp = json.loads(capsys.readouterr().out)
    assert cli_amp_rc == 1
    assert cli_amp["status"] == "fail"
    assert cli_amp["stages"][0]["rating_a"] == pytest.approx(3.0)

    # 2. Project directory + uppercase .KICAD_SCH sheet: CLI layout-audit
    cli_aud_rc = cli_main(
        [
            "board",
            "layout-audit",
            str(proj_dir),
            "--sheet",
            "SUPPLY.KICAD_SCH",
            "--copper-um",
            "35",
            "--strict",
        ]
    )
    cli_aud = json.loads(capsys.readouterr().out)

    # 3. Invalid sheet suffix and traversal return structured INVALID_ARGUMENT errors on CLI
    for bad_sheet in ("../SUPPLY.KICAD_SCH", "notes.txt"):
        rc_amp = cli_main(["board", "ampacity", str(proj_dir), "--sheet", bad_sheet])
        err_amp = json.loads(capsys.readouterr().err)
        assert rc_amp != 0
        assert err_amp["error_code"] == "INVALID_ARGUMENT"
        assert "local .kicad_sch basename" in err_amp["error"]

        rc_aud = cli_main(["board", "layout-audit", str(proj_dir), "--sheet", bad_sheet])
        err_aud = json.loads(capsys.readouterr().err)
        assert rc_aud != 0
        assert err_aud["error_code"] == "INVALID_ARGUMENT"
        assert "local .kicad_sch basename" in err_aud["error"]

    # 4. Project directory with .kicad_pro but no .kicad_pcb returns FILE_NOT_FOUND on CLI
    orphan_dir = tmp_path / "orphan_kicad_proj"
    orphan_dir.mkdir()
    (orphan_dir / "missing.kicad_pro").write_text("{}", encoding="utf-8")
    rc_orphan_amp = cli_main(["board", "ampacity", str(orphan_dir)])
    err_orphan_amp = json.loads(capsys.readouterr().err)
    assert rc_orphan_amp != 0
    assert "No .kicad_pcb" in err_orphan_amp["error"]

    rc_orphan_aud = cli_main(["board", "layout-audit", str(orphan_dir)])
    err_orphan_aud = json.loads(capsys.readouterr().err)
    assert rc_orphan_aud != 0
    assert "No .kicad_pcb" in err_orphan_aud["error"]

    server = _build_server()
    async with open_client_session(server) as session:
        # 5. MCP ampacity matches CLI ampacity for project directory + uppercase .KICAD_SCH
        mcp_amp = await session.call_tool(
            "eprjphys_board_ampacity",
            {
                "board_path": str(proj_dir),
                "sheet": "SUPPLY.KICAD_SCH",
                "copper_um": 35.0,
                "strict": True,
            },
        )
        assert not mcp_amp.is_error
        sc_amp = mcp_amp.structured_content
        assert sc_amp["status"] == cli_amp["status"]
        assert sc_amp["exit_code"] == cli_amp_rc
        assert sc_amp["board_sha256"] == cli_amp["board_sha256"]
        assert sc_amp["stages"] == cli_amp["stages"]
        assert sc_amp["paths"] == cli_amp["paths"]

        # 6. MCP layout_audit matches CLI layout-audit for project directory + uppercase .KICAD_SCH
        mcp_aud = await session.call_tool(
            "eprjphys_board_layout_audit",
            {
                "board_path": str(proj_dir),
                "sheet": "SUPPLY.KICAD_SCH",
                "copper_um": 35.0,
                "strict": True,
            },
        )
        assert not mcp_aud.is_error
        sc_aud = mcp_aud.structured_content
        assert sc_aud["schema"] == cli_aud["schema"]
        assert sc_aud["status"] == cli_aud["status"]
        assert sc_aud["exit_code"] == cli_aud_rc
        assert sc_aud["board_sha256"] == cli_aud["board_sha256"]
        assert sc_aud["metrics"] == cli_aud["metrics"]
        assert sc_aud["ampacity"] == cli_aud["ampacity"]

        # 7. MCP rejects invalid sheet basenames identically to CLI
        for bad_sheet in ("../SUPPLY.KICAD_SCH", "notes.txt"):
            bad_amp = await session.call_tool(
                "eprjphys_board_ampacity",
                {"board_path": str(proj_dir), "sheet": bad_sheet},
            )
            assert bad_amp.is_error
            bad_aud = await session.call_tool(
                "eprjphys_board_layout_audit",
                {"board_path": str(proj_dir), "sheet": bad_sheet},
            )
            assert bad_aud.is_error

        # 8. MCP rejects orphan KiCad project directory identically to CLI
        bad_dir_amp = await session.call_tool(
            "eprjphys_board_ampacity",
            {"board_path": str(orphan_dir)},
        )
        assert bad_dir_amp.is_error
        bad_dir_aud = await session.call_tool(
            "eprjphys_board_layout_audit",
            {"board_path": str(orphan_dir)},
        )
        assert bad_dir_aud.is_error

        # 9. MCP preserves ARTIFACT_NOT_FOUND for unknown a_* candidate/baseline IDs
        missing_art = await session.call_tool(
            "eprjphys_board_layout_audit",
            {"board_path": str(proj_dir), "baseline": "a_missing_report_id"},
        )
        assert missing_art.is_error
        assert missing_art.structured_content["error_code"] == "ARTIFACT_NOT_FOUND"


@pytest.mark.integration
@pytest.mark.anyio
async def test_signal_waveform_defaults_no_spectrum_inline_and_preserves_explicit_spectrum() -> (
    None
):
    from eprjphys.mcp.middleware import MAX_INLINE_CHARS
    from eprjphys.services.signal_service import run_signal_waveform

    expected_mixed_s = {
        f"s{out}{stim}{1 + i // 2}{1 + j // 2}"
        for i, out in enumerate("dcdc")
        for j, stim in enumerate("dcdc")
    }
    expected_spectrum_keys = {"frequency_hz", "h", *expected_mixed_s}
    assert len(expected_spectrum_keys) == 18

    baseline = run_signal_waveform(DEMO_BOARD, config={"spectrum": True}, surface="mcp")
    baseline_lane = baseline["lanes"][0]

    async with open_client_session(_build_server()) as session:
        # 1. Default call (no config): omits spectrum, stays inline under MAX_INLINE_CHARS.
        default_res = await session.call_tool(
            "eprjphys_signal_waveform",
            {"board_path": str(DEMO_BOARD)},
        )
        assert default_res.is_error is False
        default_sc = default_res.structured_content
        assert isinstance(default_sc, dict)
        assert default_sc.get("truncated") is not True
        inline_text = default_res.content[0].text  # type: ignore[union-attr]
        assert len(inline_text) <= MAX_INLINE_CHARS
        assert len(default_sc["lanes"]) == len(baseline["lanes"]) >= 1
        lane = default_sc["lanes"][0]
        assert "spectrum" not in lane

        # Dense plot arrays are stripped in compact mode.
        for key in ("traces_mv", "high_mv", "low_mv"):
            assert key not in lane["eye"]
        for key in ("time_ps", "rho", "z_ohm", "step"):
            assert key not in lane["tdr"]
        for stage in ("before", "after"):
            for sub in ("pda", "statistical_eye"):
                assert "high_mv" not in lane["equalization"][stage][sub]
                assert "low_mv" not in lane["equalization"][stage][sub]

        # Scalar metrics, verdict, tests, warnings, mixed_mode, equalization summary,
        # and top-level aggregates are preserved.
        assert lane["verdict"] == baseline_lane["verdict"]
        assert lane["tests"] == baseline_lane["tests"]
        assert lane["warnings"] == baseline_lane["warnings"]
        assert lane["insertion_loss_db"] == pytest.approx(baseline_lane["insertion_loss_db"])
        assert lane["return_loss_db"] == pytest.approx(baseline_lane["return_loss_db"])
        assert lane["skew_ps"] == pytest.approx(baseline_lane["skew_ps"])
        assert lane["eye"]["height_mv"] == pytest.approx(baseline_lane["eye"]["height_mv"])
        assert lane["eye"]["width_ui"] == pytest.approx(baseline_lane["eye"]["width_ui"])
        assert lane["eye"]["width_ps"] == pytest.approx(baseline_lane["eye"]["width_ps"])
        assert lane["tdr"]["flight_ps"] == pytest.approx(baseline_lane["tdr"]["flight_ps"])
        assert lane["tdr"]["launch_ps"] == pytest.approx(baseline_lane["tdr"]["launch_ps"])
        assert lane["tdr"]["precursor_ratio"] == pytest.approx(
            baseline_lane["tdr"]["precursor_ratio"]
        )
        assert lane["mixed_mode"] == baseline_lane["mixed_mode"]
        assert lane["equalization"]["mode"] == baseline_lane["equalization"]["mode"]
        assert lane["equalization"]["after"]["height_mv"] == pytest.approx(
            baseline_lane["equalization"]["after"]["height_mv"]
        )
        for agg in (
            "max_lane_scd21_db",
            "max_lane_sdc21_db",
            "min_lane_sdd21_db",
            "max_lane_sdd11_db",
            "min_lane_pda_height_mv",
            "min_lane_pda_width_ui",
            "worst_lane_insertion_loss_db",
            "min_lane_eye_height_mv",
        ):
            assert default_sc[agg] == pytest.approx(baseline[agg])

        # 2. Explicit config={"spectrum": None} still defaults to spectrum=False and inline.
        none_res = await session.call_tool(
            "eprjphys_signal_waveform",
            {"board_path": str(DEMO_BOARD), "config": {"spectrum": None}},
        )
        assert none_res.is_error is False
        none_sc = none_res.structured_content
        assert isinstance(none_sc, dict)
        assert none_sc.get("truncated") is not True
        assert "spectrum" not in none_sc["lanes"][0]

        # 3. Explicit config={"spectrum": True} emits all 18 spectral arrays and matches baseline.
        spec_res = await session.call_tool(
            "eprjphys_signal_waveform",
            {"board_path": str(DEMO_BOARD), "config": {"spectrum": True}},
        )
        assert spec_res.is_error is False
        spec_sc = spec_res.structured_content
        assert isinstance(spec_sc, dict)
        assert spec_sc.get("truncated") is True
        art_read = await session.read_resource(spec_sc["resource_uri"])
        art_doc = json.loads(art_read.contents[0].text)  # type: ignore[union-attr]
        art_lane = art_doc["lanes"][0]
        assert set(art_lane["spectrum"].keys()) == expected_spectrum_keys
        assert art_lane["spectrum"] == baseline_lane["spectrum"]
        # Spilled artifact preserves uncompacted eye/tdr plot arrays.
        assert len(art_lane["eye"]["traces_mv"]) == len(baseline_lane["eye"]["traces_mv"])
        assert len(art_lane["tdr"]["time_ps"]) == len(baseline_lane["tdr"]["time_ps"])


@pytest.mark.integration
@pytest.mark.anyio
async def test_board_summary_preserved_after_hazards_and_signal_coverage() -> None:
    async with open_client_session(_build_server()) as session:
        val = await session.call_tool(
            "eprjphys_board_validate",
            {"board_path": str(DEMO_BOARD), "include_image": False},
        )
        assert not val.is_error
        board_ref = val.structured_content["board_ref"]

        summary_uri = f"eprjphys://boards/{board_ref}/summary"
        initial_res = await session.read_resource(summary_uri)
        initial_summary = json.loads(initial_res.contents[0].text)  # type: ignore[union-attr]
        for key in (
            "board_ref",
            "name",
            "source_eda",
            "stackup_preset",
            "counts",
            "copper_layers",
            "net_names_sample",
        ):
            assert key in initial_summary
        assert initial_summary["counts"]["pads"] > 0
        assert initial_summary["counts"]["nets"] > 0

        hazards = await session.call_tool("eprjphys_board_hazards", {"board_ref": board_ref})
        assert not hazards.is_error
        after_hazards_res = await session.read_resource(summary_uri)
        after_hazards = json.loads(after_hazards_res.contents[0].text)  # type: ignore[union-attr]
        assert after_hazards == initial_summary

        coverage = await session.call_tool("eprjphys_signal_coverage", {"board_ref": board_ref})
        assert not coverage.is_error
        after_coverage_res = await session.read_resource(summary_uri)
        after_coverage = json.loads(after_coverage_res.contents[0].text)  # type: ignore[union-attr]
        assert after_coverage == initial_summary


@pytest.mark.integration
@pytest.mark.anyio
async def test_board_ampacity_mcp_forwards_pulse_and_pulse_train_parameters(
    tmp_path,
) -> None:
    """eprjphys_board_ampacity validates and forwards all 6 pulse params + pulse-train fields."""
    pcb = tmp_path / "pulse_train.kicad_pcb"
    pcb.write_text(
        """(kicad_pcb (version 20240108) (generator "eprjphys_test")
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
  )
  (setup
    (stackup
      (layer "F.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 1" (type "core") (thickness 1.53) (material "FR4"))
      (layer "B.Cu" (type "copper") (thickness 0.035))
    )
  )
  (net 0 "")
  (net 1 "VBUS")
  (footprint "Test:Pad" (layer "F.Cu") (at 0 0)
    (property "Reference" "J1")
    (pad "1" smd rect (at 0 0) (size 2 2) (layers "F.Cu") (net 1 "VBUS"))
  )
  (footprint "Test:Pad" (layer "F.Cu") (at 16 0)
    (property "Reference" "J2")
    (pad "1" smd rect (at 0 0) (size 2 2) (layers "F.Cu") (net 1 "VBUS"))
  )
  (segment (start 0 0) (end 16 0) (width 0.5) (layer "F.Cu") (net 1))
)
""",
        encoding="utf-8",
    )

    server = _build_server()
    async with open_client_session(server) as session:
        # 1. Steady-state call with no pulse fields remains backward-compatible.
        steady = await session.call_tool(
            "eprjphys_board_ampacity",
            {
                "board_path": str(pcb),
                "paths": [["J1.1", "J2.1", 1.0]],
                "copper_um": 35.0,
            },
        )
        assert not steady.is_error
        assert steady.structured_content.get("pulse_screening") is None
        assert "pulse_heating" not in steady.structured_content["paths"][0]

        # 2. 30 A, 1 ms on, 10 ms period, 50-pulse train flags tg_exceeded at pulse 23.
        train_30a = await session.call_tool(
            "eprjphys_board_ampacity",
            {
                "board_path": str(pcb),
                "paths": [["J1.1", "J2.1", 5.0]],
                "copper_um": 35.0,
                "pulse_current_a": 30.0,
                "pulse_duration_s": 1.0e-3,
                "pulse_ambient_c": 25.0,
                "pulse_tg_c": 135.0,
                "pulse_coupled": True,
                "pulse_period_s": 10.0e-3,
                "pulse_count": 50,
            },
        )
        assert not train_30a.is_error
        sc30 = train_30a.structured_content
        assert sc30["pulse_screening"]["status"] == "fail"
        assert sc30["pulse_screening"]["worst_regime"] == "tg_exceeded"
        assert sc30["pulse_screening"]["inputs"]["pulse_period_s"] == pytest.approx(10.0e-3)
        assert sc30["pulse_screening"]["inputs"]["pulse_count"] == 50
        ph30 = sc30["paths"][0]["pulse_heating"]
        assert ph30["verdict"] == "fail"
        assert ph30["regime"] == "tg_exceeded"
        assert ph30["coupled_transient"]["pulse_to_tg"] == 23
        assert ph30["coupled_transient"]["peak_temp_c"] == pytest.approx(190.46, rel=0.02)
        assert 30.7 <= ph30["adiabatic"]["melt_complete_action_limit_a2s"] <= 34.4

        # 3. 20 A, 1 ms on, 10 ms period, 50-pulse train passes using coupled cooling.
        train_20a = await session.call_tool(
            "eprjphys_board_ampacity",
            {
                "board_path": str(pcb),
                "paths": [["J1.1", "J2.1", 5.0]],
                "copper_um": 35.0,
                "pulse_current_a": 20.0,
                "pulse_duration_s": 1.0e-3,
                "pulse_period_s": 10.0e-3,
                "pulse_count": 50,
                "pulse_coupled": True,
            },
        )
        assert not train_20a.is_error
        sc20 = train_20a.structured_content
        assert sc20["pulse_screening"]["status"] == "pass"
        assert sc20["pulse_screening"]["worst_regime"] == "safe"
        assert sc20["paths"][0]["pulse_heating"]["coupled_transient"]["peak_temp_c"] == pytest.approx(
            83.15, rel=0.02
        )

        # 4. Explicit pulse_i2t_a2s with pulse_coupled=False works end-to-end.
        i2t_res = await session.call_tool(
            "eprjphys_board_ampacity",
            {
                "board_path": str(pcb),
                "paths": [["J1.1", "J2.1", 1.0]],
                "copper_um": 35.0,
                "pulse_i2t_a2s": 0.2076,
                "pulse_coupled": False,
            },
        )
        assert not i2t_res.is_error
        assert i2t_res.structured_content["pulse_screening"]["status"] == "pass"
        assert "coupled_transient" not in i2t_res.structured_content["paths"][0]["pulse_heating"]

        # 5. Schema validation rejects conflicting or invalid pulse combinations.
        bad_both = await session.call_tool(
            "eprjphys_board_ampacity",
            {
                "board_path": str(pcb),
                "pulse_current_a": 20.0,
                "pulse_duration_s": 1.0e-3,
                "pulse_i2t_a2s": 0.4,
            },
        )
        assert bad_both.is_error

        bad_width = await session.call_tool(
            "eprjphys_board_ampacity",
            {
                "board_path": str(pcb),
                "pulse_current_a": 20.0,
                "pulse_duration_s": 12.0e-3,
                "pulse_period_s": 10.0e-3,
                "pulse_count": 5,
            },
        )
        assert bad_width.is_error
