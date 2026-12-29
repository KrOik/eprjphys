"""Unit and loopback integration tests for daemon lifecycle, lease routing, and MCP v2 protocol."""

from __future__ import annotations

import ast
import json
import re
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from conftest import McpSyncTestClient
from eprjphys.mcp.artifacts import (
    ArtifactNotFoundError,
    ArtifactResourceStore,
    ArtifactSliceError,
)
from eprjphys.mcp.handle_store import HandleStore, HandleStoreError
from eprjphys.mcp.server import create_mcp_server
from eprjphys.server.broker_lease import (
    BrokerLeaseManager,
    LeaseRoutingError,
    RoleBroadcast,
    routing_context,
)
from eprjphys.server.daemon import (
    CONTROL_STOP_HEADER,
    CONTROL_STOP_VALUE,
    DAEMON_SERVICE_NAME,
    DaemonConfig,
    DaemonPortOccupiedError,
    DaemonStatus,
    DaemonStopRefusedError,
    build_status_payload,
    ensure_daemon,
    start,
    status,
    stop,
    validate_loopback_endpoint,
    validate_stop_request,
)
from eprjphys.services.unsafe_service import ApiInvokePolicy, PolicyViolationError


class _FakeClock:
    def __init__(self, start_time: float = 1000.0) -> None:
        self.now = start_time

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += seconds
        return self.now


def _pick_free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


# ---------------------------------------------------------------------------
# 1. BrokerLeaseManager: election, multi-page strict routing, fencing, TTL
# ---------------------------------------------------------------------------


def test_lease_deterministic_election_and_standby_retention() -> None:
    clock = _FakeClock(100.0)
    broadcasts: list[RoleBroadcast] = []
    mgr = BrokerLeaseManager(ttl_seconds=120.0, clock=clock, on_role_change=broadcasts.append)

    # First peer becomes active with lease_term == 1.
    p1, b1 = mgr.register_peer("win-b", document_uuid="doc-1", connected_at=100.0)
    assert p1.role == "active"
    assert mgr.active_client_id == "win-b"
    assert mgr.lease_term == 1
    assert b1 is not None and b1.lease_term == 1

    # Second peer joins as standby; first stays active and is never kicked.
    p2, b2 = mgr.register_peer("win-a", document_uuid="doc-2", connected_at=105.0)
    assert p2.role == "standby"
    assert b2 is None
    assert mgr.active_client_id == "win-b"
    assert mgr.lease_term == 1

    # Third peer with identical connected_at as win-a; lexicographical tie-break prefers "win-a".
    p3, _ = mgr.register_peer("win-c", document_uuid="doc-3", connected_at=105.0)
    assert p3.role == "standby"

    # Disconnecting active peer deterministically elects oldest connected_at, tie-break client_id.
    cancelled, b3 = mgr.disconnect_peer("win-b")
    assert cancelled == []
    assert b3 is not None
    assert b3.active_client_id == "win-a"
    assert b3.lease_term == 2
    assert mgr.active_client_id == "win-a"
    assert mgr.lease_term == 2
    assert mgr.verify_ownership("win-a", 2) is True
    assert mgr.verify_ownership("win-b", 1) is False


def test_lease_multipage_strict_routing_and_promotion() -> None:
    clock = _FakeClock(50.0)
    mgr = BrokerLeaseManager(clock=clock)

    # 0 peers -> BRIDGE_OFFLINE
    with pytest.raises(LeaseRoutingError) as exc_off:
        mgr.begin_request("req-0")
    assert exc_off.value.code == "BRIDGE_OFFLINE"

    mgr.register_peer("page-1", document_uuid="doc-aaa", connected_at=50.0)
    # 1 peer -> allowed without explicit target
    d1 = mgr.begin_request("req-1")
    assert d1.client_id == "page-1"
    assert d1.lease_term == 1
    assert mgr.complete_request("req-1", client_id="page-1", lease_term=1).accepted is True

    # Connect second peer -> strict multi-page routing activates!
    mgr.register_peer("page-2", document_uuid="doc-bbb", connected_at=60.0)

    # Missing both targets -> TARGET_CLIENT_REQUIRED
    with pytest.raises(LeaseRoutingError) as exc_missing:
        mgr.begin_request("req-2")
    assert exc_missing.value.code == "TARGET_CLIENT_REQUIRED"

    # Provided target_client_id but missing target_document_uuid -> TARGET_CLIENT_REQUIRED
    with pytest.raises(LeaseRoutingError) as exc_missing_doc:
        mgr.begin_request("req-3", target_client_id="page-2")
    assert exc_missing_doc.value.code == "TARGET_CLIENT_REQUIRED"

    # Unknown target_client_id -> TARGET_CLIENT_NOT_FOUND
    with pytest.raises(LeaseRoutingError) as exc_not_found:
        mgr.begin_request("req-4", target_client_id="page-999", target_document_uuid="doc-bbb")
    assert exc_not_found.value.code == "TARGET_CLIENT_NOT_FOUND"

    # Wrong document_uuid -> TARGET_DOCUMENT_MISMATCH
    with pytest.raises(LeaseRoutingError) as exc_mismatch:
        mgr.begin_request("req-5", target_client_id="page-2", target_document_uuid="doc-wrong")
    assert exc_mismatch.value.code == "TARGET_DOCUMENT_MISMATCH"

    # Explicit target on standby peer promotes standby to active and increments lease_term.
    with routing_context(target_client_id="page-2", target_document_uuid="doc-bbb"):
        d2 = mgr.begin_request("req-6")
    assert d2.client_id == "page-2"
    assert d2.promoted is True
    assert d2.lease_term == 2
    assert mgr.active_client_id == "page-2"


def test_lease_fencing_drops_stale_results() -> None:
    clock = _FakeClock(10.0)
    mgr = BrokerLeaseManager(clock=clock)
    mgr.register_peer("p1", document_uuid="doc-1", connected_at=10.0)
    mgr.register_peer("p2", document_uuid="doc-2", connected_at=11.0)

    dispatch = mgr.begin_request("req-fence", target_client_id="p1", target_document_uuid="doc-1")
    assert dispatch.lease_term == 1

    # Wrong lease_term -> dropped, pending request stays live.
    stale_term = mgr.complete_request("req-fence", client_id="p1", lease_term=99, result="bad")
    assert stale_term.accepted is False
    assert stale_term.reason == "STALE_LEASE_FENCE"
    assert mgr.pending_count() == 1

    # Wrong client_id -> dropped, pending request stays live.
    stale_client = mgr.complete_request("req-fence", client_id="p2", lease_term=1, result="bad")
    assert stale_client.accepted is False
    assert stale_client.reason == "STALE_LEASE_FENCE"
    assert mgr.pending_count() == 1

    # Exact fence match -> accepted.
    good = mgr.complete_request("req-fence", client_id="p1", lease_term=1, result={"ok": True})
    assert good.accepted is True
    assert good.result == {"ok": True}
    assert mgr.pending_count() == 0


def test_lease_ttl_eviction_skips_pending_and_uncertain_peers() -> None:
    clock = _FakeClock(0.0)
    mgr = BrokerLeaseManager(ttl_seconds=120.0, clock=clock)
    mgr.register_peer("idle-peer", document_uuid="d1", connected_at=0.0)
    mgr.register_peer("busy-peer", document_uuid="d2", connected_at=1.0)
    mgr.register_peer("uncertain-peer", document_uuid="d3", connected_at=2.0)

    d_busy = mgr.begin_request("req-busy", target_client_id="busy-peer", target_document_uuid="d2")
    d_unc = mgr.begin_request(
        "req-unc", target_client_id="uncertain-peer", target_document_uuid="d3"
    )
    assert mgr.mark_uncertain("req-unc") is True

    # Uncertain peer refuses new work with EXECUTION_UNCERTAIN.
    with pytest.raises(LeaseRoutingError) as exc_unc:
        mgr.begin_request(
            "req-unc-2", target_client_id="uncertain-peer", target_document_uuid="d3"
        )
    assert exc_unc.value.code == "EXECUTION_UNCERTAIN"
    assert exc_unc.value.retry_safe is False

    # Advance past 120s TTL: idle-peer is evicted, busy-peer and uncertain-peer survive!
    clock.advance(150.0)
    evicted = mgr.evict_expired()
    assert evicted == ["idle-peer"]
    snap = mgr.status()
    online = {p["client_id"] for p in snap["peers"]}
    assert online == {"busy-peer", "uncertain-peer"}

    # Late fenced result clears uncertainty.
    late = mgr.complete_request(
        "req-unc", client_id=d_unc.client_id, lease_term=d_unc.lease_term, result="late-ok"
    )
    assert late.accepted is True
    assert late.cleared_uncertain is True
    assert (
        mgr.complete_request(
            "req-busy", client_id=d_busy.client_id, lease_term=d_busy.lease_term
        ).accepted
        is True
    )


# ---------------------------------------------------------------------------
# 2. Daemon lifecycle: status, CSRF / busy stop validation, loopback HTTP
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_daemon_validate_loopback_and_stop_request_guard() -> None:
    assert validate_loopback_endpoint("127.0.0.1", 49620) == ("127.0.0.1", 49620)
    with pytest.raises(ValueError):
        validate_loopback_endpoint("0.0.0.0", 49620)
    with pytest.raises(ValueError):
        validate_loopback_endpoint("127.0.0.1", 0)
    with pytest.raises(ValueError):
        validate_loopback_endpoint("127.0.0.1", True)  # type: ignore[arg-type]

    # Missing header -> 403
    code, body = validate_stop_request({})
    assert code == 403 and body["error_code"] == "CSRF_FORBIDDEN"

    # Origin header present -> 403 even with right control header
    code, body = validate_stop_request(
        {"Origin": "https://evil.example", CONTROL_STOP_HEADER: CONTROL_STOP_VALUE}
    )
    assert code == 403 and body["error_code"] == "CSRF_FORBIDDEN"

    # Wrong control header value -> 403
    code, body = validate_stop_request({CONTROL_STOP_HEADER: "restart"})
    assert code == 403

    # Active plans / pending requests / uncertain -> 409
    code, body = validate_stop_request({CONTROL_STOP_HEADER: CONTROL_STOP_VALUE}, active_plans=1)
    assert code == 409 and body["error_code"] == "DAEMON_BUSY"

    code, body = validate_stop_request(
        {CONTROL_STOP_HEADER: CONTROL_STOP_VALUE}, pending_requests=2
    )
    assert code == 409 and body["error_code"] == "DAEMON_BUSY"

    code, body = validate_stop_request(
        {CONTROL_STOP_HEADER: CONTROL_STOP_VALUE}, has_uncertain=True
    )
    assert code == 409 and body["error_code"] == "DAEMON_BUSY"

    # Clean request -> 200
    code, body = validate_stop_request({CONTROL_STOP_HEADER: CONTROL_STOP_VALUE})
    assert code == 200 and body["ok"] is True and body["stopping"] is True


@pytest.mark.integration
def test_daemon_status_stop_and_foreign_port_loopback() -> None:
    # 1. Unused port -> offline
    free_port = _pick_free_loopback_port()
    off = status(host="127.0.0.1", port=free_port, timeout_s=0.5)
    assert off.state == "offline"
    assert off.ok is False

    # 2. Foreign HTTP server -> foreign_port
    class _ForeignHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            body = json.dumps({"service": "some-other-service"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    foreign_srv = ThreadingHTTPServer(("127.0.0.1", 0), _ForeignHandler)
    foreign_port = int(foreign_srv.server_address[1])
    t_foreign = threading.Thread(target=foreign_srv.serve_forever, daemon=True)
    t_foreign.start()
    try:
        st_foreign = status(host="127.0.0.1", port=foreign_port, timeout_s=1.0)
        assert st_foreign.state == "foreign_port"
        assert st_foreign.ok is False
        with pytest.raises(DaemonPortOccupiedError):
            start(host="127.0.0.1", port=foreign_port)
    finally:
        foreign_srv.shutdown()
        foreign_srv.server_close()

    # 3. Real mock eprjphys-daemon server testing status, busy 409 stop, and clean 200 stop
    state: dict[str, Any] = {"busy": True, "stop_headers": {}}

    class _MockDaemonHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            if self.path == "/status":
                payload = build_status_payload(
                    host="127.0.0.1", port=self.server.server_address[1], version="0.4.0"
                )
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            if length > 0:
                self.rfile.read(length)
            if self.path == "/control/stop":
                state["stop_headers"] = dict(self.headers.items())
                code, resp = validate_stop_request(
                    self.headers,
                    pending_requests=1 if state["busy"] else 0,
                )
                raw = json.dumps(resp).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                if code == 200:
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            self.send_response(404)
            self.end_headers()

    daemon_srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockDaemonHandler)
    daemon_port = int(daemon_srv.server_address[1])
    def _serve_until_shutdown() -> None:
        with daemon_srv:
            daemon_srv.serve_forever(poll_interval=0.05)

    t_daemon = threading.Thread(target=_serve_until_shutdown, daemon=True)
    t_daemon.start()
    try:
        st_ok = status(host="127.0.0.1", port=daemon_port)
        assert st_ok.state == "running"
        assert st_ok.ok is True
        assert st_ok.service == DAEMON_SERVICE_NAME

        # Busy daemon refuses stop with 409
        with pytest.raises(DaemonStopRefusedError) as exc_busy:
            stop(host="127.0.0.1", port=daemon_port)
        assert exc_busy.value.http_status == 409
        assert exc_busy.value.code == "DAEMON_BUSY"

        # Once idle, stop succeeds with CSRF header and no Origin
        state["busy"] = False
        res = stop(host="127.0.0.1", port=daemon_port, wait_offline=True)
        assert res["ok"] is True and res["stopped"] is True
        lower_hdrs = {k.lower(): v for k, v in state["stop_headers"].items()}
        assert "origin" not in lower_hdrs
        assert lower_hdrs.get(CONTROL_STOP_HEADER.lower()) == CONTROL_STOP_VALUE
    finally:
        daemon_srv.shutdown()
        daemon_srv.server_close()


@pytest.mark.integration
def test_ensure_daemon_coalesces_concurrent_spawns() -> None:
    port = _pick_free_loopback_port()
    spawn_calls = 0
    spawn_lock = threading.Lock()
    srv_holder: list[ThreadingHTTPServer] = []

    class _MinimalDaemon(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            raw = json.dumps(build_status_payload(host="127.0.0.1", port=port)).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    def _fake_spawner(_cmd: Any, _log: Path, _env: Any) -> None:
        nonlocal spawn_calls
        with spawn_lock:
            spawn_calls += 1
        srv = ThreadingHTTPServer(("127.0.0.1", port), _MinimalDaemon)
        srv_holder.append(srv)
        threading.Thread(target=srv.serve_forever, daemon=True).start()

    cfg = DaemonConfig(host="127.0.0.1", port=port, start_timeout_s=5.0, poll_interval_s=0.05)
    results: list[Any] = []
    errors: list[Exception] = []

    def _worker() -> None:
        try:
            results.append(ensure_daemon(cfg, spawner=_fake_spawner, check_abi=False))
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)

    try:
        assert not errors
        assert len(results) == 4
        assert all(r.state == "running" for r in results)
        assert spawn_calls == 1
    finally:
        for srv in srv_holder:
            srv.shutdown()
            srv.server_close()


@pytest.mark.integration
def test_daemon_fast_unbound_status_and_transient_timeout_tolerance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import eprjphys.server.daemon as daemon_mod

    # 1. status() checks can_bind_loopback() before urlopen, returning offline fast.
    free_port = _pick_free_loopback_port()

    def _forbid_opener() -> Any:
        raise AssertionError("_loopback_opener should not be invoked for bindable loopback port")

    monkeypatch.setattr(daemon_mod, "_loopback_opener", _forbid_opener)
    t0 = time.monotonic()
    st_off = status(host="127.0.0.1", port=free_port, timeout_s=1.5)
    elapsed = time.monotonic() - t0
    assert st_off.state == "offline"
    assert st_off.ok is False
    assert elapsed < 0.5

    # 2. start() tolerates transient timeout probes (http_status is None) during boot polling.
    probes = iter(
        [
            DaemonStatus(state="offline", ok=False, host="127.0.0.1", port=free_port),
            DaemonStatus(
                state="foreign_port",
                ok=False,
                host="127.0.0.1",
                port=free_port,
                http_status=None,
                service=None,
                error="Port occupied and failed /status probe: timed out",
            ),
            DaemonStatus(
                state="foreign_port",
                ok=False,
                host="127.0.0.1",
                port=free_port,
                http_status=None,
                service=None,
                error="Port occupied and failed /status probe: timed out",
            ),
            DaemonStatus(
                state="running",
                ok=True,
                host="127.0.0.1",
                port=free_port,
                service=DAEMON_SERVICE_NAME,
                pid=43210,
                http_status=200,
            ),
        ]
    )
    spawned: list[list[str]] = []
    monkeypatch.setattr(daemon_mod, "status", lambda _cfg: next(probes))
    cfg = DaemonConfig(
        host="127.0.0.1", port=free_port, start_timeout_s=2.0, poll_interval_s=0.01
    )
    st_ready = start(cfg, spawner=lambda cmd, _log, _env: spawned.append(list(cmd)))
    assert st_ready.state == "running"
    assert st_ready.pid == 43210
    assert len(spawned) == 1

    # 3. start() still fails fast when a real foreign HTTP server answers during polling.
    foreign_probes = iter(
        [
            DaemonStatus(state="offline", ok=False, host="127.0.0.1", port=free_port),
            DaemonStatus(
                state="foreign_port",
                ok=False,
                host="127.0.0.1",
                port=free_port,
                http_status=404,
                error="Foreign HTTP 404 on /status",
            ),
        ]
    )
    monkeypatch.setattr(daemon_mod, "status", lambda _cfg: next(foreign_probes))
    with pytest.raises(DaemonPortOccupiedError) as exc_foreign:
        start(cfg, spawner=lambda _cmd, _log, _env: None)
    assert exc_foreign.value.code == "PORT_OCCUPIED"
    assert exc_foreign.value.http_status == 404


@pytest.mark.integration
def test_daemon_real_start_stop_and_streamable_http_session_lifecycle(tmp_path: Path) -> None:
    port = _pick_free_loopback_port()
    cfg = DaemonConfig(
        host="127.0.0.1",
        port=port,
        start_timeout_s=20.0,
        stop_timeout_s=8.0,
        poll_interval_s=0.1,
        log_path=tmp_path / f"daemon-{port}.log",
    )
    try:
        started = start(cfg)
        assert started.state == "running"
        assert started.ok is True
        assert started.service == DAEMON_SERVICE_NAME
        assert started.pid is not None
        assert isinstance(started.payload, dict)
        assert isinstance(started.payload.get("abi_fingerprint"), str)

        async def _verify_mcp_over_daemon() -> set[str]:
            async with (
                streamable_http_client(f"http://127.0.0.1:{port}/mcp/static") as (read_s, write_s),
                ClientSession(read_s, write_s) as session,
            ):
                await session.initialize()
                await session.send_ping()
                return {t.name for t in (await session.list_tools()).tools}

        tool_names = anyio.run(_verify_mcp_over_daemon)
        assert "eprjphys_power_solve" in tool_names
        assert "eprjphys_unsafe_check_eda_api" not in tool_names
        assert "eprjphys_unsafe_run_solver" not in tool_names

        # Closing the MCP client session MUST NOT stop the shared background daemon!
        assert status(cfg).state == "running"
    finally:
        stop_res = stop(cfg, wait_offline=True)
        assert stop_res["ok"] is True

    after = status(cfg)
    assert after.state == "offline"


# ---------------------------------------------------------------------------
# 3. ArtifactResourceStore: art_<hex>, RFC 6901 JSON pointer slicing, LRU, TTL
# ---------------------------------------------------------------------------


def test_artifact_resource_store_json_pointer_slice_lru_and_ttl() -> None:
    clock = _FakeClock(1000.0)
    store = ArtifactResourceStore(max_entries=2, ttl_seconds=60.0, clock=clock)

    payload = {
        "layers": {"top": {"name": "TopLayer", "oz": 1.0}, "bottom": {"name": "BottomLayer"}},
        "hotspots": [
            {"rank": 1, "net": "VCC_3V3", "segments": ["seg-a", "seg-b", "seg-c"]},
            {"rank": 2, "net": "GND", "segments": ["seg-d"]},
        ],
        "a/b": {"tilde~key": 42},
    }
    rec = store.put(payload, tool_name="eprjphys_power_solve")
    assert rec.artifact_id.startswith("a_")
    assert rec.resource_uri == f"eprjphys://artifacts/{rec.artifact_id}"

    # RFC 6901 JSON Pointer slice extraction (including ~1 and ~0 escapes)
    assert store.get_slice(rec.artifact_id, "/hotspots/0/segments/1") == "seg-b"
    assert store.get_slice(rec.artifact_id, "/layers/top") == {"name": "TopLayer", "oz": 1.0}
    assert store.get_slice(rec.artifact_id, "/a~1b/tilde~0key") == 42

    # Forbidden prototype-pollution segments blocked
    for forbidden in (
        "/__proto__",
        "/layers/prototype",
        "/layers/constructor",
        "/layers/__class__",
    ):
        with pytest.raises(ArtifactSliceError) as exc_forb:
            store.get_slice(rec.artifact_id, forbidden)
        assert exc_forb.value.error_code == "FORBIDDEN_JSON_POINTER"

    # Capacity LRU eviction (max_entries=2: adding 2 more evicts rec)
    rec2 = store.put({"second": True}, tool_name="eprjphys_board_validate")
    rec3 = store.put({"third": True}, tool_name="eprjphys_board_validate")
    assert store.get(rec.artifact_id) is None
    assert store.get_payload(rec2.artifact_id) == {"second": True}
    assert store.get_payload(rec3.artifact_id) == {"third": True}

    # TTL eviction -> ArtifactNotFoundError
    clock.advance(61.0)
    with pytest.raises(ArtifactNotFoundError):
        store.get_payload(rec3.artifact_id)


# ---------------------------------------------------------------------------
# 4. HandleStore: composite keys, TTL/eviction expiry vs not-found, conflict
# ---------------------------------------------------------------------------


def test_handle_store_lifecycle_expiry_and_conflict() -> None:
    clock = _FakeClock(500.0)
    store = HandleStore(max_entries=2, ttl_seconds=30.0, clock=clock)

    h_patch = store.register(
        ("board-sha-1", "patch-001", "fp-aaa"),
        prefix="p",
        payload={"board_token": "board-sha-1", "patch_id": "patch-001"},
        fingerprint="fp-aaa",
    )
    assert re.match(r"^p_[0-9a-f]{10}$", h_patch)

    # Deduplication for same composite key
    h_patch_dup = store.register(
        ("board-sha-1", "patch-001", "fp-aaa"),
        prefix="p",
        fingerprint="fp-aaa",
    )
    assert h_patch_dup == h_patch

    # Fingerprint conflict on re-register or resolve -> HANDLE_CONFLICT
    with pytest.raises(HandleStoreError) as exc_fp:
        store.resolve(h_patch, expected_fingerprint="fp-stale")
    assert exc_fp.value.code == "HANDLE_CONFLICT"

    # expand() checks conflicts with explicit arguments without mutating input
    raw_args = {"patch_ref": h_patch, "patch_id": "patch-999"}
    with pytest.raises(HandleStoreError) as exc_field:
        store.expand(raw_args, handle_field="patch_ref", expected_prefix="p")
    assert exc_field.value.code == "HANDLE_CONFLICT"
    assert raw_args["patch_ref"] == h_patch  # input dict untouched

    expanded = store.expand({"patch_ref": h_patch, "dry_run": True}, handle_field="patch_ref")
    assert "patch_ref" not in expanded
    assert expanded["board_token"] == "board-sha-1"
    assert expanded["patch_id"] == "patch-001"
    assert expanded["dry_run"] is True

    # Unknown handle -> HANDLE_NOT_FOUND
    with pytest.raises(HandleStoreError) as exc_nf:
        store.resolve("c_0123456789")
    assert exc_nf.value.code == "HANDLE_NOT_FOUND"

    # Capacity eviction marks evicted handle as HANDLE_EXPIRED
    h_c1 = store.register(("lib-1", "uuid-1"), prefix="c", payload={"uuid": "uuid-1"})
    h_c2 = store.register(("lib-1", "uuid-2"), prefix="c", payload={"uuid": "uuid-2"})
    assert re.match(r"^c_[0-9a-f]{10}$", h_c1)
    assert re.match(r"^c_[0-9a-f]{10}$", h_c2)
    with pytest.raises(HandleStoreError) as exc_evicted:
        store.resolve(h_patch)
    assert exc_evicted.value.code == "HANDLE_EXPIRED"

    # TTL expiration -> HANDLE_EXPIRED
    clock.advance(31.0)
    with pytest.raises(HandleStoreError) as exc_ttl:
        store.resolve(h_c2)
    assert exc_ttl.value.code == "HANDLE_EXPIRED"


# ---------------------------------------------------------------------------
# 5. ToolsetCatalog & ApiInvokePolicy
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_toolset_catalog_unsafe_gating_and_pydantic_validation() -> None:
    std_client = McpSyncTestClient(enable_unsafe=False)
    std_tools = {t.name: t for t in std_client.list_tools()}
    assert "eprjphys_power_solve" in std_tools
    assert "eprjphys_unsafe_check_eda_api" not in std_tools
    assert "eprjphys_unsafe_run_solver" not in std_tools

    # Only live panel calls expose EDA target selectors.
    solve_props = std_tools["eprjphys_power_solve"].input_schema["properties"]
    assert "response_detail" in solve_props
    routing = {"target_client_id", "target_document_uuid"}
    assert routing.isdisjoint(solve_props)
    assert routing <= std_tools["eprjphys_workbench_current"].input_schema["properties"].keys()

    # Disabled unsafe tool is rejected with isError=True
    denied_res = std_client.call_tool("eprjphys_unsafe_check_eda_api", {"api_path": "eda.ping"})
    assert denied_res.is_error is True
    denied_payload = std_client.call_dict("eprjphys_unsafe_check_eda_api", {"api_path": "eda.ping"})
    assert denied_payload["error_code"] == "UNSAFE_TOOLSET_DISABLED"

    # Invalid enum and unknown fields are rejected by Pydantic validation
    bad_detail_res = std_client.call_tool(
        "eprjphys_power_solve", {"board_path": "a.epro2", "response_detail": "verbose"}
    )
    assert bad_detail_res.is_error is True
    bad_detail = std_client.call_dict(
        "eprjphys_power_solve", {"board_path": "a.epro2", "response_detail": "verbose"}
    )
    assert bad_detail["ok"] is False
    assert bad_detail["error_code"] in {"INVALID_ARGUMENT", "VALIDATION_ERROR"}

    bad_extra_res = std_client.call_tool(
        "eprjphys_power_solve", {"board_path": "a.epro2", "unknown_extra_field": 1}
    )
    assert bad_extra_res.is_error is True
    bad_extra = std_client.call_dict(
        "eprjphys_power_solve", {"board_path": "a.epro2", "unknown_extra_field": 1}
    )
    assert bad_extra["ok"] is False
    assert bad_extra["error_code"] in {"INVALID_ARGUMENT", "VALIDATION_ERROR"}

    # With enable_unsafe=True, unsafe toolset is unlocked
    unsafe_app = create_mcp_server(enable_unsafe=True)
    unsafe_names = {
        t.name for t in unsafe_app.catalog.all_tools if t.meta.toolset == "unsafe"
    }
    assert {"eprjphys_unsafe_check_eda_api", "eprjphys_unsafe_run_solver"} <= unsafe_names


def test_api_invoke_policy_blocks_geometry_allows_metadata() -> None:
    policy = ApiInvokePolicy()

    # Protected native copper creation blocked
    with pytest.raises(PolicyViolationError) as exc_via:
        policy.enforce("eda.pcb_primitiveVia.create", args=["VCC", 10, 20])
    assert exc_via.value.code == "PROTECTED_COPPER_API"
    assert exc_via.value.recommended_tool == "eprjphys_patch_propose"
    assert exc_via.value.executed is False

    # Raw modify mutating geometry/copper fields blocked
    with pytest.raises(PolicyViolationError) as exc_geom:
        policy.enforce(
            "eda.pcb_primitiveLine.modify",
            args=["line-1", {"width": 0.5, "pts": [[0, 0], [10, 0]]}],
        )
    assert exc_geom.value.code == "PROTECTED_GEOMETRY_MUTATION"
    assert set(exc_geom.value.forbidden_fields) == {"pts", "width"}

    with pytest.raises(PolicyViolationError) as exc_place:
        policy.enforce(
            "eda.sch_primitiveComponent.modify",
            args=["comp-1", {"x": 100, "rotation": 90, "comment": "10k"}],
        )
    assert exc_place.value.code == "PROTECTED_GEOMETRY_MUTATION"
    assert set(exc_place.value.forbidden_fields) == {"rotation", "x"}

    # Safe metadata-only modify is ALLOWED
    ok_meta = policy.enforce(
        "eda.sch_primitiveComponent.modify",
        args=["comp-1", {"name": "R1", "comment": "10k 1%", "manufacturer": "Yageo"}],
    )
    assert ok_meta.allowed is True

    # Read-only query API is ALLOWED
    assert policy.enforce("eda.pcb_document.getCurrentDocumentInfo").allowed is True


# ---------------------------------------------------------------------------
# 6. Layer boundary sanity check for server/ and mcp/ modules
# ---------------------------------------------------------------------------


def test_new_modules_respect_stdlib_and_layer_boundaries() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    server_files = [
        repo_root / "src/eprjphys/server/broker_lease.py",
        repo_root / "src/eprjphys/server/daemon.py",
        repo_root / "src/eprjphys/server/engine_upgrade.py",
    ]
    mcp_files = [
        repo_root / "src/eprjphys/mcp/artifacts.py",
        repo_root / "src/eprjphys/mcp/asgi_host.py",
        repo_root / "src/eprjphys/mcp/context.py",
        repo_root / "src/eprjphys/mcp/handle_store.py",
        repo_root / "src/eprjphys/mcp/middleware.py",
        repo_root / "src/eprjphys/mcp/resources.py",
        repo_root / "src/eprjphys/mcp/router_base.py",
        repo_root / "src/eprjphys/mcp/server.py",
        repo_root / "src/eprjphys/mcp/stdio_tunnel.py",
        repo_root / "src/eprjphys/mcp/toolsets.py",
    ]

    def _imported_roots(path: Path) -> set[str]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        mods: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    mods.add(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods.add(node.module)
        return mods

    for sfile in server_files:
        imports = _imported_roots(sfile)
        has_bad = any(
            m.startswith("eprjphys.mcp") or m.startswith("eprjphys.cli") for m in imports
        )
        assert not has_bad, f"Layer violation in {sfile.name}: {imports}"

    for mfile in mcp_files:
        imports = _imported_roots(mfile)
        assert not any(m.startswith("eprjphys.cli") for m in imports), (
            f"Layer violation in {mfile.name}: {imports}"
        )
