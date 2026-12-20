"""Tests for MCP v2 Streamable HTTP ASGI host, Origin security, draining, and stdio tunnel."""

import io
import json
import os
import pathlib
import secrets
import sys
import threading
import urllib.error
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
from pydantic import Field

from conftest import STANDARD_TOOL_NAMES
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
from eprjphys.mcp.session_binding import SESSION_HEADER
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

            # Enabling 'power' triggers notifications/tools/list_changed over GET /mcp SSE stream!
            await anyio.sleep(0.05)  # allow background GET SSE stream setup
            enable_res = await session.call_tool(
                KIT_TOOLS_NAME,
                {"action": "enable", "toolsets": ["power"]},
            )
            assert enable_res.is_error is False

            with anyio.move_on_after(2.0):
                while not any(
                    n.method == "notifications/tools/list_changed" for n in received_notifications
                ):
                    await anyio.sleep(0.03)
            assert any(
                n.method == "notifications/tools/list_changed" for n in received_notifications
            )

            power_res = await session.call_tool("eprjphys_power_solve", {"label": "VDD_CORE"})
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
                en = await session.call_tool(
                    KIT_TOOLS_NAME,
                    {"action": "enable", "toolsets": ["power"]},
                )
                assert en.is_error is False

                with anyio.move_on_after(2.0):
                    while not any(
                        n.method == "notifications/tools/list_changed" for n in notifications
                    ):
                        await anyio.sleep(0.03)
                assert any(n.method == "notifications/tools/list_changed" for n in notifications)

            # Closing client_out_send closes c2t_pipe -> tunnel exits cleanly & releases lease!
            await client_out_send.aclose()

        assert bridge.life.snapshot()["clients"].get("mcp", 0) == 0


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
        #    unlocks `power`, and reports the same abi_fingerprint!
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
            initial_tools = {t.name for t in (await dyn_session.list_tools()).tools}
            assert initial_tools == DYNAMIC_DISCOVERY_TOOL_NAMES
            assert KIT_TOOLS_NAME in initial_tools

            unlock = await dyn_session.call_tool(
                KIT_TOOLS_NAME,
                {"action": "enable", "toolsets": ["power"]},
            )
            assert unlock.is_error is False
            after_tools = {t.name for t in (await dyn_session.list_tools()).tools}
            assert after_tools == initial_tools | {
                t.name for t in std_tools if t.name.startswith("eprjphys_power_")
            }
            assert "eprjphys_power_solve" in after_tools

            dyn_status = await dyn_session.read_resource(SYSTEM_STATUS_URI)
            dyn_status_json = json.loads(dyn_status.contents[0].text)
            assert dyn_status_json["abi_fingerprint"] == daemon_abi
            assert dyn_status_json["dynamic_toolsets"] is True
    finally:
        bridge.shutdown()
        bridge.server_close()
        thread.join(timeout=5.0)


@pytest.mark.anyio
async def test_modern_http_dynamic_sessions_require_isolated_bindings(
    tmp_path: pathlib.Path,
) -> None:
    with running_bridge_with_mcp(tmp_path, dynamic_toolsets=True) as bridge:
        url = f"http://127.0.0.1:{bridge.port}/mcp"
        first = secrets.token_hex(32)
        second = secrets.token_hex(32)
        for index, key in enumerate((None, first, second, first)):
            headers = {SESSION_HEADER: key} if key else {}
            async with (
                httpx2.AsyncClient(headers=headers, trust_env=False) as http,
                streamable_http_client(url, http_client=http) as streams,
                ClientSession(*streams) as session,
            ):
                await session.discover()
                names = {t.name for t in (await session.list_tools()).tools}
                assert ("eprjphys_power_solve" in names) == (index == 3)
                if key == second:
                    assert "eprjphys_power_solve" not in names
                    continue
                changed = await session.call_tool(
                    KIT_TOOLS_NAME, {"action": "enable", "toolsets": ["power"]}
                )
                assert changed.structured_content is not None
                if key is None:
                    assert changed.is_error
                    assert changed.structured_content["error_code"] == "TOOLSET_SESSION_REQUIRED"
                else:
                    assert not changed.is_error
                    assert "eprjphys_power_solve" in {
                        t.name for t in (await session.list_tools()).tools
                    }
                    assert changed.structured_content["list_changed"] == (
                        "eprjphys_power_solve" not in names
                    )
