"""End-to-end in-memory `mcp.ClientSession` tests for Wave 2B domains (29 canonical tools).

Covers:
- `workbench` (12 tools)
- `vcs` (12 tools)
- `watermark` (2 tools)
- `kit` (3 tools)
- `engine` (1 tool)
- `telemetry` (2 tools)
- `unsafe` (2 tools)
"""

import ast
import contextvars
import io
import json
import pathlib
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import anyio
import mcp.types as types
import pytest
from mcp import ClientSession
from mcp.shared.memory import create_client_server_memory_streams

from eprjphys.core.telemetry import TelemetryTracker
from eprjphys.mcp.context import STANDARD_PROFILE, McpRuntimeContext
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.routers import (
    engine as engine_router_mod,
)
from eprjphys.mcp.routers import (
    kit as kit_router_mod,
)
from eprjphys.mcp.routers import (
    telemetry as telemetry_router_mod,
)
from eprjphys.mcp.routers import (
    unsafe as unsafe_router_mod,
)
from eprjphys.mcp.routers import (
    vcs as vcs_router_mod,
)
from eprjphys.mcp.routers import (
    watermark as watermark_router_mod,
)
from eprjphys.mcp.routers import (
    workbench as workbench_router_mod,
)
from eprjphys.mcp.toolsets import EprjPhysMcpServer, McpAppBuilder
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.services.kit_service import resolve_runtime_handles

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
MINI_2LAYER_EPRO2 = REPO_ROOT / "tests" / "fixtures" / "public" / "mini_2layer.epro2"
MINI_IDENTITY = {"project_uuid": "project1", "document_uuid": "pcb_mini2"}

EXPECTED_TOOLS: frozenset[str] = frozenset(
    {
        # workbench (12)
        "eprjphys_workbench_transaction",
        "eprjphys_workbench_drc",
        "eprjphys_workbench_peers",
        "eprjphys_workbench_current",
        "eprjphys_workbench_sync",
        "eprjphys_workbench_workspace",
        "eprjphys_workbench_zoom",
        "eprjphys_workbench_focus",
        "eprjphys_workbench_rules",
        "eprjphys_workbench_history",
        "eprjphys_workbench_apply_length_match",
        "eprjphys_workbench_apply_route",
        # vcs (12)
        "eprjphys_vcs_init",
        "eprjphys_vcs_branch",
        "eprjphys_vcs_tag",
        "eprjphys_vcs_checkout",
        "eprjphys_vcs_revert",
        "eprjphys_vcs_status",
        "eprjphys_vcs_commit",
        "eprjphys_vcs_log",
        "eprjphys_vcs_diff",
        "eprjphys_vcs_lock",
        "eprjphys_vcs_unlock",
        "eprjphys_vcs_locks",
        # watermark (2)
        "eprjphys_watermark_embed",
        "eprjphys_watermark_extract",
        # kit (4)
        "eprjphys_kit_doctor",
        "eprjphys_kit_artifact",
        "eprjphys_kit_benchmark",
        "eprjphys_kit_tools",
        # engine (1)
        "eprjphys_engine_metrics",
        # telemetry (2)
        "eprjphys_telemetry_summary",
        "eprjphys_telemetry_privacy",
        # unsafe (2)
        "eprjphys_unsafe_run_solver",
        "eprjphys_unsafe_check_eda_api",
    }
)

KICAD_REV1 = """(kicad_pcb (version 20240108) (generator "eprjphys_test")
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (net 0 "")
  (net 1 "VDD_3V3")
  (net 2 "GND")
  (gr_rect (start 0 0) (end 40 30) (stroke (width 0.1)) (layer "Edge.Cuts"))
  (footprint "Package_SO:SOIC-8" (layer "F.Cu") (at 10 15)
    (property "Reference" "U1")
    (property "Value" "BUCK_REG")
    (pad "1" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu") (net 1 "VDD_3V3"))
    (pad "2" smd rect (at 2 0) (size 1.2 1.2) (layers "F.Cu") (net 2 "GND"))
  )
  (footprint "Resistor_SMD:R_0603" (layer "F.Cu") (at 30 15)
    (property "Reference" "R1")
    (property "Value" "10k")
    (pad "1" smd rect (at 0 0) (size 1.0 1.0) (layers "F.Cu") (net 1 "VDD_3V3"))
    (pad "2" smd rect (at 2 0) (size 1.0 1.0) (layers "F.Cu") (net 2 "GND"))
  )
  (segment (start 10 15) (end 30 15) (width 1.0) (layer "F.Cu") (net 1))
  (segment (start 12 15) (end 32 15) (width 1.0) (layer "B.Cu") (net 2))
)
"""

KICAD_REV2 = KICAD_REV1.replace('(property "Value" "10k")', '(property "Value" "4.7k")').replace(
    "(width 1.0) (layer \"F.Cu\")",
    "(width 0.4) (layer \"F.Cu\")",
)


def _all_seven_routers() -> list[DomainRouter]:
    return [
        workbench_router_mod.router,
        vcs_router_mod.router,
        watermark_router_mod.router,
        kit_router_mod.router,
        engine_router_mod.router,
        telemetry_router_mod.router,
        unsafe_router_mod.router,
    ]


@asynccontextmanager
async def open_test_session(
    server: EprjPhysMcpServer,
    *,
    notifications: list[types.ServerNotification] | None = None,
) -> AsyncIterator[ClientSession]:
    """Connect an official `mcp.ClientSession` to `server` over in-memory AnyIO streams."""

    async def _on_message(msg: Any) -> None:
        if notifications is not None and isinstance(msg, types.ServerNotification):
            notifications.append(msg)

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
                    message_handler=_on_message,
                    validate_tool_results=True,
                ) as session:
                    await session.initialize()
                    yield session
            finally:
                await client_write.aclose()
                await server_write.aclose()


def test_cython_annotations_and_zero_singleton_rules() -> None:
    """Ensure all owned schemas, routers, and services obey Cython and zero-global rules."""
    schema_and_router_files = [
        REPO_ROOT / "src/eprjphys/mcp/schemas/workbench.py",
        REPO_ROOT / "src/eprjphys/mcp/schemas/vcs.py",
        REPO_ROOT / "src/eprjphys/mcp/schemas/kit.py",
        REPO_ROOT / "src/eprjphys/mcp/schemas/unsafe.py",
        REPO_ROOT / "src/eprjphys/mcp/routers/workbench.py",
        REPO_ROOT / "src/eprjphys/mcp/routers/vcs.py",
        REPO_ROOT / "src/eprjphys/mcp/routers/watermark.py",
        REPO_ROOT / "src/eprjphys/mcp/routers/kit.py",
        REPO_ROOT / "src/eprjphys/mcp/routers/engine.py",
        REPO_ROOT / "src/eprjphys/mcp/routers/telemetry.py",
        REPO_ROOT / "src/eprjphys/mcp/routers/unsafe.py",
    ]
    service_files = [
        REPO_ROOT / "src/eprjphys/services/workbench_service.py",
        REPO_ROOT / "src/eprjphys/services/vcs_service.py",
        REPO_ROOT / "src/eprjphys/services/kit_service.py",
        REPO_ROOT / "src/eprjphys/services/unsafe_service.py",
    ]

    for path in schema_and_router_files:
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(path))
        future_imports = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
            and node.module == "__future__"
            and any(alias.name == "annotations" for alias in node.names)
        ]
        assert not future_imports, f"Cython rule violated in {path}"

    forbidden_globals = ("_HANDLE_STORE", "_API_POLICY", "_EXECUTION_HISTORY", "_RESPONSE_STORE")
    for path in [*schema_and_router_files, *service_files]:
        src = path.read_text(encoding="utf-8")
        for banned in forbidden_globals:
            assert banned not in src, f"Forbidden legacy singleton {banned} referenced in {path}"


def test_tools_catalog_metadata_and_no_gate_leak() -> None:
    """Verify exact tool registrations, toolset assignments, lanes, and annotations."""
    routers = _all_seven_routers()
    assert len(workbench_router_mod.router.tools) == 12
    assert len(vcs_router_mod.router.tools) == 12
    assert len(watermark_router_mod.router.tools) == 2
    assert len(kit_router_mod.router.tools) == 4
    assert len(engine_router_mod.router.tools) == 1
    assert len(telemetry_router_mod.router.tools) == 2
    assert len(unsafe_router_mod.router.tools) == 2

    wb_names = {t.name for t in workbench_router_mod.router.tools}
    assert not any(n.startswith("eprjphys_ci_") for n in wb_names)

    runtime = McpRuntimeContext(
        profile=STANDARD_PROFILE,
        enable_unsafe=True,
        log_stream=io.StringIO(),
    )
    server = McpAppBuilder().include_routers(routers).build(runtime)
    registered_names = {t.name for t in server.catalog.all_tools}
    assert registered_names == EXPECTED_TOOLS
    assert len(registered_names) == len(EXPECTED_TOOLS)

    kit_tools_reg = server.catalog.get("eprjphys_kit_tools")
    assert kit_tools_reg is not None
    assert kit_tools_reg.meta.toolset == "core"
    assert kit_tools_reg.meta.lane == "normal"
    assert kit_tools_reg.meta.annotations.read_only_hint is False

    for unsafe_name in ("eprjphys_unsafe_run_solver", "eprjphys_unsafe_check_eda_api"):
        reg = server.catalog.get(unsafe_name)
        assert reg is not None
        assert reg.meta.unsafe is True
        check_only = unsafe_name == "eprjphys_unsafe_check_eda_api"
        assert reg.meta.lane == ("normal" if check_only else "write")
        assert reg.meta.annotations.read_only_hint is check_only
        assert reg.meta.annotations.destructive_hint is (not check_only)


@pytest.mark.anyio
async def test_unsafe_tools_hidden_by_default_and_policy_enforced() -> None:
    """Verify `unsafe` tools hide unless `enable_unsafe=True` and enforce `ApiInvokePolicy`."""
    safe_runtime = McpRuntimeContext(enable_unsafe=False, log_stream=io.StringIO())
    safe_app = McpAppBuilder().include_routers(_all_seven_routers()).build(safe_runtime)

    async with open_test_session(safe_app) as session:
        visible = {t.name for t in (await session.list_tools()).tools}
        assert visible == {name for name in EXPECTED_TOOLS if "_unsafe_" not in name}
        assert "eprjphys_unsafe_run_solver" not in visible
        assert "eprjphys_unsafe_check_eda_api" not in visible

        blocked = await session.call_tool(
            "eprjphys_unsafe_check_eda_api",
            {"api_path": "eda.sys_log.add"},
        )
        assert blocked.is_error is True
        assert blocked.structured_content["error_code"] == "UNSAFE_TOOLSET_DISABLED"  # type: ignore[index]

    unsafe_runtime = McpRuntimeContext(enable_unsafe=True, log_stream=io.StringIO())
    unsafe_app = McpAppBuilder().include_routers(_all_seven_routers()).build(unsafe_runtime)

    async with open_test_session(unsafe_app) as session:
        visible_unsafe = {t.name for t in (await session.list_tools()).tools}
        assert visible_unsafe == EXPECTED_TOOLS

        # Allowed metadata-only modify call passes ApiInvokePolicy.
        allowed_res = await session.call_tool(
            "eprjphys_unsafe_check_eda_api",
            {
                "api_path": "eda.pcb_primitivecomponent.modify",
                "kwargs": {"designator": "R1", "comment": "10k_1%"},
            },
        )
        assert allowed_res.is_error is False
        assert allowed_res.structured_content["policy_allowed"] is True  # type: ignore[index]

        # Protected copper primitive creation is blocked by ApiInvokePolicy.
        denied_copper = await session.call_tool(
            "eprjphys_unsafe_check_eda_api",
            {"api_path": "eda.pcb_primitivevia.create", "kwargs": {"net": "GND"}},
        )
        assert denied_copper.is_error is True
        assert denied_copper.structured_content["error_code"] == "PROTECTED_COPPER_API"  # type: ignore[index]
        assert (
            denied_copper.structured_content["details"]["recommended_tool"]  # type: ignore[index]
            == "eprjphys_patch_propose"
        )

        # Geometry coordinate mutation inside a modify call is blocked by ApiInvokePolicy.
        denied_geom = await session.call_tool(
            "eprjphys_unsafe_check_eda_api",
            {
                "api_path": "eda.pcb_primitivecomponent.modify",
                "kwargs": {"designator": "U1", "x": 15.0, "y": 20.0},
            },
        )
        assert denied_geom.is_error is True
        assert denied_geom.structured_content["error_code"] == "PROTECTED_GEOMETRY_MUTATION"  # type: ignore[index]

        # Valid unsafe_kernel solver invocation succeeds.
        kernel_res = await session.call_tool(
            "eprjphys_unsafe_run_solver",
            {
                "plugin_id": "thermal_25d",
                "action": "solve_thermal_25d",
                "payload": {
                    "layers": [
                        {
                            "name": "TopLayer",
                            "copper_thickness_m": 3.5e-5,
                            "copper_fill": 0.5,
                        }
                    ],
                    "x_coords_mm": [0.0, 1.0],
                    "y_coords_mm": [0.0, 1.0],
                    "dx_mm": 1.0,
                },
            },
        )
        assert kernel_res.is_error is False
        assert kernel_res.structured_content["plugin_id"] == "thermal_25d"  # type: ignore[index]


@pytest.mark.anyio
async def test_vcs_and_watermark_end_to_end(tmp_path: pathlib.Path) -> None:
    """Verify VCS commit, lock, locks, unlock, log and diff plus watermark roundtrip."""
    repo_dir = tmp_path / "hw_repo"
    repo_dir.mkdir()
    board_file = repo_dir / "board.kicad_pcb"
    board_file.write_text(KICAD_REV1, encoding="utf-8", newline="\n")

    runtime = McpRuntimeContext(log_stream=io.StringIO())
    app = McpAppBuilder().include_routers(_all_seven_routers()).build(runtime)

    async with open_test_session(app) as session:
        # 1. Overview before repo init.
        ov0 = await session.call_tool(
            "eprjphys_vcs_status",
            {"repo_root": str(repo_dir)},
        )
        assert ov0.is_error is False
        assert ov0.structured_content["initialized"] is False  # type: ignore[index]

        # 2. First snapshot with auto_init=True.
        snap1 = await session.call_tool(
            "eprjphys_vcs_commit",
            {
                "repo_root": str(repo_dir),
                "board_path": str(board_file),
                "message": "rev1: baseline buck layout",
                "author": "alice",
                "auto_init": True,
            },
        )
        assert snap1.is_error is False
        c1 = snap1.structured_content
        assert isinstance(c1, dict)
        commit1_id = str(c1["commit_id"])
        board_ref1 = str(c1["board_ref"])
        assert board_ref1.startswith("c_")

        # 3. Claim exclusive SVN-style lock as agent-a.
        claim_res = await session.call_tool(
            "eprjphys_vcs_lock",
            {
                "repo_root": str(repo_dir),
                "target": "board.kicad_pcb",
                "owner": "agent-a",
                "reason": "adjust R1 value and trace width",
                "ttl_seconds": 1800,
            },
        )
        assert claim_res.is_error is False
        lock_id = str(claim_res.structured_content["lock"]["lock_id"])  # type: ignore[index]

        # Competing claim from agent-b fails with VCS_LOCK_CONFLICT.
        conflict_res = await session.call_tool(
            "eprjphys_vcs_lock",
            {
                "repo_root": str(repo_dir),
                "target": "board.kicad_pcb",
                "owner": "agent-b",
            },
        )
        assert conflict_res.is_error is True
        assert conflict_res.structured_content["error_code"] == "VCS_LOCK_CONFLICT"  # type: ignore[index]

        # 4. List active lock holders.
        holders_res = await session.call_tool(
            "eprjphys_vcs_locks",
            {"repo_root": str(repo_dir)},
        )
        assert holders_res.is_error is False
        assert holders_res.structured_content["count"] == 1  # type: ignore[index]
        assert holders_res.structured_content["locks"][0]["owner"] == "agent-a"  # type: ignore[index]

        # 5. Edit board and commit rev2 with lock_token.
        board_file.write_text(KICAD_REV2, encoding="utf-8", newline="\n")
        snap2 = await session.call_tool(
            "eprjphys_vcs_commit",
            {
                "repo_root": str(repo_dir),
                "board_path": str(board_file),
                "message": "rev2: retune R1 and narrow VDD_3V3 trace",
                "author": "agent-a",
                "owner": "agent-a",
                "lock_token": lock_id,
                "require_lock": True,
            },
        )
        assert snap2.is_error is False
        commit2_id = str(snap2.structured_content["commit_id"])  # type: ignore[index]
        assert commit2_id != commit1_id

        # 6. Vacate lock by lock_id alone.
        vacate_res = await session.call_tool(
            "eprjphys_vcs_unlock",
            {
                "repo_root": str(repo_dir),
                "owner": "agent-a",
                "lock_id": lock_id,
            },
        )
        assert vacate_res.is_error is False
        assert vacate_res.structured_content["released"] is True  # type: ignore[index]

        holders_after = await session.call_tool(
            "eprjphys_vcs_locks",
            {"repo_root": str(repo_dir)},
        )
        assert holders_after.structured_content["count"] == 0  # type: ignore[index]

        # 7. Timeline & semantic divergence between rev1 and rev2.
        tl_res = await session.call_tool(
            "eprjphys_vcs_log",
            {"repo_root": str(repo_dir), "limit": 1},
        )
        assert tl_res.is_error is False
        assert tl_res.structured_content["total_returned"] == 1  # type: ignore[index]
        next_cur = tl_res.structured_content.get("nextCursor")  # type: ignore[union-attr]
        assert isinstance(next_cur, str) and next_cur

        tl_page2 = await session.call_tool(
            "eprjphys_vcs_log",
            {"repo_root": str(repo_dir), "limit": 1, "cursor": next_cur},
        )
        assert tl_page2.is_error is False
        assert tl_page2.structured_content["commits"][0]["commit_id"] == commit1_id  # type: ignore[index]

        div_res = await session.call_tool(
            "eprjphys_vcs_diff",
            {
                "repo_root": str(repo_dir),
                "base": commit1_id,
                "head": commit2_id,
            },
        )
        assert div_res.is_error is False
        assert div_res.structured_content["ok"] is True  # type: ignore[index]

        # 8. Watermark embed + blind extract roundtrip.
        embed_res = await session.call_tool(
            "eprjphys_watermark_embed",
            {
                "text": "EprjPhys Signoff Summary: PASS (0 blocking findings)",
                "surface": "mcp",
                "mode": "unicode_zw",
                "channel": "qa-test",
            },
        )
        assert embed_res.is_error is False
        wm_text = str(embed_res.structured_content["watermarked_text"])  # type: ignore[index]

        extract_res = await session.call_tool(
            "eprjphys_watermark_extract",
            {"text": wm_text},
        )
        assert extract_res.is_error is False
        assert extract_res.structured_content["found"] is True  # type: ignore[index]
        assert extract_res.structured_content["verified"] is True  # type: ignore[index]
        assert extract_res.structured_content["detail"]["surface"] == "mcp"  # type: ignore[index]


@pytest.mark.anyio
async def test_kit_preflight_kit_tools_engine_metrics_and_telemetry(
    tmp_path: pathlib.Path,
) -> None:
    """Verify `kit_preflight`, `kit_calibrate`, `kit_tools`, `engine_metrics`, and `telemetry`."""
    telemetry = TelemetryTracker(base_dir=tmp_path / "telemetry_home")
    runtime = McpRuntimeContext(
        profile=STANDARD_PROFILE,
        enable_unsafe=False,
        dynamic_toolsets=True,
        telemetry_tracker=telemetry,
        log_stream=io.StringIO(),
    )
    app = McpAppBuilder().include_routers(_all_seven_routers()).build(runtime)
    notifications: list[types.ServerNotification] = []

    async with open_test_session(app, notifications=notifications) as session:
        # Initially only core + discovery tools are visible.
        init_tools = {t.name for t in (await session.list_tools()).tools}
        assert "eprjphys_kit_doctor" in init_tools
        assert "eprjphys_kit_artifact" in init_tools
        assert "eprjphys_kit_tools" in init_tools
        assert "eprjphys_workbench_peers" in init_tools
        assert "eprjphys_vcs_commit" not in init_tools
        assert "eprjphys_engine_metrics" not in init_tools

        preflight = await session.call_tool("eprjphys_kit_doctor", {})
        assert preflight.is_error is False
        assert preflight.structured_content["packages"]["numpy"] is True  # type: ignore[index]

        # Inspect domains via kit_tools.
        listed = await session.call_tool("eprjphys_kit_tools", {"action": "list"})
        assert listed.is_error is False
        assert listed.structured_content is not None
        available = {entry["toolset"] for entry in listed.structured_content["toolsets"]}
        assert "vcs" in available
        assert "unsafe" not in available
        assert "power" not in available  # This server only registered a subset of routers.

        # Enable vcs, kit, engine, telemetry toolsets via kit_tools.
        enabled = await session.call_tool(
            "eprjphys_kit_tools",
            {
                "action": "enable",
                "toolsets": ["vcs", "kit", "engine", "telemetry"],
            },
        )
        assert enabled.is_error is False
        assert enabled.structured_content["list_changed_notified"] is True  # type: ignore[index]
        await anyio.sleep(0.02)
        assert any(n.method == "notifications/tools/list_changed" for n in notifications)

        unlocked_tools = {t.name for t in (await session.list_tools()).tools}
        assert "eprjphys_vcs_commit" in unlocked_tools
        assert "eprjphys_kit_benchmark" in unlocked_tools
        assert "eprjphys_engine_metrics" in unlocked_tools
        assert "eprjphys_telemetry_summary" in unlocked_tools

        cal_res = await session.call_tool("eprjphys_kit_benchmark", {})
        assert cal_res.is_error is False
        assert cal_res.structured_content["ok"] is True  # type: ignore[index]

        metrics_res = await session.call_tool("eprjphys_engine_metrics", {"limit": 10})
        assert metrics_res.is_error is False
        m_doc = metrics_res.structured_content
        assert isinstance(m_doc, dict)
        assert str(m_doc["abi_fingerprint"]).startswith("abi1-")
        assert m_doc["metrics"]["total_calls"] >= 3
        assert "artifact_count" in m_doc["artifact_store"]

        telem_sum = await session.call_tool("eprjphys_telemetry_summary", {})
        assert telem_sum.is_error is False
        assert telem_sum.structured_content["ok"] is True  # type: ignore[index]

        telem_priv = await session.call_tool(
            "eprjphys_telemetry_privacy",
            {"enabled": False, "provider": "none"},
        )
        assert telem_priv.is_error is False
        assert telem_priv.structured_content["updated"] is True  # type: ignore[index]

        # Disable vcs and then reset toolsets via kit_tools.
        notifications.clear()
        dis_res = await session.call_tool(
            "eprjphys_kit_tools",
            {"action": "disable", "toolsets": ["vcs"]},
        )
        assert dis_res.is_error is False
        assert "vcs" in dis_res.structured_content["newly_disabled"]  # type: ignore[index]
        await anyio.sleep(0.02)
        assert any(n.method == "notifications/tools/list_changed" for n in notifications)
        assert "eprjphys_vcs_commit" not in {
            t.name for t in (await session.list_tools()).tools
        }

        reset_res = await session.call_tool("eprjphys_kit_tools", {"action": "reset"})
        assert reset_res.is_error is False
        assert reset_res.structured_content["enabled_toolsets"] == ["core"]  # type: ignore[index]


@pytest.mark.anyio
async def test_workbench_peers_mirror_handle_minting_and_live_panel(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify `workbench_peers`, `workbench_mirror` handles, `savepoint`, and live panel."""
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "private_ws"))
    monkeypatch.setenv("EPRJPHYS_LOCAL_VAULT_KEY_PATH", str(tmp_path / "vault.key"))

    bridge = create_bridge_server(port=0, quiet=True)
    try:
        runtime = McpRuntimeContext(
            profile=STANDARD_PROFILE,
            bridge_server=bridge,
            log_stream=io.StringIO(),
        )
        app = McpAppBuilder().include_routers(_all_seven_routers()).build(runtime)

        async with open_test_session(app) as session:
            # 1. Peers with no online panel reports `no_online_panel`.
            peers0 = await session.call_tool("eprjphys_workbench_peers", {})
            assert peers0.is_error is False
            assert peers0.structured_content["peers"] == []  # type: ignore[index]
            assert peers0.structured_content["connection_status"] == "no_online_panel"  # type: ignore[index]

            # 2. Mirror local `.epro2` export -> mints `board_ref` (`c_*`) into runtime.handles!
            mirror_res = await session.call_tool(
                "eprjphys_workbench_sync",
                {
                    "gateway_export": str(MINI_2LAYER_EPRO2),
                    "response_detail": "standard",
                    **MINI_IDENTITY,
                },
            )
            assert mirror_res.is_error is False
            m_data = mirror_res.structured_content
            assert isinstance(m_data, dict)
            board_ref = str(m_data["board_ref"])
            board_token = str(m_data["board_token"])
            repo_root = str(m_data["repo_root"])
            assert board_ref.startswith("c_")

            # Confirm handle was registered in runtime.handles and board summary resource cached.
            handles = resolve_runtime_handles(runtime)
            rec = handles.resolve(board_ref, expected_prefix="c")
            assert pathlib.Path(rec.payload["board_path"]).is_file()

            board_res = await session.read_resource(f"eprjphys://boards/{board_ref}/summary")
            board_summary = json.loads(board_res.contents[0].text)  # type: ignore[union-attr]
            assert board_summary["board_ref"] == board_ref

            # 3. Directory, activity, thresholds, and vcs_commit consuming `board_ref`!
            dir_res = await session.call_tool(
                "eprjphys_workbench_workspace",
                {"board_token": board_token},
            )
            assert dir_res.is_error is False
            assert dir_res.structured_content["board_ref"] == board_ref  # type: ignore[index]

            act_res = await session.call_tool(
                "eprjphys_workbench_history",
                {"board_token": board_token, "limit": 5},
            )
            assert act_res.is_error is False
            assert act_res.structured_content["scope"] == "cached_board"  # type: ignore[index]

            thresh_res = await session.call_tool(
                "eprjphys_workbench_rules",
                {"repo_root": repo_root},
            )
            assert thresh_res.is_error is False
            assert "manifest" in thresh_res.structured_content  # type: ignore[operator]

            save_res = await session.call_tool(
                "eprjphys_workbench_transaction",
                {
                    "board_ref": board_ref,
                    "repo_root": repo_root,
                    "expected_head": "unborn",
                    "message": "checkpoint 1 from MCP v2 mirror handle",
                },
            )
            assert save_res.is_error is False
            assert save_res.structured_content["ok"] is True  # type: ignore[index]
            assert save_res.structured_content["created"] is True  # type: ignore[index]

            # 4. Simulate live JLC EDA panel peer answering `workbench_zoom` via PanelMailbox.
            peer_data = {
                **MINI_IDENTITY,
                "board_token": board_token,
            }
            peer_obj, _ = bridge.lease_manager.register_peer(
                "panel-tab-1",
                document_uuid=MINI_IDENTITY["document_uuid"],
                document_type="pcb",
                is_ready=True,
            )
            bridge.panel_mailbox.poll(peer_obj, peer_data)

            peers1 = await session.call_tool("eprjphys_workbench_peers", {})
            assert len(peers1.structured_content["peers"]) == 1  # type: ignore[index]

            stop_responder = threading.Event()

            def _panel_responder() -> None:
                while not stop_responder.is_set():
                    cmd = bridge.panel_mailbox.poll(peer_obj, peer_data)
                    if cmd is not None:
                        bridge.panel_mailbox.poll(
                            peer_obj,
                            {
                                **peer_data,
                                "workbench_result": {
                                    **MINI_IDENTITY,
                                    "id": cmd["id"],
                                    "ok": True,
                                    "zoomed": [cmd["x_mm"], cmd["y_mm"]],
                                },
                            },
                        )
                        return
                    stop_responder.wait(0.01)

            responder_ctx = contextvars.copy_context()
            worker = threading.Thread(
                target=responder_ctx.run,
                args=(_panel_responder,),
                daemon=True,
            )
            worker.start()
            try:
                zoom_res = await session.call_tool(
                    "eprjphys_workbench_zoom",
                    {
                        "target_client_id": "panel-tab-1",
                        "target_document_uuid": MINI_IDENTITY["document_uuid"],
                        "x_mm": 12.5,
                        "y_mm": 8.25,
                    },
                )
                assert zoom_res.is_error is False
                assert zoom_res.structured_content["zoomed"] == [12.5, 8.25]  # type: ignore[index]
            finally:
                stop_responder.set()
                worker.join(timeout=2.0)
    finally:
        bridge.server_close()


@pytest.mark.anyio
async def test_mcp_vcs_error_wrapping_and_blank_input_validation(
    tmp_path: pathlib.Path,
) -> None:
    """Regression: router VcsError wrapping preserves details/retry_safe and schemas reject blanks."""
    repo_dir = tmp_path / "err_repo"
    repo_dir.mkdir()
    board_file = repo_dir / "board.kicad_pcb"
    board_file.write_text(KICAD_REV1, encoding="utf-8", newline="\n")

    runtime = McpRuntimeContext(log_stream=io.StringIO())
    app = McpAppBuilder().include_routers(_all_seven_routers()).build(runtime)

    async with open_test_session(app) as session:
        # Blank strings rejected at schema layer
        for tool_name, args in (
            (
                "eprjphys_vcs_commit",
                {"repo_root": str(repo_dir), "board_path": str(board_file), "message": "   "},
            ),
            ("eprjphys_vcs_log", {"repo_root": str(repo_dir), "ref": "   "}),
            ("eprjphys_vcs_diff", {"repo_root": str(repo_dir), "base": "   ", "head": "HEAD"}),
            (
                "eprjphys_vcs_lock",
                {"repo_root": str(repo_dir), "target": "   ", "owner": "alice"},
            ),
        ):
            res = await session.call_tool(tool_name, args)
            assert res.is_error is True, (tool_name, args)
            assert res.structured_content["error_code"] == "INVALID_ARGUMENT"  # type: ignore[index]

        # Initialize & commit once, then verify VcsError wrapping on branch/tag/checkout
        init_res = await session.call_tool("eprjphys_vcs_init", {"repo_root": str(repo_dir)})
        assert init_res.is_error is False
        c_res = await session.call_tool(
            "eprjphys_vcs_commit",
            {"repo_root": str(repo_dir), "board_path": str(board_file), "message": "v1"},
        )
        assert c_res.is_error is False

        # Tag gate failure preserves error_code, details.missing_checks, and retry_safe=False
        tag_fail = await session.call_tool(
            "eprjphys_vcs_tag",
            {
                "repo_root": str(repo_dir),
                "action": "create",
                "name": "v1.0.0",
                "require_checks": True,
                "required_checks": ["ci/pr-fast"],
            },
        )
        assert tag_fail.is_error is True
        assert tag_fail.structured_content["error_code"] == "VCS_TAG_GATE_FAILED"  # type: ignore[index]
        assert tag_fail.structured_content["retry_safe"] is False  # type: ignore[index]
        assert "ci/pr-fast" in tag_fail.structured_content["details"]["missing_checks"]  # type: ignore[index]

        # Missing ref on checkout preserves error_code, details.ref, and retry_safe=False
        co_fail = await session.call_tool(
            "eprjphys_vcs_checkout",
            {"repo_root": str(repo_dir), "ref": "no-such-ref", "output_path": "copy.kicad_pcb"},
        )
        assert co_fail.is_error is True
        assert co_fail.structured_content["error_code"] == "VCS_REF_NOT_FOUND"  # type: ignore[index]
        assert co_fail.structured_content["retry_safe"] is False  # type: ignore[index]
        assert co_fail.structured_content["details"]["ref"] == "no-such-ref"  # type: ignore[index]

        # Deleting current branch preserves error_code and retry_safe=False
        del_fail = await session.call_tool(
            "eprjphys_vcs_branch",
            {"repo_root": str(repo_dir), "action": "delete", "name": "main"},
        )
        assert del_fail.is_error is True
        assert del_fail.structured_content["error_code"] == "VCS_CANNOT_DELETE_CURRENT_BRANCH"  # type: ignore[index]
        assert del_fail.structured_content["retry_safe"] is False  # type: ignore[index]

