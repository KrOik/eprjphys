"""Tests for MCP v2 Streamable HTTP ASGI host, Origin security, draining, and stdio tunnel."""

import io
import json
import os
import pathlib
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import anyio
import httpx2
import mcp.types as types
import pytest
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.message import SessionMessage
from mcp_types import CLIENT_CAPABILITIES_META_KEY, HEADER_MISMATCH, PROTOCOL_VERSION_META_KEY
from mcp_types.version import LATEST_MODERN_VERSION
from pydantic import Field

from conftest import STANDARD_TOOL_NAMES
from eprjphys.demo import demo_board_path
from eprjphys.mcp.asgi_host import McpAsgiHost, is_mcp_origin_allowed
from eprjphys.mcp.context import (
    PCB_PROBES_PROFILE,
    STANDARD_PROFILE,
    McpRuntimeContext,
)
from eprjphys.mcp.handle_store import HandleStoreError
from eprjphys.mcp.middleware import ToolCallContext
from eprjphys.mcp.resources import SYSTEM_STATUS_URI
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.schemas import TargetRoutingMixin
from eprjphys.mcp.stdio_tunnel import run_stdio_tunnel_async
from eprjphys.mcp.toolsets import (
    DYNAMIC_DISCOVERY_TOOL_NAMES,
    KIT_TOOLS_NAME,
    McpAppBuilder,
)
from eprjphys.server.daemon import (
    CONTROL_DRAIN_VALUE,
    CONTROL_STOP_HEADER,
    DaemonConfig,
)
from eprjphys.server.http_bridge import BridgeServer


class EchoProbeRequest(TargetRoutingMixin):
    label: str = Field(default="VCC")
    steps: int = Field(default=2, ge=1, le=10)


def _make_test_routers() -> list[DomainRouter]:
    board_router = DomainRouter(domain="board", default_toolset="board")
    power_router = DomainRouter(domain="power", default_toolset="power")

    @board_router.tool(
        "validate",
        description="Check board stackup over Streamable HTTP.",
        request_model=EchoProbeRequest,
        lane="normal",
        read_only=True,
    )
    def handle_sanity(
        req: EchoProbeRequest,
        _runtime: McpRuntimeContext,
        call_ctx: ToolCallContext,
    ) -> dict[str, Any]:
        for idx in range(1, req.steps + 1):
            call_ctx.report_progress_sync(float(idx), float(req.steps), f"step-{idx}")
        return {"ok": True, "label": req.label, "steps": req.steps}

    @board_router.tool(
        "inspect",
        description="Pad neighborhood probe.",
        request_model=EchoProbeRequest,
        lane="normal",
        read_only=True,
    )
    def handle_neighborhood(req: EchoProbeRequest) -> dict[str, Any]:
        return {"ok": True, "probe": "neighborhood", "label": req.label}

    @board_router.tool(
        "pinout",
        description="Pinout probe.",
        request_model=EchoProbeRequest,
        lane="normal",
        read_only=True,
    )
    def handle_pinout(req: EchoProbeRequest) -> dict[str, Any]:
        return {"ok": True, "probe": "pinout", "label": req.label}

    @power_router.tool(
        "resistance",
        description="DC pad resistance probe.",
        request_model=EchoProbeRequest,
        lane="normal",
        read_only=True,
    )
    def handle_resistance(req: EchoProbeRequest) -> dict[str, Any]:
        return {"ok": True, "probe": "resistance", "label": req.label}

    @power_router.tool(
        "solve",
        description="Full power rail solve.",
        request_model=EchoProbeRequest,
        lane="normal",
        read_only=True,
    )
    def handle_solve(req: EchoProbeRequest) -> dict[str, Any]:
        return {"ok": True, "solved_rail": req.label}

    return [board_router, power_router]


@contextmanager
def running_bridge_with_mcp(
    tmp_path: pathlib.Path,
    *,
    dynamic_toolsets: bool = False,
) -> Iterator[BridgeServer]:
    log_buf = io.StringIO()
    server = BridgeServer(
        "127.0.0.1",
        0,
        cache_dir=tmp_path / "cache",
        quiet=True,
    )
    std_runtime = McpRuntimeContext(
        profile=STANDARD_PROFILE,
        dynamic_toolsets=dynamic_toolsets,
        bridge_server=server,
        log_stream=log_buf,
    )
    probes_runtime = McpRuntimeContext(
        profile=PCB_PROBES_PROFILE,
        dynamic_toolsets=False,
        bridge_server=server,
        log_stream=log_buf,
    )
    std_app = McpAppBuilder().include_routers(_make_test_routers()).build(std_runtime)
    probes_app = McpAppBuilder().include_routers(_make_test_routers()).build(probes_runtime)
    if server.mcp_host is not None:
        server.mcp_host.close()
    mcp_host = McpAsgiHost(std_app, probes_server=probes_app)
    server.mcp_host = mcp_host

    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.05},
        daemon=True,
    )
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


def _no_proxy_open(
    req: urllib.request.Request,
    timeout: float = 5.0,
) -> tuple[int, dict[str, str], bytes]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return int(resp.status), hdrs, resp.read()
    except urllib.error.HTTPError as exc:
        hdrs = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        return int(exc.code), hdrs, exc.read()


def test_runtime_context_handle_store_helpers(tmp_path: pathlib.Path) -> None:
    ctx_a = McpRuntimeContext()
    ctx_b = McpRuntimeContext()

    board_file = tmp_path / "demo.epro2"
    board_file.write_bytes(b"demo")

    bref = ctx_a.mint_board_ref(
        board_file,
        pcb_index=1,
        board_name="demo_pcb",
        fingerprint="fp_v1",
        metadata={"layers": 4},
    )
    assert bref.startswith("c_")

    # Isolated instance store: ctx_b never sees ctx_a's handles.
    with pytest.raises(HandleStoreError):
        ctx_b.resolve_board_ref(bref)

    rec = ctx_a.resolve_board_ref(bref)
    assert rec.payload["board_name"] == "demo_pcb"
    assert rec.payload["pcb_index"] == 1
    assert rec.fingerprint == "fp_v1"

    patches = [
        {"kind": "add_via", "net": "GND", "x_mm": 4.0, "y_mm": 5.0},
        {"kind": "widen_trace", "net": "VDD", "width_mm": 0.6},
    ]
    prefs = ctx_a.mint_patch_refs(bref, patches)
    assert len(prefs) == 2 and all(p.startswith("p_") for p in prefs)

    resolved = ctx_a.resolve_patch_refs(prefs, expected_board_ref=bref)
    assert resolved == patches

    with pytest.raises(HandleStoreError):
        ctx_a.resolve_patch_refs(prefs, expected_board_ref="c_0000000000")


@pytest.mark.integration
def test_mcp_origin_allowlist_rules() -> None:
    assert is_mcp_origin_allowed(None) is True
    assert is_mcp_origin_allowed("") is True
    assert is_mcp_origin_allowed("http://127.0.0.1:49620") is True
    assert is_mcp_origin_allowed("http://localhost:3000") is True
    assert is_mcp_origin_allowed("http://[::1]:49620") is True

    assert is_mcp_origin_allowed("https://evil.example") is False
    assert is_mcp_origin_allowed("http://127.0.0.1.evil.example") is False
    assert is_mcp_origin_allowed("https://pro.lceda.cn") is False
    assert is_mcp_origin_allowed("null") is False
    assert is_mcp_origin_allowed("file:///C:/index.html") is False


@pytest.mark.integration
@pytest.mark.anyio
async def test_streamable_http_post_get_sse_notifications_and_delete(
    tmp_path: pathlib.Path,
) -> None:
    with running_bridge_with_mcp(tmp_path, dynamic_toolsets=True) as bridge:
        base_url = f"http://127.0.0.1:{bridge.port}"
        received_notifications: list[types.ServerNotification] = []
        progress_events: list[tuple[float, float | None, str | None]] = []

        async def _on_msg(msg: Any) -> None:
            if isinstance(msg, types.ServerNotification):
                received_notifications.append(msg)

        async def _on_progress(done: float, total: float | None, message: str | None) -> None:
            progress_events.append((done, total, message))

        async with (
            streamable_http_client(f"{base_url}/mcp") as (read_stream, write_stream),
            ClientSession(
                read_stream,
                write_stream,
                message_handler=_on_msg,
                validate_tool_results=True,
            ) as session,
        ):
            init_res = await session.initialize()
            assert init_res.server_info.name == "eprjphys"

            # Progress notifications ride the Streamable HTTP response stream.
            sanity_res = await session.call_tool(
                "eprjphys_board_validate",
                {"label": "VDD_1V8", "steps": 3},
                progress_callback=_on_progress,
            )
            assert sanity_res.is_error is False
            assert sanity_res.structured_content == {"ok": True, "label": "VDD_1V8", "steps": 3}
            assert len(progress_events) >= 1

            assert not init_res.capabilities.tools.list_changed
            power_res = await session.call_tool(
                "eprjphys_kit_read",
                {"name": "eprjphys_power_solve", "arguments": {"label": "VDD_CORE"}},
            )
            assert not any(
                n.method == "notifications/tools/list_changed" for n in received_notifications
            )
            assert power_res.is_error is False
            assert power_res.structured_content == {"ok": True, "solved_rail": "VDD_CORE"}

            res_read = await session.read_resource(SYSTEM_STATUS_URI)
            status_doc = json.loads(res_read.contents[0].text)  # type: ignore[union-attr]
            assert status_doc["ok"] is True

        # Verify /mcp/pcb-probes exposes only the 3 probe tools while allowing resources/read.
        async with (
            streamable_http_client(f"{base_url}/mcp/pcb-probes") as (p_read, p_write),
            ClientSession(p_read, p_write, validate_tool_results=True) as probe_session,
        ):
            await probe_session.initialize()
            probe_tools = {t.name for t in (await probe_session.list_tools()).tools}
            assert probe_tools == {
                "eprjphys_board_inspect",
                "eprjphys_board_pinout",
                "eprjphys_power_resistance",
            }
            probe_status = await probe_session.read_resource(SYSTEM_STATUS_URI)
            assert json.loads(probe_status.contents[0].text)["profile"] == PCB_PROBES_PROFILE  # type: ignore[union-attr]


@pytest.mark.integration
def test_streamable_http_origin_rejection_status_fields_and_draining_503(
    tmp_path: pathlib.Path,
) -> None:
    with running_bridge_with_mcp(tmp_path) as bridge:
        base_url = f"http://127.0.0.1:{bridge.port}"

        # 1. Verify GET /status includes enriched MCP v2 & ABI fields.
        st_code, _, st_raw = _no_proxy_open(urllib.request.Request(f"{base_url}/status"))
        assert st_code == 200
        st_json = json.loads(st_raw.decode("utf-8"))
        assert st_json["abi_fingerprint"].startswith("abi1-")
        assert len(st_json["tool_catalog_sha256"]) == 64
        assert "2025-11-25" in st_json["mcp_protocol_versions"]
        assert st_json["draining"] is False
        assert st_json["active_requests"] == 0
        assert st_json["active_plans"] == 0

        # 2. Untrusted Origin headers on /mcp (POST, GET, DELETE) -> 403 Forbidden.
        for bad_origin in ("https://evil.example", "https://pro.lceda.cn", "null"):
            for method in ("POST", "GET", "DELETE"):
                req = urllib.request.Request(
                    f"{base_url}/mcp",
                    data=b"{}" if method == "POST" else None,
                    method=method,
                    headers={
                        "Origin": bad_origin,
                        "Content-Type": "application/json",
                        "Accept": "application/json, text/event-stream",
                    },
                )
                code, _, raw = _no_proxy_open(req)
                assert code == 403, f"Expected 403 for {method} /mcp with Origin={bad_origin}"
                assert json.loads(raw.decode("utf-8"))["error_code"] == "ORIGIN_FORBIDDEN"

        # 3. POST /control/drain CSRF guards (missing header or Origin present -> 403).
        bad_drain_1 = urllib.request.Request(f"{base_url}/control/drain", data=b"{}", method="POST")
        c1, _, _ = _no_proxy_open(bad_drain_1)
        assert c1 == 403

        bad_drain_2 = urllib.request.Request(
            f"{base_url}/control/drain",
            data=b"{}",
            method="POST",
            headers={
                "Origin": "http://127.0.0.1:49620",
                CONTROL_STOP_HEADER: CONTROL_DRAIN_VALUE,
            },
        )
        c2, _, _ = _no_proxy_open(bad_drain_2)
        assert c2 == 403

        # 4. Authorized POST /control/drain -> 200 draining=True, and new /mcp calls get 503.
        ok_drain = urllib.request.Request(
            f"{base_url}/control/drain",
            data=b"{}",
            method="POST",
            headers={
                "Content-Type": "application/json",
                CONTROL_STOP_HEADER: CONTROL_DRAIN_VALUE,
            },
        )
        dc, _, draw = _no_proxy_open(ok_drain)
        assert dc == 200
        assert json.loads(draw.decode("utf-8"))["draining"] is True

        for method in ("POST", "GET"):
            mcp_req = urllib.request.Request(
                f"{base_url}/mcp",
                data=b"{}" if method == "POST" else None,
                method=method,
                headers={"Content-Type": "application/json"},
            )
            mcode, mhdrs, mraw = _no_proxy_open(mcp_req)
            assert mcode == 503
            assert mhdrs.get("retry-after") == "1"
            assert json.loads(mraw.decode("utf-8"))["error_code"] == "DAEMON_DRAINING"


class _AsyncLinePipe:
    """In-memory `anyio.AsyncFile[str]`-compatible newline stream for testing `stdio_server`."""

    def __init__(self) -> None:
        self._send, self._recv = anyio.create_memory_object_stream[str](64)
        self._buffer = ""

    async def write(self, data: str) -> int:
        self._buffer += data
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            await self._send.send(line + "\n")
        return len(data)

    async def flush(self) -> None:
        return None

    async def aclose(self) -> None:
        if self._buffer:
            rem, self._buffer = self._buffer, ""
            await self._send.send(rem)
        await self._send.aclose()

    def __aiter__(self) -> "_AsyncLinePipe":
        return self

    async def __anext__(self) -> str:
        try:
            return await self._recv.receive()
        except anyio.EndOfStream as exc:
            raise StopAsyncIteration from exc


@pytest.mark.integration
@pytest.mark.anyio
async def test_stdio_tunnel_end_to_end_over_pipes_with_lifecycle_lease(
    tmp_path: pathlib.Path,
) -> None:
    with running_bridge_with_mcp(tmp_path, dynamic_toolsets=True) as bridge:
        cfg = DaemonConfig(host="127.0.0.1", port=bridge.port)

        c2t_pipe = _AsyncLinePipe()
        t2c_pipe = _AsyncLinePipe()

        client_in_send, client_in_recv = anyio.create_memory_object_stream[
            SessionMessage | Exception
        ](16)
        client_out_send, client_out_recv = anyio.create_memory_object_stream[SessionMessage](16)

        async def _pump_to_tunnel() -> None:
            async with client_out_recv:
                async for msg in client_out_recv:
                    line = msg.message.model_dump_json(by_alias=True, exclude_unset=True)
                    await c2t_pipe.write(line + "\n")
                    await c2t_pipe.flush()
            await c2t_pipe.aclose()

        async def _pump_from_tunnel() -> None:
            async with client_in_send:
                async for line in t2c_pipe:
                    if not line.strip():
                        continue
                    parsed = types.jsonrpc_message_adapter.validate_json(line, by_name=False)
                    await client_in_send.send(SessionMessage(parsed))

        async def _drive_tunnel() -> None:
            try:
                await run_stdio_tunnel_async(
                    daemon_config=cfg,
                    expected_abi=bridge.abi_fingerprint,
                    heartbeat_interval_s=0.1,
                    stdin=c2t_pipe,  # type: ignore[arg-type]
                    stdout=t2c_pipe,  # type: ignore[arg-type]
                )
            finally:
                await t2c_pipe.aclose()

        notifications: list[types.ServerNotification] = []

        async def _on_msg(msg: Any) -> None:
            if isinstance(msg, types.ServerNotification):
                notifications.append(msg)

        async with anyio.create_task_group() as tg:
            tg.start_soon(_drive_tunnel)
            tg.start_soon(_pump_to_tunnel)
            tg.start_soon(_pump_from_tunnel)

            async with ClientSession(
                client_in_recv,
                client_out_send,
                message_handler=_on_msg,
                validate_tool_results=True,
            ) as session:
                await session.initialize()

                # Confirm lifecycle lease was registered on BridgeServer.
                snap_during = bridge.life.snapshot()
                assert snap_during["clients"].get("mcp", 0) >= 1

                res = await session.call_tool(
                    "eprjphys_board_validate",
                    {"label": "TUNNEL_RAIL", "steps": 2},
                )
                assert res.is_error is False
                assert res.structured_content == {"ok": True, "label": "TUNNEL_RAIL", "steps": 2}

                await anyio.sleep(0.05)
                reply = await session.call_tool(
                    "eprjphys_kit_read", {"name": "eprjphys_power_solve", "arguments": {}}
                )
                assert not reply.is_error
                assert not any(
                    n.method == "notifications/tools/list_changed" for n in notifications
                )

            # Closing client_out_send closes c2t_pipe -> tunnel exits cleanly & releases lease!
            await client_out_send.aclose()

        assert bridge.life.snapshot()["clients"].get("mcp", 0) == 0


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("modern", [False, True])
async def test_default_daemon_serves_dynamic_toolsets_over_cli_stdio_and_aligns_abi(
    tmp_path: pathlib.Path,
    modern: bool,
) -> None:
    """`eprjphys mcp stdio --dynamic-toolsets` must work against an already-running standard daemon,
    and `GET /status` must report the exact same `abi_fingerprint` as `eprjphys://system/status`."""
    bridge = BridgeServer(
        "127.0.0.1",
        0,
        cache_dir=tmp_path / "cache",
        quiet=True,
    )
    thread = threading.Thread(
        target=bridge.serve_forever,
        kwargs={"poll_interval": 0.05},
        daemon=True,
    )
    thread.start()
    try:
        st_code, _, st_body = _no_proxy_open(
            urllib.request.Request(f"http://127.0.0.1:{bridge.port}/status")
        )
        assert st_code == 200
        http_status_json = json.loads(st_body.decode("utf-8"))
        daemon_abi = http_status_json["abi_fingerprint"]
        assert isinstance(daemon_abi, str) and daemon_abi.startswith("abi1-")

        assert http_status_json["dynamic_toolsets"] is True
        async with (
            streamable_http_client(f"http://127.0.0.1:{bridge.port}/mcp") as (read, write),
            ClientSession(read, write) as default_session,
        ):
            await default_session.initialize()
            names = {t.name for t in (await default_session.list_tools()).tools}
            assert names == DYNAMIC_DISCOVERY_TOOL_NAMES

        # 1. The fixed static endpoint exposes the full standard catalog
        #    and identical abi_fingerprint on eprjphys://system/status.
        async with (
            streamable_http_client(f"http://127.0.0.1:{bridge.port}/mcp/static") as (r, w),
            ClientSession(r, w, validate_tool_results=True) as http_session,
        ):
            await http_session.initialize()
            std_tools = (await http_session.list_tools()).tools
            assert {t.name for t in std_tools} == STANDARD_TOOL_NAMES
            res_status = await http_session.read_resource(SYSTEM_STATUS_URI)
            mcp_status_json = json.loads(res_status.contents[0].text)
            assert mcp_status_json["abi_fingerprint"] == daemon_abi

        # 2. Subprocess `eprjphys mcp stdio --port <port> --no-auto-start`
        #    against the SAME running default daemon exposes only the discovery tools,
        #    calls an on-demand tool, and reports the same abi_fingerprint!
        repo_src = str(pathlib.Path(__file__).resolve().parents[1] / "src")
        env = dict(os.environ)
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{repo_src}{os.pathsep}{existing_pp}" if existing_pp else repo_src
        env["DO_NOT_TRACK"] = "1"

        params = StdioServerParameters(
            command=sys.executable,
            args=[
                "-m",
                "eprjphys",
                "mcp",
                "stdio",
                "--host",
                "127.0.0.1",
                "--port",
                str(bridge.port),
                "--no-auto-start",
            ],
            env=env,
        )
        async with (
            stdio_client(params) as (s_read, s_write),
            ClientSession(s_read, s_write, validate_tool_results=True) as dyn_session,
        ):
            with anyio.fail_after(20):
                if modern:
                    await dyn_session.discover()
                else:
                    await dyn_session.initialize()
            initial_list = await dyn_session.list_tools()
            wire = initial_list.model_dump_json(by_alias=True, exclude_none=True)
            assert len(wire.encode("utf-8")) <= 11_000
            initial_tools = {t.name for t in initial_list.tools}
            assert initial_tools == DYNAMIC_DISCOVERY_TOOL_NAMES
            assert KIT_TOOLS_NAME in initial_tools

            # A host with a frozen registry needs no enable, schema resource,
            # list-changed notification or second tools/list to reach a real handler.
            found = await dyn_session.call_tool(KIT_TOOLS_NAME, {"query": "engine metrics"})
            assert not found.is_error
            (match,) = found.structured_content["matches"]
            assert match["name"] == "eprjphys_engine_metrics" and match["name"] not in initial_tools
            assert match["call_via"] in initial_tools
            assert "limit" in match["input_schema"]["properties"]
            metrics = await dyn_session.call_tool(
                match["call_via"], {"name": match["name"], "arguments": {"limit": 1}}
            )
            assert not metrics.is_error and metrics.structured_content["ok"]
            impedance = await dyn_session.call_tool(
                "eprjphys_kit_read",
                {
                    "name": "eprjphys_signal_impedance",
                    "arguments": {"calc_width_mm": 0.2, "stackup_preset": "JLC04161H-7628"},
                },
            )
            assert not impedance.is_error
            assert impedance.structured_content["calculator_mode"] == "calculate"

            assert {t.name for t in (await dyn_session.list_tools()).tools} == initial_tools
            dyn_status = await dyn_session.read_resource(SYSTEM_STATUS_URI)
            dyn_status_json = json.loads(dyn_status.contents[0].text)
            assert dyn_status_json["abi_fingerprint"] == daemon_abi
            assert dyn_status_json["dynamic_toolsets"] is True
    finally:
        bridge.shutdown()
        bridge.server_close()
        thread.join(timeout=5.0)


@pytest.mark.integration
def test_modern_first_post_can_call_a_tool_without_discovery(tmp_path: pathlib.Path) -> None:
    with running_bridge_with_mcp(tmp_path, dynamic_toolsets=True) as bridge:
        url = f"http://127.0.0.1:{bridge.port}/mcp"
        name = "eprjphys_kit_read"
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": LATEST_MODERN_VERSION,
            "Mcp-Method": "tools/call",
            "Mcp-Name": name,
        }
        rpc = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": name,
                "arguments": {"name": "eprjphys_power_solve", "arguments": {}},
                "_meta": {
                    PROTOCOL_VERSION_META_KEY: LATEST_MODERN_VERSION,
                    CLIENT_CAPABILITIES_META_KEY: {},
                },
            },
        }
        body = json.dumps(rpc).encode()
        code, response_headers, data = _no_proxy_open(
            urllib.request.Request(url, data=body, headers=headers)
        )
        assert code == 200 and "mcp-session-id" not in response_headers
        assert json.loads(data)["result"]["structuredContent"]["solved_rail"] == "VCC"

        # The SDK must still reject a routing header inconsistent with the RPC body.
        headers["Mcp-Name"] = "eprjphys_board_validate"
        code, _, data = _no_proxy_open(urllib.request.Request(url, data=body, headers=headers))
        assert code == 400 and json.loads(data)["error"]["code"] == HEADER_MISMATCH


@pytest.mark.integration
@pytest.mark.anyio
async def test_registry_http_without_session_headers_supports_compact_and_static_catalogs(
    tmp_path: pathlib.Path,
) -> None:
    descriptor = pathlib.Path(__file__).resolve().parents[1] / "server.json"
    transport = next(
        pkg["transport"]
        for pkg in json.loads(descriptor.read_text("utf-8"))["packages"]
        if pkg["transport"]["type"] == "streamable-http"
    )
    assert "headers" not in transport
    path = urllib.parse.urlsplit(transport["url"]).path
    assert path == "/mcp"
    # Even an existing daemon with dynamic discovery enabled must work for a
    # client using only the registry URL or a previously exported bare URL.
    with BridgeServer("127.0.0.1", 0, cache_dir=tmp_path, quiet=True) as bridge:
        thread = threading.Thread(target=bridge.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            for endpoint in (path, "/mcp/dynamic", "/mcp/static"):
                compact = endpoint != "/mcp/static"
                url = f"http://127.0.0.1:{bridge.port}{endpoint}"
                async with (
                    streamable_http_client(url) as streams,
                    ClientSession(*streams) as session,
                ):
                    discovery = await session.discover()
                    assert discovery.capabilities.tools.list_changed is False
                    assert "action=enable" not in (discovery.instructions or "")
                    listing = await session.list_tools()
                    listed = listing.tools
                    if compact:
                        wire = listing.model_dump_json(by_alias=True, exclude_none=True)
                        assert len(wire.encode("utf-8")) <= 11_000
                    assert {t.name for t in listed} == (
                        DYNAMIC_DISCOVERY_TOOL_NAMES if compact else STANDARD_TOOL_NAMES
                    )
                    kit = next(t for t in listed if t.name == KIT_TOOLS_NAME)
                    assert kit.annotations.read_only_hint
                    fields = kit.input_schema["properties"]
                    assert fields["action"]["const"] == "list" and "toolsets" not in fields
                    schema = await session.read_resource(
                        f"eprjphys://schemas/{KIT_TOOLS_NAME}/input"
                    )
                    assert json.loads(schema.contents[0].text) == kit.input_schema
                    target = "eprjphys_engine_metrics"
                    if compact:
                        found = await session.call_tool(KIT_TOOLS_NAME, {"query": target})
                        (match,) = found.structured_content["matches"]
                        assert match["call_via"] == "eprjphys_kit_read"
                        assert "limit" in match["input_schema"]["properties"]
                        blocked_write = await session.call_tool(
                            match["call_via"], {"name": "eprjphys_vcs_commit", "arguments": {}}
                        )
                        assert blocked_write.is_error
                        assert blocked_write.structured_content["error_code"] == (
                            "INVALID_DISPATCH_TARGET"
                        )
                        metrics = await session.call_tool(
                            match["call_via"], {"name": target, "arguments": {"limit": 1}}
                        )
                        denied = await session.call_tool(
                            KIT_TOOLS_NAME, {"action": "enable", "toolsets": ["power"]}
                        )
                        assert denied.is_error
                        assert denied.structured_content["error_code"] == "INVALID_ARGUMENT"
                    else:
                        metrics = await session.call_tool(target, {})
                    assert not metrics.is_error
                    assert metrics.structured_content["dynamic_toolsets"] is compact
                    status = await session.read_resource(SYSTEM_STATUS_URI)
                    state = json.loads(status.contents[0].text)
                    assert state["dynamic_toolsets"] is compact
                    assert "power" in state["active_toolsets"]
                    result = await session.call_tool(KIT_TOOLS_NAME, {"query": "power solve"})
                    assert result.structured_content["dynamic_toolsets"] is compact
                    assert result.structured_content["visible_tool_count"] == len(listed)
                    assert result.structured_content["matches"][0]["visible"] is not compact
                    blocked = await session.call_tool("eprjphys_unsafe_check_eda_api", {})
                    assert blocked.is_error
                    assert blocked.structured_content["error_code"] == "UNSAFE_TOOLSET_DISABLED"
                    assert (await session.list_tools()).tools == listed
        finally:
            bridge.shutdown()
            thread.join(timeout=5)


@pytest.mark.integration
@pytest.mark.anyio
async def test_old_private_header_cannot_change_catalog(tmp_path: pathlib.Path) -> None:
    with running_bridge_with_mcp(tmp_path, dynamic_toolsets=True) as bridge:
        url = f"http://127.0.0.1:{bridge.port}/mcp"
        for key in ("a" * 64, "b" * 64):
            headers = {"X-EprjPhys-Mcp-Session": key}
            async with (
                httpx2.AsyncClient(headers=headers, trust_env=False) as http,
                streamable_http_client(url, http_client=http) as streams,
                ClientSession(*streams) as session,
            ):
                discovery = await session.discover()
                assert not discovery.capabilities.tools.list_changed
                tools = (await session.list_tools()).tools
                assert "eprjphys_power_solve" not in {t.name for t in tools}
                result = await session.call_tool(
                    "eprjphys_kit_read", {"name": "eprjphys_power_solve", "arguments": {}}
                )
                assert not result.is_error
                assert (await session.list_tools()).tools == tools


@pytest.mark.integration
def test_closed_mcp_asgi_host_returns_503_and_does_not_restart(tmp_path: pathlib.Path) -> None:
    with running_bridge_with_mcp(tmp_path) as bridge:
        host = bridge.mcp_host
        assert isinstance(host, McpAsgiHost)
        original_thread = host._thread
        assert original_thread is not None and original_thread.is_alive()

        host.close()
        # Repeated close() calls remain idempotent.
        host.close()

        assert host._closed is True
        assert not original_thread.is_alive()
        assert host._loop is None
        assert host._asgi_app is None
        assert host._shutdown_trigger is None
        assert host._thread is None

        base_url = f"http://127.0.0.1:{bridge.port}"
        init_payload = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": LATEST_MODERN_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "closed-host-test", "version": "1.0.0"},
                },
            }
        ).encode("utf-8")

        for method in ("GET", "POST", "DELETE"):
            req = urllib.request.Request(
                f"{base_url}/mcp",
                data=init_payload if method == "POST" else None,
                method=method,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                },
            )
            code, hdrs, raw = _no_proxy_open(req)
            assert code == 503, f"Expected 503 for {method} /mcp on closed host"
            assert hdrs.get("retry-after") == "1"
            payload = json.loads(raw.decode("utf-8"))
            assert payload["ok"] is False
            assert payload["error_code"] == "MCP_HOST_UNAVAILABLE"

            assert host._closed is True
            assert host._thread is None
            assert host._loop is None
            assert host._asgi_app is None
            assert host._shutdown_trigger is None


@pytest.mark.integration
def test_mcp_asgi_host_autostart_false_lazy_start_and_post_close_rejection(
    tmp_path: pathlib.Path,
) -> None:
    runtime = McpRuntimeContext(profile=STANDARD_PROFILE, dynamic_toolsets=False)
    app = McpAppBuilder().include_routers(_make_test_routers()).build(runtime)

    # 1. Lazy startup via asgi_app before close(), then RuntimeError after close().
    host_app = McpAsgiHost(app, autostart=False)
    assert host_app._thread is None
    assert host_app._loop is None
    assert host_app._asgi_app is None

    asgi_callable = host_app.asgi_app
    assert callable(asgi_callable)
    assert host_app._thread is not None and host_app._thread.is_alive()
    assert host_app._loop is not None

    host_app.close()
    assert host_app._closed is True
    assert host_app._thread is None

    with pytest.raises(RuntimeError):
        host_app.start()
    with pytest.raises(RuntimeError):
        _ = host_app.asgi_app
    assert host_app._closed is True
    assert host_app._thread is None

    # 2. Lazy startup via handle_http before close(), then 503 after close().
    with running_bridge_with_mcp(tmp_path) as bridge:
        assert bridge.mcp_host is not None
        bridge.mcp_host.close()
        lazy_host = McpAsgiHost(app, autostart=False)
        bridge.mcp_host = lazy_host
        assert lazy_host._thread is None

        base_url = f"http://127.0.0.1:{bridge.port}"
        init_payload = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": LATEST_MODERN_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "lazy-host-test", "version": "1.0.0"},
                },
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{base_url}/mcp",
            data=init_payload,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
        )
        code, _, _ = _no_proxy_open(req)
        assert code == 200
        assert lazy_host._thread is not None and lazy_host._thread.is_alive()

        lazy_host.close()
        code_after, hdrs_after, raw_after = _no_proxy_open(req)
        assert code_after == 503
        assert hdrs_after.get("retry-after") == "1"
        assert json.loads(raw_after.decode("utf-8"))["error_code"] == "MCP_HOST_UNAVAILABLE"
        assert lazy_host._thread is None


@pytest.mark.integration
def test_mcp_asgi_host_handle_http_concurrent_close_during_lazy_start(
    tmp_path: pathlib.Path,
) -> None:
    runtime = McpRuntimeContext(profile=STANDARD_PROFILE, dynamic_toolsets=False)
    app = McpAppBuilder().include_routers(_make_test_routers()).build(runtime)

    with running_bridge_with_mcp(tmp_path) as bridge:
        assert bridge.mcp_host is not None
        bridge.mcp_host.close()
        racy_host = McpAsgiHost(app, autostart=False)
        original_start = racy_host.start

        def _racing_start(timeout_s: float = 10.0) -> None:
            racy_host.close()
            original_start(timeout_s=timeout_s)

        racy_host.start = _racing_start  # type: ignore[method-assign]
        bridge.mcp_host = racy_host

        req = urllib.request.Request(
            f"http://127.0.0.1:{bridge.port}/mcp",
            data=b"{}",
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
        )
        code, hdrs, raw = _no_proxy_open(req)
        assert code == 503
        assert hdrs.get("retry-after") == "1"
        assert json.loads(raw.decode("utf-8"))["error_code"] == "MCP_HOST_UNAVAILABLE"
        assert racy_host._closed is True
        assert racy_host._thread is None


class _FakeHttpHandler:
    """Minimal handler stub for direct `McpAsgiHost.handle_http` tests."""

    def __init__(
        self,
        *,
        command: str = "GET",
        path: str = "/mcp",
        headers: dict[str, str] | None = None,
        body: bytes = b"",
    ) -> None:
        from email.message import Message

        self.command = command
        self.path = path
        self.headers = Message()
        for k, v in (headers or {}).items():
            self.headers[k] = v
        self.rfile = io.BytesIO(body)
        self.wfile = io.BytesIO()
        self.close_connection = False
        self.client_address = ("127.0.0.1", 54321)
        self.server = type("_FakeServer", (), {"server_address": ("127.0.0.1", 49620)})()
        self.connection = None
        self.status_code: int | None = None
        self.sent_headers: dict[str, str] = {}

    def send_response(self, code: int, _message: str | None = None) -> None:
        self.status_code = code

    def send_header(self, keyword: str, value: str) -> None:
        self.sent_headers[keyword.lower()] = value

    def end_headers(self) -> None:
        return None


@pytest.mark.integration
def test_draining_rejects_mcp_get_with_session_id_and_preserves_delete_and_tools_list(
    tmp_path: pathlib.Path,
) -> None:
    with running_bridge_with_mcp(tmp_path) as bridge:
        base_url = f"http://127.0.0.1:{bridge.port}"

        init_body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": LATEST_MODERN_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "pytest-drain-client", "version": "1.0.0"},
                },
            }
        ).encode("utf-8")
        init_req = urllib.request.Request(
            f"{base_url}/mcp",
            data=init_body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
        )
        init_code, init_hdrs, _ = _no_proxy_open(init_req)
        assert init_code == 200
        session_id = init_hdrs.get("mcp-session-id")
        assert session_id

        drain_req = urllib.request.Request(
            f"{base_url}/control/drain",
            data=b"{}",
            method="POST",
            headers={
                "Content-Type": "application/json",
                CONTROL_STOP_HEADER: CONTROL_DRAIN_VALUE,
            },
        )
        dc, _, draw = _no_proxy_open(drain_req)
        assert dc == 200
        assert json.loads(draw.decode("utf-8"))["draining"] is True

        # Existing session GET /mcp (SSE stream reconnect) must be rejected with 503 during drain.
        get_req = urllib.request.Request(
            f"{base_url}/mcp",
            method="GET",
            headers={
                "Accept": "text/event-stream",
                "Mcp-Session-Id": session_id,
            },
        )
        gcode, ghdrs, graw = _no_proxy_open(get_req)
        assert gcode == 503
        assert ghdrs.get("retry-after") == "1"
        assert json.loads(graw.decode("utf-8"))["error_code"] == "DAEMON_DRAINING"
        assert bridge.mcp_host is not None
        assert not any(is_idle for _, is_idle in bridge.mcp_host._active_disconnects.values())

        # Existing session POST tools/list and DELETE session cleanup remain allowed during drain.
        list_req = urllib.request.Request(
            f"{base_url}/mcp",
            data=json.dumps(
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
            ).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "Mcp-Session-Id": session_id,
            },
        )
        lcode, _, _ = _no_proxy_open(list_req)
        assert lcode == 200

        del_req = urllib.request.Request(
            f"{base_url}/mcp",
            method="DELETE",
            headers={"Mcp-Session-Id": session_id},
        )
        del_code, _, _ = _no_proxy_open(del_req)
        assert del_code in (200, 204)


def _make_test_mcp_host(*, autostart: bool = True) -> McpAsgiHost:
    runtime = McpRuntimeContext(
        profile=STANDARD_PROFILE,
        dynamic_toolsets=False,
        log_stream=io.StringIO(),
    )
    mcp_server = McpAppBuilder().include_routers(_make_test_routers()).build(runtime)
    return McpAsgiHost(mcp_server, autostart=autostart)


@pytest.mark.integration
def test_asgi_host_persists_draining_for_idle_get() -> None:
    host = _make_test_mcp_host()
    try:
        host.begin_drain()
        assert host._draining is True

        handler = _FakeHttpHandler(
            command="GET",
            path="/mcp",
            headers={"Accept": "text/event-stream", "Mcp-Session-Id": "sess-123"},
        )
        obs_status, obs_result, obs_error = host.handle_http(handler)  # type: ignore[arg-type]
        assert obs_status == "failed"
        assert obs_result["http_status"] == 503
        assert obs_error == "DAEMON_DRAINING"
        assert handler.status_code == 503
        assert handler.sent_headers.get("retry-after") == "1"
        assert json.loads(handler.wfile.getvalue().decode("utf-8"))["error_code"] == (
            "DAEMON_DRAINING"
        )
        assert host._active_disconnects == {}
    finally:
        host.close()

    # Draining before lazy start on an autostart=False host must also persist across start().
    lazy_host = _make_test_mcp_host(autostart=False)
    try:
        lazy_host.begin_drain()
        assert lazy_host._draining is True
        lazy_handler = _FakeHttpHandler(
            command="GET",
            path="/mcp",
            headers={"Accept": "text/event-stream", "Mcp-Session-Id": "sess-lazy"},
        )
        obs_status, obs_result, obs_error = lazy_host.handle_http(lazy_handler)  # type: ignore[arg-type]
        assert obs_status == "failed"
        assert obs_result["http_status"] == 503
        assert obs_error == "DAEMON_DRAINING"
        assert lazy_host._draining is True
    finally:
        lazy_host.close()


@pytest.mark.integration
def test_asgi_host_latches_disconnect_when_begin_drain_races_drive_asgi_startup() -> None:
    host = _make_test_mcp_host()
    try:
        received_disconnect = threading.Event()

        async def _fake_sse_app(scope: Any, receive: Any, send: Any) -> None:
            first = await receive()
            assert first["type"] == "http.request"
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [(b"content-type", b"text/event-stream")],
                }
            )
            second = await receive()
            if second.get("type") == "http.disconnect":
                received_disconnect.set()
            await send({"type": "http.response.body", "body": b"", "more_body": False})

        host._asgi_app = _fake_sse_app

        orig_register = host._register_disconnect

        def _racing_register(callback: Any, *, is_idle_get: bool) -> int | None:
            sid = orig_register(callback, is_idle_get=is_idle_get)
            # Fire begin_drain() synchronously before _drive_asgi() is even scheduled on the loop.
            host.begin_drain()
            host.begin_drain()
            return sid

        host._register_disconnect = _racing_register  # type: ignore[method-assign]

        handler = _FakeHttpHandler(
            command="GET",
            path="/mcp",
            headers={"Accept": "text/event-stream"},
        )
        outcome: dict[str, Any] = {}

        def _run_request() -> None:
            outcome["result"] = host.handle_http(handler)  # type: ignore[arg-type]

        worker = threading.Thread(target=_run_request, daemon=True)
        worker.start()
        worker.join(timeout=3.0)

        assert not worker.is_alive(), "handle_http hung after begin_drain raced _drive_asgi startup"
        assert received_disconnect.is_set()
        assert outcome["result"][0] == "completed"
        assert outcome["result"][1]["http_status"] == 200
        assert host._active_disconnects == {}
    finally:
        host.close()


def _modern_rpc_post(
    url: str,
    *,
    rpc_id: int,
    method: str,
    params: dict[str, Any],
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], dict[str, Any]]:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": LATEST_MODERN_VERSION,
        "Mcp-Method": method,
    }
    if method == "tools/call" and isinstance(params.get("name"), str):
        headers["Mcp-Name"] = params["name"]
    elif method == "resources/read" and isinstance(params.get("uri"), str):
        headers["Mcp-Name"] = params["uri"]
    if extra_headers:
        headers.update(extra_headers)
    envelope_params = {
        **params,
        "_meta": {
            PROTOCOL_VERSION_META_KEY: LATEST_MODERN_VERSION,
            CLIENT_CAPABILITIES_META_KEY: {},
        },
    }
    body = json.dumps(
        {"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": envelope_params}
    ).encode("utf-8")
    code, resp_headers, raw = _no_proxy_open(
        urllib.request.Request(url, data=body, headers=headers),
        timeout=30.0,
    )
    return code, resp_headers, json.loads(raw.decode("utf-8"))


@pytest.mark.integration
def test_modern_streamable_http_client_binding_continuity_and_isolation(
    tmp_path: pathlib.Path,
) -> None:
    """Modern 2026-07-28 HTTP keeps handles/artifacts for explicit X-EprjPhys-Client-Id and isolates others."""
    demo_path = str(demo_board_path())
    with BridgeServer("127.0.0.1", 0, cache_dir=tmp_path / "cache", quiet=True) as bridge:
        assert bridge.mcp_host is not None
        assert bridge.mcp_host.static_server is not None
        bridge.mcp_host.static_server.runtime.max_inline_chars = 1200

        thread = threading.Thread(
            target=bridge.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        thread.start()
        try:
            url = f"http://127.0.0.1:{bridge.port}/mcp/static"
            client_a_headers = {"X-EprjPhys-Client-Id": "modern-client-alpha"}
            client_b_headers = {"X-EprjPhys-Client-Id": "modern-client-beta"}
            origin_headers = {
                "X-EprjPhys-Client-Id": "modern-client-alpha",
                "Origin": "http://localhost:3000",
            }

            # 1. Client A validates demo board -> receives board_ref without Mcp-Session-Id header.
            code, hdrs, val_msg = _modern_rpc_post(
                url,
                rpc_id=1,
                method="tools/call",
                params={
                    "name": "eprjphys_board_validate",
                    "arguments": {"board_path": demo_path, "include_image": False},
                },
                extra_headers=client_a_headers,
            )
            assert code == 200 and "mcp-session-id" not in hdrs
            val_res = val_msg["result"]
            assert not val_res.get("isError")
            board_ref = str(val_res["structuredContent"]["board_ref"])
            assert board_ref.startswith("c_")

            # 2. Client A immediately calls eprjphys_board_pinout with board_ref -> succeeds.
            code, hdrs, pin_msg = _modern_rpc_post(
                url,
                rpc_id=2,
                method="tools/call",
                params={
                    "name": "eprjphys_board_pinout",
                    "arguments": {"board_ref": board_ref},
                },
                extra_headers=client_a_headers,
            )
            assert code == 200 and "mcp-session-id" not in hdrs
            pin_res = pin_msg["result"]
            assert not pin_res.get("isError")
            assert pin_res["structuredContent"]["ok"] is True

            # 3. Client A triggers a spilled artifact and reads both board summary and artifact resources.
            code, _, dfm_msg = _modern_rpc_post(
                url,
                rpc_id=3,
                method="tools/call",
                params={
                    "name": "eprjphys_ci_dfm",
                    "arguments": {"board_ref": board_ref, "response_detail": "full"},
                },
                extra_headers=client_a_headers,
            )
            assert code == 200
            dfm_sc = dfm_msg["result"]["structuredContent"]
            assert dfm_sc.get("truncated") is True
            artifact_id = str(dfm_sc["artifact_id"])
            assert artifact_id.startswith("a_")

            code, _, board_res = _modern_rpc_post(
                url,
                rpc_id=4,
                method="resources/read",
                params={"uri": f"eprjphys://boards/{board_ref}/summary"},
                extra_headers=client_a_headers,
            )
            assert code == 200 and "result" in board_res
            assert json.loads(board_res["result"]["contents"][0]["text"])["board_ref"] == board_ref

            code, _, art_res = _modern_rpc_post(
                url,
                rpc_id=5,
                method="resources/read",
                params={"uri": f"eprjphys://artifacts/{artifact_id}"},
                extra_headers=client_a_headers,
            )
            assert code == 200 and "result" in art_res
            assert len(art_res["result"]["contents"][0]["text"]) > 0

            # 4. Client B (different client ID) and Client C (different Origin) get HANDLE_NOT_FOUND.
            for idx, other_headers in enumerate((client_b_headers, origin_headers), start=10):
                code, _, probe_msg = _modern_rpc_post(
                    url,
                    rpc_id=idx,
                    method="tools/call",
                    params={
                        "name": "eprjphys_board_pinout",
                        "arguments": {"board_ref": board_ref},
                    },
                    extra_headers=other_headers,
                )
                assert code == 200
                probe_res = probe_msg["result"]
                assert probe_res.get("isError") is True
                assert probe_res["structuredContent"]["error_code"] == "HANDLE_NOT_FOUND"

            # Client B also cannot read Client A's artifact or board snapshot.
            code, _, art_b = _modern_rpc_post(
                url,
                rpc_id=12,
                method="resources/read",
                params={"uri": f"eprjphys://artifacts/{artifact_id}"},
                extra_headers=client_b_headers,
            )
            assert code == 200 and art_b["error"]["data"]["error_code"] == "ARTIFACT_NOT_FOUND"

            # 5. Anonymous callers without X-EprjPhys-Client-Id fail closed per request.
            code, _, anon_val = _modern_rpc_post(
                url,
                rpc_id=20,
                method="tools/call",
                params={
                    "name": "eprjphys_board_validate",
                    "arguments": {"board_path": demo_path, "include_image": False},
                },
            )
            assert code == 200 and not anon_val["result"].get("isError")
            anon_ref = str(anon_val["result"]["structuredContent"]["board_ref"])

            code, _, anon_pin = _modern_rpc_post(
                url,
                rpc_id=21,
                method="tools/call",
                params={
                    "name": "eprjphys_board_pinout",
                    "arguments": {"board_ref": anon_ref},
                },
            )
            assert code == 200
            assert anon_pin["result"].get("isError") is True
            assert anon_pin["result"]["structuredContent"]["error_code"] == "HANDLE_NOT_FOUND"
        finally:
            bridge.shutdown()
            thread.join(timeout=5.0)


@pytest.mark.integration
@pytest.mark.anyio
async def test_modern_stdio_tunnel_preserves_board_ref_and_isolates_concurrent_tunnels(
    tmp_path: pathlib.Path,
) -> None:
    """Modern 2026-07-28 stdio tunnels preserve board_ref across calls and stay isolated from each other."""
    demo_path = str(demo_board_path())

    @contextmanager
    def _running_real_bridge() -> Iterator[BridgeServer]:
        with BridgeServer("127.0.0.1", 0, cache_dir=tmp_path / "cache", quiet=True) as bridge:
            thread = threading.Thread(
                target=bridge.serve_forever,
                kwargs={"poll_interval": 0.05},
                daemon=True,
            )
            thread.start()
            try:
                yield bridge
            finally:
                bridge.shutdown()
                thread.join(timeout=5.0)

    async def _run_tunnel_client(
        tg: anyio.abc.TaskGroup,
        bridge: BridgeServer,
    ) -> tuple[
        anyio.streams.memory.MemoryObjectReceiveStream[SessionMessage | Exception],
        anyio.streams.memory.MemoryObjectSendStream[SessionMessage],
    ]:
        cfg = DaemonConfig(host="127.0.0.1", port=bridge.port)
        c2t_pipe = _AsyncLinePipe()
        t2c_pipe = _AsyncLinePipe()
        client_in_send, client_in_recv = anyio.create_memory_object_stream[
            SessionMessage | Exception
        ](16)
        client_out_send, client_out_recv = anyio.create_memory_object_stream[SessionMessage](16)

        async def _pump_to_tunnel() -> None:
            async with client_out_recv:
                async for msg in client_out_recv:
                    line = msg.message.model_dump_json(by_alias=True, exclude_unset=True)
                    await c2t_pipe.write(line + "\n")
                    await c2t_pipe.flush()
            await c2t_pipe.aclose()

        async def _pump_from_tunnel() -> None:
            async with client_in_send:
                async for line in t2c_pipe:
                    if not line.strip():
                        continue
                    parsed = types.jsonrpc_message_adapter.validate_json(line, by_name=False)
                    await client_in_send.send(SessionMessage(parsed))

        async def _drive_tunnel() -> None:
            try:
                await run_stdio_tunnel_async(
                    daemon_config=cfg,
                    expected_abi=bridge.abi_fingerprint,
                    heartbeat_interval_s=0.1,
                    stdin=c2t_pipe,  # type: ignore[arg-type]
                    stdout=t2c_pipe,  # type: ignore[arg-type]
                )
            finally:
                await t2c_pipe.aclose()

        tg.start_soon(_drive_tunnel)
        tg.start_soon(_pump_to_tunnel)
        tg.start_soon(_pump_from_tunnel)
        return client_in_recv, client_out_send

    with _running_real_bridge() as bridge:
        async with anyio.create_task_group() as tg:
            a_recv, a_send = await _run_tunnel_client(tg, bridge)
            b_recv, b_send = await _run_tunnel_client(tg, bridge)
            try:
                async with (
                    ClientSession(a_recv, a_send, validate_tool_results=True) as session_a,
                    ClientSession(b_recv, b_send, validate_tool_results=True) as session_b,
                ):
                    await session_a.discover()
                    await session_b.discover()

                    val_a = await session_a.call_tool(
                        "eprjphys_board_validate",
                        {"board_path": demo_path, "include_image": False},
                    )
                    assert not val_a.is_error and val_a.structured_content
                    board_ref = str(val_a.structured_content["board_ref"])
                    assert board_ref.startswith("c_")

                    pin_a = await session_a.call_tool(
                        "eprjphys_kit_write",
                        {"name": "eprjphys_board_pinout", "arguments": {"board_ref": board_ref}},
                    )
                    assert not pin_a.is_error and pin_a.structured_content
                    assert pin_a.structured_content["ok"] is True

                    summary_a = await session_a.read_resource(
                        f"eprjphys://boards/{board_ref}/summary"
                    )
                    assert json.loads(summary_a.contents[0].text)["board_ref"] == board_ref  # type: ignore[union-attr]

                    pin_b = await session_b.call_tool(
                        "eprjphys_kit_write",
                        {"name": "eprjphys_board_pinout", "arguments": {"board_ref": board_ref}},
                    )
                    assert pin_b.is_error is True and pin_b.structured_content
                    assert pin_b.structured_content["error_code"] == "HANDLE_NOT_FOUND"
            finally:
                await a_send.aclose()
                await b_send.aclose()


