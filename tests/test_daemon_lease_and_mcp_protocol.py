"""Unit and loopback integration tests for daemon lifecycle, lease routing, and MCP protocol."""

from __future__ import annotations

import ast
import io
import json
import re
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from eprjphys.mcp.handle_store import HandleStore, HandleStoreError
from eprjphys.mcp.registry import (
    ApiInvokePolicy,
    PolicyViolationError,
    ToolArgumentError,
    ToolDefinition,
    ToolDefinitionRegistry,
)
from eprjphys.mcp.response_store import ResponseStore
from eprjphys.mcp.stdio_proxy import (
    DEFAULT_RAW_TOOL_NAMES,
    JSONRPC_INVALID_PARAMS,
    JSONRPC_PARSE_ERROR,
    JSONRPC_SERVER_ERROR,
    StdioMcpProxy,
    StdioProxyConfig,
)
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

    # Exact explicit target on standby peer -> promotes standby to active and increments lease_term.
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
    assert mgr.complete_request(
        "req-busy", client_id=d_busy.client_id, lease_term=d_busy.lease_term
    ).accepted is True


# ---------------------------------------------------------------------------
# 2. Daemon lifecycle: status, CSRF / busy stop validation, loopback HTTP
# ---------------------------------------------------------------------------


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
    code, body = validate_stop_request(
        {CONTROL_STOP_HEADER: CONTROL_STOP_VALUE}, active_plans=1
    )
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
    state = {"busy": True, "stop_headers": {}}

    class _MockDaemonHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            if self.path == "/status":
                payload = build_status_payload(
                    host="127.0.0.1", port=self.server.server_address[1], version="0.1.0"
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
    t_daemon = threading.Thread(target=daemon_srv.serve_forever, daemon=True)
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
            results.append(ensure_daemon(cfg, spawner=_fake_spawner))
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


def test_daemon_real_start_stop_and_stdio_autostart_lifecycle(tmp_path: Path) -> None:
    port = _pick_free_loopback_port()
    cfg = DaemonConfig(
        host="127.0.0.1",
        port=port,
        start_timeout_s=15.0,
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

        # Stdio proxy with auto_start=True reuses the running daemon and succeeds on ping.
        proxy = StdioMcpProxy(
            config=StdioProxyConfig(
                host="127.0.0.1",
                port=port,
                auto_start=True,
                expose_raw=False,
                daemon_config=cfg,
            )
        )
        assert "eprjphys_unsafe_edaapi" in DEFAULT_RAW_TOOL_NAMES
        assert "eprjphys_unsafe_kernel" in DEFAULT_RAW_TOOL_NAMES
        pong = proxy.handle_message({"jsonrpc": "2.0", "id": 1, "method": "ping"})
        assert pong == {"jsonrpc": "2.0", "id": 1, "result": {}}
    finally:
        stop_res = stop(cfg, wait_offline=True)
        assert stop_res["ok"] is True

    after = status(cfg)
    assert after.state == "offline"


# ---------------------------------------------------------------------------
# 3. ResponseStore: res_<10hex>, slicing, pagination, proto/dunder block, search, TTL
# ---------------------------------------------------------------------------


def test_response_store_slicing_pagination_search_proto_block_and_ttl() -> None:
    clock = _FakeClock(1000.0)
    store = ResponseStore(max_entries=2, ttl_seconds=60.0, clock=clock)

    payload = {
        "layers": {"top": {"name": "TopLayer", "oz": 1.0}, "bottom": {"name": "BottomLayer"}},
        "hotspots": [
            {"rank": 1, "net": "VCC_3V3", "segments": ["seg-a", "seg-b", "seg-c"]},
            {"rank": 2, "net": "GND", "segments": ["seg-d"]},
        ],
        "notes": "Thermal hotspot near U1 regulator on TopLayer.",
    }
    ref = store.save(payload, tool_name="eprjphys_power_solve")
    assert ref is not None
    assert re.match(r"^res_[0-9a-f]{10}$", ref)

    # Identical payload deduplicates to same ref.
    assert store.save(payload) == ref

    # Dot-path & bracket slicing with pagination
    res_seg = store.read(ref, path="hotspots[0].segments", offset=1, limit=1)
    assert res_seg["ok"] is True
    assert res_seg["value"] == ["seg-b"]
    assert res_seg["total_items"] == 3
    assert res_seg["done"] is False
    assert res_seg["next_offset"] == 2

    res_layer = store.read(ref, path="layers.top")
    assert res_layer["ok"] is True
    assert res_layer["value"] == {"name": "TopLayer", "oz": 1.0}

    # Dict pagination at top level
    res_dict = store.read(ref, offset=0, limit=2)
    assert res_dict["ok"] is True
    assert len(res_dict["value"]) == 2
    assert res_dict["done"] is False
    assert res_dict["next_offset"] == 2

    # String pagination
    str_ref = store.save("abcdefghij")
    assert str_ref is not None
    s1 = store.read(str_ref, offset=2, limit=4)
    assert s1["ok"] is True
    assert s1["value"] == "cdef"
    assert s1["next_offset"] == 6

    # Prototype-pollution and dunder segments MUST be blocked
    for forbidden in (
        "__proto__",
        "layers.prototype",
        "layers.constructor",
        "hotspots[0].__class__",
        'layers["__proto__"]',
        'layers["__dict__"]',
    ):
        blocked = store.read(ref, path=forbidden)
        assert blocked["ok"] is False
        assert blocked["error_code"] == "FORBIDDEN_PATH_SEGMENT"

    # Case-insensitive nested search returns paths + bounded snippets
    found = store.read(ref, search="toplayer")
    assert found["ok"] is True
    assert found["total_matches"] == 2
    paths = {m["path"] for m in found["matches"]}
    assert "layers.top.name" in paths
    assert "notes" in paths

    # Capacity FIFO eviction (max_entries=2: adding 3rd evicts oldest)
    ref3 = store.save({"third": True})
    assert ref3 is not None
    assert len(store) == 2

    # TTL eviction
    clock.advance(61.0)
    expired = store.read(ref3)
    assert expired["ok"] is False
    assert expired["error_code"] == "RESULT_EXPIRED"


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
# 5. ToolDefinitionRegistry & ApiInvokePolicy
# ---------------------------------------------------------------------------


def test_tool_registry_progressive_exposure_and_validation() -> None:
    reg = ToolDefinitionRegistry(
        [
            ToolDefinition(
                name="eprjphys_power_solve",
                description="Run electro-thermal analysis",
                input_schema={
                    "type": "object",
                    "properties": {
                        "board_path": {"type": "string", "minLength": 1},
                        "top_n": {"type": "integer", "default": 10, "minimum": 1},
                    },
                    "required": ["board_path"],
                    "additionalProperties": False,
                },
                read_only=True,
            ),
            ToolDefinition(
                name="eprjphys_xref_slice",
                description="Read stored result reference",
                input_schema={
                    "type": "object",
                    "properties": {"result_ref": {"type": "string"}},
                    "required": ["result_ref"],
                    "additionalProperties": False,
                },
                read_only=True,
            ),
            ToolDefinition(
                name="eprjphys_api_invoke",
                description="Raw escape hatch",
                input_schema={
                    "type": "object",
                    "properties": {"api_path": {"type": "string"}},
                    "required": ["api_path"],
                    "additionalProperties": False,
                },
                raw=True,
            ),
        ]
    )

    # Default exposure hides raw tools
    default_tools = reg.list_tools(expose_raw=False)
    assert [t["name"] for t in default_tools] == ["eprjphys_power_solve", "eprjphys_xref_slice"]
    assert reg.raw_tool_names() == frozenset({"eprjphys_api_invoke"})

    # Common parameters injected automatically (response_detail skipped on result_read)
    analyze_props = default_tools[0]["inputSchema"]["properties"]
    assert "response_detail" in analyze_props
    assert "target_client_id" in analyze_props
    assert "target_document_uuid" in analyze_props

    read_props = default_tools[1]["inputSchema"]["properties"]
    assert "response_detail" not in read_props
    assert "target_client_id" in read_props

    # Validation succeeds & applies defaults
    valid = reg.validate_arguments("eprjphys_power_solve", {"board_path": "board.epro2"})
    assert valid["response_detail"] == "compact"
    assert valid["top_n"] == 10

    # Validation rejects hidden raw tool, bool-as-int, bad enum, whitespace target_client_id
    with pytest.raises(ToolArgumentError) as exc_raw:
        reg.validate_arguments("eprjphys_api_invoke", {"api_path": "eda.ping"}, expose_raw=False)
    assert exc_raw.value.code == "RAW_TOOL_DISABLED"
    assert exc_raw.value.executed is False

    # With expose_raw=True, raw tool is listed and validates
    all_tools = reg.list_tools(expose_raw=True)
    assert [t["name"] for t in all_tools] == [
        "eprjphys_power_solve",
        "eprjphys_xref_slice",
        "eprjphys_api_invoke",
    ]
    assert reg.validate_arguments(
        "eprjphys_api_invoke", {"api_path": "eda.ping"}, expose_raw=True
    )["api_path"] == "eda.ping"

    with pytest.raises(ToolArgumentError):
        reg.validate_arguments("eprjphys_power_solve", {"board_path": "a.epro2", "top_n": True})

    with pytest.raises(ToolArgumentError):
        reg.validate_arguments(
            "eprjphys_power_solve", {"board_path": "a.epro2", "response_detail": "verbose"}
        )

    with pytest.raises(ToolArgumentError):
        reg.validate_arguments(
            "eprjphys_power_solve", {"board_path": "a.epro2", "target_client_id": "   "}
        )


def test_api_invoke_policy_blocks_geometry_allows_metadata() -> None:
    policy = ApiInvokePolicy()

    # Protected native copper creation blocked
    with pytest.raises(PolicyViolationError) as exc_via:
        policy.enforce("eda.pcb_primitiveVia.create", args=["VCC", 10, 20])
    assert exc_via.value.code == "PROTECTED_COPPER_API"
    assert exc_via.value.recommended_tool == "eprjphys_remedy_propose"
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
# 6. StdioMcpProxy: concurrent forwarding, raw filter, forwarding_started, EOF non-kill
# ---------------------------------------------------------------------------


def test_stdio_proxy_concurrent_dispatch_policy_filter_and_eof_non_kill() -> None:
    received_methods: list[str] = []
    received_lock = threading.Lock()
    stop_called = threading.Event()
    slow_started = threading.Event()
    release_slow = threading.Event()

    class _MockMcpDaemon(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            if self.path == "/status":
                raw = json.dumps(
                    build_status_payload(host="127.0.0.1", port=self.server.server_address[1])
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            if self.path == "/control/stop":
                stop_called.set()
                self.send_response(200)
                self.end_headers()
                return
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            method = body.get("method")
            req_id = body.get("id")
            with received_lock:
                received_methods.append(f"{method}:{body.get('params', {}).get('name', '')}")

            if method == "tools/call" and body.get("params", {}).get("name") == "slow_tool":
                slow_started.set()
                release_slow.wait(timeout=3.0)
                reply = {"jsonrpc": "2.0", "id": req_id, "result": {"ok": True, "slow": True}}
            elif method == "ping":
                release_slow.set()
                reply = {"jsonrpc": "2.0", "id": req_id, "result": {"pong": True}}
            elif method == "tools/list":
                reply = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "tools": [
                            {"name": "eprjphys_power_solve", "description": "semantic"},
                            {"name": "eprjphys_api_invoke", "description": "raw"},
                        ]
                    },
                }
            elif method == "drop_after_receive":
                # Simulate abrupt connection reset AFTER forwarding has started.
                self.connection.close()
                return
            else:
                reply = {"jsonrpc": "2.0", "id": req_id, "result": {"echo": method}}

            raw = json.dumps(reply).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockMcpDaemon)
    port = int(srv.server_address[1])
    t_srv = threading.Thread(target=srv.serve_forever, daemon=True)
    t_srv.start()

    try:
        ensure_calls: list[DaemonConfig] = []
        proxy = StdioMcpProxy(
            host="127.0.0.1",
            port=port,
            auto_start=True,
            expose_raw=False,
            ensure_daemon_fn=lambda cfg: ensure_calls.append(cfg),
        )

        # Feed slow_tool FIRST, then ping, tools/list, blocked raw tool, and invalid JSON.
        lines = [
            json.dumps(
                {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "slow_tool"}}
            ),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "eprjphys_api_invoke", "arguments": {"api_path": "eda.x"}},
                }
            ),
            "{not-valid-json",
            json.dumps({"jsonrpc": "2.0", "id": 5, "method": "drop_after_receive"}),
        ]
        stdin = io.StringIO("\n".join(lines) + "\n")
        stdout = io.StringIO()

        rc = proxy.serve(stdin=stdin, stdout=stdout)
        assert rc == 0

        # EOF MUST NEVER kill the daemon!
        assert not stop_called.is_set()
        assert status(host="127.0.0.1", port=port).state == "running"

        responses = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
        by_id = {r.get("id"): r for r in responses}

        # Non-blocking proof: ping unblocked slow_tool (sequential would time out after 3s).
        assert by_id[1]["result"] == {"ok": True, "slow": True}
        assert by_id[2]["result"] == {"pong": True}

        # tools/list filtered out raw tool locally
        assert [t["name"] for t in by_id[3]["result"]["tools"]] == ["eprjphys_power_solve"]

        # Raw tools/call blocked locally without forwarding (-32602, executed=False).
        raw_err = by_id[4]["error"]
        assert raw_err["code"] == JSONRPC_INVALID_PARAMS
        assert raw_err["data"]["executed"] is False
        assert raw_err["data"]["forwarded"] is False
        assert "tools/call:eprjphys_api_invoke" not in received_methods

        # Parse error handled cleanly
        parse_err = by_id[None]["error"]
        assert parse_err["code"] == JSONRPC_PARSE_ERROR
        assert parse_err["data"]["executed"] is False

        # Post-forward transport drop warns of uncertain execution and does NOT claim executed=False
        drop_err = by_id[5]["error"]
        assert drop_err["code"] == JSONRPC_SERVER_ERROR
        assert drop_err["data"]["forwarded"] is True
        assert drop_err["data"]["execution_uncertain"] is True
        assert drop_err["data"]["retry_safe"] is False
        assert drop_err["data"].get("executed") is not False

        # Pre-forward connect failure on closed port marks executed=False, forwarded=False
        dead_port = _pick_free_loopback_port()
        dead_proxy = StdioMcpProxy(host="127.0.0.1", port=dead_port, auto_start=False)
        pre_err = dead_proxy.handle_message({"jsonrpc": "2.0", "id": 9, "method": "ping"})
        assert pre_err is not None
        assert pre_err["error"]["code"] == JSONRPC_SERVER_ERROR
        assert pre_err["error"]["data"]["executed"] is False
        assert pre_err["error"]["data"]["forwarded"] is False
    finally:
        srv.shutdown()
        srv.server_close()


# ---------------------------------------------------------------------------
# 7. Layer boundary sanity check for new server/ and mcp/ modules
# ---------------------------------------------------------------------------


def test_new_modules_respect_stdlib_and_layer_boundaries() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    server_files = [
        repo_root / "src/eprjphys/server/broker_lease.py",
        repo_root / "src/eprjphys/server/daemon.py",
    ]
    mcp_files = [
        repo_root / "src/eprjphys/mcp/response_store.py",
        repo_root / "src/eprjphys/mcp/handle_store.py",
        repo_root / "src/eprjphys/mcp/registry.py",
        repo_root / "src/eprjphys/mcp/stdio_proxy.py",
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
