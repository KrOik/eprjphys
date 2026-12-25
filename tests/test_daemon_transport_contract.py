"""Daemon-origin checks, lifecycle admission, and stdio configuration propagation."""

import http.client
import json
import os
import socket
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import anyio
import pytest

from eprjphys.mcp.asgi_host import LoopbackOriginGuardMiddleware
from eprjphys.mcp.session_binding import SESSION_HEADER, current_session_binding
from eprjphys.mcp.stdio_tunnel import run_stdio_tunnel_async
from eprjphys.server import build_info, daemon
from eprjphys.server.http_bridge import BridgeServer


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


def test_stdio_autostart_preserves_extra_args(monkeypatch):
    captured = []

    def capture(cfg, **kwargs):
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


def test_stdio_without_autostart_still_probes(bridge):
    with pytest.raises(daemon.DaemonError, match="ABI mismatch"):
        anyio.run(
            lambda: run_stdio_tunnel_async(
                port=bridge.port, expected_abi="incompatible", ensure_running=False
            )
        )
    assert "mcp" not in bridge.life.snapshot()["clients"]


def test_modern_session_binding_is_private_and_endpoint_specific():
    bindings = []
    key = SESSION_HEADER.lower().encode()

    async def app(scope, receive, send):
        assert not any(k == key for k, _ in scope["headers"])
        bindings.append(current_session_binding.get())

    middleware = LoopbackOriginGuardMiddleware(app)

    async def exercise():
        for path, secret in (
            ("/mcp", b"a"),
            ("/mcp", b"a"),
            ("/mcp/dynamic", b"a"),
            ("/mcp", b"b"),
            ("/mcp", None),
        ):
            headers = [(key, secret * 64)] if secret else []
            scope = {"type": "http", "path": path, "client": ("127.0.0.1", 123), "headers": headers}
            await middleware(scope, None, None)
            assert current_session_binding.get() is None

    anyio.run(exercise)
    assert bindings[0] == bindings[1]
    assert len(set(bindings)) == 4
    assert bindings[-1] is None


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


def test_stop_timeout_does_not_report_success(bridge, monkeypatch):
    monkeypatch.setattr(bridge, "schedule_shutdown", lambda **kwargs: False)
    cfg = daemon.DaemonConfig(port=bridge.port, stop_timeout_s=0.1, poll_interval_s=0.02)
    result = daemon.stop(cfg)
    assert not result["ok"] and not result["stopped"]
    assert result["error_code"] == "DAEMON_STOP_TIMEOUT"
    assert _call(bridge, "/api/v1/analyze", {})[0] == 503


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

    def anchor(args):
        req = JSONRPCRequest(
            jsonrpc="2.0", id=1, method="tools/call", params={"name": "test", "arguments": args}
        )
        return _anchor_client_relative_paths(req, tmp_path).params["arguments"]

    files = {key: "demo" for key in paths}
    anchored = anchor(files)
    assert all(anchored[key] == str(tmp_path / "demo") for key in paths)
    assert all(files[key] == "demo" for key in paths)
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
