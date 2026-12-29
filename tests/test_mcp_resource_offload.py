"""Tests for offloading MCP resource handlers to bounded worker threads."""

import asyncio
import json
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import anyio
import mcp.types as types
import pytest
from mcp import ClientSession
from mcp.shared.exceptions import MCPError
from mcp.shared.memory import create_client_server_memory_streams
from pydantic import Field

from eprjphys.core.ir import BoardGeometry, Pad, StackupLayer, TraceSegment, Via
from eprjphys.core.vault_crypto import vault_key_scope
from eprjphys.mcp.context import DEFAULT_SESSION_ID, McpRuntimeContext, McpSessionState
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.schemas import McpRequestModel
from eprjphys.mcp.toolsets import (
    DEFAULT_RESOURCE_MAX_CONCURRENCY,
    EprjPhysMcpServer,
    McpAppBuilder,
)

pytestmark = pytest.mark.integration

VAULT_A = b"a" * 32
VAULT_B = b"b" * 32


class _EchoRequest(McpRequestModel):
    label: str = Field(default="ping")


@dataclass
class _BoardCacheEntry:
    board: BoardGeometry


class _SlowBoardBridge:
    """Fake bridge whose board cache lookup records thread identity and sleeps."""

    def __init__(self, board_ref: str, board: BoardGeometry, delay_s: float = 0.06) -> None:
        self._board_ref = board_ref
        self._board = board
        self._delay_s = delay_s
        self.worker_threads: list[int] = []

    def get_cached_board(self, board_ref: str) -> _BoardCacheEntry | None:
        if board_ref != self._board_ref:
            return None
        self.worker_threads.append(threading.get_ident())
        time.sleep(self._delay_s)
        return _BoardCacheEntry(board=self._board)


def _make_small_board(net_count: int = 8) -> BoardGeometry:
    stackup = (
        StackupLayer(name="TopLayer", index=0, kind="copper", thickness_m=35e-6),
        StackupLayer(name="BottomLayer", index=1, kind="copper", thickness_m=35e-6),
    )
    pads = tuple(
        Pad(
            refdes=f"U{i}",
            pin="1",
            net=f"NET_{i}",
            layer="TopLayer",
            x_mm=float(i),
            y_mm=0.0,
            width_mm=0.4,
            height_mm=0.4,
        )
        for i in range(net_count)
    )
    vias = tuple(
        Via(
            net=f"NET_{i}",
            x_mm=float(i),
            y_mm=1.0,
            drill_mm=0.2,
            pad_mm=0.45,
            start_layer="TopLayer",
            end_layer="BottomLayer",
        )
        for i in range(net_count)
    )
    traces = tuple(
        TraceSegment(
            net=f"NET_{i}",
            layer="TopLayer",
            start_mm=(float(i), 0.0),
            end_mm=(float(i), 1.0),
            width_mm=0.15,
        )
        for i in range(net_count)
    )
    return BoardGeometry(
        name="offload_test_board",
        stackup=stackup,
        pads=pads,
        vias=vias,
        traces=traces,
        nets={f"NET_{i}": [] for i in range(net_count)},
    )


@asynccontextmanager
async def _open_session(server: EprjPhysMcpServer) -> AsyncIterator[ClientSession]:
    async with create_client_server_memory_streams() as (client_streams, server_streams):
        client_read, client_write = client_streams
        server_read, server_write = server_streams
        init_opts = server.create_initialization_options()

        async with anyio.create_task_group() as tg:
            tg.start_soon(server.run, server_read, server_write, init_opts, True)
            try:
                async with ClientSession(client_read, client_write) as session:
                    await session.initialize()
                    yield session
            finally:
                await client_write.aclose()
                await server_write.aclose()


@pytest.mark.asyncio
async def test_read_and_list_resources_offload_off_event_loop_with_heartbeat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Resource reads and listings must execute on worker threads without stalling the loop."""
    loop_thread = threading.get_ident()
    board_ref = "tok_uncached_heartbeat"
    bridge = _SlowBoardBridge(board_ref, _make_small_board(8), delay_s=0.08)
    runtime = McpRuntimeContext(bridge_server=bridge)
    server = McpAppBuilder().build(runtime)
    assert server.resource_limiter is not None
    assert server.resource_limiter.total_tokens == DEFAULT_RESOURCE_MAX_CONCURRENCY

    list_threads: list[int] = []
    orig_list = runtime.artifacts.list_artifacts

    def _tracked_list_artifacts() -> list[Any]:
        list_threads.append(threading.get_ident())
        return orig_list()

    monkeypatch.setattr(runtime.artifacts, "list_artifacts", _tracked_list_artifacts)

    stop = asyncio.Event()
    max_gap_ms = 0.0
    ticks = 0

    async def _heartbeat() -> None:
        nonlocal max_gap_ms, ticks
        last = time.perf_counter()
        while not stop.is_set():
            await asyncio.sleep(0.005)
            now = time.perf_counter()
            max_gap_ms = max(max_gap_ms, (now - last) * 1000.0)
            ticks += 1
            last = now

    async with _open_session(server) as session:
        hb_task = asyncio.create_task(_heartbeat())
        try:
            await asyncio.sleep(0.015)
            read_result = await session.read_resource(f"eprjphys://boards/{board_ref}/summary")
            list_result = await session.list_resources()
        finally:
            stop.set()
            await hb_task

    assert bridge.worker_threads, "Expected uncached board read to hit bridge cache"
    assert all(tid != loop_thread for tid in bridge.worker_threads), (
        "_on_read_resource ran synchronously on the event loop thread"
    )
    assert list_threads, "Expected list_resources to query ArtifactResourceStore"
    assert all(tid != loop_thread for tid in list_threads), (
        "_on_list_resources ran synchronously on the event loop thread"
    )

    # An 80ms sleep inside the resource read must not block the 5ms heartbeat timer.
    assert ticks >= 8, f"Heartbeat stalled during resource read (only {ticks} ticks)"
    assert max_gap_ms < 45.0, f"Event loop stalled for {max_gap_ms:.1f}ms during 80ms read"

    assert len(read_result.contents) == 1
    assert read_result.contents[0].mime_type == "application/json"
    summary = json.loads(read_result.contents[0].text)
    assert summary["board_ref"] == board_ref
    assert summary["counts"]["nets"] == 8
    listed_uris = {str(r.uri) for r in list_result.resources}
    assert f"eprjphys://boards/{board_ref}/summary" in listed_uris


@pytest.mark.asyncio
async def test_concurrent_vault_isolated_resource_reads_and_lists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Parallel resource reads/lists in distinct vault_key_scope contexts must never leak."""
    runtime = McpRuntimeContext()
    with vault_key_scope(VAULT_A):
        art_a = runtime.artifacts.put({"vault": "A", "secret": "alpha"}, artifact_id="a_only_a")
        runtime.artifacts.put({"vault": "A", "shared": True}, artifact_id="a_shared_id")
    with vault_key_scope(VAULT_B):
        art_b = runtime.artifacts.put({"vault": "B", "secret": "beta"}, artifact_id="a_only_b")
        runtime.artifacts.put({"vault": "B", "shared": True}, artifact_id="a_shared_id")

    barrier = threading.Barrier(2, timeout=5.0)
    orig_get_payload = runtime.artifacts.get_payload

    def _synchronized_get_payload(artifact_id: str) -> Any:
        if artifact_id == "a_shared_id":
            barrier.wait()
        return orig_get_payload(artifact_id)

    monkeypatch.setattr(runtime.artifacts, "get_payload", _synchronized_get_payload)
    # Pin both connections to the same session_id to isolate vault-key propagation.
    monkeypatch.setattr(
        McpRuntimeContext,
        "get_session_state",
        lambda _self, _ctx=None: McpSessionState(session_id=DEFAULT_SESSION_ID),
    )

    server = McpAppBuilder().build(runtime)

    async def _run_vault_client(
        vault_key: bytes,
        expected_vault: str,
        own_uri: str,
        foreign_uri: str,
    ) -> None:
        with vault_key_scope(vault_key):
            async with _open_session(server) as session:
                shared_res = await session.read_resource("eprjphys://artifacts/a_shared_id")
                assert json.loads(shared_res.contents[0].text) == {
                    "vault": expected_vault,
                    "shared": True,
                }

                own_res = await session.read_resource(own_uri)
                assert json.loads(own_res.contents[0].text)["vault"] == expected_vault

                with pytest.raises(MCPError) as foreign_exc:
                    await session.read_resource(foreign_uri)
                assert foreign_exc.value.code == types.INVALID_PARAMS

                listed = {str(r.uri) for r in (await session.list_resources()).resources}
                assert own_uri in listed
                assert foreign_uri not in listed

    await asyncio.gather(
        _run_vault_client(VAULT_A, "A", art_a.resource_uri, art_b.resource_uri),
        _run_vault_client(VAULT_B, "B", art_b.resource_uri, art_a.resource_uri),
    )


@pytest.mark.asyncio
async def test_resource_limiter_saturation_does_not_starve_tool_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Saturating the dedicated resource CapacityLimiter must not starve tools/call."""
    router = DomainRouter(domain="board", default_toolset="board")
    tool_threads: list[int] = []

    @router.tool(
        "echo",
        description="Lightweight worker-thread echo tool.",
        request_model=_EchoRequest,
        lane="normal",
        read_only=True,
    )
    def _handle_echo(req: _EchoRequest) -> dict[str, Any]:
        tool_threads.append(threading.get_ident())
        return {"ok": True, "label": req.label}

    runtime = McpRuntimeContext()
    art = runtime.artifacts.put({"value": 123}, artifact_id="a_slow_limit")

    entered_count = 0
    entered_lock = threading.Lock()
    two_active = threading.Event()
    release_reads = threading.Event()
    orig_get_payload = runtime.artifacts.get_payload

    def _blocking_get_payload(artifact_id: str) -> Any:
        nonlocal entered_count
        if artifact_id == "a_slow_limit":
            with entered_lock:
                entered_count += 1
                if entered_count >= 2:
                    two_active.set()
            assert release_reads.wait(timeout=5.0), "Timed out waiting for release_reads"
        return orig_get_payload(artifact_id)

    monkeypatch.setattr(runtime.artifacts, "get_payload", _blocking_get_payload)
    monkeypatch.setattr(
        McpRuntimeContext,
        "get_session_state",
        lambda _self, _ctx=None: McpSessionState(session_id=DEFAULT_SESSION_ID),
    )

    limiter = anyio.CapacityLimiter(2)
    server = McpAppBuilder().include_router(router).build(runtime, resource_limiter=limiter)
    loop_thread = threading.get_ident()

    async with _open_session(server) as session:
        read_tasks = [
            asyncio.create_task(session.read_resource(art.resource_uri)) for _ in range(3)
        ]
        try:
            # Wait until both resource limiter slots are occupied by blocked worker threads.
            deadline = time.perf_counter() + 5.0
            while not two_active.is_set() and time.perf_counter() < deadline:
                await asyncio.sleep(0.005)
            assert two_active.is_set(), "Resource reads did not occupy both limiter slots"
            await asyncio.sleep(0.02)
            # The 3rd read must still be queued behind the capacity-2 limiter.
            assert entered_count == 2
            assert limiter.borrowed_tokens == 2

            # tools/call must execute immediately on the default AnyIO thread pool.
            t0 = time.perf_counter()
            tool_result = await asyncio.wait_for(
                session.call_tool("eprjphys_board_echo", {"label": "unblocked"}),
                timeout=2.0,
            )
            tool_elapsed_s = time.perf_counter() - t0
            assert not tool_result.is_error
            assert tool_result.structured_content == {"ok": True, "label": "unblocked"}
            assert tool_elapsed_s < 1.0
            assert tool_threads and tool_threads[0] != loop_thread
        finally:
            release_reads.set()

        read_results = await asyncio.gather(*read_tasks)
        assert len(read_results) == 3
        for res in read_results:
            assert json.loads(res.contents[0].text) == {"value": 123}


@pytest.mark.asyncio
async def test_resource_read_and_list_timeout_maps_to_structured_mcp_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stuck resource reads and listings must time out cleanly into structured MCPError."""
    runtime = McpRuntimeContext()
    art = runtime.artifacts.put({"value": "stuck"}, artifact_id="a_stuck")
    release_stuck = threading.Event()

    def _stuck_get_payload(_artifact_id: str) -> Any:
        release_stuck.wait(timeout=5.0)
        return {"value": "late"}

    def _stuck_list_artifacts() -> list[Any]:
        release_stuck.wait(timeout=5.0)
        return []

    monkeypatch.setattr(runtime.artifacts, "get_payload", _stuck_get_payload)
    monkeypatch.setattr(runtime.artifacts, "list_artifacts", _stuck_list_artifacts)

    with pytest.raises(ValueError, match="resource_timeout_s"):
        McpAppBuilder().build(runtime, resource_timeout_s=0)

    server = McpAppBuilder().build(runtime, resource_timeout_s=0.05)

    try:
        async with _open_session(server) as session:
            t0 = time.perf_counter()
            with pytest.raises(MCPError) as read_exc:
                await session.read_resource(art.resource_uri)
            read_elapsed = time.perf_counter() - t0

            assert read_elapsed < 1.0, "abandon_on_cancel did not return promptly on timeout"
            assert read_exc.value.code == types.REQUEST_TIMEOUT
            assert read_exc.value.data == {
                "uri": art.resource_uri,
                "error_code": "RESOURCE_READ_TIMEOUT",
                "timeout_s": 0.05,
            }

            t1 = time.perf_counter()
            with pytest.raises(MCPError) as list_exc:
                await session.list_resources()
            list_elapsed = time.perf_counter() - t1

            assert list_elapsed < 1.0
            assert list_exc.value.code == types.REQUEST_TIMEOUT
            assert list_exc.value.data == {
                "error_code": "RESOURCE_LIST_TIMEOUT",
                "timeout_s": 0.05,
            }
    finally:
        release_stuck.set()
