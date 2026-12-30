"""Daemon-origin checks, lifecycle admission, and stdio configuration propagation."""

import http.client
import json
import os
import socket
import threading
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import anyio
import pytest

from eprjphys.mcp.asgi_host import LoopbackOriginGuardMiddleware
from eprjphys.mcp.stdio_tunnel import run_stdio_tunnel_async
from eprjphys.server import build_info, daemon
from eprjphys.server.bridge.handler import _BridgeRequestHandler
from eprjphys.server.http_bridge import BridgeServer


@pytest.mark.parametrize("error", [ConnectionAbortedError, ConnectionResetError])
def test_idle_browser_disconnect_closes_only_the_idle_connection(monkeypatch, error):
    handler = object.__new__(_BridgeRequestHandler)
    handler.raw_requestline = b"GET /health HTTP/1.1\r\n"
    handler.close_connection = False

    def disconnect(self):
        raise error()

    monkeypatch.setattr(BaseHTTPRequestHandler, "handle_one_request", disconnect)
    handler.handle_one_request()
    assert handler.close_connection

    def interrupted_request(self):
        self.raw_requestline = b"POST /api/v1/board HTTP/1.1\r\n"
        raise error()

    monkeypatch.setattr(BaseHTTPRequestHandler, "handle_one_request", interrupted_request)
    with pytest.raises(error):
        handler.handle_one_request()


def test_source_handshake_uses_content_independently_of_git_and_install_time(tmp_path, monkeypatch):
    monkeypatch.delenv(build_info.ABI_FINGERPRINT_ENV, raising=False)
    monkeypatch.setattr(build_info, "_load_compiled_build_constants", lambda: None)
    monkeypatch.setattr(
        build_info, "get_git_short_hash", lambda *_: pytest.fail("ABI must not depend on Git")
    )
    files = []
    for i in (1, 2):
        source = tmp_path / str(i) / "src" / "eprjphys" / "server.py"
        source.parent.mkdir(parents=True)
        source.write_bytes(b"flag = 1")
        os.utime(source, (i * 1000, i * 1000))
        files.append(source)
    first = build_info.get_abi_fingerprint(repo_root=tmp_path / "1")
    assert first == build_info.get_abi_fingerprint(repo_root=tmp_path / "2")
    files[1].write_bytes(b"flag = 2")
    os.utime(files[1], (2000, 2000))
    assert first != build_info.get_abi_fingerprint(repo_root=tmp_path / "2")


def test_build_stamp_uses_one_git_lookup(monkeypatch):
    monkeypatch.delenv(build_info.BUILD_STAMP_ENV, raising=False)
    monkeypatch.setattr(build_info, "DEFAULT_BUILD_STAMP", None)
    revisions = iter(["12ffaba", "nogit"])
    monkeypatch.setattr(build_info, "get_git_short_hash", lambda *_: next(revisions))
    info = build_info.get_build_info()
    assert info["git_commit"] == "12ffaba"
    assert "+12ffaba+" in info["build_stamp"]
    assert next(revisions) == "nogit"


@pytest.fixture
def bridge(tmp_path):
    with BridgeServer("127.0.0.1", 0, cache_dir=tmp_path, quiet=True) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(5)


def _call(server, path, data=None, headers=None):
    conn = http.client.HTTPConnection(*server.server_address, timeout=4)
    try:
        conn.request(
            "GET" if data is None else "POST",
            path,
            body=None if data is None else json.dumps(data),
            headers={"Content-Type": "application/json", **(headers or {})},
        )
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())
    finally:
        conn.close()


@pytest.mark.integration
def test_daemon_and_health_share_identity_and_drain_admission(bridge):
    cfg = daemon.DaemonConfig(port=bridge.port, poll_interval_s=0.02)
    before = daemon.status(cfg)
    daemon.require_compatible(before, cfg, expected_abi=bridge.abi_fingerprint)
    health = _call(bridge, "/health")[1]
    assert health["service"] == before.service == daemon.DAEMON_SERVICE_NAME
    assert health["instance_id"] == before.payload["instance_id"]
    assert health["lifecycle_state"] == "READY"
    assert health["vault_mode"] == "local"
    with bridge.track_active_request():
        with pytest.raises(daemon.DaemonStopRefusedError, match="active"):
            daemon.stop(cfg)
        assert not bridge.life.stopping
        assert daemon.drain(cfg)["draining"]
        assert not bridge.life.stopping
    for path in ("/status", "/health"):
        _, payload = _call(bridge, path)
        assert payload["draining"] is True
        assert payload["lifecycle_state"] == "DRAINING"
    with pytest.raises(daemon.DaemonError, match="draining"):
        daemon.require_compatible(daemon.status(cfg), cfg)
    for path in (
        "/mcp",
        "/api/v1/analyze",
        "/api/v1/lifecycle/register",
        "/api/v1/sessions/dispatch",
    ):
        code, payload = _call(bridge, path, {})
        assert code == 503
        assert payload["error_code"] == "DAEMON_DRAINING"
    headers = {"X-EprjPhys-Client-Id": "tester"}
    assert _call(bridge, "/api/v1/jobs/list", {}, headers)[0] == 200
    assert _call(bridge, "/api/v1/lifecycle/release", {"kind": "cli"}, headers)[0] == 200
    assert daemon.stop(cfg, wait_offline=False)["ok"]
    assert bridge.life.stopping


@pytest.mark.integration
def test_auto_rollover_defers_before_drain_for_unlisted_request(bridge, monkeypatch, tmp_path):
    cfg = daemon.DaemonConfig(port=bridge.port)
    scheduled = []
    monkeypatch.setattr(
        daemon, "schedule_deferred_rollover", lambda cfg, **kw: scheduled.append(kw)
    )
    with bridge.track_active_request():
        with pytest.raises(daemon.DaemonStopRefusedError) as exc:
            daemon.ensure_daemon(
                cfg, expected_abi="fresh", defer_if_busy=True, runtime_dir=tmp_path
            )
        assert exc.value.code == "DAEMON_BUSY"
        assert len(scheduled) == 1
        assert scheduled[0]["expected_instance"] == daemon.status(cfg).payload["instance_id"]
        assert not bridge.draining
        assert _call(bridge, "/health")[1]["lifecycle_state"] == "READY"


@pytest.mark.integration
def test_deferred_watcher_does_not_reclaim_unlisted_request(bridge, monkeypatch, tmp_path):
    cfg = daemon.DaemonConfig(port=bridge.port)
    monkeypatch.setattr(daemon, "ensure_daemon", lambda *a, **kw: pytest.fail("unexpected switch"))
    with bridge.track_active_request():
        result = daemon._run_deferred_rollover_loop(
            cfg, target_abi="fresh", expected_instance=daemon.status(cfg).payload["instance_id"],
            poll_interval_s=0.04, max_wait_s=0.6, stuck_timeout_s=0.2, runtime_dir=tmp_path,
        )
        assert result["reason"] == "timeout"
        assert not bridge.draining


@pytest.mark.integration
def test_retry_after_interrupted_rollover_cancels_detached_read(bridge, monkeypatch):
    from eprjphys.core.vault_crypto import vault_key_scope
    from eprjphys.server.jobs import JobRejectedError
    from eprjphys.solvers.worker_runner import current_cancel

    cfg = daemon.DaemonConfig(port=bridge.port, poll_interval_s=0.02)
    entered = threading.Event()
    cancelled = threading.Event()

    def solve():
        entered.set()
        if current_cancel.get().wait(8):
            cancelled.set()

    def run():
        with (
            vault_key_scope(bridge.ephemeral_vault_key),
            pytest.raises(JobRejectedError, match="CANCELLED"),
        ):
            bridge.scheduler.run("old-panel", "analysis", solve)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    assert entered.wait(2)
    assert daemon.drain(cfg)["draining"]
    assert daemon._needs_rollover(daemon.status(cfg), bridge.abi_fingerprint)
    monkeypatch.setattr(daemon, "can_bind_loopback", lambda *_: bridge.life.stopping)
    started = []
    monkeypatch.setattr(daemon, "_start_locked", lambda *_a, **_kw: started.append(True))
    daemon.ensure_daemon(cfg, expected_abi="fresh", drain_timeout_s=0.1)
    worker.join(2)
    assert cancelled.is_set() and not worker.is_alive()
    assert bridge.life.stopping and started == [True]


@pytest.mark.integration
def test_orphan_recovery_protects_writes_and_live_clients(bridge):
    st = daemon.status(port=bridge.port)
    item = {"id": "read", "lane": "interactive", "subscribers": 1}
    jobs = {"running": 1, "queued": 0, "items": [item]}
    data = {**st.payload, "jobs": jobs, "pending_requests": 1}
    assert daemon._orphaned_reads(replace(st, payload=data)) == ["read"]
    for fields in (
        {"active_plans": 1}, {"has_uncertain": True}, {"peer_count": 1},
        {"pending_requests": 2}, {"clients": {"eda": 1}}, {"clients": {"mcp": 1}},
        {"jobs": {**jobs, "items": [{**item, "lane": "write"}]}},
        {"jobs": {**jobs, "items": [{**item, "subscribers": 2}]}},
    ):
        assert not daemon._orphaned_reads(replace(st, payload={**data, **fields}))


@pytest.mark.integration
@pytest.mark.parametrize("change", ["none", "instance", "write", "subscriber", "pid"])
def test_explicit_recovery_rechecks_target_and_work(bridge, monkeypatch, change):
    from unittest.mock import Mock

    cfg = daemon.DaemonConfig(port=bridge.port, stop_timeout_s=0.01)
    initial = daemon.status(cfg)
    item = {"id": "stuck", "lane": "normal", "subscribers": 0}
    jobs = {"running": 1, "queued": 0, "items": [item]}
    data = {**initial.payload, "jobs": jobs, "draining": True, "lifecycle_state": "DRAINING"}
    old = replace(initial, payload=data)
    updated = {**data}
    if change == "instance":
        updated["instance_id"] = "other"
    if change == "write":
        updated["jobs"] = {**jobs, "items": [{**item, "lane": "write"}]}
    if change == "subscriber":
        updated["clients"] = {"eda": 1}
    new = replace(old, payload=updated, pid=123 if change == "pid" else old.pid)
    probes = iter([old, new, replace(old, state="offline")])
    proc = Mock(pid=old.pid)
    monkeypatch.setattr(daemon, "_engine_process", lambda _: proc)
    monkeypatch.setattr(daemon, "status", lambda _: next(probes))
    monkeypatch.setattr(daemon, "_cancel_orphaned_reads", Mock())
    busy = daemon.DaemonStopRefusedError(
        "busy", code="DAEMON_BUSY", details={"has_uncertain": False, "active_plans": 0}
    )
    monkeypatch.setattr(daemon, "stop", Mock(side_effect=busy))
    if change == "none":
        assert daemon.recover_stuck(cfg, data["instance_id"])["offline_confirmed"]
        proc.terminate.assert_called_once()
    else:
        with pytest.raises(daemon.DaemonError):
            daemon.recover_stuck(cfg, data["instance_id"])
        proc.terminate.assert_not_called()


@pytest.mark.integration
def test_pre_abi_daemon_can_be_replaced_but_never_reused(bridge, monkeypatch):
    from eprjphys.server.http_bridge import _BridgeRequestHandler

    cfg = daemon.DaemonConfig(port=bridge.port, poll_interval_s=0.02)
    original = _BridgeRequestHandler._build_daemon_status_payload

    def legacy(handler):
        payload = original(handler)
        for key in ("abi_fingerprint", "enable_unsafe", "dynamic_toolsets", "draining"):
            del payload[key]
        return {**payload, "version": "0.4.0-dev", "base_version": "0.4.0"}

    monkeypatch.setattr(_BridgeRequestHandler, "_build_daemon_status_payload", legacy)
    old = daemon.status(cfg)
    assert old.state == "running"
    with pytest.raises(daemon.DaemonError, match="Legacy"):
        daemon.require_compatible(old, cfg)
    assert not daemon._legacy_status({**old.payload, "instance_id": ""})
    assert not daemon._legacy_status({**old.payload, "version": "0.4.1"})
    monkeypatch.setattr(daemon, "drain", lambda *_a, **_kw: pytest.fail("legacy has no drain"))
    monkeypatch.setattr(daemon, "can_bind_loopback", lambda *_: bridge.life.stopping)
    monkeypatch.setattr(daemon, "_start_locked", lambda *_a, **_kw: "new")
    assert daemon.ensure_daemon(cfg) == "new"
    assert bridge.life.stopping


@pytest.mark.integration
def test_configuration_source_and_mcp_agent_checks(bridge):
    cfg = daemon.DaemonConfig(port=bridge.port)
    status = daemon.status(cfg)
    dynamic = replace(cfg, extra_args=("--dynamic-toolsets",), mcp_profile="standard")
    daemon.require_compatible(status, dynamic)
    with pytest.raises(daemon.DaemonError, match="enable_unsafe"):
        daemon.require_compatible(status, replace(cfg, extra_args=("--enable-unsafe",)))
    with pytest.raises(daemon.DaemonError, match="ABI mismatch"):
        daemon.require_compatible(status, cfg, expected_abi="incompatible")
    with pytest.raises(daemon.DaemonError, match="PID"):
        daemon.verify_listener(replace(status, pid=0))
    with pytest.raises(daemon.DaemonError, match="dynamic_toolsets"):
        daemon.require_compatible(
            replace(
                status,
                payload={
                    **status.payload,
                    "dynamic_toolsets_available": False,
                    "dynamic_toolsets": False,
                },
            ),
            dynamic,
        )
    code, data = _call(bridge, "/mcp", {}, {"X-EprjPhys-Instance-Id": "stale"})
    assert code == 409 and data["error_code"] == "DAEMON_INSTANCE_CHANGED"
    code, data = _call(bridge, "/mcp", {}, {"X-Forwarded-For": "192.0.2.1"})
    assert code == 403 and data["error_code"] == "MCP_SOURCE_FORBIDDEN"
    for info in ({}, {"name": "", "version": "1"}, {"name": "bad\nagent", "version": "1"}):
        code, data = _call(bridge, "/mcp", {"method": "initialize", "params": {"clientInfo": info}})
        assert code == 400 and data["error_code"] == "INVALID_MCP_CLIENT"
    code, data = _call(bridge, "/status", headers={"X-EprjPhys-Vault-Key": "bad"})
    assert code == 400 and "64 hexadecimal" in json.dumps(data)


@pytest.mark.integration
def test_tunnel_reuses_matching_endpoints_without_restarting_daemon(bridge):
    cfg = daemon.DaemonConfig(port=bridge.port, mcp_profile="standard")
    status = daemon.status(cfg)
    static = replace(cfg, extra_args=("--dynamic-toolsets", "false", "--enable-unsafe=false"))
    daemon.require_compatible(status, static)
    legacy = dict(status.payload)
    legacy.pop("static_toolsets_available")
    with pytest.raises(daemon.DaemonError, match="dynamic_toolsets"):
        daemon.require_compatible(replace(status, payload=legacy), static)
    legacy["dynamic_toolsets"] = False
    daemon.require_compatible(replace(status, payload=legacy), static)
    daemon.require_compatible(replace(status, payload=legacy), cfg)
    with pytest.raises(daemon.DaemonError, match="standalone"):
        daemon.require_compatible(replace(status, payload={**legacy, "enable_unsafe": True}), cfg)
    with pytest.raises(daemon.DaemonError, match="ABI mismatch"):
        daemon.ensure_daemon(cfg, expected_abi="different-abi")
    assert not bridge.life.draining and not bridge.life.stopping


@pytest.mark.integration
def test_stdio_autostart_preserves_extra_args(monkeypatch):
    captured = []

    def capture(cfg, **kwargs):
        assert kwargs["defer_if_busy"] is True
        captured.append(daemon.build_daemon_command(cfg))
        raise daemon.DaemonError("captured")

    monkeypatch.setattr(daemon, "ensure_daemon", capture)
    for args in (("--enable-unsafe",), ("--enable-unsafe", "--dynamic-toolsets")):
        config = daemon.DaemonConfig(port=49621, extra_args=args)
        with pytest.raises(daemon.DaemonError, match="captured"):
            anyio.run(
                lambda config=config: run_stdio_tunnel_async(
                    daemon_config=config, dynamic_toolsets=True
                )
            )
        assert captured[-1][-4:] == ["--port", "49621", "--enable-unsafe", "--dynamic-toolsets"]


@pytest.mark.integration
def test_stdio_without_autostart_still_probes(bridge):
    with pytest.raises(daemon.DaemonError, match="ABI mismatch"):
        anyio.run(
            lambda: run_stdio_tunnel_async(
                port=bridge.port, expected_abi="incompatible", ensure_running=False
            )
        )
    assert "mcp" not in bridge.life.snapshot()["clients"]


@pytest.mark.integration
def test_standard_session_owner_stays_bound_to_endpoint():
    owners = []

    async def app(scope, receive, send):
        owners.append(scope["user"].access_token.client_id)

    middleware = LoopbackOriginGuardMiddleware(app)

    async def exercise():
        for path in ("/mcp", "/mcp", "/mcp/dynamic"):
            scope = {"type": "http", "path": path, "client": ("127.0.0.1", 123), "headers": []}
            await middleware(scope, None, None)

    anyio.run(exercise)
    assert owners[0] == owners[1] != owners[2]


@pytest.mark.integration
def test_status_never_follows_redirect_or_sends_control_to_foreign_port():
    seen = []

    class ForeignHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(302 if self.path == "/status" else 200)
            self.send_header("Location", "/elsewhere")
            self.end_headers()

        def do_POST(self):
            seen.append(self.path)
            self.send_error(404)

    with ThreadingHTTPServer(("127.0.0.1", 0), ForeignHandler) as foreign:
        thread = threading.Thread(target=foreign.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            cfg = daemon.DaemonConfig(port=foreign.server_port)
            assert daemon.status(cfg).state == "foreign_port"
            for command in (daemon.drain, daemon.stop):
                with pytest.raises(daemon.DaemonPortOccupiedError):
                    command(cfg)
            assert seen == ["/status"] * 3
        finally:
            foreign.shutdown()
            thread.join(3)


def test_embedded_vault_binding_can_close_from_another_thread():
    from eprjphys.core.vault_crypto import (
        HostVaultBinding,
        current_vault_key,
        process_vault_key,
        vault_key_scope,
    )

    with vault_key_scope(process_vault_key()):
        key = bytes(range(32))
        binding = HostVaultBinding(key)
        assert current_vault_key() is key
        with vault_key_scope(key[::-1]):
            thread = threading.Thread(target=binding.close)
            thread.start()
            thread.join(3)
            assert current_vault_key() == key[::-1]
        assert current_vault_key() is process_vault_key()


@pytest.mark.integration
@pytest.mark.skipif(not socket.has_ipv6, reason="IPv6 is unavailable")
def test_ipv6_loopback_endpoint_is_usable(tmp_path):
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
            probe.bind(("::1", 0))
    except OSError:
        pytest.skip("IPv6 loopback is unavailable")
    with BridgeServer("::1", 0, cache_dir=tmp_path, quiet=True) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            cfg = daemon.DaemonConfig(host="::1", port=server.port)
            assert cfg.base_url == f"http://[::1]:{server.port}"
            daemon.require_compatible(daemon.status(cfg), cfg)
        finally:
            server.shutdown()
            thread.join(3)


@pytest.mark.integration
def test_stop_timeout_does_not_report_success(bridge, monkeypatch):
    monkeypatch.setattr(bridge, "schedule_shutdown", lambda **kwargs: False)
    cfg = daemon.DaemonConfig(port=bridge.port, stop_timeout_s=0.1, poll_interval_s=0.02)
    result = daemon.stop(cfg)
    assert not result["ok"] and not result["stopped"]
    assert result["error_code"] == "DAEMON_STOP_TIMEOUT"
    assert _call(bridge, "/api/v1/analyze", {})[0] == 503


@pytest.mark.integration
@pytest.mark.parametrize("change_at", [2, 3, 4, 5])
def test_rollover_does_not_stop_replacement_instance(bridge, monkeypatch, change_at):
    cfg = daemon.DaemonConfig(port=bridge.port, poll_interval_s=0.01)
    initial = daemon.status(cfg)
    replacement = replace(initial, payload={**initial.payload, "instance_id": "replacement"})
    calls = 0

    def probe(_cfg):
        nonlocal calls
        calls += 1
        return replacement if calls >= change_at else initial

    monkeypatch.setattr(daemon, "status", probe)
    with pytest.raises(daemon.DaemonError) as caught:
        daemon.ensure_daemon(cfg, expected_abi="new-abi")
    assert caught.value.code == "DAEMON_INSTANCE_CHANGED"
    assert not bridge.life.stopping
    assert bridge.life.draining is (change_at > 3)


@pytest.mark.integration
def test_rollover_requires_compatible_configuration_before_drain(bridge):
    cfg = daemon.DaemonConfig(port=bridge.port, extra_args=("--enable-unsafe",))
    with pytest.raises(daemon.DaemonError) as caught:
        daemon.ensure_daemon(cfg, expected_abi="new-abi")
    assert caught.value.code == "DAEMON_CONFIG_MISMATCH"
    assert not bridge.draining


def test_daemon_python_uses_safe_imports_and_utf8(monkeypatch):
    import sys

    monkeypatch.delattr(sys, "frozen", raising=False)
    cmd = daemon.build_daemon_command(daemon.DaemonConfig())
    assert cmd[1:6] == ["-P", "-X", "utf8", "-m", "eprjphys"]
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert daemon.build_daemon_command(daemon.DaemonConfig())[1:3] == ["daemon", "run"]


@pytest.mark.integration
def test_relative_file_arguments_remain_client_scoped(tmp_path):
    from mcp_types import JSONRPCRequest

    from eprjphys.mcp.stdio_tunnel import _anchor_client_relative_paths
    from eprjphys.services.intent_service import validate_output_file_path

    paths = {
        "base_board",
        "base_repo_root",
        "gateway_export",
        "dsn_input_path",
        "dsn_output_path",
        "ses_input_path",
        "src_path",
        "dst_path",
        "design_path",
        "obj_path",
        "netlist_path",
        "out_csv",
        "out_html",
        "out_md",
        "out_markdown",
    }

    def anchor(args, name="test"):
        req = JSONRPCRequest(
            jsonrpc="2.0", id=1, method="tools/call", params={"name": name, "arguments": args}
        )
        return _anchor_client_relative_paths(req, tmp_path).params["arguments"]

    files = {key: "demo" for key in paths}
    anchored = anchor(files)
    assert all(anchored[key] == str(tmp_path / "demo") for key in paths)
    assert all(files[key] == "demo" for key in paths)
    for via in ("eprjphys_kit_read", "eprjphys_kit_write"):
        envelope = {"name": "target", "arguments": files}
        assert anchor(envelope, via) == {"name": "target", "arguments": anchored}
        assert anchor(envelope) == envelope
        assert anchor({"name": "target"}, via) == {"name": "target"}
    payload = anchor(
        {
            "inputs": ["one.lib", "two.s2p"],
            "output": "../outside.yaml",
            "config": {"intent_path": "nested.yml", "api_path": "eda.invoke"},
            "base": "board.epro2",
            "head": "feature/routing",
            "repo_root": "repo",
            "board_relpath": "original.epro2",
            "base_ref": "release/v1",
        }
    )
    assert payload["inputs"] == [str(tmp_path / f) for f in ("one.lib", "two.s2p")]
    assert payload["output"] == str(tmp_path / ".." / "outside.yaml")
    with pytest.raises(ValueError, match="traversal"):
        validate_output_file_path(payload["output"], allowed_suffixes=(".yaml",))
    assert payload["config"] == {
        "intent_path": str(tmp_path / "nested.yml"),
        "api_path": "eda.invoke",
    }
    assert payload["base"] == str(tmp_path / "board.epro2")
    assert payload["head"] == "feature/routing"
    assert payload["board_relpath"] == "original.epro2"
    assert payload["base_ref"] == "release/v1"
    assert anchor({"base": "v1", "head": "HEAD"}) == {
        "base": "v1",
        "head": "HEAD",
        "repo_root": str(tmp_path),
    }


@pytest.mark.integration
@pytest.mark.parametrize("stream_error", [EOFError("unexpected EOF"), None])
def test_stdio_http_stream_failure_releases_lease_and_fails(bridge, monkeypatch, stream_error):
    from contextlib import asynccontextmanager

    from eprjphys.mcp import stdio_tunnel

    @asynccontextmanager
    async def fake_stream(*args, **kwargs):
        incoming, source = anyio.create_memory_object_stream(1)
        sink, outgoing = anyio.create_memory_object_stream(1)
        async with incoming, outgoing:
            if args:
                if stream_error is not None:
                    await incoming.send(stream_error)
                await incoming.aclose()
            yield source, sink

    monkeypatch.setattr(stdio_tunnel, "stdio_server", fake_stream)
    monkeypatch.setattr(stdio_tunnel, "streamable_http_client", fake_stream)
    with pytest.raises(daemon.DaemonError) as caught:
        anyio.run(
            lambda: run_stdio_tunnel_async(
                port=bridge.port,
                expected_abi=bridge.abi_fingerprint,
                ensure_running=False,
            )
        )
    assert caught.value.code == "MCP_HTTP_RELAY_FAILED"
    assert "mcp" not in bridge.life.snapshot()["clients"]


@pytest.mark.integration
@pytest.mark.parametrize(
    "scenario",
    ["connect_error", "http_409_rollover", "instance_mismatch", "draining"],
)
def test_stdio_heartbeat_failure_unwinds_tunnel(bridge, monkeypatch, scenario):
    from contextlib import asynccontextmanager

    import httpx2

    from eprjphys.mcp import stdio_tunnel

    actions: list[str] = []
    heartbeat_headers: list[dict[str, str]] = []
    orig_instance = bridge.life.instance
    orig_post = httpx2.AsyncClient.post

    @asynccontextmanager
    async def idle_stream(*args, **kwargs):
        incoming, source = anyio.create_memory_object_stream(1)
        sink, outgoing = anyio.create_memory_object_stream(1)
        async with incoming, outgoing:
            yield source, sink

    async def fake_post(self, url, *args, **kwargs):
        action = str(url).rsplit("/", 1)[-1]
        actions.append(action)
        if action == "heartbeat":
            req_headers = dict(self.headers)
            if kwargs.get("headers"):
                req_headers.update(kwargs["headers"])
            heartbeat_headers.append({k.lower(): v for k, v in req_headers.items()})
            req = httpx2.Request("POST", str(url))
            if scenario == "connect_error":
                raise httpx2.ConnectError("daemon stopped", request=req)
            if scenario == "http_409_rollover":
                bridge.life.instance = "rolled-over-instance"
                return await orig_post(self, url, *args, **kwargs)
            if scenario == "instance_mismatch":
                return httpx2.Response(
                    200,
                    json={
                        "ok": True,
                        "instance_id": "different-instance",
                        "lifecycle_state": "READY",
                    },
                    request=req,
                )
            if scenario == "draining":
                return httpx2.Response(
                    200,
                    json={
                        "ok": True,
                        "instance_id": orig_instance,
                        "lifecycle_state": "DRAINING",
                    },
                    request=req,
                )
        return await orig_post(self, url, *args, **kwargs)

    monkeypatch.setattr(stdio_tunnel, "stdio_server", idle_stream)
    monkeypatch.setattr(stdio_tunnel, "streamable_http_client", idle_stream)
    monkeypatch.setattr(httpx2.AsyncClient, "post", fake_post)

    try:
        with pytest.raises(daemon.DaemonError) as caught:
            anyio.run(
                lambda: run_stdio_tunnel_async(
                    port=bridge.port,
                    expected_abi=bridge.abi_fingerprint,
                    ensure_running=False,
                    heartbeat_interval_s=0.02,
                )
            )
    finally:
        bridge.life.instance = orig_instance

    assert caught.value.code == "MCP_HTTP_RELAY_FAILED"
    hb_err = caught.value.__cause__
    assert isinstance(hb_err, daemon.DaemonError)
    assert hb_err.code == "MCP_HEARTBEAT_FAILED"
    assert heartbeat_headers
    assert heartbeat_headers[0].get("x-eprjphys-instance-id") == orig_instance

    if scenario == "connect_error":
        assert isinstance(hb_err.__cause__, httpx2.ConnectError)
        assert "release" not in actions
    elif scenario == "http_409_rollover":
        assert isinstance(hb_err.__cause__, httpx2.HTTPStatusError)
        assert hb_err.__cause__.response.status_code == 409
        assert "release" in actions
    else:
        assert isinstance(hb_err.__cause__, ValueError)
        assert "release" in actions


@pytest.mark.integration
def test_post_lifecycle_release_remains_best_effort():
    import httpx2

    from eprjphys.mcp.stdio_tunnel import _post_lifecycle

    class _FailingClient:
        async def post(self, url, *args, **kwargs):
            raise httpx2.ConnectError("gone", request=httpx2.Request("POST", url))

    anyio.run(
        lambda: _post_lifecycle(
            _FailingClient(),  # type: ignore[arg-type]
            "http://127.0.0.1:1",
            "release",
            client_id="mcp-stdio-test",
            instance_id="inst-1",
        )
    )


@pytest.mark.skipif(not hasattr(os, "fork"), reason="POSIX advisory lock")
def test_startup_lock_serializes_forked_callers(tmp_path, monkeypatch):
    import multiprocessing

    from eprjphys.server.lifecycle import startup_lock

    monkeypatch.setenv("HOME", str(tmp_path))
    ctx = multiprocessing.get_context("fork")
    ready, entered = ctx.Event(), ctx.Event()

    def acquire():
        with startup_lock(49622):
            ready.set()
        with startup_lock(49621):
            entered.set()

    proc = ctx.Process(target=acquire)
    try:
        with startup_lock(49621):
            proc.start()
            assert ready.wait(3)
            assert not entered.wait(0.2)
        assert entered.wait(3)
        proc.join(2)
        assert proc.exitcode == 0
    finally:
        if proc.is_alive():
            proc.terminate()
            proc.join(2)


def test_lease_begin_request_invokes_role_callback_outside_lock():
    from eprjphys.server.broker_lease import BrokerLeaseManager

    lock_free_in_callback = threading.Event()
    callback_error: list[BaseException] = []

    def on_role_change(_broadcast):
        def probe_other_thread():
            try:
                if mgr._lock.acquire(timeout=1.0):
                    mgr._lock.release()
                    lock_free_in_callback.set()
            except BaseException as exc:
                callback_error.append(exc)

        t = threading.Thread(target=probe_other_thread, daemon=True)
        t.start()
        t.join(timeout=2.0)

    mgr = BrokerLeaseManager(on_role_change=on_role_change)
    mgr.register_peer("win-1", document_uuid="doc-1", connected_at=1.0)
    mgr.register_peer("win-2", document_uuid="doc-2", connected_at=2.0)
    lock_free_in_callback.clear()

    dispatch = mgr.begin_request(
        "req-promote",
        target_client_id="win-2",
        target_document_uuid="doc-2",
    )
    assert dispatch.promoted is True
    assert not callback_error
    assert lock_free_in_callback.is_set(), (
        "on_role_change ran while holding BrokerLeaseManager._lock"
    )


@pytest.mark.integration
def test_analysis_cache_disk_io_does_not_block_memory_hits(tmp_path, monkeypatch):
    from eprjphys.server.http_bridge import CACHE_SCHEMA_VERSION, AnalysisCache

    cache = AnalysisCache(cache_dir=tmp_path, ttl_seconds=300)
    hot_key = "1" * 64
    cold_key = "2" * 64
    hot_entry = {
        "schema_version": CACHE_SCHEMA_VERSION,
        "cache_key": hot_key,
        "geometry_hash": "g1",
        "board_token": "t1",
        "payload": {"ok": True},
    }
    cold_entry = {
        "schema_version": CACHE_SCHEMA_VERSION,
        "cache_key": cold_key,
        "geometry_hash": "g2",
        "board_token": "t2",
        "payload": {"ok": True},
    }
    cache.put(hot_key, hot_entry)
    cache.put(cold_key, cold_entry)
    # Evict only cold_key from memory so its next get() must hit disk.
    with cache._lock:
        for k in [key for key in cache._entries if key.endswith(":" + cold_key)]:
            del cache._entries[k]

    entered_disk_read = threading.Event()
    release_disk_read = threading.Event()
    real_read_disk = cache._read_disk

    def slow_read_disk(path, expected=None):
        entered_disk_read.set()
        release_disk_read.wait(timeout=5.0)
        return real_read_disk(path, expected)

    monkeypatch.setattr(cache, "_read_disk", slow_read_disk)
    disk_result: list[tuple[object, str]] = []

    def reader():
        disk_result.append(cache.get(cold_key))

    worker = threading.Thread(target=reader, daemon=True)
    worker.start()
    try:
        assert entered_disk_read.wait(timeout=3.0)
        # While disk decryption is paused, memory hits and stats must complete immediately.
        val, src = cache.get(hot_key)
        assert val is not None and src == "memory"
        assert cache.stats()["memory_hits"] >= 1
    finally:
        release_disk_read.set()
        worker.join(timeout=5.0)
    assert disk_result and disk_result[0][1] == "disk"


@pytest.mark.integration
def test_http_bridge_facade_forwards_monkeypatches_and_caches_request_json(monkeypatch):
    import sys

    from eprjphys.server import http_bridge
    from eprjphys.server.http_bridge import _BridgeRequestHandler

    inspect_mod = sys.modules["eprjphys.server.bridge.inspect"]
    orig_loader = http_bridge.load_jlc_board

    def sentinel_loader(*_a, **_kw):
        return "sentinel"

    with monkeypatch.context() as ctx:
        ctx.setattr(http_bridge, "load_jlc_board", sentinel_loader)
        assert inspect_mod.load_jlc_board is sentinel_loader
    assert inspect_mod.load_jlc_board is orig_loader

    # Verify _decode_json_object avoids re-parsing identical body bytes within one request.
    handler = object.__new__(_BridgeRequestHandler)
    raw = b'{"a": 1, "nested": {"x": 2}}'
    first = handler._decode_json_object(raw)
    second = handler._decode_json_object(raw)
    assert first == second == {"a": 1, "nested": {"x": 2}}
    assert first is not second
    first["a"] = 999
    assert handler._decode_json_object(raw)["a"] == 1


def test_progressive_job_registry_fast_prune_and_non_nested_cancel():
    from eprjphys.server.progressive_jobs import ProgressiveJobRegistry, StageSpec

    now = [100.0]
    reg = ProgressiveJobRegistry(capacity=8, ttl_s=60, clock=lambda: now[0])
    job = reg.create_job("analyze", b"v" * 32, [StageSpec("s1", "阶段1", 1.0, 10.0)])
    reg.finish(job.job_id, {"ok": True})
    assert len(reg) == 1
    now[0] = 159.0
    assert len(reg) == 1
    now[0] = 160.0
    assert len(reg) == 0

    live = reg.create_job("analyze", b"v" * 32, [StageSpec("s1", "阶段1", 1.0, 10.0)])
    now[0] = 250.0
    cancelled = reg.cancel_abandoned(stale_s=60.0)
    assert [c.job_id for c in cancelled] == [live.job_id]
    assert live.status == "cancelled"


def test_cached_board_entry_get_discretization_single_flight_and_error_recovery(monkeypatch):
    from eprjphys.server import http_bridge
    from eprjphys.server.bridge.cache import CachedBoardEntry

    board = object()
    entry = CachedBoardEntry(
        board_token="tok-grid",
        filename="board.epro",
        board=board,  # type: ignore[arg-type]
        intent=object(),  # type: ignore[arg-type]
    )

    build_count = 0
    build_lock = threading.Lock()
    first_started = threading.Event()
    release_first = threading.Event()
    fail_next = [False]

    class _FakeGrid:
        def __init__(self, b, dx_mm, max_cells):
            nonlocal build_count
            self.board = b
            self.dx_mm = dx_mm
            self.max_cells = max_cells
            with build_lock:
                build_count += 1
                n = build_count
            if n == 1:
                first_started.set()
                release_first.wait(timeout=5.0)
            if fail_next[0]:
                fail_next[0] = False
                raise RuntimeError("discretization failed")

        def check_board(self, b):
            if b is not self.board:
                raise ValueError("board mismatch")

    monkeypatch.setattr(http_bridge, "CachedDiscretization", _FakeGrid)

    key = (0.5, 500_000, None)
    results: list[object] = []
    errors: list[BaseException] = []
    res_lock = threading.Lock()

    def _call():
        try:
            g = entry.get_discretization(key[0], key[1], preset=key[2])
            with res_lock:
                results.append(g)
        except BaseException as exc:  # pragma: no cover - asserted below
            with res_lock:
                errors.append(exc)

    leader = threading.Thread(target=_call, daemon=True)
    leader.start()
    assert first_started.wait(timeout=3.0)

    # Verify cache publication occurs before build_event.set() wakes waiters.
    inflight_ev = entry._grid_inflight[key]
    published_before_signal: list[bool] = []
    orig_set = inflight_ev.set

    def _checked_set():
        published_before_signal.append(key in entry.discretizations)
        orig_set()

    inflight_ev.set = _checked_set  # type: ignore[method-assign]

    waiters_blocked = 0
    all_waiters_blocked = threading.Event()
    orig_wait = inflight_ev.wait

    def _tracked_wait(*args, **kwargs):
        nonlocal waiters_blocked
        with res_lock:
            waiters_blocked += 1
            if waiters_blocked == 3:
                all_waiters_blocked.set()
        return orig_wait(*args, **kwargs)

    inflight_ev.wait = _tracked_wait  # type: ignore[method-assign]

    waiters = [threading.Thread(target=_call, daemon=True) for _ in range(3)]
    for w in waiters:
        w.start()
    assert all_waiters_blocked.wait(timeout=5.0)
    release_first.set()
    leader.join(timeout=5.0)
    for w in waiters:
        w.join(timeout=5.0)

    assert not errors
    assert published_before_signal == [True]
    assert len(results) == 4
    assert all(r is results[0] for r in results)
    assert build_count == 1
    assert entry.grid_misses == 1
    assert entry.grid_hits == 3
    assert key not in entry._grid_inflight

    # Failure in leader build must release inflight slot so a waiting caller recovers cleanly.
    err_key = (0.25, 250_000, None)
    fail_next[0] = True
    first_started.clear()
    release_first.clear()
    build_count = 0
    results.clear()
    errors.clear()

    t1 = threading.Thread(target=lambda: _call_key(err_key), daemon=True)
    t2 = threading.Thread(target=lambda: _call_key(err_key), daemon=True)

    def _call_key(k):
        try:
            g = entry.get_discretization(k[0], k[1], preset=k[2])
            with res_lock:
                results.append(g)
        except BaseException as exc:
            with res_lock:
                errors.append(exc)

    t1.start()
    assert first_started.wait(timeout=5.0)
    err_inflight_ev = entry._grid_inflight[err_key]
    second_waiting = threading.Event()
    orig_err_wait = err_inflight_ev.wait

    def _tracked_err_wait(*args, **kwargs):
        second_waiting.set()
        return orig_err_wait(*args, **kwargs)

    err_inflight_ev.wait = _tracked_err_wait  # type: ignore[method-assign]
    t2.start()
    assert second_waiting.wait(timeout=5.0)
    release_first.set()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert len(errors) == 1 and isinstance(errors[0], RuntimeError)
    assert len(results) == 1
    assert build_count == 2
    assert err_key in entry.discretizations
    assert err_key not in entry._grid_inflight


def test_cached_board_entry_discretization_preset_isolation_and_has_discretization(monkeypatch):
    from eprjphys.orchestration import bridge_cache
    from eprjphys.orchestration.bridge_cache import CachedBoardEntry

    base_board = ("board", None)
    preset_boards = {
        "preset-a": ("board", "preset-a"),
        "preset-b": ("board", "preset-b"),
    }
    entry = CachedBoardEntry(
        board_token="tok-preset-iso",
        filename="board.epro",
        board=base_board,  # type: ignore[arg-type]
        intent=object(),  # type: ignore[arg-type]
    )

    builds: list[tuple[object, float, int]] = []

    class _FakeGrid:
        def __init__(self, b, dx_mm, max_cells):
            self.board = b
            self.dx_mm = dx_mm
            self.max_cells = max_cells
            builds.append((b, dx_mm, max_cells))

        def check_board(self, b):
            if b != self.board:
                raise ValueError("board mismatch")

    monkeypatch.setattr(bridge_cache, "CachedDiscretization", _FakeGrid)
    monkeypatch.setattr(
        bridge_cache, "apply_stackup_preset", lambda _b, preset: preset_boards[preset]
    )

    assert not entry.has_discretization(0.5, 500_000, preset=None)
    assert not entry.has_discretization(0.5, 500_000, preset="preset-a")

    g_none = entry.get_discretization(0.5, 500_000, preset=None)
    assert entry.has_discretization(0.5, 500_000, preset=None)
    assert entry.has_discretization(0.5, 500_000, preset="")
    assert entry.has_discretization(0.5, 500_000, preset="   ")
    assert not entry.has_discretization(0.5, 500_000, preset="preset-a")

    # Empty and whitespace-only presets share the None slot without eviction.
    assert entry.get_discretization(0.5, 500_000, preset="") is g_none
    assert entry.get_discretization(0.5, 500_000, preset="   ") is g_none

    # Alternating distinct presets stay cached side-by-side without evicting each other.
    g_a = entry.get_discretization(0.5, 500_000, preset="preset-a")
    assert g_a is not g_none
    assert entry.has_discretization(0.5, 500_000, preset="preset-a")
    assert entry.has_discretization(0.5, 500_000, preset=" preset-a ")
    assert not entry.has_discretization(0.5, 500_000, preset="preset-b")

    g_b = entry.get_discretization(0.5, 500_000, preset="preset-b")
    assert g_b is not g_a and g_b is not g_none
    assert entry.get_discretization(0.5, 500_000, preset=None) is g_none
    assert entry.get_discretization(0.5, 500_000, preset=" preset-a ") is g_a
    assert entry.get_discretization(0.5, 500_000, preset="preset-b") is g_b

    assert len(builds) == 3
    assert entry.grid_misses == 3
    assert entry.grid_hits == 5
    assert set(entry.discretizations) == {
        (0.5, 500_000, None),
        (0.5, 500_000, "preset-a"),
        (0.5, 500_000, "preset-b"),
    }


def test_cached_board_entry_concurrent_distinct_presets_do_not_serialize(monkeypatch):
    from eprjphys.orchestration import bridge_cache
    from eprjphys.orchestration.bridge_cache import CachedBoardEntry

    entry = CachedBoardEntry(
        board_token="tok-preset-conc",
        filename="board.epro",
        board=("board", None),  # type: ignore[arg-type]
        intent=object(),  # type: ignore[arg-type]
    )

    both_building = threading.Barrier(2, timeout=3.0)

    class _FakeGrid:
        def __init__(self, b, dx_mm, max_cells):
            self.board = b
            self.dx_mm = dx_mm
            self.max_cells = max_cells
            # If the two distinct presets serialized on _grid_inflight, this barrier would time out.
            both_building.wait()

        def check_board(self, b):
            if b != self.board:
                raise ValueError("board mismatch")

    monkeypatch.setattr(bridge_cache, "CachedDiscretization", _FakeGrid)
    monkeypatch.setattr(bridge_cache, "apply_stackup_preset", lambda _b, preset: ("board", preset))

    results: dict[str, object] = {}
    errors: list[BaseException] = []
    lock = threading.Lock()

    def _worker(preset: str):
        try:
            g = entry.get_discretization(0.5, 500_000, preset=preset)
            with lock:
                results[preset] = g
        except BaseException as exc:  # pragma: no cover - asserted below
            with lock:
                errors.append(exc)

    t_a = threading.Thread(target=_worker, args=("preset-a",), daemon=True)
    t_b = threading.Thread(target=_worker, args=("preset-b",), daemon=True)
    t_a.start()
    t_b.start()
    t_a.join(timeout=5.0)
    t_b.join(timeout=5.0)

    assert not errors
    assert set(results) == {"preset-a", "preset-b"}
    assert results["preset-a"] is not results["preset-b"]
    assert entry.has_discretization(0.5, 500_000, preset="preset-a")
    assert entry.has_discretization(0.5, 500_000, preset="preset-b")


def test_clear_operators_wakes_inflight_grid_waiters_and_ignores_stale_build(monkeypatch):
    from eprjphys.orchestration import bridge_cache
    from eprjphys.orchestration.bridge_cache import CachedBoardEntry

    entry = CachedBoardEntry(
        board_token="tok-clear-waiters",
        filename="board.epro",
        board=("board", None),  # type: ignore[arg-type]
        intent=object(),  # type: ignore[arg-type]
    )

    build_lock = threading.Lock()
    build_seq = 0
    leader_started = threading.Event()
    release_leader = threading.Event()

    class _FakeGrid:
        def __init__(self, b, dx_mm, max_cells):
            nonlocal build_seq
            self.board = b
            self.dx_mm = dx_mm
            self.max_cells = max_cells
            with build_lock:
                build_seq += 1
                self.seq = build_seq
            if self.seq == 1:
                leader_started.set()
                release_leader.wait(timeout=5.0)

        def check_board(self, b):
            if b != self.board:
                raise ValueError("board mismatch")

    monkeypatch.setattr(bridge_cache, "CachedDiscretization", _FakeGrid)
    monkeypatch.setattr(bridge_cache, "apply_stackup_preset", lambda _b, preset: ("board", preset))

    key = (0.5, 500_000, "preset-a")
    leader_out: list[object] = []
    waiter_out: list[object] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def _run(target_list: list[object]):
        try:
            g = entry.get_discretization(0.5, 500_000, preset="preset-a")
            with lock:
                target_list.append(g)
        except BaseException as exc:  # pragma: no cover - asserted below
            with lock:
                errors.append(exc)

    leader = threading.Thread(target=_run, args=(leader_out,), daemon=True)
    leader.start()
    assert leader_started.wait(timeout=3.0)

    inflight_ev = entry._grid_inflight[key]
    waiter_waiting = threading.Event()
    orig_wait = inflight_ev.wait

    def _tracked_wait(*args, **kwargs):
        waiter_waiting.set()
        return orig_wait(*args, **kwargs)

    inflight_ev.wait = _tracked_wait  # type: ignore[method-assign]

    waiter = threading.Thread(target=_run, args=(waiter_out,), daemon=True)
    waiter.start()
    assert waiter_waiting.wait(timeout=3.0)

    # clear_operators must wake the waiter and clear _grid_inflight while leader is still blocked.
    entry.clear_operators()
    assert not entry._grid_inflight

    waiter.join(timeout=3.0)
    assert not waiter.is_alive(), "waiter stayed blocked after clear_operators"
    assert len(waiter_out) == 1
    fresh_grid = waiter_out[0]
    assert fresh_grid.seq == 2
    assert entry.discretizations.get(key) is fresh_grid

    # Releasing the stale leader must not overwrite the fresh cached grid.
    release_leader.set()
    leader.join(timeout=3.0)
    assert not errors
    assert len(leader_out) == 1
    assert leader_out[0].seq == 1
    assert entry.discretizations.get(key) is fresh_grid
    assert not entry._grid_inflight


@pytest.mark.integration
def test_bridge_server_get_key_lock_weakref_lifetime_and_mutual_exclusion():
    import gc
    import weakref

    from eprjphys.server.bridge.common import _KeyLock
    from eprjphys.server.bridge.server import BridgeServer

    srv = object.__new__(BridgeServer)
    srv._key_locks_guard = threading.Lock()
    srv._key_locks = weakref.WeakValueDictionary()

    lock_a = srv.get_key_lock("cache-key-1")
    lock_b = srv.get_key_lock("cache-key-1")
    assert isinstance(lock_a, _KeyLock)
    assert lock_a is lock_b
    assert len(srv._key_locks) == 1

    # Verify genuine mutual exclusion across threads calling get_key_lock("cache-key-1").
    entered_first = threading.Event()
    second_attempting = threading.Event()
    release_first = threading.Event()
    active = 0
    max_active = 0
    state_lock = threading.Lock()

    def _worker(is_first: bool) -> None:
        nonlocal active, max_active
        if not is_first:
            second_attempting.set()
        with srv.get_key_lock("cache-key-1"):
            with state_lock:
                active += 1
                max_active = max(max_active, active)
            if is_first:
                entered_first.set()
                assert release_first.wait(timeout=5.0)
            with state_lock:
                active -= 1

    t1 = threading.Thread(target=_worker, args=(True,), daemon=True)
    t2 = threading.Thread(target=_worker, args=(False,), daemon=True)
    t1.start()
    assert entered_first.wait(timeout=5.0)
    t2.start()
    assert second_attempting.wait(timeout=5.0)
    assert max_active == 1
    release_first.set()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)
    assert max_active == 1

    # Dropping all strong references allows WeakValueDictionary eviction (no leak).
    del lock_a, lock_b
    gc.collect()
    assert len(srv._key_locks) == 0


@pytest.mark.integration
def test_partial_upload_blocks_switch_only_until_io_timeout(bridge, monkeypatch):
    from eprjphys.server.bridge.handler import _BridgeRequestHandler

    monkeypatch.setattr(_BridgeRequestHandler, "post_io_timeout_s", 0.5)
    cfg = daemon.DaemonConfig(port=bridge.port)
    with socket.create_connection(bridge.server_address, timeout=3) as conn:
        conn.sendall(
            b"POST /api/v1/analyze HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            b"Content-Type: application/json\r\nContent-Length: 25\r\n\r\n{"
        )
        deadline = time.monotonic() + 2
        while not bridge.is_busy_for_upgrade() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert bridge.is_busy_for_upgrade()
        assert not bridge.scheduler.snapshot()["items"]
        with pytest.raises(daemon.DaemonStopRefusedError):
            daemon.stop(cfg, wait_offline=False)
        assert b"400" in conn.recv(1024).splitlines()[0]
    deadline = time.monotonic() + 2
    while bridge.is_busy_for_upgrade() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not bridge.is_busy_for_upgrade()
    assert daemon.status(cfg).payload["lifecycle_state"] == "READY"
