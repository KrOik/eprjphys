"""Tests for MCP v2 dynamic toolset discovery, list_changed notifications, and Streamable HTTP."""

from __future__ import annotations

import json
import threading
from typing import Any

import anyio
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.client.subscriptions import listen
from mcp.server.subscriptions import ToolsListChanged
from mcp.shared.memory import create_client_server_memory_streams

from conftest import STANDARD_TOOL_NAMES, parse_call_tool_dict
from eprjphys.mcp import server as mcp_server
from eprjphys.mcp.stdio_tunnel import run_stdio_tunnel_async
from eprjphys.mcp.toolsets import (
    DYNAMIC_DISCOVERY_TOOL_NAMES,
    KIT_TOOLS_NAME,
)
from eprjphys.server.http_bridge import BridgeServer


class _AsyncLineStdin:
    """In-memory async line iterator matching `stdio_server(stdin=...)`."""

    def __init__(self, rx: Any) -> None:
        self._rx = rx

    def __aiter__(self) -> _AsyncLineStdin:
        return self

    async def __anext__(self) -> str:
        try:
            return str(await self._rx.receive())
        except anyio.EndOfStream:
            raise StopAsyncIteration from None


class _AsyncLineStdout:
    """In-memory async line writer matching `stdio_server(stdout=...)`."""

    def __init__(self, tx: Any) -> None:
        self._tx = tx

    async def write(self, data: str) -> int:
        for line in data.splitlines():
            if line.strip():
                await self._tx.send(line)
        return len(data)

    async def flush(self) -> None:
        return None


async def _drive_interactive_ndjson(
    server_coro_fn: Any,
    requests: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Feed JSON-RPC NDJSON requests interactively, awaiting each response before closing stdin."""
    in_tx, in_rx = anyio.create_memory_object_stream[str](64)
    out_tx, out_rx = anyio.create_memory_object_stream[str](64)
    stdin_pipe = _AsyncLineStdin(in_rx)
    stdout_pipe = _AsyncLineStdout(out_tx)
    frames: list[dict[str, Any]] = []

    async def _run_server() -> None:
        try:
            await server_coro_fn(stdin_pipe, stdout_pipe)
        finally:
            await out_tx.aclose()

    async with anyio.create_task_group() as tg:
        tg.start_soon(_run_server)
        for req in requests:
            await in_tx.send(json.dumps(req) + "\n")
            expected_id = req.get("id")
            if expected_id is not None:
                while True:
                    raw_line = await out_rx.receive()
                    parsed = json.loads(raw_line)
                    frames.append(parsed)
                    if parsed.get("id") == expected_id:
                        break
        await in_tx.aclose()
        async for trailing in out_rx:
            frames.append(json.loads(trailing))
    return frames


def test_initialize_declares_list_changed_and_updated_instructions() -> None:
    async def _check() -> None:
        app = mcp_server.create_mcp_server()
        async with create_client_server_memory_streams() as (c_streams, s_streams):
            c_read, c_write = c_streams
            s_read, s_write = s_streams
            init_opts = app.create_initialization_options()
            async with anyio.create_task_group() as tg:
                tg.start_soon(app.run, s_read, s_write, init_opts, True)
                try:
                    async with ClientSession(c_read, c_write) as session:
                        init = await session.initialize()
                        assert init.capabilities.tools is not None
                        assert init.capabilities.tools.list_changed is True
                        assert init.capabilities.resources is not None
                        assert init.capabilities.resources.list_changed is True
                        instr = init.instructions or ""
                        assert "eprjphys://artifacts/" in instr
                        assert "read-only" in instr and "authorized writer" in instr
                        assert "BEFORE DC" not in instr
                        assert "eprjphys_workbench_peers" not in instr
                        assert len(instr) < 500
                finally:
                    await c_write.aclose()
                    await s_write.aclose()

    anyio.run(_check)


def test_dynamic_toolsets_enable_session_isolation_and_stdio_list_changed() -> None:
    # 1. Verify NDJSON stdio `notifications/tools/list_changed` emission on toolset unlock & reset.
    requests: list[dict[str, Any]] = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "dyn-test", "version": "1.0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "eprjphys_patch_plan_route", "arguments": {}},
        },
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": KIT_TOOLS_NAME, "arguments": {}},
        },
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": KIT_TOOLS_NAME,
                "arguments": {"action": "enable", "toolsets": ["patch"]},
            },
        },
        {"jsonrpc": "2.0", "id": 6, "method": "tools/list", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "eprjphys_kit_tools", "arguments": {"action": "reset"}},
        },
        {"jsonrpc": "2.0", "id": 8, "method": "tools/list", "params": {}},
    ]

    frames = anyio.run(
        lambda: _drive_interactive_ndjson(
            lambda sin, sout: mcp_server.run_standalone_stdio_async(
                dynamic_toolsets=True,
                stdin=sin,  # type: ignore[arg-type]
                stdout=sout,  # type: ignore[arg-type]
            ),
            requests,
        )
    )
    notifications = [f for f in frames if f.get("method") == "notifications/tools/list_changed"]
    assert len(notifications) == 2  # once on enable, once on reset

    by_id = {f["id"]: f for f in frames if "id" in f}
    initial_names = {t["name"] for t in by_id[2]["result"]["tools"]}
    assert initial_names == set(DYNAMIC_DISCOVERY_TOOL_NAMES)
    assert "eprjphys_patch_plan_route" not in initial_names

    # Calling a non-enabled toolset tool fails cleanly with TOOLSET_NOT_ENABLED
    blocked_res = by_id[3]["result"]
    assert blocked_res["isError"] is True
    assert blocked_res["structuredContent"]["error_code"] == "TOOLSET_NOT_ENABLED"

    listed_ts = by_id[4]["result"]["structuredContent"]
    assert listed_ts["ok"] is True
    assert listed_ts["dynamic_toolsets"] is True
    patch_entry = next(item for item in listed_ts["toolsets"] if item["toolset"] == "patch")
    assert patch_entry["enabled"] is False

    enable_sc = by_id[5]["result"]["structuredContent"]
    assert enable_sc["ok"] is True
    assert enable_sc["newly_enabled"] == ["patch"]
    assert "patch" in enable_sc["enabled_toolsets"]
    assert enable_sc["list_changed_notified"] is True

    expanded_names = {t["name"] for t in by_id[6]["result"]["tools"]}
    assert "eprjphys_patch_plan_route" in expanded_names
    assert "eprjphys_patch_plan_length_match" in expanded_names
    assert len(expanded_names) > len(initial_names)

    after_reset_names = {t["name"] for t in by_id[8]["result"]["tools"]}
    assert after_reset_names == initial_names

    # 2. Verify per-connection session isolation across two concurrent sessions on one server.
    async def _check_isolation(modern: bool) -> None:
        app = mcp_server.create_mcp_server(dynamic_toolsets=True)
        init_opts = app.create_initialization_options()
        async with (
            create_client_server_memory_streams() as (c1, s1),
            create_client_server_memory_streams() as (c2, s2),
            anyio.create_task_group() as tg,
        ):
            tg.start_soon(app.run, s1[0], s1[1], init_opts, True)
            tg.start_soon(app.run, s2[0], s2[1], init_opts, True)
            try:
                async with (
                    ClientSession(c1[0], c1[1]) as sess1,
                    ClientSession(c2[0], c2[1]) as sess2,
                ):
                    if modern:
                        await sess1.discover()
                        await sess2.discover()
                    else:
                        await sess1.initialize()
                        await sess2.initialize()
                    en = await sess1.call_tool(
                        KIT_TOOLS_NAME,
                        {"action": "enable", "toolsets": ["power"]},
                    )
                    assert not en.is_error
                    t1 = {t.name for t in (await sess1.list_tools()).tools}
                    t2 = {t.name for t in (await sess2.list_tools()).tools}
                    assert "eprjphys_power_solve" in t1
                    assert "eprjphys_power_solve" not in t2
                    if modern:
                        with anyio.fail_after(5):
                            async with listen(sess1, tools_list_changed=True) as subscription:
                                reset = await sess1.call_tool(KIT_TOOLS_NAME, {"action": "reset"})
                                assert not reset.is_error
                                assert isinstance(await anext(subscription), ToolsListChanged)
            finally:
                await c1[1].aclose()
                await s1[1].aclose()
                await c2[1].aclose()
                await s2[1].aclose()

    anyio.run(_check_isolation, False)
    anyio.run(_check_isolation, True)


def test_stdio_tunnel_relays_requests_and_list_changed_to_bridge() -> None:
    srv = BridgeServer(("127.0.0.1", 0), quiet=True, dynamic_toolsets=True)
    port = int(srv.server_address[1])
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        requests: list[dict[str, Any]] = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "tunnel-test", "version": "1.0"},
                },
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": KIT_TOOLS_NAME,
                    "arguments": {"action": "enable", "toolsets": ["signal"]},
                },
            },
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}},
        ]

        frames = anyio.run(
            lambda: _drive_interactive_ndjson(
                lambda sin, sout: run_stdio_tunnel_async(
                    host="127.0.0.1",
                    port=port,
                    ensure_running=False,
                    dynamic_toolsets=True,
                    heartbeat_interval_s=0.0,
                    stdin=sin,  # type: ignore[arg-type]
                    stdout=sout,  # type: ignore[arg-type]
                ),
                requests,
            )
        )
        by_id = {f["id"]: f for f in frames if "id" in f}
        assert by_id[2]["result"]["structuredContent"]["newly_enabled"] == ["signal"]
        tunneled_names = {t["name"] for t in by_id[3]["result"]["tools"]}
        assert "eprjphys_signal_impedance" in tunneled_names
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)


def test_http_bridge_streamable_http_profiles_resources_and_peers_empty_hint() -> None:
    srv = BridgeServer(("127.0.0.1", 0), quiet=True)
    port = int(srv.server_address[1])
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        async def _exercise_http() -> None:
            # 1. Standard static Streamable HTTP profile and system/peers resources
            std_url = f"http://127.0.0.1:{port}/mcp/static"
            async with (
                streamable_http_client(std_url) as (r_std, w_std),
                ClientSession(r_std, w_std, validate_tool_results=True) as sess_std,
            ):
                await sess_std.initialize()
                std_tools = (await sess_std.list_tools()).tools
                assert {t.name for t in std_tools} == STANDARD_TOOL_NAMES

                peers_res = await sess_std.call_tool("eprjphys_workbench_peers", {})
                assert peers_res.is_error is False
                sc = parse_call_tool_dict(peers_res)
                assert sc["ok"] is True
                assert sc["peers"] == []
                assert sc["connection_status"] == "no_online_panel"
                assert "EprjPhys" in sc["next_step"]

                sys_res = await sess_std.read_resource("eprjphys://system/status")
                sys_doc = json.loads(getattr(sys_res.contents[0], "text", "{}"))
                assert sys_doc["abi_fingerprint"]
                assert sys_doc["tool_catalog_sha256"] == srv.mcp_host.tool_catalog_sha256

            # 2. Lightweight /mcp/pcb-probes Streamable HTTP profile (3 read-only probe tools)
            probes_url = f"http://127.0.0.1:{port}/mcp/pcb-probes"
            async with (
                streamable_http_client(probes_url) as (r_prb, w_prb),
                ClientSession(r_prb, w_prb, validate_tool_results=True) as sess_prb,
            ):
                await sess_prb.initialize()
                prb_names = {t.name for t in (await sess_prb.list_tools()).tools}
                assert prb_names == {
                    "eprjphys_board_inspect",
                    "eprjphys_board_pinout",
                    "eprjphys_power_resistance",
                }

        anyio.run(_exercise_http)
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)
