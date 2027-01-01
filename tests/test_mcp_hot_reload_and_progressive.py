"""Fixed MCP discovery over stdio and Streamable HTTP."""

from __future__ import annotations

import json
import threading
from typing import Any

import anyio
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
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


@pytest.mark.integration
def test_initialize_declares_fixed_catalog_and_updated_instructions() -> None:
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
                        assert init.capabilities.tools.list_changed is False
                        assert init.capabilities.resources is not None
                        assert init.capabilities.resources.list_changed is True
                        from eprjphys.report.provenance_copy import NON_CERTIFICATION_DISCLAIMER_EN

                        instr = init.instructions or ""
                        assert "eprjphys://artifacts/" in instr
                        assert "read-only" in instr and "authorized writer" in instr
                        assert "BEFORE DC" not in instr
                        assert "eprjphys_workbench_peers" not in instr
                        assert NON_CERTIFICATION_DISCLAIMER_EN in instr
                        core_instr = instr.replace(NON_CERTIFICATION_DISCLAIMER_EN, "").strip()
                        assert len(core_instr) < 500
                        assert len(instr) < 620
                finally:
                    await c_write.aclose()
                    await s_write.aclose()

    anyio.run(_check)


def test_fixed_catalog_rejects_obsolete_actions_on_stdio() -> None:
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        *[
            {
                "jsonrpc": "2.0",
                "id": i,
                "method": "tools/call",
                "params": {"name": KIT_TOOLS_NAME, "arguments": {"action": action}},
            }
            for i, action in enumerate(("enable", "disable", "reset"), 3)
        ],
        {"jsonrpc": "2.0", "id": 6, "method": "tools/list", "params": {}},
    ]
    frames = anyio.run(
        lambda: _drive_interactive_ndjson(
            lambda sin, sout: mcp_server.run_standalone_stdio_async(
                dynamic_toolsets=True, stdin=sin, stdout=sout
            ),
            requests,
        )
    )
    by_id = {f["id"]: f["result"] for f in frames if "id" in f}
    assert by_id[2] == by_id[6]
    assert {t["name"] for t in by_id[2]["tools"]} == DYNAMIC_DISCOVERY_TOOL_NAMES
    assert all(by_id[i]["isError"] for i in (3, 4, 5))
    assert not any(f.get("method") == "notifications/tools/list_changed" for f in frames)


@pytest.mark.integration
def test_stdio_tunnel_relays_compact_calls_to_bridge() -> None:
    srv = BridgeServer(("127.0.0.1", 0), quiet=True, dynamic_toolsets=True)
    port = int(srv.server_address[1])
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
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
                    "arguments": {"query": "signal impedance"},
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
        assert (
            by_id[2]["result"]["structuredContent"]["matches"][0]["call_via"] == "eprjphys_kit_read"
        )
        tunneled_names = {t["name"] for t in by_id[3]["result"]["tools"]}
        assert tunneled_names == DYNAMIC_DISCOVERY_TOOL_NAMES
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)


@pytest.mark.integration
def test_http_bridge_streamable_http_profiles_resources_and_peers_empty_hint() -> None:
    srv = BridgeServer(("127.0.0.1", 0), quiet=True)
    port = int(srv.server_address[1])
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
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
