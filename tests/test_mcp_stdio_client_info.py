"""Regression tests for MCP stdio tunnel disconnect, standalone clientInfo, and strict ints."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp_types import CLIENT_INFO_META_KEY
from mcp_types.jsonrpc import INTERNAL_ERROR, INVALID_PARAMS
from pydantic import ValidationError

from conftest import McpSyncTestClient
from eprjphys.mcp.schemas.board import (
    BoardContrastRequest,
    BoardNeighborhoodRequest,
    BoardPinoutRequest,
    BoardSanityRequest,
    BoardTopologyRequest,
)
from eprjphys.mcp.schemas.common import build_tool_input_schema
from eprjphys.mcp.server import run_standalone_stdio_async
from eprjphys.server.http_bridge import BridgeServer

REPO_ROOT = Path(__file__).resolve().parents[1]
MINI_2L_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "public" / "mini_2layer.epro2"


def _subprocess_env() -> dict[str, str]:
    env = dict(os.environ)
    src_dir = str(REPO_ROOT / "src")
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{existing}" if existing else src_dir
    env["DO_NOT_TRACK"] = "1"
    return env


def _send_json_line(proc: subprocess.Popen[str], obj: dict[str, Any]) -> None:
    assert proc.stdin is not None
    proc.stdin.write(json.dumps(obj) + "\n")
    proc.stdin.flush()


def _read_json_line(proc: subprocess.Popen[str], timeout_s: float = 15.0) -> dict[str, Any]:
    assert proc.stdout is not None
    result_q: queue.Queue[str] = queue.Queue()

    def _reader() -> None:
        result_q.put(proc.stdout.readline())  # type: ignore[union-attr]

    thread = threading.Thread(target=_reader, daemon=True)
    thread.start()
    line = result_q.get(timeout=timeout_s)
    if not line:
        raise EOFError("Unexpected EOF reading MCP stdout.")
    return json.loads(line)


def _terminate_proc(proc: subprocess.Popen[str] | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5.0)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=3.0)


class _AsyncLinePipe:
    """In-memory `anyio.AsyncFile[str]`-compatible pipe for standalone stdio tests."""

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

    def __aiter__(self) -> _AsyncLinePipe:
        return self

    async def __anext__(self) -> str:
        try:
            return await self._recv.receive()
        except anyio.EndOfStream as exc:
            raise StopAsyncIteration from exc


@pytest.mark.integration
def test_subprocess_stdio_tunnel_exits_promptly_when_daemon_stops_with_stdin_open(
    tmp_path: Path,
) -> None:
    """Regression: `eprjphys mcp stdio` must not deadlock on Windows stdin after daemon exit."""
    bridge = BridgeServer(
        "127.0.0.1",
        0,
        cache_dir=tmp_path / "cache",
        quiet=True,
    )
    bridge_thread = threading.Thread(
        target=bridge.serve_forever,
        kwargs={"poll_interval": 0.05},
        daemon=True,
    )
    bridge_thread.start()
    tunnel_proc: subprocess.Popen[str] | None = None
    try:
        tunnel_proc = subprocess.Popen(
            [
                sys.executable,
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
            cwd=str(REPO_ROOT),
            env=_subprocess_env(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        _send_json_line(
            tunnel_proc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "regression-test", "version": "1.0"},
                },
            },
        )
        init_resp = _read_json_line(tunnel_proc, timeout_s=20.0)
        assert "result" in init_resp

        _send_json_line(tunnel_proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        _send_json_line(
            tunnel_proc,
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        list_resp = _read_json_line(tunnel_proc, timeout_s=15.0)
        assert "result" in list_resp
        assert len(list_resp["result"]["tools"]) > 0

        # Stop the daemon mid-session while intentionally keeping tunnel stdin OPEN.
        bridge.shutdown()
        bridge.server_close()
        bridge_thread.join(timeout=5.0)

        _send_json_line(
            tunnel_proc,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "eprjphys_kit_doctor", "arguments": {}},
            },
        )

        # Tunnel must return a JSON-RPC error for the in-flight request AND exit promptly.
        err_resp = _read_json_line(tunnel_proc, timeout_s=10.0)
        assert err_resp["id"] == 3
        assert err_resp["error"]["code"] == INTERNAL_ERROR
        assert "MCP HTTP relay failed" in err_resp["error"]["message"]

        rc = tunnel_proc.wait(timeout=10.0)
        assert rc != 0
    finally:
        _terminate_proc(tunnel_proc)
        try:
            bridge.shutdown()
            bridge.server_close()
        except Exception:
            pass
        bridge_thread.join(timeout=5.0)


@pytest.mark.anyio
async def test_standalone_stdio_enforces_client_info_validation() -> None:
    """Regression: standalone stdio must enforce `validate_client_info()` on initialize & _meta."""
    in_pipe = _AsyncLinePipe()
    out_pipe = _AsyncLinePipe()

    async def _send_req(payload: dict[str, Any]) -> dict[str, Any]:
        await in_pipe.write(json.dumps(payload) + "\n")
        raw = await out_pipe.__anext__()
        return json.loads(raw)

    async def _run_server() -> None:
        try:
            await run_standalone_stdio_async(
                stdin=in_pipe,  # type: ignore[arg-type]
                stdout=out_pipe,  # type: ignore[arg-type]
            )
        finally:
            await out_pipe.aclose()

    async with anyio.create_task_group() as tg:
        tg.start_soon(_run_server)
        try:
            for req_id, bad_client_info in (
                (1, {"name": "", "version": "1.0"}),
                (2, {"name": "   ", "version": "1.0"}),
                (3, {"name": "valid", "version": ""}),
                (4, {"name": "x" * 257, "version": "1.0"}),
                (5, None),
            ):
                params: dict[str, Any] = {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                }
                if bad_client_info is not None:
                    params["clientInfo"] = bad_client_info
                resp = await _send_req(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "method": "initialize",
                        "params": params,
                    }
                )
                assert resp["id"] == req_id
                assert "error" in resp
                assert resp["error"]["code"] == INVALID_PARAMS
                assert "clientInfo" in resp["error"]["message"]

            # Server remains alive and accepts a valid initialize afterward.
            ok_init = await _send_req(
                {
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "clientInfo": {"name": "standalone-qa", "version": "1.0"},
                    },
                }
            )
            assert ok_init["id"] == 10
            assert "result" in ok_init
            await in_pipe.write(
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"
            )

            # Mutating clientInfo mid-session via _meta is rejected.
            mut_resp = await _send_req(
                {
                    "jsonrpc": "2.0",
                    "id": 11,
                    "method": "tools/list",
                    "params": {
                        "_meta": {
                            CLIENT_INFO_META_KEY: {"name": "spoofed-client", "version": "2.0"}
                        }
                    },
                }
            )
            assert mut_resp["id"] == 11
            assert "error" in mut_resp
            assert mut_resp["error"]["code"] == INVALID_PARAMS
            assert "changed" in mut_resp["error"]["message"]

            # Valid tools/list still works.
            ok_list = await _send_req(
                {"jsonrpc": "2.0", "id": 12, "method": "tools/list", "params": {}}
            )
            assert ok_list["id"] == 12
            assert "result" in ok_list
        finally:
            await in_pipe.aclose()


def test_subprocess_standalone_rejects_empty_client_info_and_recovers() -> None:
    """Subprocess verification matching `eprjphys mcp standalone` CLI behavior."""
    proc: subprocess.Popen[str] | None = None
    try:
        proc = subprocess.Popen(
            [sys.executable, "-m", "eprjphys", "mcp", "standalone"],
            cwd=str(REPO_ROOT),
            env=_subprocess_env(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        _send_json_line(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "", "version": "1.0"},
                },
            },
        )
        bad_resp = _read_json_line(proc, timeout_s=20.0)
        assert bad_resp["id"] == 1
        assert "error" in bad_resp
        assert bad_resp["error"]["code"] == INVALID_PARAMS

        _send_json_line(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "valid-cli", "version": "1.0"},
                },
            },
        )
        ok_resp = _read_json_line(proc, timeout_s=15.0)
        assert ok_resp["id"] == 2
        assert "result" in ok_resp

        assert proc.stdin is not None
        proc.stdin.close()
        assert proc.wait(timeout=10.0) == 0
    finally:
        _terminate_proc(proc)


@pytest.mark.integration
def test_board_schema_strict_int_rejects_booleans() -> None:
    """Regression: `BoardNeighborhoodRequest.limit` and sibling board int fields reject bools."""
    # Direct Pydantic schema validation checks.
    for bad_kwargs in (
        {"board_path": "a.epro2", "limit": True},
        {"board_path": "a.epro2", "limit": False},
        {"board_path": "a.epro2", "offset": True},
        {"board_path": "a.epro2", "refs": ["U1"], "after_pcb_index": True},
    ):
        with pytest.raises(ValidationError):
            BoardNeighborhoodRequest(**bad_kwargs)

    with pytest.raises(ValidationError):
        BoardSanityRequest(list_stackup_presets=True, layer_count=True)
    with pytest.raises(ValidationError):
        BoardContrastRequest(limit=True)
    with pytest.raises(ValidationError):
        BoardContrastRequest(max_rails=True)
    with pytest.raises(ValidationError):
        BoardTopologyRequest(board_path="a.epro2", limit=True)
    with pytest.raises(ValidationError):
        BoardTopologyRequest(board_path="a.epro2", max_hops=True)
    with pytest.raises(ValidationError):
        BoardTopologyRequest(board_path="a.epro2", offset=True)
    with pytest.raises(ValidationError):
        BoardPinoutRequest(board_path="a.epro2", limit=True)
    with pytest.raises(ValidationError):
        BoardPinoutRequest(board_path="a.epro2", offset=True)

    # Valid integer inputs remain accepted and JSON schema stays compact integer.
    req = BoardNeighborhoodRequest(board_path="a.epro2", limit=5, offset=0)
    assert req.limit == 5
    assert req.offset == 0
    schema = build_tool_input_schema(BoardNeighborhoodRequest)
    assert schema["properties"]["limit"]["type"] == ["integer", "null"]

    # End-to-end MCP tool boundary check on `eprjphys_board_inspect`.
    client = McpSyncTestClient()
    bad_res = client.call_tool(
        "eprjphys_board_inspect",
        {"board_path": str(MINI_2L_FIXTURE), "limit": True},
    )
    assert bad_res.is_error is True
    bad_payload = client.call_dict(
        "eprjphys_board_inspect",
        {"board_path": str(MINI_2L_FIXTURE), "limit": True},
    )
    assert bad_payload["ok"] is False
    assert bad_payload["error_code"] == "INVALID_ARGUMENT"

    ok_res = client.call_tool(
        "eprjphys_board_inspect",
        {"board_path": str(MINI_2L_FIXTURE), "limit": 2},
    )
    assert ok_res.is_error is False


@pytest.mark.integration
@pytest.mark.skipif(os.name == "nt", reason="POSIX selector polling for non-FIFO stdin")
def test_stdin_chunks_exits_promptly_on_socketpair_pty_and_devnull() -> None:
    """Regression: `_stdin_chunks` must poll socketpairs/PTYs and fall back cleanly on /dev/null."""
    import socket

    from eprjphys.mcp.stdio_tunnel import _stdin_chunks

    # 1. Socketpair (S_ISSOCK): reads data and exits promptly when stopped while peer stays open.
    sock_r, sock_w = socket.socketpair()
    try:
        sock_w.sendall(b"hello-sock\n")
        stopped = threading.Event()
        chunks: list[bytes] = []
        first_chunk = threading.Event()

        def _read_sock() -> None:
            for chunk in _stdin_chunks(sock_r.fileno(), stopped):
                chunks.append(chunk)
                first_chunk.set()

        t = threading.Thread(target=_read_sock, daemon=True)
        t.start()
        assert first_chunk.wait(timeout=1.0)
        assert b"".join(chunks) == b"hello-sock\n"
        stopped.set()
        t.join(timeout=1.0)
        assert not t.is_alive()
    finally:
        sock_r.close()
        sock_w.close()

    # 2. PTY (S_ISCHR): reads data and exits promptly when stopped while master stays open.
    master_fd, slave_fd = os.openpty()
    try:
        os.write(master_fd, b"hello-pty\n")
        stopped = threading.Event()
        chunks = []
        first_chunk = threading.Event()

        def _read_pty() -> None:
            for chunk in _stdin_chunks(slave_fd, stopped):
                chunks.append(chunk)
                first_chunk.set()

        t = threading.Thread(target=_read_pty, daemon=True)
        t.start()
        assert first_chunk.wait(timeout=1.0)
        assert b"hello-pty" in b"".join(chunks)
        stopped.set()
        t.join(timeout=1.0)
        assert not t.is_alive()
    finally:
        os.close(slave_fd)
        os.close(master_fd)

    # 3. /dev/null (S_ISCHR unpollable by Linux epoll): falls back to os.read and yields EOF.
    devnull_fd = os.open(os.devnull, os.O_RDONLY)
    try:
        stopped = threading.Event()
        assert list(_stdin_chunks(devnull_fd, stopped)) == [b""]
    finally:
        os.close(devnull_fd)
