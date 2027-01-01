"""Wave 2 integration tests for BridgeServer daemon, lease, OTA, MCP, envelope & worker."""

from __future__ import annotations

import base64
import http.client
import inspect
import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

import pytest

import eprjphys.server as server_pkg
from conftest import STANDARD_TOOL_NAMES
from eprjphys.core.envelope import pack_envelope, unpack_envelope
from eprjphys.server.broker_lease import BrokerLeaseManager
from eprjphys.server.coordinator import RequestCoordinator
from eprjphys.server.daemon import (
    CONTROL_STOP_HEADER,
    CONTROL_STOP_VALUE,
    DAEMON_SERVICE_NAME,
    DaemonConfig,
)
from eprjphys.server.daemon import status as daemon_status
from eprjphys.server.daemon import stop as daemon_stop
from eprjphys.server.http_bridge import ALLOWED_ORIGINS_ENV, BridgeServer
from eprjphys.server.ota import OtaBundleStore

pytestmark = pytest.mark.integration

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


@contextmanager
def _serve(server: BridgeServer) -> Iterator[tuple[BridgeServer, str]]:
    host, port = server.server_address[:2]

    def _run() -> None:
        try:
            server.serve_forever(poll_interval=0.05)
        finally:
            server.server_close()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    try:
        yield server, f"http://{host}:{port}"
    finally:
        server.shutdown()
        thread.join(timeout=5.0)


def _http(
    url: str,
    *,
    method: str = "GET",
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=20.0) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, hdrs, resp.read()
    except urllib.error.HTTPError as err:
        hdrs = {k.lower(): v for k, v in err.headers.items()}
        return err.code, hdrs, err.read()


def _make_connected_epcb2_bytes() -> bytes:
    """Minimal valid 2-layer .epcb2 with connected VCC_3V3 rail and split GND crossing."""
    records = [
        ({"type": "DOCHEAD", "ticket": 1}, {"docType": "FOOTPRINT", "uuid": "fp1"}),
        (
            {"type": "PAD", "ticket": 2, "id": "p1"},
            {
                "layerId": 1,
                "num": "1",
                "centerX": 0,
                "centerY": 0,
                "defaultPad": {"padType": "RECT", "width": 40, "height": 40},
                "hole": None,
                "plated": True,
            },
        ),
        (
            {"type": "PAD", "ticket": 3, "id": "p2"},
            {
                "layerId": 1,
                "num": "2",
                "centerX": 0,
                "centerY": 150,
                "defaultPad": {"padType": "RECT", "width": 40, "height": 40},
                "hole": None,
                "plated": True,
            },
        ),
        (
            {"type": "DOCHEAD", "ticket": 10},
            {"docType": "PCB", "uuid": "pcb_wave2_test", "editVersion": "4.1.126"},
        ),
        ({"type": "META", "ticket": 11, "id": "META"}, {"title": "wave2_test"}),
        (
            {"type": "LAYER", "ticket": 12, "id": '["LAYER",1]'},
            {"layerId": 1, "layerType": "TOP", "layerName": "TopLayer", "use": True},
        ),
        (
            {"type": "LAYER", "ticket": 13, "id": '["LAYER",2]'},
            {"layerId": 2, "layerType": "BOTTOM", "layerName": "BottomLayer", "use": True},
        ),
        (
            {"type": "LAYER_PHYS", "ticket": 14, "id": '["LAYER_PHYS",1]'},
            {"zIndex": 1000, "thickness": 1.378, "material": "", "permittivity": 0},
        ),
        (
            {"type": "LAYER_PHYS", "ticket": 15, "id": '["LAYER_PHYS",361]'},
            {"zIndex": 1001, "thickness": 60.0, "material": "FR4", "permittivity": 4.5},
        ),
        (
            {"type": "LAYER_PHYS", "ticket": 16, "id": '["LAYER_PHYS",2]'},
            {"zIndex": 1002, "thickness": 1.378, "material": "", "permittivity": 0},
        ),
        ({"type": "NET", "ticket": 20, "id": '["NET","VCC_3V3"]'}, {}),
        ({"type": "NET", "ticket": 21, "id": '["NET","GND"]'}, {}),
        ({"type": "NET", "ticket": 22, "id": '["NET","MIPI_CLK_P"]'}, {}),
        (
            {"type": "LINE", "ticket": 30, "id": "l_pwr_1"},
            {
                "layerId": 1,
                "netName": "VCC_3V3",
                "startX": 200,
                "startY": 400,
                "endX": 600,
                "endY": 400,
                "width": 20,
            },
        ),
        (
            {"type": "VIA", "ticket": 31, "id": "v_pwr_1"},
            {
                "netName": "VCC_3V3",
                "centerX": 600,
                "centerY": 400,
                "holeDiameter": 12,
                "viaDiameter": 24,
                "viaType": "NORMAL",
            },
        ),
        (
            {"type": "LINE", "ticket": 32, "id": "l_pwr_2"},
            {
                "layerId": 2,
                "netName": "VCC_3V3",
                "startX": 600,
                "startY": 400,
                "endX": 1000,
                "endY": 400,
                "width": 20,
            },
        ),
        (
            {"type": "LINE", "ticket": 33, "id": "l_hs_1"},
            {
                "layerId": 1,
                "netName": "MIPI_CLK_P",
                "startX": 200,
                "startY": 900,
                "endX": 1000,
                "endY": 900,
                "width": 8,
            },
        ),
        (
            {"type": "FILL", "ticket": 34, "id": "f_gnd_left"},
            {
                "layerId": 2,
                "netName": "GND",
                "fillStyle": "SOLID",
                "path": [[100, 700, "L", 500, 700, 500, 1100, 100, 1100, 100, 700]],
            },
        ),
        (
            {"type": "FILL", "ticket": 35, "id": "f_gnd_right"},
            {
                "layerId": 2,
                "netName": "GND",
                "fillStyle": "SOLID",
                "path": [[700, 700, "L", 1100, 700, 1100, 1100, 700, 1100, 700, 700]],
            },
        ),
        ({"type": "COMPONENT", "ticket": 40, "id": "c_u1"}, {"layerId": 1, "x": 200, "y": 400}),
        (
            {"type": "ATTR", "ticket": 41, "id": "a_u1_d"},
            {"parentId": "c_u1", "key": "Designator", "value": "U1"},
        ),
        (
            {"type": "ATTR", "ticket": 42, "id": "a_u1_f"},
            {"parentId": "c_u1", "key": "Footprint", "value": "fp1"},
        ),
        (
            {"type": "PAD_NET", "ticket": 43, "id": '["PAD_NET","c_u1","1","p1"]'},
            {"padNet": "VCC_3V3"},
        ),
        ({"type": "COMPONENT", "ticket": 44, "id": "c_u2"}, {"layerId": 2, "x": 1000, "y": 400}),
        (
            {"type": "ATTR", "ticket": 45, "id": "a_u2_d"},
            {"parentId": "c_u2", "key": "Designator", "value": "U2"},
        ),
        (
            {"type": "ATTR", "ticket": 46, "id": "a_u2_f"},
            {"parentId": "c_u2", "key": "Footprint", "value": "fp1"},
        ),
        (
            {"type": "PAD_NET", "ticket": 47, "id": '["PAD_NET","c_u2","1","p1"]'},
            {"padNet": "VCC_3V3"},
        ),
        # Give the DC loop its own continuous return, separate from the split
        # under MIPI_CLK_P. Neither GND terminal lies on a power trace.
        ({"type": "PAD_NET", "ticket": 48, "id": '["PAD_NET","c_u1","2","p2"]'}, {"padNet": "GND"}),
        ({"type": "PAD_NET", "ticket": 49, "id": '["PAD_NET","c_u2","2","p2"]'}, {"padNet": "GND"}),
        (
            {"type": "LINE", "ticket": 50, "id": "l_ret_top"},
            {
                "layerId": 1,
                "netName": "GND",
                "startX": 200,
                "startY": 550,
                "endX": 400,
                "endY": 550,
                "width": 30,
            },
        ),
        (
            {"type": "VIA", "ticket": 51, "id": "v_ret"},
            {
                "netName": "GND",
                "centerX": 400,
                "centerY": 550,
                "holeDiameter": 12,
                "viaDiameter": 24,
                "viaType": "NORMAL",
            },
        ),
        (
            {"type": "LINE", "ticket": 52, "id": "l_ret_bot"},
            {
                "layerId": 2,
                "netName": "GND",
                "startX": 400,
                "startY": 550,
                "endX": 400,
                "endY": 250,
                "width": 30,
            },
        ),
        (
            {"type": "LINE", "ticket": 53, "id": "l_ret_sink"},
            {
                "layerId": 2,
                "netName": "GND",
                "startX": 400,
                "startY": 250,
                "endX": 1000,
                "endY": 250,
                "width": 30,
            },
        ),
    ]
    lines = [
        f"{json.dumps(hdr, separators=(',', ':'))}||{json.dumps(pay, separators=(',', ':'))}|"
        for hdr, pay in records
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


def test_bridge_server_signature_contract_and_exports() -> None:
    sig = inspect.signature(BridgeServer.__init__)
    params = sig.parameters
    expected = (
        "host",
        "port",
        "max_cached_boards",
        "mcp_host",
        "enable_unsafe",
        "dynamic_toolsets",
        "ota_root",
        "coordinator",
        "lease_manager",
        "execution_history",
        "solver_runner",
        "enable_worker_isolation",
    )
    for name in expected:
        assert name in params, f"Missing required BridgeServer parameter: {name}"

    for sym in (
        "BridgeServer",
        "BrokerLeaseManager",
        "OtaBundleStore",
        "RequestCoordinator",
        "build_status_payload",
        "get_build_info",
        "validate_stop_request",
    ):
        assert hasattr(server_pkg, sym)

    # Verify both new (host, port) and legacy ((host, port),) constructor styles work.
    s1 = BridgeServer("127.0.0.1", 0, quiet=True)
    try:
        assert s1.port > 0
    finally:
        s1.server_close()

    s2 = BridgeServer(("127.0.0.1", 0), quiet=True)
    try:
        assert s2.port > 0
    finally:
        s2.server_close()


def test_bridge_refuses_unknown_web_origins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Any web page the user visits must not be able to drive the loopback engine."""
    monkeypatch.delenv(ALLOWED_ORIGINS_ENV, raising=False)
    server = BridgeServer("127.0.0.1", 0, quiet=True)
    with _serve(server) as (_srv, base_url):
        evil = {"Origin": "https://evil.example"}

        # GET, preflight, and a file-writing POST are all refused with 403.
        st, hdrs, body = _http(f"{base_url}/health", headers=evil)
        assert st == 403
        assert json.loads(body.decode("utf-8"))["error_code"] == "ORIGIN_FORBIDDEN"
        assert "access-control-allow-origin" not in hdrs

        st, hdrs, _ = _http(
            f"{base_url}/api/v1/intent",
            method="OPTIONS",
            headers={**evil, "Access-Control-Request-Method": "POST"},
        )
        assert st == 403
        assert "access-control-allow-private-network" not in hdrs

        target = tmp_path / "pwned.yaml"
        st, _, body = _http(
            f"{base_url}/api/v1/intent",
            method="POST",
            data=json.dumps(
                {"intent": {"rails": []}, "intent_path": str(target), "save_to_disk": True}
            ).encode("utf-8"),
            headers={**evil, "Content-Type": "application/json"},
        )
        assert st == 403
        assert json.loads(body.decode("utf-8"))["error_code"] == "ORIGIN_FORBIDDEN"
        assert not target.exists()

        # Non-browser clients (no Origin) keep working unchanged.
        st, hdrs, _ = _http(f"{base_url}/health")
        assert st == 200
        assert hdrs.get("access-control-allow-origin") == "*"

        # Opaque "null" origin is rejected without the per-daemon session token and
        # succeeds once authenticated with X-EprjPhys-Bridge-Token.
        st, hdrs, body = _http(f"{base_url}/health", headers={"Origin": "null"})
        assert st == 403
        assert json.loads(body.decode("utf-8"))["error_code"] == "ORIGIN_FORBIDDEN"
        assert "access-control-allow-origin" not in hdrs
        assert "access-control-allow-private-network" not in hdrs

        st, hdrs, _ = _http(
            f"{base_url}/health",
            headers={"Origin": "null", "X-EprjPhys-Bridge-Token": server.bridge_session_token},
        )
        assert st == 200
        assert hdrs.get("access-control-allow-origin") == "null"
        assert hdrs.get("access-control-allow-private-network") == "true"

        # Official EDA domains and loopback pages remain allowed without a bridge token.
        for origin in (
            "https://pro.lceda.cn",
            "https://pro.easyeda.com",
            "http://127.0.0.1:5173",
            "http://localhost:49620",
        ):
            st, hdrs, _ = _http(f"{base_url}/health", headers={"Origin": origin})
            assert st == 200, origin
            assert hdrs.get("access-control-allow-origin") == origin
            assert hdrs.get("access-control-allow-private-network") == "true"

        # Look-alike and downgraded hosts stay blocked.
        for origin in (
            "https://lceda.cn.evil.example",
            "https://evillceda.cn",
            "http://pro.lceda.cn",
        ):
            st, _, _ = _http(f"{base_url}/health", headers={"Origin": origin})
            assert st == 403, origin

        # Explicit opt-in via environment variable.
        monkeypatch.setenv(ALLOWED_ORIGINS_ENV, "https://evil.example/")
        st, hdrs, _ = _http(f"{base_url}/health", headers=evil)
        assert st == 200
        assert hdrs.get("access-control-allow-origin") == "https://evil.example"


def test_health_status_and_csrf_protected_stop_lifecycle() -> None:
    server = BridgeServer("127.0.0.1", 0, quiet=True)
    with _serve(server) as (srv, base_url):
        # 1. GET /health includes legacy + Wave 2 keys
        st, _, body = _http(f"{base_url}/health")
        assert st == 200
        health = json.loads(body.decode("utf-8"))
        assert health["ok"] is True
        assert health["service"] == "eprjphys-daemon"
        assert "solver_stack" in health
        assert health["cached_boards"] == 0
        assert isinstance(health["build_stamp"], str) and health["build_stamp"]
        assert isinstance(health["git_commit"], str) and health["git_commit"]
        assert isinstance(health["lease"], dict)
        assert health["ota_enabled"] is False

        # 2. GET /status works with daemon.status()
        st, _, body = _http(f"{base_url}/status")
        assert st == 200
        status_json = json.loads(body.decode("utf-8"))
        assert status_json["service"] == DAEMON_SERVICE_NAME
        assert status_json["host"] == "127.0.0.1"
        assert status_json["port"] == srv.port
        assert status_json["active_plans"] == 0
        assert status_json["pending_requests"] == 0
        assert status_json["has_uncertain"] is False
        assert status_json["peer_count"] == 0
        assert status_json["peers"] == []
        assert status_json["build_stamp"] == health["build_stamp"]

        probe = daemon_status(host="127.0.0.1", port=srv.port)
        assert probe.state == "running"
        assert probe.ok is True
        assert probe.service == DAEMON_SERVICE_NAME

        # 3. POST /control/stop CSRF checks -> 403
        st_no_hdr, _, body_no_hdr = _http(
            f"{base_url}/control/stop",
            method="POST",
            data=b"{}",
            headers={"Content-Type": "application/json"},
        )
        assert st_no_hdr == 403
        assert json.loads(body_no_hdr.decode("utf-8"))["error_code"] == "CSRF_FORBIDDEN"

        st_origin, _, body_origin = _http(
            f"{base_url}/control/stop",
            method="POST",
            data=b"{}",
            headers={
                "Content-Type": "application/json",
                "Origin": "https://evil.example",
                CONTROL_STOP_HEADER: CONTROL_STOP_VALUE,
            },
        )
        assert st_origin == 403
        assert json.loads(body_origin.decode("utf-8"))["error_code"] == "CSRF_FORBIDDEN"

        # 4. Busy state -> 409
        srv.active_plans = 1
        st_busy, _, body_busy = _http(
            f"{base_url}/control/stop",
            method="POST",
            data=b"{}",
            headers={
                "Content-Type": "application/json",
                CONTROL_STOP_HEADER: CONTROL_STOP_VALUE,
            },
        )
        assert st_busy == 409
        assert json.loads(body_busy.decode("utf-8"))["error_code"] == "DAEMON_BUSY"
        srv.active_plans = 0

        # 5. Valid stop via daemon.stop() triggers clean shutdown and offline confirmation
        stop_res = daemon_stop(
            DaemonConfig(host="127.0.0.1", port=srv.port, stop_timeout_s=3.0, poll_interval_s=0.05),
            wait_offline=True,
        )
        assert stop_res["ok"] is True
        assert stop_res["stopped"] is True
        assert stop_res["offline_confirmed"] is True


def test_mcp_endpoint_streamable_http_and_origin_guard() -> None:
    import anyio
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    # 1. Explicit disabled mcp_host -> HTTP 503 MCP_HOST_UNAVAILABLE
    srv_no_mcp = BridgeServer("127.0.0.1", 0, quiet=True)
    srv_no_mcp.mcp_host.close()
    srv_no_mcp.mcp_host = None
    with _serve(srv_no_mcp) as (_, base_url):
        st, _, body = _http(
            f"{base_url}/mcp",
            method="POST",
            data=json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st == 503
        resp = json.loads(body.decode("utf-8"))
        assert resp["ok"] is False
        assert resp["error_code"] == "MCP_HOST_UNAVAILABLE"

    # 2. Default BridgeServer mounts Streamable HTTP /mcp and /mcp/pcb-probes + strict Origin guard
    srv_mcp = BridgeServer("127.0.0.1", 0, quiet=True)
    with _serve(srv_mcp) as (_, base_url):
        # Non-loopback Origin -> 403 Forbidden on /mcp even when allowed on /health
        st_evil, _, _ = _http(
            f"{base_url}/mcp",
            method="POST",
            data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Origin": "https://pro.lceda.cn",
            },
        )
        assert st_evil == 403

        async def _verify_sessions() -> tuple[int, set[str]]:
            async with (
                streamable_http_client(f"{base_url}/mcp/static") as (r1, w1),
                ClientSession(r1, w1) as s1,
            ):
                await s1.initialize()
                std_count = len((await s1.list_tools()).tools)
            async with (
                streamable_http_client(f"{base_url}/mcp/pcb-probes") as (r2, w2),
                ClientSession(r2, w2) as s2,
            ):
                await s2.initialize()
                probe_names = {t.name for t in (await s2.list_tools()).tools}
            return std_count, probe_names

        std_count, probe_names = anyio.run(_verify_sessions)
        assert std_count == len(STANDARD_TOOL_NAMES)
        assert probe_names == {
            "eprjphys_board_inspect",
            "eprjphys_board_pinout",
            "eprjphys_power_resistance",
        }


def test_multipage_sessions_lease_routing_and_fencing() -> None:
    mgr = BrokerLeaseManager()
    srv = BridgeServer("127.0.0.1", 0, lease_manager=mgr, quiet=True)

    with _serve(srv) as (_, base_url):
        # Register peer 1 -> active
        st, _, body = _http(
            f"{base_url}/api/v1/sessions/register",
            method="POST",
            data=json.dumps(
                {
                    "client_id": "win-1",
                    "document_uuid": "doc-alpha",
                    "build_stamp": "0.1.0+abc+202601010000",
                    "client_version": "0.1.0",
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st == 200
        reg1 = json.loads(body.decode("utf-8"))
        assert reg1["role"] == "active"
        assert reg1["peer"]["build_stamp"] == "0.1.0+abc+202601010000"
        assert reg1["peer"]["client_version"] == "0.1.0"

        # Register peer 2 -> standby
        st, _, body = _http(
            f"{base_url}/api/v1/sessions/register",
            method="POST",
            data=json.dumps(
                {
                    "client_id": "win-2",
                    "document_uuid": "doc-beta",
                    "build_stamp": "0.1.0+abc+202601010000",
                    "client_version": "0.1.0",
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st == 200
        reg2 = json.loads(body.decode("utf-8"))
        assert reg2["role"] == "standby"

        # Heartbeat + context update
        st, _, body = _http(
            f"{base_url}/api/v1/sessions/heartbeat",
            method="POST",
            data=json.dumps({"client_id": "win-2", "pong": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st == 200

        st, _, body = _http(
            f"{base_url}/api/v1/sessions/context",
            method="POST",
            data=json.dumps({"client_id": "win-2", "document_type": "PCB"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st == 200
        assert json.loads(body.decode("utf-8"))["peer"]["document_type"] == "PCB"

        # GET /api/v1/sessions lists both peers
        st, _, body = _http(f"{base_url}/api/v1/sessions")
        assert st == 200
        sess = json.loads(body.decode("utf-8"))
        assert sess["peer_count"] == 2
        assert sess["active_client_id"] == "win-1"

        # Multi-page dispatch without explicit target -> 409 TARGET_CLIENT_REQUIRED
        st_req, _, b_req = _http(
            f"{base_url}/api/v1/sessions/dispatch",
            method="POST",
            data=json.dumps({}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_req == 409
        assert json.loads(b_req.decode("utf-8"))["error_code"] == "TARGET_CLIENT_REQUIRED"

        # Mismatched document UUID -> 409 TARGET_DOCUMENT_MISMATCH
        st_mis, _, b_mis = _http(
            f"{base_url}/api/v1/sessions/dispatch",
            method="POST",
            data=json.dumps(
                {"target_client_id": "win-2", "target_document_uuid": "doc-wrong"}
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_mis == 409
        assert json.loads(b_mis.decode("utf-8"))["error_code"] == "TARGET_DOCUMENT_MISMATCH"

        # Valid explicit target with hold_lease=True -> promotes win-2, enforces fencing
        st_ok, _, b_ok = _http(
            f"{base_url}/api/v1/sessions/dispatch",
            method="POST",
            data=json.dumps(
                {
                    "request_id": "req-hold-1",
                    "target_client_id": "win-2",
                    "target_document_uuid": "doc-beta",
                    "hold_lease": True,
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_ok == 200
        disp = json.loads(b_ok.decode("utf-8"))
        assert disp["client_id"] == "win-2"
        assert disp["promoted"] is True
        assert disp["lease_term"] == 2

        # While pending, /control/stop refuses with 409 DAEMON_BUSY
        st_stop, _, _ = _http(
            f"{base_url}/control/stop",
            method="POST",
            data=b"{}",
            headers={"Content-Type": "application/json", CONTROL_STOP_HEADER: CONTROL_STOP_VALUE},
        )
        assert st_stop == 409

        # Stale lease_term completion -> 409
        st_stale, _, b_stale = _http(
            f"{base_url}/api/v1/sessions/complete",
            method="POST",
            data=json.dumps(
                {"request_id": "req-hold-1", "client_id": "win-2", "lease_term": 1}
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_stale == 409
        assert json.loads(b_stale.decode("utf-8"))["reason"] == "STALE_LEASE_FENCE"

        # Exact fence completion -> 200
        st_done, _, b_done = _http(
            f"{base_url}/api/v1/sessions/complete",
            method="POST",
            data=json.dumps(
                {"request_id": "req-hold-1", "client_id": "win-2", "lease_term": 2}
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_done == 200
        assert json.loads(b_done.decode("utf-8"))["accepted"] is True

        # Disconnect peer 2 -> peer 1 re-elected active
        st_disc, _, b_disc = _http(
            f"{base_url}/api/v1/sessions/disconnect",
            method="POST",
            data=json.dumps({"client_id": "win-2"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_disc == 200
        assert json.loads(b_disc.decode("utf-8"))["status"]["active_client_id"] == "win-1"


def test_ota_endpoints_loopback_headers_and_tamper_detection(tmp_path: Path) -> None:
    store = OtaBundleStore(tmp_path, allow_js_bundles=True)
    bundle_code = b"// eprjphys ota test bundle\nvar x = 42;\n"
    published = store.publish_bundle(bundle_code, version="0.1.0", build_stamp="0.1.0+test+2026")
    sha = published["sha256"]

    # Default BridgeServer(ota_root=...) disables executable .js OTA bundles (HTTP 403)
    default_srv = BridgeServer("127.0.0.1", 0, ota_root=tmp_path, quiet=True)
    with _serve(default_srv) as (_, default_url):
        st_def_m, _, body_def_m = _http(f"{default_url}/ota/manifest")
        assert st_def_m == 403
        assert json.loads(body_def_m.decode("utf-8"))["error_type"] == "OtaJsBundlesDisabledError"
        st_def_b, _, _ = _http(f"{default_url}/ota/bundles/{sha}.js")
        assert st_def_b == 403

    srv = BridgeServer("127.0.0.1", 0, ota_store=store, quiet=True)
    with _serve(srv) as (_, base_url):
        # Health confirms ota_enabled=True
        _, _, h_body = _http(f"{base_url}/health")
        assert json.loads(h_body.decode("utf-8"))["ota_enabled"] is True

        # GET /ota/manifest
        st_m, hdrs_m, body_m = _http(f"{base_url}/ota/manifest")
        assert st_m == 200
        assert hdrs_m.get("cache-control") == "no-store"
        assert hdrs_m.get("x-content-type-options") == "nosniff"
        manifest = json.loads(body_m.decode("utf-8"))
        assert manifest["sha256"] == sha

        # GET /ota/bundles/<64-hex>.js
        st_b, hdrs_b, body_b = _http(f"{base_url}/ota/bundles/{sha}.js")
        assert st_b == 200
        assert hdrs_b.get("cache-control") == "no-store"
        assert hdrs_b.get("x-content-type-options") == "nosniff"
        assert body_b == bundle_code

        # POST /ota/manifest -> 405 Method Not Allowed
        st_post, hdrs_post, _ = _http(f"{base_url}/ota/manifest", method="POST", data=b"{}")
        assert st_post == 405
        assert hdrs_post.get("allow") == "GET"

        # Non-loopback Host header -> 403
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5.0)
        try:
            conn.putrequest("GET", "/ota/manifest", skip_host=True)
            conn.putheader("Host", "evil.example:49620")
            conn.endheaders()
            resp = conn.getresponse()
            resp.read()
            assert resp.status == 403
            assert resp.getheader("Cache-Control") == "no-store"
            assert resp.getheader("X-Content-Type-Options") == "nosniff"
        finally:
            conn.close()

        # Tamper bundle on disk -> live SHA-256 check returns 404
        (tmp_path / "bundles" / f"{sha}.js").write_bytes(b"// tampered!\n")
        st_tamper, _, _ = _http(f"{base_url}/ota/bundles/{sha}.js")
        assert st_tamper == 404


def test_envelope_diagnostics_coordinator_and_worker_isolation() -> None:
    srv = BridgeServer("127.0.0.1", 0, quiet=True)
    raw_epcb2 = _make_connected_epcb2_bytes()
    b64_board = base64.b64encode(raw_epcb2).decode("ascii")

    with _serve(srv) as (_, base_url):
        # 1. Inspect using transparent JSON string envelope + response envelope packing
        inspect_inner = {
            "filename": "connected_wave2.epcb2",
            "content_base64": b64_board,
        }
        st_in, _, body_in = _http(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=json.dumps(pack_envelope(inspect_inner)).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-EprjPhys-Envelope": "1",
                "X-EprjPhys-Client-Id": "diag-session-1",
            },
        )
        assert st_in == 200
        wrapped_resp = json.loads(body_in.decode("utf-8"))
        assert "envelope_json" in wrapped_resp
        insp = unpack_envelope(wrapped_resp)
        assert insp["ok"] is True
        board_token = insp["board_token"]

        # 2. Malformed envelope_json -> 400 BRIDGE_RESPONSE_ENVELOPE_INVALID (no secret leak)
        st_bad, _, body_bad = _http(
            f"{base_url}/api/v1/analyze",
            method="POST",
            data=json.dumps({"envelope_json": "{not-json SECRET_PAYLOAD_TOKEN"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_bad == 400
        bad_text = body_bad.decode("utf-8")
        assert "SECRET_PAYLOAD_TOKEN" not in bad_text
        assert json.loads(bad_text)["error_code"] == "BRIDGE_RESPONSE_ENVELOPE_INVALID"

        # 3. Analyze with use_worker=True routes through TerminableSolverRunner
        analyze_req = {
            "board_token": board_token,
            "net": "VCC_3V3",
            "source_refs": ["U1"],
            "sink_refs": ["U2"],
            "voltage_v": 3.3,
            "current_a": 2.0,
            "dx_mm": 0.5,
            "coupled": False,
            "skip_return_path": False,
            "top_n": 5,
            "use_worker": True,
            "use_cache": True,
            "coalesce": True,
        }
        st_w, _, body_w = _http(
            f"{base_url}/api/v1/analyze",
            method="POST",
            data=json.dumps(pack_envelope(analyze_req)).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-EprjPhys-Client-Id": "diag-session-1",
            },
        )
        assert st_w == 200, body_w.decode("utf-8", errors="replace")
        worker_res = json.loads(body_w.decode("utf-8"))
        assert worker_res["ok"] is True
        assert worker_res["summary"]["worker_isolated"] is True
        assert worker_res["summary"]["max_drop_mv"] > 0.0
        assert worker_res["summary"]["overloaded_vias_count"] >= 1
        assert worker_res["summary"]["split_crossings_count"] >= 1
        assert len(worker_res["patches"]) >= 1
        assert len(worker_res["heatmaps"]) >= 1

        # Second identical call hits coordinator cache
        st_c, _, body_c = _http(
            f"{base_url}/api/v1/analyze",
            method="POST",
            data=json.dumps(analyze_req).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_c == 200
        cached_res = json.loads(body_c.decode("utf-8"))
        assert cached_res["summary"]["max_drop_mv"] == worker_res["summary"]["max_drop_mv"]
        assert srv.coordinator.cache_size >= 1

        # 4. GET /api/v1/diagnostics exposes zero-PII history and sealed timing records
        st_d, _, body_d = _http(f"{base_url}/api/v1/diagnostics?session_id=diag-session-1")
        assert st_d == 200
        diag_text = body_d.decode("utf-8")
        # Ensure zero board payload / base64 leakage
        assert b64_board[:24] not in diag_text
        assert "SECRET_PAYLOAD_TOKEN" not in diag_text
        diag = json.loads(diag_text)
        assert diag["ok"] is True
        assert len(diag["history"]) >= 2
        assert len(diag["timings"]) >= 2
        assert diag["timings"][0]["schema_version"] == 1
        assert diag["coordinator"]["cache_size"] >= 1
        assert diag["worker"]["active_workers"] == 0


def test_bridge_server_coordinator_rate_limit_and_coalescing() -> None:
    calls = {"n": 0}
    coord = RequestCoordinator(interval_ms=0)
    srv = BridgeServer("127.0.0.1", 0, coordinator=coord, quiet=True)
    try:

        entered = threading.Event()
        second_started = threading.Event()
        release = threading.Event()

        def _work() -> dict[str, Any]:
            calls["n"] += 1
            entered.set()
            assert release.wait(timeout=5.0)
            return {"ok": True, "count": calls["n"]}

        results: list[dict[str, Any]] = []

        def _worker(is_second: bool = False) -> None:
            if is_second:
                second_started.set()
            results.append(srv.execute_coordinated("shared-key", _work, use_cache=True))

        t1 = threading.Thread(target=_worker)
        t2 = threading.Thread(target=_worker, args=(True,))
        t1.start()
        assert entered.wait(timeout=5.0)
        t2.start()
        assert second_started.wait(timeout=5.0)
        release.set()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)

        assert calls["n"] == 1
        assert len(results) == 2
        assert results[0] == {"ok": True, "count": 1}
        assert results[1] == {"ok": True, "count": 1}
        # Deep-copy isolation: mutating one does not affect cached/other result
        results[0]["mutated"] = True
        assert "mutated" not in results[1]
    finally:
        srv.server_close()


def test_multipage_routing_on_analyze_and_coupled_worker() -> None:
    mgr = BrokerLeaseManager()
    srv = BridgeServer("127.0.0.1", 0, lease_manager=mgr, quiet=True)
    raw_epcb2 = _make_connected_epcb2_bytes()

    with _serve(srv) as (_, base_url):
        # Inspect board first (0 peers -> allowed cleanly)
        st_in, _, body_in = _http(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=raw_epcb2,
            headers={
                "Content-Type": "application/octet-stream",
                "X-Filename": "multi_route.epcb2",
            },
        )
        assert st_in == 200
        token = json.loads(body_in.decode("utf-8"))["board_token"]

        # Register 2 peers
        for cid, doc in (("page-a", "doc-a"), ("page-b", "doc-b")):
            st, _, _ = _http(
                f"{base_url}/api/v1/sessions/register",
                method="POST",
                data=json.dumps({"client_id": cid, "document_uuid": doc}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            assert st == 200

        # Analyze with partial routing params (missing target_document_uuid) -> 409
        st_part, _, body_part = _http(
            f"{base_url}/api/v1/analyze",
            method="POST",
            data=json.dumps(
                {
                    "board_token": token,
                    "net": "VCC_3V3",
                    "source_refs": ["U1"],
                    "sink_refs": ["U2"],
                    "target_client_id": "page-b",
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_part == 409
        assert json.loads(body_part.decode("utf-8"))["error_code"] == "TARGET_CLIENT_REQUIRED"

        # Analyze with valid routing params + coupled + use_worker=True -> 200 & promotes page-b
        st_ok, _, body_ok = _http(
            f"{base_url}/api/v1/analyze",
            method="POST",
            data=json.dumps(
                {
                    "board_token": token,
                    "net": "VCC_3V3",
                    "source_refs": ["U1"],
                    "sink_refs": ["U2"],
                    "voltage_v": 3.3,
                    "current_a": 2.0,
                    "dx_mm": 0.5,
                    "coupled": True,
                    "skip_return_path": True,
                    "use_worker": True,
                    "target_client_id": "page-b",
                    "target_document_uuid": "doc-b",
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_ok == 200, body_ok.decode("utf-8", errors="replace")
        res = json.loads(body_ok.decode("utf-8"))
        assert res["ok"] is True
        assert res["summary"]["worker_isolated"] is True
        assert res["summary"]["peak_temp_c"] is not None
        assert res["summary"]["peak_temp_c"] >= 25.0
        assert mgr.active_client_id == "page-b"


def _make_patched_epcb2_bytes() -> bytes:
    """Same connected board as `_make_connected_epcb2_bytes` plus 2 extra parallel VCC_3V3 vias."""
    base = _make_connected_epcb2_bytes().decode("utf-8")
    extra_records = [
        (
            {"type": "VIA", "ticket": 90, "id": "v_pwr_extra_1"},
            {
                "netName": "VCC_3V3",
                "centerX": 580,
                "centerY": 400,
                "holeDiameter": 12,
                "viaDiameter": 24,
                "viaType": "NORMAL",
            },
        ),
        (
            {"type": "VIA", "ticket": 91, "id": "v_pwr_extra_2"},
            {
                "netName": "VCC_3V3",
                "centerX": 620,
                "centerY": 400,
                "holeDiameter": 12,
                "viaDiameter": 24,
                "viaType": "NORMAL",
            },
        ),
    ]
    extra_lines = "\n".join(
        f"{json.dumps(hdr, separators=(',', ':'))}||{json.dumps(pay, separators=(',', ':'))}|"
        for hdr, pay in extra_records
    )
    return (base + extra_lines + "\n").encode("utf-8")


def test_phase2_http_bridge_what_if_recheck_report_scan_and_intent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from eprjphys.vcs.store import HardwareRepo

    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "workspaces"))
    server = BridgeServer("127.0.0.1", 0, quiet=True)
    with _serve(server) as (_, base_url):
        # 1. Inspect baseline board
        raw_before = _make_connected_epcb2_bytes()
        st, _, body = _http(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=raw_before,
            headers={"Content-Type": "application/octet-stream", "X-Filename": "demo.epcb2"},
        )
        assert st == 200
        inspected = json.loads(body.decode("utf-8"))
        tok_before = inspected["board_token"]
        repo = HardwareRepo(inspected["workspace"]["repo_root"])
        assert len(repo.log()) == 0

        # 2. Extended /api/v1/analyze with per-load weights, device power, loop GND & ROI flags
        st_ana, _, body_ana = _http(
            f"{base_url}/api/v1/analyze",
            method="POST",
            data=json.dumps(
                {
                    "board_token": tok_before,
                    "net": "VCC_3V3",
                    "source_refs": ["U1"],
                    "sink_refs": ["U2"],
                    "voltage_v": 3.3,
                    "current_a": 2.0,
                    "dx_mm": 0.5,
                    "coupled": True,
                    "device_powers_w": {"U2": 1.5},
                    "include_loop_gnd": True,
                    "roi_zoom": True,
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_ana == 200, body_ana.decode("utf-8", errors="replace")
        ana = json.loads(body_ana.decode("utf-8"))
        assert ana["ok"] is True
        assert ana["roles"]["net"] == "VCC_3V3"
        assert ana["loop_ir"] is not None
        assert "loop_drop_mv" in ana["summary"]
        assert ana["summary"]["peak_temp_c"] > 25.0

        # 3. POST /api/v1/what-if and alias /api/what-if (in-memory virtual vias, no disk touch)
        for route in ("/api/v1/what-if", "/api/what-if"):
            st_wf, _, body_wf = _http(
                f"{base_url}{route}",
                method="POST",
                data=json.dumps(
                    {
                        "board_token": tok_before,
                        "net": "VCC_3V3",
                        "source_refs": ["U1"],
                        "sink_refs": ["U2"],
                        "voltage_v": 3.3,
                        "current_a": 2.0,
                        "dx_mm": 0.5,
                        "candidate_vias": [
                            {"x_mil": 580, "y_mil": 400, "hole_mil": 12, "diameter_mil": 24},
                            {"x_mil": 620, "y_mil": 400, "hole_mil": 12, "diameter_mil": 24},
                        ],
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            assert st_wf == 200, body_wf.decode("utf-8", errors="replace")
            wf = json.loads(body_wf.decode("utf-8"))
            assert wf["ok"] is True
            assert wf["injected_vias_count"] == 2
            assert wf["after"]["max_drop_mv"] <= wf["before"]["max_drop_mv"]
            assert "delta" in wf

        # Regression: sending BOTH candidate_vias (with patch_id) AND matching patch_ids
        # must deduplicate by patch_id and NOT inject each via twice.
        native_patches = [p for p in ana.get("patches", []) if p.get("native_supported")]
        assert native_patches, "Expected at least one native via patch for dedup regression test"
        sample_patch = native_patches[0]
        st_dedup, _, body_dedup = _http(
            f"{base_url}/api/v1/what-if",
            method="POST",
            data=json.dumps(
                {
                    "board_token": tok_before,
                    "net": "VCC_3V3",
                    "source_refs": ["U1"],
                    "sink_refs": ["U2"],
                    "voltage_v": 3.3,
                    "current_a": 2.0,
                    "dx_mm": 0.5,
                    "candidate_vias": [sample_patch],
                    "patch_ids": [sample_patch["patch_id"]],
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_dedup == 200, body_dedup.decode("utf-8", errors="replace")
        dedup_wf = json.loads(body_dedup.decode("utf-8"))
        assert dedup_wf["injected_vias_count"] == 1

        # 4. POST /api/v1/recheck with updated base64 board
        patched_b64 = base64.b64encode(_make_patched_epcb2_bytes()).decode("ascii")
        repair_request = {
            "before_board_token": tok_before,
            "content_base64": patched_b64,
            "filename": "demo.epcb2",
            "net": "VCC_3V3",
            "source_refs": ["U1"],
            "sink_refs": ["U2"],
            "voltage_v": 3.3,
            "current_a": 2.0,
            "dx_mm": 0.5,
            "applied_patches": [
                {
                    "patch_id": "p_stitch_1",
                    "kind": "add_current_via",
                    "net": "VCC_3V3",
                    "layer": "TopLayer",
                    "status": "applied",
                    "new_drc_errors": 0,
                    "summary": "Added 2 parallel vias",
                }
            ],
        }
        st_probe, _, _ = _http(
            f"{base_url}/api/v1/recheck",
            method="POST",
            data=json.dumps({**repair_request, "applied_patches": []}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_probe == 200 and len(repo.log()) == 1

        def recheck() -> tuple[int, Any, bytes]:
            return _http(
                f"{base_url}/api/v1/recheck",
                method="POST",
                data=json.dumps(repair_request).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )

        st_rc, _, body_rc = recheck()
        assert st_rc == 200, body_rc.decode("utf-8", errors="replace")
        rc_data = json.loads(body_rc.decode("utf-8"))
        assert rc_data["ok"] is True
        tok_after = rc_data["board_token"]
        assert tok_after != tok_before
        assert rc_data["comparison"]["patch_entries"][0]["patch_id"] == "p_stitch_1"
        assert rc_data["analysis"]["ok"] is True

        assert rc_data["workspace_snapshot"]["message"] == "一键修复：+1 过孔"
        assert len(repo.log()) == 2
        assert recheck()[0] == 200
        assert len(repo.log()) == 2
        assert len(repo.read_ledger()) == 2

        # 5. POST /api/v1/report/comparison (HTML download + JSON format)
        st_html, hdrs_html, body_html = _http(
            f"{base_url}/api/v1/report/comparison",
            method="POST",
            data=json.dumps(
                {
                    "before_board_token": tok_before,
                    "after_board_token": tok_after,
                    "net": "VCC_3V3",
                    "source_refs": ["U1"],
                    "sink_refs": ["U2"],
                    "voltage_v": 3.3,
                    "current_a": 2.0,
                    "format": "html",
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_html == 200
        assert "text/html" in hdrs_html.get("content-type", "")
        assert "attachment" in hdrs_html.get("content-disposition", "")
        html_str = body_html.decode("utf-8")
        assert "优化前后对比" in html_str
        assert "http://" not in html_str and "https://" not in html_str

        st_rjson, _, body_rjson = _http(
            f"{base_url}/api/report/comparison",
            method="POST",
            data=json.dumps(
                {
                    "before_board_token": tok_before,
                    "board_token": tok_after,
                    "net": "VCC_3V3",
                    "format": "json",
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_rjson == 200
        rjson = json.loads(body_rjson.decode("utf-8"))
        assert rjson["ok"] is True
        assert rjson["filename"].endswith(".html")
        assert "<!doctype html>" in rjson["html"].lower()

        # 5b. POST /api/v1/report/physics (HTML direct download + JSON alias + cached reuse + coupled thermal)
        st_phtml, hdrs_phtml, body_phtml = _http(
            f"{base_url}/api/v1/report/physics",
            method="POST",
            data=json.dumps(
                {
                    "board_token": tok_after,
                    "net": "VCC_3V3",
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_phtml == 200
        assert "text/html" in hdrs_phtml.get("content-type", "")
        cd_phtml = hdrs_phtml.get("content-disposition", "")
        assert "attachment" in cd_phtml
        assert "eprjphys_report_" in cd_phtml and "VCC_3V3.html" in cd_phtml
        phtml_str = body_phtml.decode("utf-8")
        assert 'id="btn-print-report"' in phtml_str
        assert "http://" not in phtml_str and "https://" not in phtml_str

        st_pjson, _, body_pjson = _http(
            f"{base_url}/api/report/physics",
            method="POST",
            data=json.dumps(
                {
                    "board_token": tok_after,
                    "net": "VCC_3V3",
                    "coupled": True,
                    "ambient_temp_c": 30.0,
                    "format": "json",
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_pjson == 200
        pjson = json.loads(body_pjson.decode("utf-8"))
        assert pjson["ok"] is True
        assert pjson["filename"].startswith("eprjphys_report_")
        assert pjson["filename"].endswith("_VCC_3V3.html")
        assert "<!doctype html>" in pjson["html"].lower()
        assert 'id="btn-print-report"' in pjson["html"]
        assert "30.0" in pjson["html"]

        # Verify cached bundle is reused without calling run_board_analysis when force_refresh=False
        from unittest.mock import patch

        with patch(
            "eprjphys.server.bridge.handlers_whatif.run_board_analysis",
            side_effect=AssertionError("should reuse cached bundle"),
        ):
            st_cached, _, body_cached = _http(
                f"{base_url}/api/v1/report/physics",
                method="POST",
                data=json.dumps(
                    {
                        "board_token": tok_after,
                        "net": "VCC_3V3",
                        "coupled": True,
                        "format": "json",
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            assert st_cached == 200
            cached_json = json.loads(body_cached.decode("utf-8"))
            assert cached_json["ok"] is True
            assert 'id="btn-print-report"' in cached_json["html"]

        # Verify force_refresh=True triggers run_board_analysis
        import eprjphys.server.bridge.handlers_whatif as hw_mod

        orig_run = hw_mod.run_board_analysis
        run_calls = 0

        def _counting_run(*args, **kwargs):
            nonlocal run_calls
            run_calls += 1
            return orig_run(*args, **kwargs)

        with patch(
            "eprjphys.server.bridge.handlers_whatif.run_board_analysis",
            side_effect=_counting_run,
        ):
            st_ref, _, _ = _http(
                f"{base_url}/api/v1/report/physics",
                method="POST",
                data=json.dumps(
                    {
                        "board_token": tok_after,
                        "net": "VCC_3V3",
                        "force_refresh": True,
                        "format": "json",
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            assert st_ref == 200
            assert run_calls == 1

        # 6. POST /api/v1/scan-rails (and alias /api/scan-rails)
        st_scan, _, body_scan = _http(
            f"{base_url}/api/v1/scan-rails",
            method="POST",
            data=json.dumps({"board_token": tok_before, "dx_mm": 0.5}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_scan == 200
        scan = json.loads(body_scan.decode("utf-8"))
        assert scan["ok"] is True
        assert scan["scanned_count"] >= 1
        assert scan["rails"][0]["net"] == "VCC_3V3"

        # 7. GET & POST /api/v1/intent (read roles, update + save power-intent.yaml, reload)
        st_ig, _, body_ig = _http(
            f"{base_url}/api/v1/intent?board_token={tok_before}&net=VCC_3V3",
            method="GET",
        )
        assert st_ig == 200
        ig = json.loads(body_ig.decode("utf-8"))
        assert ig["ok"] is True
        assert ig["active_rail_roles"]["net"] == "VCC_3V3"

        intent_file = tmp_path / "power-intent.yaml"
        st_ip, _, body_ip = _http(
            f"{base_url}/api/v1/intent",
            method="POST",
            data=json.dumps(
                {
                    "board_token": tok_before,
                    "repo_root": str(tmp_path),
                    "net": "VCC_3V3",
                    "intent_path": str(intent_file),
                    "save_to_disk": True,
                    "intent": {
                        "schema_version": "0.1",
                        "ambient_temp_c": 30.0,
                        "ground_nets": ["GND"],
                        "rails": [
                            {
                                "net": "VCC_3V3",
                                "nominal_voltage_v": 3.3,
                                "max_current_a": 2.5,
                                "source_refs": ["U1"],
                                "sink_refs": ["U2"],
                                "sink_currents": {"U2": 2.5},
                                "confirmed": True,
                            }
                        ],
                        "devices": [
                            {"refdes": "U2", "dissipation_w": 1.8, "confirmed": True},
                        ],
                    },
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_ip == 200, body_ip.decode("utf-8", errors="replace")
        ip_resp = json.loads(body_ip.decode("utf-8"))
        assert ip_resp["ok"] is True
        assert intent_file.is_file()
        assert ip_resp["intent"]["devices"][0]["dissipation_w"] == 1.8

        # Reload from saved file via alias GET /api/intent
        qs_reload = urllib.parse.urlencode(
            {
                "board_token": tok_before,
                "net": "VCC_3V3",
                "repo_root": str(tmp_path),
                "intent_path": str(intent_file),
            }
        )
        st_ig2, _, body_ig2 = _http(
            f"{base_url}/api/intent?{qs_reload}",
            method="GET",
        )
        assert st_ig2 == 200
        ig2 = json.loads(body_ig2.decode("utf-8"))
        assert ig2["source"] == "file"
        assert ig2["intent"]["devices"][0]["refdes"] == "U2"
        assert ig2["intent"]["rails"][0]["sink_currents"] == {"U2": 2.5}


def test_bridge_intent_path_validation_security(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GET/POST /api/v1/intent and /api/intent must anchor and validate intent_path."""
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "workspaces"))
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()

    outside_txt = outside_dir / "probe.txt"
    outside_yaml = outside_dir / "external.yaml"
    outside_yaml.write_text("ambient_temp_c: 42.0\nground_nets: [GND]\nrails: []\n", encoding="utf-8")
    git_hook_path = repo_root / ".git" / "hooks" / "pre-commit"
    git_yaml_path = repo_root / ".git" / "hooks" / "evil.yaml"
    eprj_yaml_path = repo_root / ".eprjphys" / "evil.yaml"

    symlink_file = repo_root / "link-intent.yaml"
    symlink_dir = repo_root / "link-dir"
    can_symlink = True
    try:
        symlink_file.symlink_to(outside_yaml)
        symlink_dir.symlink_to(outside_dir, target_is_directory=True)
    except OSError:
        can_symlink = False

    origin_headers = {
        "Origin": "https://pro.lceda.cn",
        "Content-Type": "application/json",
    }
    origin_get_headers = {"Origin": "https://pro.lceda.cn"}

    server = BridgeServer("127.0.0.1", 0, quiet=True)
    with _serve(server) as (_, base_url):
        # 1. Reproduction probes from security report: unanchored .txt, .git/hooks, external YAML read
        st1, _, _ = _http(
            f"{base_url}/api/v1/intent",
            method="POST",
            data=json.dumps(
                {
                    "mode": "yaml",
                    "save_to_disk": True,
                    "intent_path": str(outside_txt),
                    "yaml_text": "probe: ok\n",
                }
            ).encode("utf-8"),
            headers=origin_headers,
        )
        assert st1 == 400
        assert not outside_txt.exists()

        st2, _, _ = _http(
            f"{base_url}/api/v1/intent",
            method="POST",
            data=json.dumps(
                {
                    "mode": "yaml",
                    "save_to_disk": True,
                    "intent_path": str(git_hook_path),
                    "yaml_text": "probe: ok\n",
                }
            ).encode("utf-8"),
            headers=origin_headers,
        )
        assert st2 == 400
        assert not git_hook_path.exists()

        st3, _, _ = _http(
            f"{base_url}/api/v1/intent?{urllib.parse.urlencode({'intent_path': str(outside_yaml)})}",
            method="GET",
            headers=origin_get_headers,
        )
        assert st3 == 400

        # 2. Anchored POST rejections: non-YAML, traversal, symlinks, .git/.eprjphys, escape, null byte
        base_post = {"mode": "yaml", "save_to_disk": True, "yaml_text": "rails: []\n"}
        bad_post_cases = [
            # Unanchored .yaml write
            {**base_post, "intent_path": str(outside_dir / "unanchored.yaml")},
            # Non-YAML extension inside repo_root
            {**base_post, "repo_root": str(repo_root), "intent_path": "notes.txt"},
            # Path traversal (POSIX & Windows separator)
            {**base_post, "repo_root": str(repo_root), "intent_path": "../outside/escape.yaml"},
            {**base_post, "repo_root": str(repo_root), "intent_path": "..\\outside\\escape.yaml"},
            # Absolute path escaping repo_root
            {**base_post, "repo_root": str(repo_root), "intent_path": str(outside_dir / "escape2.yaml")},
            # Protected metadata directories (.git and .eprjphys)
            {**base_post, "repo_root": str(repo_root), "intent_path": str(git_yaml_path)},
            {**base_post, "repo_root": str(repo_root), "intent_path": str(eprj_yaml_path)},
            # Null byte
            {**base_post, "repo_root": str(repo_root), "intent_path": "bad\x00.yaml"},
        ]
        if can_symlink:
            bad_post_cases.extend(
                [
                    {**base_post, "repo_root": str(repo_root), "intent_path": str(symlink_file)},
                    {
                        **base_post,
                        "repo_root": str(repo_root),
                        "intent_path": str(symlink_dir / "escaped.yaml"),
                    },
                ]
            )
        for payload in bad_post_cases:
            st, _, _ = _http(
                f"{base_url}/api/v1/intent",
                method="POST",
                data=json.dumps(payload).encode("utf-8"),
                headers=origin_headers,
            )
            assert st == 400, f"Expected 400 for POST payload={payload!r}, got {st}"

        assert not (outside_dir / "unanchored.yaml").exists()
        assert not (repo_root / "notes.txt").exists()
        assert not (outside_dir / "escape.yaml").exists()
        assert not (outside_dir / "escape2.yaml").exists()
        assert not (outside_dir / "escaped.yaml").exists()
        assert not git_yaml_path.exists()
        assert not eprj_yaml_path.exists()

        # 3. Anchored GET rejections: non-YAML, traversal, symlinks, .git/.eprjphys, escape
        bad_get_cases = [
            {"repo_root": str(repo_root), "intent_path": "notes.txt"},
            {"repo_root": str(repo_root), "intent_path": "../outside/external.yaml"},
            {"repo_root": str(repo_root), "intent_path": str(outside_yaml)},
            {"repo_root": str(repo_root), "intent_path": ".git/hooks/evil.yaml"},
            {"repo_root": str(repo_root), "intent_path": ".eprjphys/evil.yaml"},
        ]
        if can_symlink:
            bad_get_cases.extend(
                [
                    {"repo_root": str(repo_root), "intent_path": str(symlink_file)},
                    {"repo_root": str(repo_root), "intent_path": str(symlink_dir / "external.yaml")},
                ]
            )
        for params in bad_get_cases:
            st, _, _ = _http(
                f"{base_url}/api/intent?{urllib.parse.urlencode(params)}",
                method="GET",
                headers=origin_get_headers,
            )
            assert st == 400, f"Expected 400 for GET params={params!r}, got {st}"

        # 4. Valid anchored repo_root save and read keep working
        st_ok, _, body_ok = _http(
            f"{base_url}/api/v1/intent",
            method="POST",
            data=json.dumps(
                {
                    "mode": "yaml",
                    "save_to_disk": True,
                    "repo_root": str(repo_root),
                    "intent_path": "sub/power-intent.yaml",
                    "yaml_text": "ambient_temp_c: 33.0\nground_nets: [GND]\nrails: []\n",
                }
            ).encode("utf-8"),
            headers=origin_headers,
        )
        assert st_ok == 200, body_ok.decode("utf-8", errors="replace")
        saved_file = repo_root / "sub" / "power-intent.yaml"
        assert saved_file.is_file()

        qs_sub = urllib.parse.urlencode(
            {"repo_root": str(repo_root), "intent_path": "sub/power-intent.yaml"}
        )
        st_read, _, body_read = _http(
            f"{base_url}/api/v1/intent?{qs_sub}",
            method="GET",
            headers=origin_get_headers,
        )
        assert st_read == 200, body_read.decode("utf-8", errors="replace")
        read_resp = json.loads(body_read.decode("utf-8"))
        assert read_resp["source"] == "file"
        assert read_resp["intent"]["ambient_temp_c"] == 33.0

        # 5. Valid board_token managed workspace save works, while escaping workspace fails
        st_insp, _, body_insp = _http(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=_make_connected_epcb2_bytes(),
            headers={"Content-Type": "application/octet-stream", "X-Filename": "demo.epcb2"},
        )
        assert st_insp == 200
        insp = json.loads(body_insp.decode("utf-8"))
        tok = insp["board_token"]

        # Escaping managed workspace with board_token only -> 400
        st_esc, _, _ = _http(
            f"{base_url}/api/v1/intent",
            method="POST",
            data=json.dumps(
                {
                    "board_token": tok,
                    "mode": "yaml",
                    "save_to_disk": True,
                    "intent_path": str(outside_dir / "ws-escape.yaml"),
                    "yaml_text": "ambient_temp_c: 30.0\nrails: []\n",
                }
            ).encode("utf-8"),
            headers=origin_headers,
        )
        assert st_esc == 400
        assert not (outside_dir / "ws-escape.yaml").exists()

        # Saving into managed workspace (omitted intent_path) -> 200
        st_ws, _, body_ws = _http(
            f"{base_url}/api/v1/intent",
            method="POST",
            data=json.dumps(
                {
                    "board_token": tok,
                    "mode": "yaml",
                    "save_to_disk": True,
                    "yaml_text": "ambient_temp_c: 36.0\nground_nets: [GND]\nrails: []\n",
                }
            ).encode("utf-8"),
            headers=origin_headers,
        )
        assert st_ws == 200, body_ws.decode("utf-8", errors="replace")
        ws_resp = json.loads(body_ws.decode("utf-8"))
        assert ws_resp["saved_path"] is not None
        assert ws_resp["saved_path"].endswith("power-intent.yaml")

        # Reading back via board_token -> 200
        st_ws_get, _, body_ws_get = _http(
            f"{base_url}/api/v1/intent?{urllib.parse.urlencode({'board_token': tok})}",
            method="GET",
            headers=origin_get_headers,
        )
        assert st_ws_get == 200, body_ws_get.decode("utf-8", errors="replace")
        ws_get = json.loads(body_ws_get.decode("utf-8"))
        assert ws_get["source"] == "file"
        assert ws_get["intent"]["ambient_temp_c"] == 36.0
