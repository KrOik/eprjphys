"""Symmetric loopback HTTP Origin: null & OTA signature enforcement security tests."""

from __future__ import annotations

import base64
import http.client
import json
import threading
from pathlib import Path
from typing import Any

import pytest

from eprjphys.core.ota_registry import get_active_ota_snapshot, reset_ota_pack
from eprjphys.server.bridge.common import (
    ALLOWED_ORIGINS_ENV,
    BRIDGE_TOKEN_HEADER,
    has_non_simple_bridge_headers,
    is_opaque_null_origin,
    is_origin_allowed,
    preflight_requests_header,
)
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.server.ota_catalogs import (
    OtaCatalogStore,
    OtaCatalogStoreError,
    sign_ota_pack,
)
from eprjphys.server.release_trust import ed25519_generate_keypair


def _raw_http(
    host: str,
    port: int,
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], dict[str, Any] | None]:
    conn = http.client.HTTPConnection(host, port, timeout=5.0)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        raw = resp.read()
        hdrs = {k.lower(): v for k, v in resp.getheaders()}
        parsed = json.loads(raw.decode("utf-8")) if raw else None
        return resp.status, hdrs, parsed
    finally:
        conn.close()


def _sample_pack(revision: str = "2026.12.1") -> dict[str, Any]:
    return {
        "schema_version": 1,
        "pack_id": "sec-test-pack",
        "revision": revision,
        "domains": {
            "numeric_rules": {"design_rules": {"drop_error_pct": 3.2}},
        },
    }


def test_origin_policy_helpers_and_pseudo_schemes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ALLOWED_ORIGINS_ENV, raising=False)

    assert is_opaque_null_origin("null") is True
    assert is_opaque_null_origin("  NULL ") is True
    assert is_opaque_null_origin(None) is False
    assert is_opaque_null_origin("https://pro.lceda.cn") is False

    # Default allow_null=True supports JLC EDA sandboxed host iframes,
    # while allow_null=False rejects opaque Origin: null on privileged endpoints.
    assert is_origin_allowed("null") is True
    assert is_origin_allowed("null", allow_null=True) is True
    assert is_origin_allowed("null", allow_null=False) is False

    # Explicit opt-in via EPRJPHYS_ALLOWED_ORIGINS permits null even with allow_null=False.
    monkeypatch.setenv(ALLOWED_ORIGINS_ENV, "null")
    assert is_origin_allowed("null", allow_null=False) is True
    monkeypatch.delenv(ALLOWED_ORIGINS_ENV, raising=False)

    # Browser pseudo-schemes that can wrap web content must be refused.
    for pseudo in (
        "blob:https://evil.example/550e8400-e29b-41d4-a716-446655440000",
        "data:text/html,<script>fetch('http://127.0.0.1:49620/health')</script>",
        "javascript:alert(1)",
        "about:blank",
        "ws://127.0.0.1:49620",
    ):
        assert is_origin_allowed(pseudo) is False, pseudo

    # Desktop-app custom schemes and verified JLC/loopback origins remain allowed.
    for allowed in (
        None,
        "",
        "app://jlc-eda",
        "file://",
        "http://127.0.0.1:49620",
        "https://pro.lceda.cn",
    ):
        assert is_origin_allowed(allowed, allow_null=False) is True, allowed

    # Non-simple header proof checks for Origin: null state-mutating requests.
    assert has_non_simple_bridge_headers({}) is False
    assert has_non_simple_bridge_headers({"Content-Type": "text/plain"}) is False
    assert (
        has_non_simple_bridge_headers({"Content-Type": "application/x-www-form-urlencoded"})
        is False
    )
    assert has_non_simple_bridge_headers({"Content-Type": "multipart/form-data"}) is False
    assert has_non_simple_bridge_headers({"X-EprjPhys-Client-Id": "   "}) is False
    assert (
        has_non_simple_bridge_headers({"Content-Type": "application/json; charset=utf-8"}) is True
    )
    assert has_non_simple_bridge_headers({"X-EprjPhys-Client-Id": "eprjphys-ext-1234"}) is True

    # Preflight header detection for X-EprjPhys-Bridge-Token.
    assert preflight_requests_header({}, BRIDGE_TOKEN_HEADER) is False
    assert (
        preflight_requests_header(
            {"Access-Control-Request-Headers": "content-type, x-eprjphys-client-id"},
            BRIDGE_TOKEN_HEADER,
        )
        is False
    )
    assert (
        preflight_requests_header(
            {"Access-Control-Request-Headers": "content-type, X-EprjPhys-Bridge-Token"},
            BRIDGE_TOKEN_HEADER,
        )
        is True
    )


@pytest.mark.integration
def test_symmetric_origin_null_rejection_and_legitimate_jlc_iframe_traffic(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(ALLOWED_ORIGINS_ENV, raising=False)
    seed, pub = ed25519_generate_keypair()
    pub_b64 = base64.b64encode(pub).decode("ascii")
    store = OtaCatalogStore(tmp_path / "ota", public_key_raw_b64=pub_b64)
    server = create_bridge_server(
        host="127.0.0.1",
        port=0,
        ota_root=tmp_path / "ota",
        ota_catalog_store=store,
        quiet=True,
    )
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        pack = _sample_pack("2026.12.2")
        sig = sign_ota_pack(pack, seed)
        signed_body = json.dumps({"pack": pack, "signature": sig}).encode("utf-8")

        # 1. Privileged endpoints reject Origin: null on BOTH preflight OPTIONS and GET/POST
        #    without reflecting Access-Control-Allow-Origin or Private-Network headers.
        for method, route, payload in (
            ("OPTIONS", "/api/v1/ota/apply", None),
            ("POST", "/api/v1/ota/apply", signed_body),
            ("OPTIONS", "/api/v1/ota/rollback", None),
            ("POST", "/api/v1/ota/rollback", b"{}"),
            ("OPTIONS", "/api/v1/ota/status", None),
            ("GET", "/api/v1/ota/status", None),
            ("OPTIONS", "/api/v1/telemetry/summary", None),
            ("GET", "/api/v1/telemetry/summary", None),
            ("OPTIONS", "/control/stop", None),
            ("OPTIONS", "/control/drain", None),
            ("OPTIONS", "/mcp", None),
        ):
            hdrs_in = {"Origin": "null"}
            if method == "OPTIONS":
                hdrs_in["Access-Control-Request-Method"] = "POST"
                hdrs_in["Access-Control-Request-Headers"] = "content-type,x-eprjphys-client-id"
            elif payload is not None:
                hdrs_in["Content-Type"] = "application/json"
                hdrs_in["X-EprjPhys-Client-Id"] = "sandboxed-iframe"
            st, resp_hdrs, resp_json = _raw_http(
                host, port, method, route, body=payload, headers=hdrs_in
            )
            assert st == 403, (method, route, resp_json)
            assert resp_json is not None and resp_json["error_code"] == "ORIGIN_FORBIDDEN"
            assert "access-control-allow-origin" not in resp_hdrs
            assert "access-control-allow-private-network" not in resp_hdrs

        assert get_active_ota_snapshot().manifest.revision == "0"

        # 2. Conditional system endpoints block privileged parameters from Origin: null
        #    (e.g. URL override on /api/v1/ota/sync, batching/endpoint on /api/v1/telemetry/config).
        for route, bad_body in (
            ("/api/v1/ota/sync", {"url": "https://attacker.example/manifest.json"}),
            ("/api/v1/telemetry/config", {"endpoint": "https://attacker.example/ingest"}),
            ("/api/v1/telemetry/config", {"api_key": "stolen"}),
            ("/api/v1/telemetry/config", {"flush_interval_s": 0.5}),
            ("/api/v1/telemetry/config", {"batch_size": 1}),
        ):
            st, resp_hdrs, resp_json = _raw_http(
                host,
                port,
                "POST",
                route,
                body=json.dumps(bad_body).encode("utf-8"),
                headers={
                    "Origin": "null",
                    "Content-Type": "application/json",
                    "X-EprjPhys-Client-Id": "sandboxed-iframe",
                },
            )
            assert st == 403, (route, bad_body, resp_json)
            assert resp_json is not None and resp_json["error_code"] == "ORIGIN_FORBIDDEN"
            assert "access-control-allow-origin" not in resp_hdrs

        # 3. Preflight-free simple-request CSRF (text/plain, form-urlencoded, headerless POST)
        #    from Origin: null is blocked across state-mutating POST endpoints.
        for ctype in ("text/plain", "application/x-www-form-urlencoded", None):
            hdrs_csrf = {"Origin": "null"}
            if ctype is not None:
                hdrs_csrf["Content-Type"] = ctype
            for route, raw_payload in (
                ("/api/v1/telemetry/config", b'{"enabled": false}'),
                ("/api/v1/cache/clear", b'{"clear_boards": true}'),
                ("/api/v1/ota/sync", b"{}"),
            ):
                st, resp_hdrs, resp_json = _raw_http(
                    host, port, "POST", route, body=raw_payload, headers=hdrs_csrf
                )
                assert st == 403, (ctype, route, resp_json)
                assert resp_json is not None and resp_json["error_code"] == "ORIGIN_FORBIDDEN"
                assert "access-control-allow-origin" not in resp_hdrs

        # 4. Obtain per-daemon session token via non-browser loopback GET /status (no Origin).
        st_status, _, status_json = _raw_http(host, port, "GET", "/status")
        assert st_status == 200 and status_json is not None
        bridge_token = status_json.get("bridge_session_token")
        assert isinstance(bridge_token, str) and len(bridge_token) >= 32
        assert bridge_token == server.bridge_session_token

        # Token must NOT be exposed when any Origin header is present,
        # nor in /health or /api/v1/diagnostics.
        for origin_hdr in ("https://pro.lceda.cn", "http://127.0.0.1:5173"):
            st_o, _, o_json = _raw_http(
                host, port, "GET", "/status", headers={"Origin": origin_hdr}
            )
            assert st_o == 200 and o_json is not None
            assert "bridge_session_token" not in o_json

        st_hlth_nb, _, hlth_nb_json = _raw_http(host, port, "GET", "/health")
        assert st_hlth_nb == 200 and hlth_nb_json is not None
        assert "bridge_session_token" not in hlth_nb_json

        st_diag_nb, _, diag_nb_json = _raw_http(host, port, "GET", "/api/v1/diagnostics")
        assert st_diag_nb == 200 and diag_nb_json is not None
        assert "bridge_session_token" not in diag_nb_json
        assert bridge_token not in json.dumps(diag_nb_json)

        # 5. Unauthenticated Origin: null requests & preflights on regular routes are rejected
        #    with 403 ORIGIN_FORBIDDEN and never emit ACAO: null or Private-Network headers.
        for method, route, payload, extra_hdrs in (
            (
                "OPTIONS",
                "/api/v1/ci/manifest/read",
                None,
                {
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "content-type",
                    "Access-Control-Request-Private-Network": "true",
                },
            ),
            (
                "POST",
                "/api/v1/ci/manifest/read",
                json.dumps({"project_name": "cors-null-origin-marker"}).encode("utf-8"),
                {"Content-Type": "application/json"},
            ),
            (
                "POST",
                "/api/v1/ci/manifest/save",
                json.dumps({"project_name": "cors-null-origin-marker"}).encode("utf-8"),
                {"Content-Type": "application/json"},
            ),
            (
                "POST",
                "/api/v1/vcs/status",
                b"{}",
                {"Content-Type": "application/json"},
            ),
            ("GET", "/api/v1/diagnostics", None, {}),
            ("GET", "/api/v1/sessions", None, {}),
            ("DELETE", "/api/v1/sessions/active", None, {}),
            ("GET", "/health", None, {}),
            ("GET", "/status", None, {}),
            (
                "GET",
                "/api/v1/diagnostics",
                None,
                {BRIDGE_TOKEN_HEADER: "wrong-token"},
            ),
        ):
            st_u, hdrs_u, json_u = _raw_http(
                host,
                port,
                method,
                route,
                body=payload,
                headers={"Origin": "null", **extra_hdrs},
            )
            assert st_u == 403, (method, route, json_u)
            assert json_u is not None and json_u["error_code"] == "ORIGIN_FORBIDDEN"
            assert "access-control-allow-origin" not in hdrs_u
            assert "access-control-allow-private-network" not in hdrs_u

        # 6. Privileged routes and MCP paths remain closed to Origin: null EVEN with a valid token.
        for method, route, payload in (
            ("OPTIONS", "/api/v1/ota/apply", None),
            ("POST", "/api/v1/ota/apply", signed_body),
            ("GET", "/api/v1/ota/status", None),
            ("GET", "/api/v1/telemetry/summary", None),
            ("OPTIONS", "/control/stop", None),
            ("OPTIONS", "/mcp", None),
            ("GET", "/mcp", None),
            ("DELETE", "/mcp", None),
        ):
            hdrs_priv = {
                "Origin": "null",
                BRIDGE_TOKEN_HEADER: bridge_token,
            }
            if method == "OPTIONS":
                hdrs_priv["Access-Control-Request-Method"] = "POST"
                hdrs_priv["Access-Control-Request-Headers"] = (
                    "content-type, x-eprjphys-bridge-token"
                )
            elif payload is not None:
                hdrs_priv["Content-Type"] = "application/json"
            st_p, hdrs_p, json_p = _raw_http(
                host, port, method, route, body=payload, headers=hdrs_priv
            )
            assert st_p == 403, (method, route, json_p)
            assert json_p is not None and json_p["error_code"] == "ORIGIN_FORBIDDEN"
            assert "access-control-allow-origin" not in hdrs_p
            assert "access-control-allow-private-network" not in hdrs_p

        # 7. Legitimate JLC EDA extension iframe requests (Origin: null with valid
        #    X-EprjPhys-Bridge-Token and preflight requesting it) continue working seamlessly.
        ext_headers = {
            "Origin": "null",
            "X-EprjPhys-Client-Id": "eprjphys-ext-aabbccddeeff",
            "X-EprjPhys-Build-Stamp": "source",
            BRIDGE_TOKEN_HEADER: bridge_token,
        }
        st_opt, opt_hdrs, _ = _raw_http(
            host,
            port,
            "OPTIONS",
            "/api/v1/ota/sync",
            headers={
                "Origin": "null",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": (
                    "content-type,x-eprjphys-client-id,x-eprjphys-bridge-token"
                ),
            },
        )
        assert st_opt == 204
        assert opt_hdrs.get("access-control-allow-origin") == "null"
        assert opt_hdrs.get("access-control-allow-private-network") == "true"
        assert "x-eprjphys-bridge-token" in (
            opt_hdrs.get("access-control-allow-headers", "").lower()
        )

        st_health, h_hdrs, h_json = _raw_http(host, port, "GET", "/health", headers=ext_headers)
        assert st_health == 200 and h_json is not None and h_json["ok"] is True
        assert h_hdrs.get("access-control-allow-origin") == "null"

        st_st_null, _, st_null_json = _raw_http(host, port, "GET", "/status", headers=ext_headers)
        assert st_st_null == 200 and st_null_json is not None
        assert "bridge_session_token" not in st_null_json

        st_diag_ok, diag_hdrs, diag_json = _raw_http(
            host, port, "GET", "/api/v1/diagnostics", headers=ext_headers
        )
        assert st_diag_ok == 200 and diag_json is not None and diag_json["ok"] is True
        assert diag_hdrs.get("access-control-allow-origin") == "null"

        st_cats, _, cats_json = _raw_http(
            host, port, "GET", "/api/v1/ota/catalogs", headers=ext_headers
        )
        assert st_cats == 200 and cats_json is not None and cats_json["ok"] is True

        st_nudge, _, nudge_json = _raw_http(
            host,
            port,
            "POST",
            "/api/v1/ota/sync",
            body=b"{}",
            headers={**ext_headers, "Content-Type": "application/json"},
        )
        assert st_nudge == 200 and nudge_json is not None and nudge_json["status"] == "unconfigured"

        # 8. Explicit developer opt-in EPRJPHYS_ALLOWED_ORIGINS=null permits Origin: null
        #    without X-EprjPhys-Bridge-Token.
        monkeypatch.setenv(ALLOWED_ORIGINS_ENV, "null")
        st_opt_in, opt_in_hdrs, opt_in_json = _raw_http(
            host, port, "GET", "/health", headers={"Origin": "null"}
        )
        assert st_opt_in == 200 and opt_in_json is not None and opt_in_json["ok"] is True
        assert opt_in_hdrs.get("access-control-allow-origin") == "null"
        monkeypatch.delenv(ALLOWED_ORIGINS_ENV, raising=False)
    finally:
        reset_ota_pack()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


@pytest.mark.integration
def test_ota_apply_default_signature_enforcement_and_downgrade_prevention(
    tmp_path: Path,
) -> None:
    seed, pub = ed25519_generate_keypair()
    pub_b64 = base64.b64encode(pub).decode("ascii")
    pack = _sample_pack("2026.12.3")
    sig = sign_ota_pack(pack, seed)

    # 1. OtaCatalogStore defaults to require_signature=True and forbids per-call downgrade.
    default_store = OtaCatalogStore(tmp_path / "store_default", public_key_raw_b64=pub_b64)
    assert default_store.require_signature is True
    with pytest.raises(OtaCatalogStoreError) as exc_unsigned:
        default_store.apply_pack(pack)
    assert exc_unsigned.value.code == "OTA_SIGNATURE_INVALID"

    with pytest.raises(OtaCatalogStoreError) as exc_downgrade:
        default_store.apply_pack(pack, signature=sig, require_signature=False)
    assert exc_downgrade.value.code == "OTA_SIGNATURE_REQUIRED"
    reset_ota_pack()

    # 2. Ephemeral BridgeServer (ota_root=None, ota_catalog_store=None) ALSO enforces
    #    require_signature=True by default and blocks HTTP require_signature=False downgrades.
    ephemeral_srv = create_bridge_server(host="127.0.0.1", port=0, quiet=True)
    t_eph = threading.Thread(target=ephemeral_srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    t_eph.start()
    try:
        ehost, eport = ephemeral_srv.server_address[:2]
        for body_obj, expected_code in (
            ({"pack": pack}, "OTA_SIGNATURE_INVALID"),
            (pack, "OTA_SIGNATURE_INVALID"),
            ({"pack": pack, "require_signature": False}, "OTA_SIGNATURE_REQUIRED"),
            ({"pack": {**pack, "require_signature": False}}, "OTA_SIGNATURE_REQUIRED"),
            ({**pack, "require_signature": False}, "OTA_SIGNATURE_REQUIRED"),
        ):
            st, _, resp_json = _raw_http(
                ehost,
                eport,
                "POST",
                "/api/v1/ota/apply",
                body=json.dumps(body_obj).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            assert st == 403, (body_obj, resp_json)
            assert resp_json is not None and resp_json["error_code"] == expected_code
        assert get_active_ota_snapshot().manifest.revision == "0"
    finally:
        reset_ota_pack()
        ephemeral_srv.shutdown()
        ephemeral_srv.server_close()
        t_eph.join(timeout=5.0)

    # 3. Controlled internal Python fixture explicitly passing
    #    OtaCatalogStore(require_signature=False) permits unsigned packs when
    #    require_signature is omitted, upgrades when True,
    #    and STILL rejects untrusted HTTP {"require_signature": false}.
    fixture_store = OtaCatalogStore(
        tmp_path / "store_fixture",
        require_signature=False,
        public_key_raw_b64=pub_b64,
    )
    fixture_srv = create_bridge_server(
        host="127.0.0.1",
        port=0,
        ota_root=tmp_path / "store_fixture",
        ota_catalog_store=fixture_store,
        quiet=True,
    )
    t_fix = threading.Thread(target=fixture_srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    t_fix.start()
    try:
        fhost, fport = fixture_srv.server_address[:2]
        st_http_false, _, false_json = _raw_http(
            fhost,
            fport,
            "POST",
            "/api/v1/ota/apply",
            body=json.dumps({"pack": pack, "require_signature": False}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_http_false == 403
        assert false_json is not None and false_json["error_code"] == "OTA_SIGNATURE_REQUIRED"

        st_upgrade, _, up_json = _raw_http(
            fhost,
            fport,
            "POST",
            "/api/v1/ota/apply",
            body=json.dumps({"pack": pack, "require_signature": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_upgrade == 403
        assert up_json is not None and up_json["error_code"] == "OTA_SIGNATURE_INVALID"

        st_ok, _, ok_json = _raw_http(
            fhost,
            fport,
            "POST",
            "/api/v1/ota/apply",
            body=json.dumps({"pack": pack}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_ok == 200
        assert ok_json is not None and ok_json["revision"] == "2026.12.3"
    finally:
        reset_ota_pack()
        fixture_srv.shutdown()
        fixture_srv.server_close()
        t_fix.join(timeout=5.0)
