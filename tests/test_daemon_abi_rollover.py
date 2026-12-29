"""Tests for zero-skew daemon ABI handshake, draining, and hot-rollover."""

import contextlib
import io
import pathlib
import socket
import threading
import time
import urllib.error
import urllib.request
from typing import Any

import anyio
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import Field

from eprjphys.mcp.asgi_host import McpAsgiHost
from eprjphys.mcp.context import STANDARD_PROFILE, McpRuntimeContext
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.schemas import McpRequestModel
from eprjphys.mcp.toolsets import McpAppBuilder
from eprjphys.server.daemon import (
    CONTROL_DRAIN_VALUE,
    CONTROL_STOP_HEADER,
    DaemonConfig,
    ensure_daemon,
    status,
    stop,
    validate_drain_request,
)
from eprjphys.server.http_bridge import BridgeServer


class SlowWorkRequest(McpRequestModel):
    tag: str = Field(default="run-1")


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _spawn_inproc_bridge_daemon(
    *,
    port: int,
    abi_fingerprint: str,
    cache_dir: pathlib.Path,
    entered_event: threading.Event | None = None,
    finish_gate: threading.Event | None = None,
) -> tuple[BridgeServer, threading.Thread]:
    router = DomainRouter(domain="board", default_toolset="board")

    @router.tool(
        "validate",
        description="Test tool that can pause to simulate an in-flight solver run.",
        request_model=SlowWorkRequest,
        lane="normal",
        read_only=True,
    )
    def handle_sanity(req: SlowWorkRequest) -> dict[str, Any]:
        if entered_event is not None:
            entered_event.set()
        if finish_gate is not None:
            finish_gate.wait(timeout=5.0)
        return {"ok": True, "abi": abi_fingerprint, "tag": req.tag}

    server = BridgeServer(
        "127.0.0.1",
        port,
        cache_dir=cache_dir,
        quiet=True,
    )
    server.abi_fingerprint = abi_fingerprint
    runtime = McpRuntimeContext(
        profile=STANDARD_PROFILE,
        bridge_server=server,
        log_stream=io.StringIO(),
    )
    mcp_server = McpAppBuilder().include_router(router).build(runtime)
    server.mcp_host = McpAsgiHost(mcp_server)

    def _serve_and_close() -> None:
        try:
            server.serve_forever(poll_interval=0.05)
        finally:
            server.server_close()

    thread = threading.Thread(
        target=_serve_and_close,
        daemon=True,
    )
    thread.start()
    return server, thread


def test_validate_drain_request_csrf_guards() -> None:
    code, body = validate_drain_request({})
    assert code == 403 and body["error_code"] == "CSRF_FORBIDDEN"

    code, body = validate_drain_request({CONTROL_STOP_HEADER: "stop"})
    assert code == 403 and body["error_code"] == "CSRF_FORBIDDEN"

    code, body = validate_drain_request(
        {"Origin": "https://evil.example", CONTROL_STOP_HEADER: CONTROL_DRAIN_VALUE}
    )
    assert code == 403 and body["error_code"] == "CSRF_FORBIDDEN"

    code, body = validate_drain_request({CONTROL_STOP_HEADER: CONTROL_DRAIN_VALUE})
    assert code == 200 and body["draining"] is True


def test_ensure_daemon_reuses_matching_abi_without_rollover(tmp_path: pathlib.Path) -> None:
    port = _pick_free_port()
    srv, thread = _spawn_inproc_bridge_daemon(
        port=port,
        abi_fingerprint="abi1-same-version",
        cache_dir=tmp_path / "cache_same",
    )
    spawn_count = 0

    def _unexpected_spawner(_cmd: Any, _log: pathlib.Path, _env: Any) -> None:
        nonlocal spawn_count
        spawn_count += 1

    try:
        cfg = DaemonConfig(host="127.0.0.1", port=port, poll_interval_s=0.05)
        st = ensure_daemon(
            cfg,
            expected_abi="abi1-same-version",
            spawner=_unexpected_spawner,
        )
        assert st.state == "running"
        assert st.payload is not None
        assert st.payload["abi_fingerprint"] == "abi1-same-version"
        assert spawn_count == 0
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5.0)


def test_ensure_daemon_graceful_drain_and_hot_rollover_with_inflight_request(
    tmp_path: pathlib.Path,
) -> None:
    port = _pick_free_port()
    entered_tool = threading.Event()
    allow_finish = threading.Event()

    old_srv, old_thread = _spawn_inproc_bridge_daemon(
        port=port,
        abi_fingerprint="abi1-stale-wheel-a",
        cache_dir=tmp_path / "cache_old",
        entered_event=entered_tool,
        finish_gate=allow_finish,
    )

    new_holder: list[tuple[BridgeServer, threading.Thread]] = []
    inflight_results: list[dict[str, Any]] = []
    inflight_errors: list[BaseException] = []

    def _run_inflight_client() -> None:
        async def _call() -> None:
            async with (
                streamable_http_client(
                    f"http://127.0.0.1:{port}/mcp",
                    terminate_on_close=False,
                ) as (r_stream, w_stream),
                ClientSession(r_stream, w_stream, validate_tool_results=True) as session,
            ):
                await session.initialize()
                await session.list_tools()
                res = await session.call_tool("eprjphys_board_validate", {"tag": "inflight-job"})
                assert res.is_error is False
                assert isinstance(res.structured_content, dict)
                inflight_results.append(res.structured_content)

        try:
            anyio.run(_call)
        except BaseException as exc:
            inflight_errors.append(exc)

    client_thread = threading.Thread(target=_run_inflight_client, daemon=True)
    client_thread.start()

    try:
        assert entered_tool.wait(timeout=5.0), "In-flight tool call did not enter handler"

        cfg = DaemonConfig(
            host="127.0.0.1",
            port=port,
            poll_interval_s=0.05,
            start_timeout_s=8.0,
            stop_timeout_s=5.0,
        )

        # Confirm OldDaemon currently reports stale ABI and active_requests >= 1.
        before = status(cfg)
        assert before.state == "running"
        assert before.payload is not None
        assert before.payload["abi_fingerprint"] == "abi1-stale-wheel-a"
        assert before.payload["active_requests"] >= 1

        def _spawn_new_daemon(_cmd: Any, _log: pathlib.Path, _env: Any) -> None:
            old_thread.join(timeout=3.0)
            fresh_srv, fresh_thread = _spawn_inproc_bridge_daemon(
                port=port,
                abi_fingerprint="abi1-fresh-wheel-b",
                cache_dir=tmp_path / "cache_new",
            )
            new_holder.append((fresh_srv, fresh_thread))

        rollover_out: list[Any] = []
        rollover_err: list[BaseException] = []

        def _run_rollover() -> None:
            try:
                rolled = ensure_daemon(
                    cfg,
                    expected_abi="abi1-fresh-wheel-b",
                    drain_timeout_s=5.0,
                    spawner=_spawn_new_daemon,
                )
                rollover_out.append(rolled)
            except BaseException as exc:
                rollover_err.append(exc)

        rollover_thread = threading.Thread(target=_run_rollover, daemon=True)
        rollover_thread.start()

        # Wait until OldDaemon enters draining mode while the in-flight request is still active!
        deadline = time.monotonic() + 3.0
        while not old_srv.draining and time.monotonic() < deadline:
            time.sleep(0.02)
        assert old_srv.draining is True

        # Verify a brand-new /mcp request during drain gets 503 Retry-After: 1.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        late_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/mcp",
            data=b"{}",
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with pytest.raises(urllib.error.HTTPError) as late_exc:
            opener.open(late_req, timeout=2.0)
        assert late_exc.value.code == 503
        assert late_exc.value.headers.get("Retry-After") == "1"

        # Now release the in-flight tool call so it completes gracefully before OldDaemon stops!
        allow_finish.set()
        client_thread.join(timeout=5.0)
        rollover_thread.join(timeout=8.0)

        assert inflight_errors == []
        assert inflight_results == [
            {"ok": True, "abi": "abi1-stale-wheel-a", "tag": "inflight-job"}
        ]
        assert rollover_err == []
        assert len(rollover_out) == 1

        rolled_status = rollover_out[0]
        assert rolled_status.state == "running"
        assert rolled_status.payload["abi_fingerprint"] == "abi1-fresh-wheel-b"
        assert len(new_holder) == 1

        # Verify the newly spawned daemon on the same port serves MCP calls under the new ABI!
        async def _verify_new_daemon() -> dict[str, Any]:
            async with (
                streamable_http_client(f"http://127.0.0.1:{port}/mcp") as (r_s, w_s),
                ClientSession(r_s, w_s, validate_tool_results=True) as session,
            ):
                await session.initialize()
                await session.list_tools()
                res = await session.call_tool("eprjphys_board_validate", {"tag": "post-rollover"})
                assert res.is_error is False
                assert isinstance(res.structured_content, dict)
                return res.structured_content

        fresh_res = anyio.run(_verify_new_daemon)
        assert fresh_res == {"ok": True, "abi": "abi1-fresh-wheel-b", "tag": "post-rollover"}
    finally:
        allow_finish.set()
        with contextlib.suppress(Exception):
            stop(host="127.0.0.1", port=port, wait_offline=False)
        old_srv.shutdown()
        old_srv.server_close()
        old_thread.join(timeout=3.0)
        for srv, thr in new_holder:
            srv.shutdown()
            srv.server_close()
            thr.join(timeout=5.0)


def test_deferred_handoff_waits_for_queue_and_reuses_port_once(tmp_path, monkeypatch):
    from eprjphys.core.vault_crypto import vault_key_scope
    from eprjphys.server import daemon

    port = _pick_free_port()
    cfg = DaemonConfig(port=port, poll_interval_s=0.03, start_timeout_s=6)
    old, old_thread = _spawn_inproc_bridge_daemon(
        port=port, abi_fingerprint="old", cache_dir=tmp_path / "old"
    )
    old.scheduler.capacity = 1
    entered = [threading.Event(), threading.Event()]
    finish = [threading.Event(), threading.Event()]
    results = []
    new_servers = []
    old_instance = old.life.instance

    def solve(index):
        def compute():
            entered[index].set()
            assert finish[index].wait(8)
            results.append(index)

        with vault_key_scope(old.ephemeral_vault_key), old.track_active_request():
            old.scheduler.run("panel", f"solve-{index}", compute)

    def spawn(*_):
        old_thread.join(3)
        assert not old_thread.is_alive()
        new_servers.append(
            _spawn_inproc_bridge_daemon(
                port=port, abi_fingerprint="fresh", cache_dir=tmp_path / "fresh"
            )
        )

    workers = [threading.Thread(target=solve, args=(i,), daemon=True) for i in range(2)]
    try:
        with vault_key_scope(old.ephemeral_vault_key):
            for _ in range(20):
                old.scheduler.run("panel", "history", lambda: None)
        assert len(old.scheduler.snapshot()["recent"]) == 12
        workers[0].start()
        assert entered[0].wait(3)
        workers[1].start()
        deadline = time.monotonic() + 3
        while not old.scheduler.snapshot()["queued"] and time.monotonic() < deadline:
            time.sleep(0.01)
        assert old.scheduler.snapshot()["queued"] == 1
        monkeypatch.setattr(daemon, "drain", lambda *_a, **_kw: pytest.fail("early drain"))
        # Simulate a final request winning admission between status and stop.
        real_stop = daemon.stop
        attempts = []

        def race(*args, **kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                with old.track_active_request():
                    return real_stop(*args, **kwargs)
            return real_stop(*args, **kwargs)

        monkeypatch.setattr(daemon, "stop", race)
        watcher = daemon.schedule_deferred_rollover(
            cfg,
            expected_abi="fresh",
            expected_instance=old_instance,
            runtime_dir=tmp_path / "runtime",
            spawner=spawn,
            poll_interval_s=0.03,
            in_thread=True,
        )
        assert status(cfg).payload["lifecycle_state"] == "READY"
        finish[0].set()
        assert entered[1].wait(3)
        assert not old.draining and not attempts and not new_servers
        finish[1].set()
        assert watcher["_done_event"].wait(10)
        assert watcher["_result_box"]["ok"], watcher["_result_box"]
        assert results == [0, 1] and len(attempts) == 2 and len(new_servers) == 1
        after = status(cfg).payload
        assert after["instance_id"] != old_instance and after["abi_fingerprint"] == "fresh"
        assert after["lifecycle_state"] == "READY"
    finally:
        for gate in finish:
            gate.set()
        for worker in workers:
            if worker.ident:
                worker.join(2)
        for server, thread in [(old, old_thread), *new_servers]:
            if thread.is_alive():
                server.shutdown()
                thread.join(3)
