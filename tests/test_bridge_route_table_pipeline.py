"""Unit and transport tests for the bridge route table and shared request pipeline."""

from __future__ import annotations

import http.client
import inspect
import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from typing import Any

import pytest

from eprjphys.server.bridge.common import _MCP_PATHS
from eprjphys.server.bridge.handler import _BridgeRequestHandler
from eprjphys.server.bridge.handlers_board import BoardController
from eprjphys.server.bridge.handlers_gates import GateController
from eprjphys.server.bridge.handlers_system import SystemController
from eprjphys.server.bridge.handlers_vcs import VcsController
from eprjphys.server.bridge.handlers_whatif import WhatIfController
from eprjphys.server.bridge.router import BRIDGE_ROUTE_TABLE, RouteSpec, RouteTable
from eprjphys.server.http_bridge import create_bridge_server
from helpers.bridge_http import serve_bridge


def _raw_request(
    host: str,
    port: int,
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], dict[str, Any]]:
    conn = http.client.HTTPConnection(host, port, timeout=5.0)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        raw = resp.read()
        hdrs = {k.lower(): v for k, v in resp.getheaders()}
        parsed = json.loads(raw.decode("utf-8")) if raw else {}
        return resp.status, hdrs, parsed
    finally:
        conn.close()


class _StubMcpHost:
    tool_catalog_sha256 = "stub-sha"
    protocol_versions = ("2025-03-26",)

    def __init__(self) -> None:
        self.draining = False
        self.calls: list[tuple[str, str, str | None]] = []

    def begin_drain(self) -> None:
        self.draining = True

    def handle_http(
        self,
        handler: _BridgeRequestHandler,
        *,
        body: bytes | None = None,
        profile: str | None = None,
    ) -> tuple[str, dict[str, Any], str | None]:
        _ = body
        self.calls.append((handler.command, handler.path, profile))
        handler._send_json(HTTPStatus.OK, {"ok": True, "stub_mcp": handler.command})
        return "completed", {"ok": True, "stub_mcp": handler.command}, None


@pytest.mark.unit
def test_handler_uses_composition_without_mixin_inheritance_and_short_dispatch_methods() -> None:
    mro = _BridgeRequestHandler.__mro__
    assert mro[:2] == (_BridgeRequestHandler, BaseHTTPRequestHandler)
    for controller_cls in (
        SystemController,
        BoardController,
        WhatIfController,
        GateController,
        VcsController,
    ):
        assert controller_cls not in mro

    for method_name in ("_execute_request", "do_GET", "do_POST", "do_DELETE", "do_OPTIONS"):
        lines = inspect.getsourcelines(getattr(_BridgeRequestHandler, method_name))[0]
        assert len(lines) <= 150, f"{method_name} has {len(lines)} lines (> 150)"


@pytest.mark.unit
def test_route_table_policies_and_uniqueness() -> None:
    # Duplicate exact routes must raise ValueError.
    dummy = RouteSpec(method="GET", path="/dup", handler=lambda _ctx, _req: None)
    with pytest.raises(ValueError, match="Duplicate bridge route registration"):
        RouteTable((dummy, dummy))

    # Host-exempt routes on GET and POST, never on DELETE.
    assert BRIDGE_ROUTE_TABLE.is_host_exempt("GET", "/ota/manifest") is True
    assert BRIDGE_ROUTE_TABLE.is_host_exempt("GET", "/ota/bundles/abc") is True
    assert BRIDGE_ROUTE_TABLE.is_host_exempt("GET", "/api/v1/ci/progress") is True
    assert BRIDGE_ROUTE_TABLE.is_host_exempt("POST", "/api/v1/vcs/status") is True
    assert BRIDGE_ROUTE_TABLE.is_host_exempt("POST", "/api/v1/ci/templates") is True
    assert BRIDGE_ROUTE_TABLE.is_host_exempt("GET", "/health") is False
    assert BRIDGE_ROUTE_TABLE.is_host_exempt("POST", "/api/v1/analyze") is False
    assert BRIDGE_ROUTE_TABLE.is_host_exempt("DELETE", "/mcp") is False

    # Control routes declare explicit control_csrf and allow_control policies.
    for path in ("/control/upgrade", "/control/drain", "/control/stop"):
        spec = BRIDGE_ROUTE_TABLE.match("POST", path)
        assert spec is not None
        assert spec.origin_mode == "control_csrf"
        assert spec.allow_null_origin is False
        assert spec.draining_policy == "allow_control"
        assert spec.drain_body_on_error is True
        assert spec.track_work_post is False

    # Solve cancellation tickets are enabled only for the 7 opt-in solve routes.
    solve_routes = {
        spec.path
        for spec in BRIDGE_ROUTE_TABLE.routes
        if spec.method == "POST" and spec.allow_solve_cancel_ticket
    }
    assert solve_routes == {
        "/api/v1/analyze",
        "/api/v1/board/thermal",
        "/api/v1/integrity",
        "/api/v1/gnd-return/scan",
        "/api/v1/gnd-return/identify",
        "/api/v1/gate/collision",
        "/api/v1/vcs/diff",
    }

    # DELETE MCP paths declare mcp_delete draining policy and forbid null origin.
    for path in sorted(_MCP_PATHS):
        spec = BRIDGE_ROUTE_TABLE.match("DELETE", path)
        assert spec is not None
        assert spec.draining_policy == "mcp_delete"
        assert spec.allow_null_origin is False
        assert spec.drain_body_on_error is False


@pytest.mark.integration
def test_pipeline_host_exemptions_and_post_body_draining(tmp_path) -> None:
    mcp_host = _StubMcpHost()
    server = create_bridge_server(
        host="127.0.0.1",
        port=0,
        quiet=True,
        cache_dir=tmp_path / "cache",
        mcp_host=mcp_host,
    )
    with serve_bridge(server) as (_srv, _url):
        host, port = server.server_address[:2]

        # Non-exempt GET, POST, and DELETE reject non-loopback Host headers with 403 HOST_FORBIDDEN.
        st_get, _, body_get = _raw_request(
            host, port, "GET", "/health", headers={"Host": "evil.io"}
        )
        assert st_get == 403
        assert body_get["error_code"] == "HOST_FORBIDDEN"

        st_post, _, body_post = _raw_request(
            host,
            port,
            "POST",
            "/api/v1/sessions/register",
            body=json.dumps({"client_id": "c1"}).encode("utf-8"),
            headers={"Host": "evil.io", "Content-Type": "application/json"},
        )
        assert st_post == 403
        assert body_post["error_code"] == "HOST_FORBIDDEN"

        st_del, _, body_del = _raw_request(
            host, port, "DELETE", "/mcp", headers={"Host": "evil.io"}
        )
        assert st_del == 403
        assert body_del["error_code"] == "HOST_FORBIDDEN"

        # Host-exempt routes bypass HOST_FORBIDDEN (they reach the route handler instead).
        st_ota, _, body_ota = _raw_request(
            host, port, "GET", "/ota/manifest", headers={"Host": "evil.io"}
        )
        assert body_ota.get("error_code") != "HOST_FORBIDDEN"
        assert st_ota in (200, 403, 404, 503)

        st_ci, _, body_ci = _raw_request(
            host,
            port,
            "POST",
            "/api/v1/ci/templates",
            body=b"{}",
            headers={"Host": "evil.io", "Content-Type": "application/json"},
        )
        assert body_ci.get("error_code") != "HOST_FORBIDDEN"
        assert st_ci in (200, 403)


@pytest.mark.integration
def test_pipeline_control_csrf_and_origin_enforcement_across_verbs(tmp_path) -> None:
    mcp_host = _StubMcpHost()
    server = create_bridge_server(
        host="127.0.0.1",
        port=0,
        quiet=True,
        cache_dir=tmp_path / "cache",
        mcp_host=mcp_host,
    )
    with serve_bridge(server) as (_srv, _url):
        host, port = server.server_address[:2]

        # /control/* without X-EprjPhys-Control -> 403 CSRF_FORBIDDEN.
        st, _, payload = _raw_request(
            host,
            port,
            "POST",
            "/control/drain",
            body=b"{}",
            headers={"Content-Type": "application/json"},
        )
        assert st == 403
        assert payload["error_code"] == "CSRF_FORBIDDEN"

        # /control/* with X-EprjPhys-Control AND browser Origin -> 403 CSRF_FORBIDDEN
        # (not ORIGIN_FORBIDDEN, because control routes use control_csrf mode).
        st, _, payload = _raw_request(
            host,
            port,
            "POST",
            "/control/drain",
            body=b"{}",
            headers={
                "Content-Type": "application/json",
                "X-EprjPhys-Control": "1",
                "Origin": "https://evil.example",
            },
        )
        assert st == 403
        assert payload["error_code"] == "CSRF_FORBIDDEN"

        # Standard GET, POST, and DELETE routes reject disallowed web origins with ORIGIN_FORBIDDEN.
        for method, path in (
            ("GET", "/health"),
            ("POST", "/api/v1/sessions/register"),
            ("DELETE", "/mcp"),
        ):
            st, _, payload = _raw_request(
                host,
                port,
                method,
                path,
                body=b"{}" if method == "POST" else None,
                headers={"Origin": "https://evil.example", "Content-Type": "application/json"},
            )
            assert st == 403, f"{method} {path}"
            assert payload["error_code"] == "ORIGIN_FORBIDDEN", f"{method} {path}"


@pytest.mark.integration
def test_pipeline_draining_admission_across_verbs(tmp_path) -> None:
    mcp_host = _StubMcpHost()
    server = create_bridge_server(
        host="127.0.0.1",
        port=0,
        quiet=True,
        cache_dir=tmp_path / "cache",
        mcp_host=mcp_host,
    )
    with serve_bridge(server) as (_srv, _url):
        host, port = server.server_address[:2]

        # Enter draining via /control/drain.
        st, _, payload = _raw_request(
            host,
            port,
            "POST",
            "/control/drain",
            body=b"{}",
            headers={"Content-Type": "application/json", "X-EprjPhys-Control": "drain"},
        )
        assert st == 200
        assert payload["ok"] is True
        assert server.draining is True
        assert mcp_host.draining is True

        # Regular POST is rejected with 503 DAEMON_DRAINING and Retry-After: 1.
        st, hdrs, payload = _raw_request(
            host,
            port,
            "POST",
            "/api/v1/sessions/register",
            body=b"{}",
            headers={"Content-Type": "application/json"},
        )
        assert st == 503
        assert payload["error_code"] == "DAEMON_DRAINING"
        assert hdrs.get("retry-after") == "1"

        # Control POST (/api/v1/jobs/cancel) is admitted while draining.
        st, _, payload = _raw_request(
            host,
            port,
            "POST",
            "/api/v1/jobs/cancel",
            body=json.dumps({"request_id": "solve-abc-1"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st == 200
        assert payload["ok"] is True

        # GET /mcp is rejected while draining.
        st, _, payload = _raw_request(host, port, "GET", "/mcp")
        assert st == 503
        assert payload["error_code"] == "DAEMON_DRAINING"

        # POST /mcp without Mcp-Session-Id is rejected, while tools/list with session is admitted.
        st, _, payload = _raw_request(
            host,
            port,
            "POST",
            "/mcp",
            body=json.dumps({"jsonrpc": "2.0", "method": "initialize"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st == 503
        assert payload["error_code"] == "DAEMON_DRAINING"

        st, _, payload = _raw_request(
            host,
            port,
            "POST",
            "/mcp",
            body=json.dumps({"jsonrpc": "2.0", "method": "tools/list"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Mcp-Session-Id": "sess-1"},
        )
        assert st == 200
        assert payload["stub_mcp"] == "POST"

        # DELETE /mcp without Mcp-Session-Id is rejected, with Mcp-Session-Id is admitted.
        st, _, payload = _raw_request(host, port, "DELETE", "/mcp")
        assert st == 503
        assert payload["error_code"] == "DAEMON_DRAINING"

        st, _, payload = _raw_request(
            host, port, "DELETE", "/mcp", headers={"Mcp-Session-Id": "sess-1"}
        )
        assert st == 200
        assert payload["stub_mcp"] == "DELETE"


@pytest.mark.integration
def test_pipeline_records_observability_across_get_post_delete(tmp_path) -> None:
    mcp_host = _StubMcpHost()
    server = create_bridge_server(
        host="127.0.0.1",
        port=0,
        quiet=True,
        cache_dir=tmp_path / "cache",
        mcp_host=mcp_host,
    )
    with serve_bridge(server) as (_srv, _url):
        host, port = server.server_address[:2]

        st_get, _, _ = _raw_request(
            host, port, "GET", "/health", headers={"X-Request-Id": "req-obs-get"}
        )
        assert st_get == 200

        st_post, _, _ = _raw_request(
            host,
            port,
            "POST",
            "/api/v1/ci/templates",
            body=b"{}",
            headers={"Content-Type": "application/json", "X-Request-Id": "req-obs-post"},
        )
        assert st_post == 200

        st_del, _, _ = _raw_request(
            host, port, "DELETE", "/mcp", headers={"X-Request-Id": "req-obs-del"}
        )
        assert st_del == 200

        st_404, _, body_404 = _raw_request(
            host, port, "DELETE", "/api/v1/unknown", headers={"X-Request-Id": "req-obs-404"}
        )
        assert st_404 == 404
        assert body_404["ok"] is False

        timings = {t["request_id"]: t for t in server.recent_timings()}
        assert timings["req-obs-get"]["path"] == "GET /health"
        assert timings["req-obs-get"]["status"] == "completed"
        assert timings["req-obs-post"]["path"] == "POST /api/v1/ci/templates"
        assert timings["req-obs-post"]["status"] == "completed"
        assert timings["req-obs-del"]["path"] == "DELETE /mcp"
        assert timings["req-obs-del"]["status"] == "completed"
        assert timings["req-obs-404"]["path"] == "DELETE /api/v1/unknown"
        assert timings["req-obs-404"]["status"] == "failed"

        history = {
            item.request_id: item for item in server.execution_history.entries()
        }
        assert history["req-obs-get"].state == "completed"
        assert history["req-obs-post"].state == "completed"
        assert history["req-obs-del"].state == "completed"
        assert history["req-obs-404"].state == "failed"
        assert history["req-obs-404"].error_code == "NOT_FOUND"
