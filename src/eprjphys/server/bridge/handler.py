"""Core HTTP request handler plumbing, guards, and GET/POST/DELETE routing."""

from __future__ import annotations

import binascii
import contextlib
import hmac
import json
import re
import threading
import uuid
import zipfile
from collections.abc import Mapping
from contextlib import contextmanager
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlparse

from eprjphys.core.envelope import (
    EnvelopeError,
    make_error_envelope,
    pack_envelope,
    unpack_envelope,
)
from eprjphys.core.observability import (
    TimingCollector,
    activate_timing_collector,
    reset_timing_collector,
)
from eprjphys.core.payload import dumps_canonical, sanitize_error_text
from eprjphys.core.performance_mode import performance_budget_scope
from eprjphys.core.telemetry import bucket_count
from eprjphys.core.vault_crypto import (
    VaultDecryptionError,
    hkdf_sha256,
    vault_key_fingerprint,
    vault_key_scope,
)
from eprjphys.naming import PCB_MCP_PATH, PCB_PROFILE
from eprjphys.pipeline import intent_to_dict
from eprjphys.report.rule_catalog import rule_catalog_as_dict
from eprjphys.report.summary import translate_bridge_error
from eprjphys.server.broker_lease import LeaseRoutingError, routing_context
from eprjphys.server.coordinator import CoordinatorError
from eprjphys.server.daemon import validate_drain_request, validate_stop_request
from eprjphys.server.engine_upgrade import EngineUpgradeError, validate_upgrade_request
from eprjphys.server.jobs import JobRejectedError, current_request_id
from eprjphys.server.ota import OTA_RESPONSE_HEADERS, is_loopback_host
from eprjphys.solvers.worker_runner import SolverWorkerError
from eprjphys.vcs.metric_catalog import catalog_as_dict

from .common import (
    _CORS_ALLOW_HEADERS,
    _CORS_EXPOSE_HEADERS,
    _GATE_CHECK_ROUTES,
    _GZIP_MIN_BYTES,
    _MCP_PATHS,
    _NULL_ORIGIN_FORBIDDEN_ROUTES,
    _VCS_CI_ROUTES,
    ALLOWED_ORIGINS_ENV,
    BRIDGE_TOKEN_HEADER,
    VAULT_ACCESS_HINT,
    BoardTokenNotFoundError,
    BridgeValidationError,
    LargeProjectConfirmRequiredError,
    VaultAccessDeniedError,
    _accepts_gzip,
    _coordinator_error_http_status,
    _fast_dumps_canonical,
    _gzip_compress,
    _lease_error_http_status,
    _parse_performance_mode_params,
    _project_readonly,
    _worker_error_http_status,
    has_non_simple_bridge_headers,
    is_null_origin_explicitly_allowed,
    is_opaque_null_origin,
    is_origin_allowed,
    preflight_requests_header,
)
from .findings import _return_feed_page, _return_feed_rows
from .handlers_board import _BoardHandlersMixin
from .handlers_gates import _GateHandlersMixin
from .handlers_system import _SystemHandlersMixin
from .handlers_vcs import _VcsHandlersMixin
from .handlers_whatif import _WhatIfHandlersMixin

if TYPE_CHECKING:
    from collections.abc import Iterator

    from .server import BridgeServer


class _BridgeRequestHandler(
    _SystemHandlersMixin,
    _BoardHandlersMixin,
    _WhatIfHandlersMixin,
    _GateHandlersMixin,
    _VcsHandlersMixin,
    BaseHTTPRequestHandler,
):
    server: BridgeServer
    protocol_version = "HTTP/1.1"
    timeout = 15
    disable_nagle_algorithm = True

    def handle_one_request(self):
        self._body_consumed = False
        self._last_http_status = None
        # Browsers may abort an idle keep-alive socket between two requests.
        # Only handle disconnects before the next request line has arrived.
        self.raw_requestline = b""
        try:
            super().handle_one_request()
        except (ConnectionAbortedError, ConnectionResetError):
            if self.raw_requestline:
                raise
            self.close_connection = True

    post_io_timeout_s = 60.0

    def log_message(self, fmt: str, *args: Any) -> None:
        if not self.server.quiet:
            super().log_message(fmt, *args)

    def _normalized_route_path(self) -> str:
        return urlparse(self.path).path.rstrip("/") or "/"

    def _allows_null_origin(self) -> bool:
        raw_path = self._normalized_route_path()
        return raw_path not in _NULL_ORIGIN_FORBIDDEN_ROUTES and raw_path not in _MCP_PATHS

    def _has_valid_bridge_token(self) -> bool:
        expected = getattr(self.server, "bridge_session_token", None)
        if not isinstance(expected, str) or not expected:
            return False
        values = self.headers.get_all(BRIDGE_TOKEN_HEADER) or []
        if len(values) != 1:
            return False
        candidate = values[0].strip()
        if not candidate:
            return False
        return hmac.compare_digest(candidate, expected)

    def _preflight_requests_bridge_token(self) -> bool:
        return preflight_requests_header(self.headers, BRIDGE_TOKEN_HEADER)

    def _allows_null_origin_for_request(self) -> bool:
        if is_null_origin_explicitly_allowed():
            return True
        if not self._allows_null_origin():
            return False
        if getattr(self, "command", "") == "OPTIONS":
            return self._preflight_requests_bridge_token()
        return self._has_valid_bridge_token()

    def _send_cors_headers(self) -> None:
        origin = self.headers.get("Origin")
        self.send_header("Vary", "Origin, Accept-Encoding")
        if origin is None or not origin.strip():
            # Non-browser client: CORS headers are irrelevant but harmless.
            self.send_header("Access-Control-Allow-Origin", "*")
        elif is_origin_allowed(origin, allow_null=self._allows_null_origin_for_request()):
            self.send_header("Access-Control-Allow-Origin", origin.strip())
        else:
            # Disallowed web origin: omit ACAO / PNA so the browser blocks the response.
            return
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", _CORS_ALLOW_HEADERS)
        self.send_header("Access-Control-Expose-Headers", _CORS_EXPOSE_HEADERS)
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Access-Control-Max-Age", "600")

    def _wants_envelope_response(self) -> bool:
        return (self.headers.get("X-EprjPhys-Envelope") or "").strip() == "1"

    def _accepts_gzip(self) -> bool:
        return _accepts_gzip(getattr(self, "headers", None))

    def _request_session_id(self) -> str:
        raw = (self.headers.get("X-EprjPhys-Client-Id") or "").strip()
        return raw if raw else "default"

    def _request_id(self) -> str:
        raw = (self.headers.get("X-Request-Id") or "").strip()
        return raw if raw else uuid.uuid4().hex[:16]

    def _send_json_bytes(
        self,
        status: int,
        body: bytes,
        *,
        gzip_encoded: bool = False,
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        self._last_http_status = int(status)
        try:
            self.send_response(status)
            self._send_cors_headers()
            if extra_headers:
                for key, val in extra_headers.items():
                    self.send_header(key, val)
            if gzip_encoded:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        *,
        extra_headers: Mapping[str, str] | None = None,
        allow_envelope: bool = True,
        preserve_order: bool = False,
    ) -> None:
        self._last_http_status = int(status)
        out_payload = (
            pack_envelope(payload)
            if (allow_envelope and self._wants_envelope_response())
            else payload
        )
        # The MCP profile deliberately puts stable fields before transient references.
        body = (
            json.dumps(out_payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            if preserve_order else _fast_dumps_canonical(out_payload)
        ).encode("utf-8")
        gzip_encoded = False
        if self._accepts_gzip() and len(body) > _GZIP_MIN_BYTES:
            body = _gzip_compress(body)
            gzip_encoded = True
        self._send_json_bytes(
            status,
            body,
            gzip_encoded=gzip_encoded,
            extra_headers=extra_headers,
        )

    def _send_html(
        self,
        status: int,
        html_text: str,
        *,
        filename: str = "eprjphys_comparison.html",
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        self._last_http_status = int(status)
        body = html_text.encode("utf-8")
        gzip_encoded = False
        if self._accepts_gzip() and len(body) > _GZIP_MIN_BYTES:
            body = _gzip_compress(body)
            gzip_encoded = True
        safe_fname = (
            "".join(ch if (ch.isalnum() or ch in "._-") else "_" for ch in filename)
            or "eprjphys_comparison.html"
        )
        try:
            self.send_response(status)
            self._send_cors_headers()
            if extra_headers:
                for key, val in extra_headers.items():
                    self.send_header(key, val)
            if gzip_encoded:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="{safe_fname}"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _send_error_json(
        self,
        status: int,
        exc: Exception | str,
        error_type: str | None = None,
    ) -> None:
        if isinstance(exc, BridgeValidationError):
            envelope = translate_bridge_error(
                exc,
                status=int(status),
                error_code=exc.error_code,
                user_title=exc.user_title,
                user_message=exc.user_message,
                hints=exc.hints,
                recoverable=exc.recoverable,
            )
        else:
            envelope = translate_bridge_error(exc, status=int(status))
        if error_type is not None:
            envelope["error_type"] = error_type
        self._send_json(status, envelope)

    def _read_chunked_body(self) -> bytes:
        chunks: list[bytes] = []
        total = 0
        while True:
            line = self.rfile.readline(65536)
            if not line:
                raise BridgeValidationError("Unexpected EOF while reading chunked request body.")
            size_token = line.split(b";", 1)[0].strip()
            try:
                chunk_size = int(size_token, 16)
            except ValueError as exc:
                raise BridgeValidationError(f"Invalid chunk size line: {line!r}") from exc
            if chunk_size < 0:
                raise BridgeValidationError("Negative chunk size in chunked request body.")
            if chunk_size == 0:
                while True:
                    trailer = self.rfile.readline(65536)
                    if not trailer or not trailer.endswith(b"\n"):
                        raise BridgeValidationError("Incomplete chunk trailer.")
                    if trailer in (b"\r\n", b"\n"):
                        break
                break
            total += chunk_size
            if total > self.server.max_body_bytes:
                raise OverflowError(
                    f"Chunked request body exceeds limit ({self.server.max_body_bytes} bytes)."
                )
            data = self.rfile.read(chunk_size)
            if len(data) != chunk_size:
                raise BridgeValidationError("Truncated chunk in chunked request body.")
            chunks.append(data)
            crlf = self.rfile.read(2)
            if crlf != b"\r\n":
                raise BridgeValidationError("Missing CRLF terminator after chunk data.")
        return b"".join(chunks)

    def _read_body(self) -> bytes:
        try:
            body = self._read_body_bytes()
            self._body_consumed = True
            return body
        except TimeoutError as exc:
            self.close_connection = True
            raise BridgeValidationError("Request body timed out.") from exc
        except (BridgeValidationError, OverflowError):
            # Framing failed; never reuse a connection with unread body bytes.
            self.close_connection = True
            raise

    def _read_body_bytes(self) -> bytes:
        transfer_encoding = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in transfer_encoding:
            return self._read_chunked_body()
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            return b""
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise BridgeValidationError("Invalid Content-Length header.") from exc
        if length < 0:
            raise BridgeValidationError("Content-Length must be non-negative.")
        if length > self.server.max_body_bytes:
            raise OverflowError(
                f"Request body ({length} bytes) exceeds limit ({self.server.max_body_bytes} bytes)."
            )
        body = self.rfile.read(length) if length > 0 else b""
        if len(body) != length:
            raise BridgeValidationError("Incomplete request body.")
        return body

    def _decode_json_object(self, body: bytes, *, allow_empty: bool = False) -> dict[str, Any]:
        if not body:
            if allow_empty:
                return {}
            raise BridgeValidationError("Missing JSON request body.")
        cached = getattr(self, "_decoded_json_cache", None)
        if cached is not None and cached[0] is body:
            return dict(cached[1])
        decoded = json.loads(body.decode("utf-8"))
        unpacked = unpack_envelope(decoded)
        if not isinstance(unpacked, dict):
            raise BridgeValidationError("Request body must decode to a JSON object.")
        self._decoded_json_cache = (body, unpacked)
        return dict(unpacked)

    def _extract_routing_params(
        self,
        data: Mapping[str, Any] | None = None,
    ) -> tuple[str | None, str | None]:
        raw_cid = (
            data.get("target_client_id") if isinstance(data, Mapping) else None
        ) or self.headers.get("X-EprjPhys-Target-Client-Id")
        raw_doc = (
            data.get("target_document_uuid") if isinstance(data, Mapping) else None
        ) or self.headers.get("X-EprjPhys-Target-Document-Uuid")
        cid = str(raw_cid).strip() if raw_cid is not None and str(raw_cid).strip() else None
        doc = str(raw_doc).strip() if raw_doc is not None and str(raw_doc).strip() else None
        return cid, doc

    @contextmanager
    def _maybe_enforce_session_routing(
        self,
        data: Mapping[str, Any] | None = None,
        *,
        force: bool = False,
    ) -> Iterator[tuple[str | None, int | None]]:
        target_cid, target_doc = self._extract_routing_params(data)
        has_routing_params = target_cid is not None or target_doc is not None
        if not force and not has_routing_params:
            yield None, None
            return

        peer, lease_term, _ = self.server.lease_manager.resolve_target(
            target_client_id=target_cid,
            target_document_uuid=target_doc,
        )
        with routing_context(
            target_client_id=peer.client_id,
            target_document_uuid=peer.document_uuid,
        ):
            yield peer.client_id, lease_term

    def _record_bridge_telemetry(
        self,
        operation: str,
        *,
        timing_record: Mapping[str, Any],
        status: str,
        error_code: str | None,
        telemetry_props: Mapping[str, Any] | None = None,
    ) -> None:
        method, _, route_path = operation.partition(" ")
        if hasattr(self.server, "_total_requests_handled"):
            self.server._total_requests_handled += 1
        if route_path == "/api/v1/telemetry" or route_path.startswith("/api/v1/telemetry/"):
            return
        with contextlib.suppress(Exception):
            if error_code == "NOT_FOUND":
                norm_route = "<unknown>"
            elif route_path.startswith("/ota/bundles/"):
                norm_route = "/ota/bundles/:sha"
            else:
                norm_route = route_path
            props: dict[str, Any] = {
                "method": method,
                "route": f"{method} {norm_route}" if norm_route else method,
            }
            http_status = getattr(self, "_last_http_status", None)
            if isinstance(http_status, int):
                props["http_status"] = http_status
            if isinstance(telemetry_props, Mapping):
                for key, val in telemetry_props.items():
                    if val is not None:
                        props[str(key)] = val
            duration_ms = timing_record.get("total_elapsed_ms")
            self.server.telemetry_tracker.track(
                "bridge.request",
                surface="bridge",
                properties=props,
                duration_ms=float(duration_ms) if isinstance(duration_ms, (int, float)) else None,
                status="ok" if status == "completed" else "error",
                error_code=error_code if status != "completed" else None,
            )

    def _record_observability(
        self,
        operation: str,
        *,
        req_id: str,
        session_id: str,
        args_summary: Mapping[str, Any] | None,
        collector: TimingCollector,
        status: str = "completed",
        result: Any = None,
        error: BaseException | None = None,
        error_code: str | None = None,
        telemetry_props: Mapping[str, Any] | None = None,
    ) -> None:
        timing_record = collector.seal(status=status)
        self.server.record_timing(timing_record)
        self.server.execution_history.finish(
            req_id,
            session_id=session_id,
            state=status,
            result=result,
            error=error,
            error_code=error_code,
        )
        self._record_bridge_telemetry(
            operation,
            timing_record=timing_record,
            status=status,
            error_code=error_code,
            telemetry_props=telemetry_props,
        )
        _ = args_summary

    def _reject_disallowed_host(self) -> bool:
        """Send 403 when a loopback-bound bridge receives a non-loopback ``Host`` header."""
        if not getattr(self.server, "is_loopback_bound", False):
            return False
        host_values = self.headers.get_all("Host")
        if not host_values:
            return False
        if len(host_values) == 1 and is_loopback_host(host_values[0]):
            return False
        bad_host = host_values[0] if len(host_values) == 1 else ", ".join(host_values)
        payload = {
            "ok": False,
            "error_code": "HOST_FORBIDDEN",
            "error": (
                f"Requests with Host header {bad_host!r} are not allowed on a loopback-bound "
                "EprjPhys bridge. Only loopback Host headers (127.0.0.1, localhost, [::1]) "
                "are accepted."
            ),
        }
        body = dumps_canonical(payload).encode("utf-8")
        try:
            self.send_response(HTTPStatus.FORBIDDEN)
            self.send_header("Vary", "Origin, Host")
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        return True

    def _send_origin_forbidden(
        self,
        message: str,
        *,
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        self._last_http_status = int(HTTPStatus.FORBIDDEN)
        payload = {
            "ok": False,
            "error_code": "ORIGIN_FORBIDDEN",
            "error": message,
        }
        body = dumps_canonical(payload).encode("utf-8")
        try:
            self.send_response(HTTPStatus.FORBIDDEN)
            self.send_header("Vary", "Origin")
            if extra_headers:
                for key, val in extra_headers.items():
                    self.send_header(key, val)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _reject_disallowed_origin(self) -> bool:
        """Send 403 and return True when the request's browser ``Origin`` is not allowed."""
        values = self.headers.get_all("Origin") or []
        origin = self.headers.get("Origin")
        raw_path = self._normalized_route_path()
        allow_null = self._allows_null_origin()
        ota_hdrs = OTA_RESPONSE_HEADERS if raw_path.startswith("/api/v1/ota/") else None

        if len(values) > 1 or not is_origin_allowed(origin, allow_null=allow_null):
            if len(values) <= 1 and is_opaque_null_origin(origin) and not allow_null:
                self._send_origin_forbidden(
                    f"Opaque 'null' origin is forbidden on privileged endpoint {raw_path!r}.",
                    extra_headers=ota_hdrs,
                )
            else:
                self._send_origin_forbidden(
                    f"Requests from web origin {origin!r} are not allowed. Only the JLC EDA "
                    "extension, loopback pages, and non-browser clients may use the local engine. "
                    f"To allow another origin, set {ALLOWED_ORIGINS_ENV}=<origin>[,<origin>...] "
                    "before starting the engine.",
                    extra_headers=ota_hdrs,
                )
            return True

        if is_opaque_null_origin(origin) and not is_null_origin_explicitly_allowed():
            if getattr(self, "command", "") == "OPTIONS":
                if not self._preflight_requests_bridge_token():
                    self._send_origin_forbidden(
                        f"Opaque 'null' origin preflights must request {BRIDGE_TOKEN_HEADER}.",
                        extra_headers=ota_hdrs,
                    )
                    return True
            elif not self._has_valid_bridge_token():
                self._send_origin_forbidden(
                    f"Opaque 'null' origin requests require a valid {BRIDGE_TOKEN_HEADER} header.",
                    extra_headers=ota_hdrs,
                )
                return True

        if (
            is_opaque_null_origin(origin)
            and not is_null_origin_explicitly_allowed()
            and getattr(self, "command", "") in {"POST", "DELETE"}
            and not has_non_simple_bridge_headers(self.headers)
        ):
            self._send_origin_forbidden(
                "Opaque 'null' origin state-mutating requests must carry application/json "
                "Content-Type or X-EprjPhys-* headers.",
                extra_headers=ota_hdrs,
            )
            return True

        return False

    def do_OPTIONS(self) -> None:  # noqa: N802
        if self._reject_disallowed_host():
            return
        if self._reject_disallowed_origin():
            return
        try:
            self.send_response(HTTPStatus.NO_CONTENT)
            self._send_cors_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def end_headers(self) -> None:
        # OTA responses already supply their own no-store and nosniff headers.
        pending = getattr(self, "_headers_buffer", ())
        headers = {line.partition(b":")[0].lower() for line in pending}
        if b"cache-control" not in headers:
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, private")
        if b"x-content-type-options" not in headers:
            self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Pragma", "no-cache")
        # Never interpret an unread or ambiguous body as the next request.
        if getattr(self, "headers", None) is not None:
            lengths = self.headers.get_all("Content-Length", [])
            transfer = self.headers.get("Transfer-Encoding")
            if ((not self._body_consumed and (transfer or any(n != "0" for n in lengths)))
                    or len(lengths) > 1 or (transfer and lengths)):
                self.close_connection = True
        if b"content-length" not in headers and b"transfer-encoding" not in headers:
            self.close_connection = True
        if self.close_connection and b"connection" not in headers:
            self.send_header("Connection", "close")
        super().end_headers()

    def _resolve_request_vault_key(self) -> bytes:
        values = self.headers.get_all("X-EprjPhys-Vault-Key")
        if not values:
            return self.server.ephemeral_vault_key
        if len(values) != 1 or not re.fullmatch("[0-9a-fA-F]{64}", values[0]):
            raise BridgeValidationError(
                "Supply one X-EprjPhys-Vault-Key with exactly 64 hexadecimal characters "
                "or omit it to use the local vault.",
                error_code="INVALID_VAULT_KEY",
            )
        return hkdf_sha256(bytes.fromhex(values[0]), salt=b"eprjphys/v1", info=b"bridge-vault")[:32]

    def _with_vault(self, handler) -> None:
        instances = self.headers.get_all("X-EprjPhys-Instance-Id")
        if instances and instances != [self.server.life.instance]:
            self.close_connection = True
            self._send_json(
                409,
                {
                    "ok": False,
                    "error_code": "DAEMON_INSTANCE_CHANGED",
                    "error": "Daemon instance changed. Reconnect to the local engine.",
                },
            )
            return
        try:
            key = self._resolve_request_vault_key()
        except BridgeValidationError as exc:
            self.close_connection = True
            self._send_error_json(400, exc)
            return
        with vault_key_scope(key):
            handler()

    def do_GET(self) -> None:  # noqa: N802
        self._with_vault(self._serve_get)

    def _serve_get(self) -> None:
        raw_path = urlparse(self.path).path.rstrip("/") or "/"
        if (
            raw_path != "/ota/manifest"
            and not raw_path.startswith(("/ota/", "/api/v1/vcs/", "/api/v1/ci/"))
            and self._reject_disallowed_host()
        ):
            return
        if self._reject_disallowed_origin():
            return
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        req_id = self._request_id()
        session_id = self._request_session_id()
        collector = TimingCollector(request_id=req_id, path=f"GET {path}")
        token = activate_timing_collector(collector)
        self.server.execution_history.start(
            f"GET {path}",
            request_id=req_id,
            session_id=session_id,
            args={"query_keys": sorted(query.keys())} if query else None,
        )
        obs_status = "completed"
        obs_result: Any = None
        obs_error: BaseException | None = None
        obs_error_code: str | None = None
        self._last_http_status: int | None = None
        try:
            if path == "/health":
                payload = self._build_health_payload()
                obs_result = {"ok": True}
                self._send_json(HTTPStatus.OK, payload)
                return

            if path == "/status":
                payload = self._build_daemon_status_payload()
                if (
                    self.server.is_loopback_bound
                    and is_loopback_host(self.client_address[0])
                    and not self.headers.get_all("Origin")
                ):
                    payload["bridge_session_token"] = self.server.bridge_session_token
                obs_result = {"ok": True}
                self._send_json(HTTPStatus.OK, payload)
                return

            if path == "/api/v1/telemetry/config":
                obs_result = self._handle_telemetry_config_get()
                return

            if path == "/api/v1/telemetry/summary":
                obs_result = self._handle_telemetry_summary_get()
                return

            if path == "/api/v1/sessions":
                self.server.lease_manager.evict_expired()
                lease_snap = self._sessions_status_payload()
                obs_result = {"ok": True, "peer_count": lease_snap["peer_count"]}
                self._send_json(HTTPStatus.OK, lease_snap)
                return

            if path == "/api/v1/jobs/progress":
                obs_result = self._handle_job_progress(
                    query.get("job_id", [""])[0], since_seq=query.get("since_seq", ["0"])[0]
                )
                return

            if path == "/api/v1/gnd-return/frame":
                obs_result = self._handle_gnd_return_frame(query)
                return

            if path == "/api/v1/jobs/list":
                payload = self._build_jobs_list_payload()
                obs_result = {
                    "ok": True,
                    "running": payload["running"],
                    "queued": payload["queued"],
                }
                self._send_json(HTTPStatus.OK, payload)
                return

            if path == "/api/v1/diagnostics":
                req_sid = query.get("session_id", [None])[0]
                payload = self._build_diagnostics_payload(session_id=req_sid)
                obs_result = {"ok": True}
                self._send_json(HTTPStatus.OK, payload)
                return

            if path == "/api/v1/board/scene":
                obs_result = self._handle_board_scene_get(query)
                return

            if path == "/api/v1/ci/progress":
                obs_result = self._handle_ci_progress_get(query)
                return

            if path in {"/api/v1/intent", "/api/intent"}:
                obs_result = self._handle_intent_get(query)
                return

            if path == "/api/v1/metrics/catalog":
                rule_catalog = rule_catalog_as_dict()
                catalog_payload: dict[str, Any] = {
                    "ok": True,
                    **catalog_as_dict(),
                    "rules": rule_catalog["rules"],
                    "rule_aliases": rule_catalog["aliases"],
                }
                obs_result = {"ok": True, "count": len(catalog_payload["metrics"])}
                self._send_json(HTTPStatus.OK, catalog_payload)
                return

            if path == "/api/v1/session/restore":
                req_tok = (query.get("board_token") or [""])[0].strip() or None
                req_doc = (query.get("document_uuid") or [""])[0].strip() or None
                req_proj = (query.get("project_uuid") or [""])[0].strip() or None
                entry = self.server.board_cache.latest(
                    board_token=req_tok,
                    document_uuid=req_doc,
                    project_uuid=req_proj,
                )
                if entry is None or entry.last_inspect_payload is None:
                    resp_s: dict[str, Any] = {
                        "ok": True,
                        "found": False,
                        "cached_boards": len(self.server.board_cache),
                        "cached_analyses": len(self.server.analysis_cache),
                    }
                    obs_result = {"ok": True, "found": False}
                    self._send_json(HTTPStatus.OK, resp_s)
                    return
                inspect_copy = dict(entry.last_inspect_payload)
                inspect_copy["cache_hit"] = True
                inspect_copy["cached_boards"] = len(self.server.board_cache)
                inspect_copy["cached_analyses"] = len(self.server.analysis_cache)
                resp_s = {
                    "ok": True,
                    "found": True,
                    "board_token": entry.board_token,
                    "document_uuid": entry.document_uuid,
                    "project_uuid": entry.project_uuid,
                    "filename": entry.filename,
                    "inspect": inspect_copy,
                    "analysis": entry.last_analysis_payload,
                    "intent": intent_to_dict(
                        entry.intent, extra_rail_fields=entry.extra_rail_fields
                    ),
                    "intent_source": (
                        "file"
                        if entry.intent_path
                        else ("memory" if entry.extra_rail_fields else "draft")
                    ),
                    "intent_path": entry.intent_path,
                    "cached_boards": len(self.server.board_cache),
                    "cached_analyses": len(self.server.analysis_cache),
                }
                obs_result = {"ok": True, "found": True, "board_token": entry.board_token}
                self._send_json(HTTPStatus.OK, resp_s)
                return

            if path == "/api/v1/stackup/presets":
                from eprjphys.pipeline import list_stackup_presets_summary

                raw_layers = (query.get("layer_count") or [""])[0].strip()
                lc = int(raw_layers) if (raw_layers.isascii() and raw_layers.isdigit()) else None
                summary = list_stackup_presets_summary(layer_count=lc)
                presets_out = []
                for p in summary.get("presets") or []:
                    pid = str(p.get("id") or "")
                    lc_p = p.get("layer_count")
                    th_p = p.get("board_thickness_mm")
                    oc_p = p.get("outer_copper_oz")
                    ic_p = p.get("inner_copper_oz")
                    pp_p = p.get("prepreg_family") or ""
                    vendor_p = p.get("vendor") or ""
                    parts = [f"{lc_p}层" if lc_p else "", f"{th_p}mm" if th_p else ""]
                    if oc_p:
                        parts.append(f"外{oc_p}oz" + (f"/内{ic_p}oz" if ic_p else ""))
                    if pp_p:
                        parts.append(str(pp_p))
                    label = " · ".join(x for x in parts if x)
                    if vendor_p:
                        label = f"{vendor_p} {label}" if label else str(vendor_p)
                    presets_out.append({**p, "label": label or pid})
                resp_p = {"ok": True, "count": len(presets_out), "presets": presets_out}
                obs_result = {"ok": True, "count": len(presets_out)}
                self._send_json(HTTPStatus.OK, resp_p)
                return

            if path == "/api/v1/intent/presets":
                from eprjphys.core.intent_presets import get_intent_presets_payload

                raw_cat = (query.get("category") or [""])[0].strip() or None
                try:
                    payload_ip = get_intent_presets_payload(category=raw_cat)
                except ValueError as exc:
                    raise BridgeValidationError(str(exc), error_code="INVALID_CATEGORY") from exc
                resp_ip = {"ok": True, **payload_ip}
                obs_result = {"ok": True, "counts": payload_ip["counts"]}
                self._send_json(HTTPStatus.OK, resp_ip)
                return

            if path == "/api/v1/return-violations":
                req_tok = (query.get("board_token") or [""])[0].strip()
                if not req_tok:
                    raise BridgeValidationError("Missing required query parameter 'board_token'.")
                entry = self.server.board_cache.get(req_tok)
                if entry is None:
                    raise BoardTokenNotFoundError(req_tok)
                try:
                    offset = max(0, int((query.get("offset") or ["0"])[0]))
                except ValueError:
                    offset = 0
                try:
                    limit = max(1, min(200, int((query.get("limit") or ["50"])[0])))
                except ValueError:
                    limit = 50
                rows = _return_feed_rows(entry, self.server.return_path_cache)
                resp_rv = {
                    "ok": True,
                    "board_token": entry.board_token,
                    "available": len(rows),
                    **_return_feed_page(rows, query, offset, limit),
                }
                obs_result = {"ok": True, "total": resp_rv["total"], "shown": len(resp_rv["items"])}
                self._send_json(HTTPStatus.OK, resp_rv)
                return

            if path == "/api/v1/ota/catalogs":
                obs_result = self._handle_ota_catalogs_get()
                return

            if path == "/api/v1/ota/status":
                obs_result = self._handle_ota_status_get()
                return

            if path == "/ota/manifest" or path.startswith("/ota/"):
                ota_status = self._handle_ota("GET")
                if ota_status >= 400:
                    obs_status = "failed"
                    obs_error_code = f"HTTP_{ota_status}"
                else:
                    obs_result = {"ok": True}
                return

            if path in _MCP_PATHS and self.server.mcp_host is not None:
                if not self.headers.get("Mcp-Session-Id") and self._reject_draining():
                    obs_status = "failed"
                    obs_error_code = "DAEMON_DRAINING"
                    return
                profile = PCB_PROFILE if path == PCB_MCP_PATH else None
                obs_status, obs_result, obs_error_code = self.server.mcp_host.handle_http(
                    self,
                    profile=profile,
                )
                return

            obs_status = "failed"
            obs_error_code = "NOT_FOUND"
            self._send_error_json(HTTPStatus.NOT_FOUND, f"Unknown endpoint: {path}", "NotFound")
        except (VaultAccessDeniedError, VaultDecryptionError) as exc:
            obs_status, obs_error, obs_error_code = "failed", exc, "VAULT_ACCESS_DENIED"
            self._send_json(
                403,
                {
                    "ok": False,
                    "error_code": obs_error_code,
                    "message": VAULT_ACCESS_HINT,
                    "error": VAULT_ACCESS_HINT,
                },
            )
        except BoardTokenNotFoundError as exc:
            obs_status = "failed"
            obs_error = exc
            obs_error_code = "BOARD_TOKEN_NOT_FOUND"
            self._send_error_json(HTTPStatus.NOT_FOUND, exc)
        except (BridgeValidationError, ValueError) as exc:
            obs_status = "failed"
            obs_error = exc
            obs_error_code = "BAD_REQUEST"
            self._send_error_json(HTTPStatus.BAD_REQUEST, exc)
        except Exception as exc:
            obs_status = "failed"
            obs_error = exc
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, exc)
        finally:
            self._record_observability(
                f"GET {path}",
                req_id=req_id,
                session_id=session_id,
                args_summary=None,
                collector=collector,
                status=obs_status,
                result=obs_result,
                error=obs_error,
                error_code=obs_error_code,
            )
            reset_timing_collector(token)

    def do_POST(self) -> None:
        path = urlparse(self.path).path.rstrip("/")
        life = self.server.life
        control = (
            path.startswith("/api/v1/jobs/")
            or path in (
                "/api/v1/sessions/heartbeat", "/api/v1/sessions/disconnect",
                "/api/v1/sessions/complete",
            )
            or path in ("/api/v1/lifecycle/heartbeat", "/api/v1/lifecycle/release")
            or path in _MCP_PATHS
            or path in ("/control/stop", "/control/drain", "/control/upgrade")
        )
        with life.lock:
            admitted = not life.stopping and (not life.draining or control)
            if admitted:
                life.active += 1
                if not control or path in _MCP_PATHS:
                    life.work_posts.add(threading.current_thread())
        if not admitted:
            self._reject_draining()
            return
        try:
            if path not in _MCP_PATHS:
                self.connection.settimeout(self.post_io_timeout_s)
            # Only opt-in solve requests can be cancelled by transport id.
            # Do not propagate this capability into writes, control or CI.
            raw_id = (self.headers.get("X-Request-Id") or "").strip()
            ticket = raw_id if (
                path in {
                    "/api/v1/analyze", "/api/v1/board/thermal", "/api/v1/integrity",
                    "/api/v1/gnd-return/scan", "/api/v1/gnd-return/identify",
                    "/api/v1/gate/collision", "/api/v1/vcs/diff",
                } and re.fullmatch(r"solve-[A-Za-z0-9-]{1,80}", raw_id)
            ) else None
            request_token = current_request_id.set(ticket)
            try:
                self._with_vault(self._serve_post)
            finally:
                current_request_id.reset(request_token)
        finally:
            with life.lock:
                life.active -= 1
                life.work_posts.discard(threading.current_thread())

    def _serve_post(self) -> None:
        raw_path = urlparse(self.path).path.rstrip("/") or "/"
        if (
            raw_path != "/ota/manifest"
            and not raw_path.startswith(("/ota/", "/api/v1/vcs/", "/api/v1/ci/"))
            and self._reject_disallowed_host()
        ):
            with contextlib.suppress(Exception):
                self._read_body()
            return
        # /control/* enforce stricter rules (any Origin -> CSRF_FORBIDDEN).
        if raw_path not in ("/control/stop", "/control/drain", "/control/upgrade") and (
            self._reject_disallowed_origin()
        ):
            # Drain the body so the connection stays well-formed for the client.
            with contextlib.suppress(Exception):
                self._read_body()
            return
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        req_id = self._request_id()
        session_id = self._request_session_id()
        collector = TimingCollector(request_id=req_id, path=f"POST {path}")
        token = activate_timing_collector(collector)
        self.server.execution_history.start(
            f"POST {path}",
            request_id=req_id,
            session_id=session_id,
            args={"content_type": (self.headers.get("Content-Type") or "").split(";")[0].strip()},
        )
        obs_status = "completed"
        obs_result: Any = None
        obs_error: BaseException | None = None
        obs_error_code: str | None = None
        telemetry_props: dict[str, Any] = {}
        self._last_http_status = None
        try:
            if path == "/ota/manifest" or path.startswith("/ota/"):
                ota_status = self._handle_ota("POST")
                if ota_status >= 400:
                    obs_status = "failed"
                    obs_error_code = f"HTTP_{ota_status}"
                return

            if path in ("/control/drain", "/control/stop", "/control/upgrade") and (
                not is_loopback_host(self.client_address[0])
                or len(self.headers.get_all("X-EprjPhys-Control") or []) != 1
            ):
                with contextlib.suppress(Exception):
                    self._read_body()
                self.close_connection = True
                self._send_json(
                    403,
                    {
                        "ok": False,
                        "error_code": "CSRF_FORBIDDEN",
                        "error": "Expected a local peer and one X-EprjPhys-Control header.",
                    },
                )
                return

            if path == "/control/upgrade":
                body = self._read_body()
                status_code, guard_payload = validate_upgrade_request(self.headers)
                if status_code != int(HTTPStatus.OK):
                    obs_status = "failed"
                    obs_error_code = str(
                        guard_payload.get("error_code") or f"HTTP_{status_code}"
                    )
                    self._send_json(status_code, guard_payload, allow_envelope=False)
                    return
                data = self._decode_json_object(body, allow_empty=True)
                self.server.scheduler.enforce_deadlines()
                busy_now = self.server.is_busy_for_upgrade()
                try:
                    payload = self.server.upgrade_coordinator.handle_upgrade(
                        data, busy_now=busy_now
                    )
                except EngineUpgradeError as exc:
                    obs_status = "failed"
                    obs_error_code = exc.code
                    self._send_json(
                        exc.http_status,
                        {
                            "ok": False,
                            "error_code": exc.code,
                            "error": sanitize_error_text(str(exc), max_chars=400),
                            "user_message": exc.user_message,
                        },
                        allow_envelope=False,
                    )
                    return
                obs_result = {"ok": True, "state": payload.get("state")}
                self._send_json(HTTPStatus.OK, payload, allow_envelope=False)
                return

            if path == "/control/drain":
                self._read_body()
                status_code, payload = validate_drain_request(self.headers)
                if status_code == int(HTTPStatus.OK):
                    with self.server.life.lock:
                        self.server.life.draining = True
                    if self.server.mcp_host is not None:
                        self.server.mcp_host.begin_drain()
                    payload = {
                        **payload,
                        "active_requests": self.server.active_requests,
                        "active_plans": self.server.active_plans,
                    }
                obs_result = payload
                if status_code >= 400:
                    obs_status = "failed"
                    obs_error_code = str(payload.get("error_code") or f"HTTP_{status_code}")
                self._send_json(status_code, payload, allow_envelope=False)
                return

            if path == "/control/stop":
                self._read_body()
                life = self.server.life
                with life.lock:
                    status_code, payload = validate_stop_request(
                        self.headers,
                        active_plans=self.server.active_plans,
                        pending_requests=self.server.pending_requests_count(),
                        has_uncertain=self.server.has_uncertain_state(),
                    )
                    if status_code == int(HTTPStatus.OK):
                        life.stopping = True
                        self.server.schedule_shutdown(delay_s=0.1)
                obs_result = payload
                if status_code >= 400:
                    obs_status = "failed"
                    obs_error_code = str(payload.get("error_code") or f"HTTP_{status_code}")
                self._send_json(status_code, payload, allow_envelope=False)
                return

            body = self._read_body()

            def schedule_read(owner, label, fn, lane="interactive"):
                # Some handlers are scheduled before their own solve scope.
                # Admit them with the same budget as progressive and cached reads.
                data = self._decode_json_object(body)
                enabled, ratio = _parse_performance_mode_params(data)
                # Priority ("interactive") also covers long solves. Only known
                # metadata/preview paths may use the reserved light queue.
                light = (
                    (label == "integrity" and data.get("action") in ("autofill", "hydrate"))
                    or (label == "thermal" and data.get("catalog") is True)
                    or (label == "gnd_return_identify" and data.get("preview") is True)
                )
                with performance_budget_scope(enabled, ratio=ratio):
                    return self.server.scheduler.run(
                        owner, label, fn, lane, resource="light" if light else "solve",
                        payload=data,
                    )

            if path == "/api/v1/jobs/progress/cancel":
                if not is_loopback_host(self.client_address[0]):
                    self._send_json(403, {"ok": False, "error_code": "LOCAL_CLIENT_REQUIRED"})
                    return
                data = self._decode_json_object(body)
                obs_result = self._handle_job_progress(data.get("job_id"), cancel=True)
                return

            if path == "/api/v1/jobs/cancel":
                if not is_loopback_host(self.client_address[0]):
                    self._send_json(403, {"ok": False, "error_code": "LOCAL_CLIENT_REQUIRED"})
                    return
                data = self._decode_json_object(body, allow_empty=True)
                request_id = data.get("request_id")
                if request_id is not None:
                    if not isinstance(request_id, str) or not re.fullmatch(
                        r"solve-[A-Za-z0-9-]{1,80}", request_id
                    ):
                        raise BridgeValidationError("Invalid solve request id")
                    matched = self.server.scheduler.cancel_request(session_id, request_id)
                    self._send_json(200, {"ok": True, "matched": matched})
                    return
                jid = data.get("id") or data.get("job_id")
                if not isinstance(jid, str) or not jid.strip():
                    raise BridgeValidationError("Missing job id")
                jid = jid.strip()
                vfp = vault_key_fingerprint()
                cancelled = self.server.scheduler.cancel(session_id, jid, force=True)
                pjob = self.server.progressive_jobs.cancel_any(jid, vfp)
                if pjob is not None:
                    cancelled = True
                    self.server.scheduler.cancel(
                        pjob.owner or session_id, pjob.scheduler_id, force=True
                    )
                with self.server._ci_jobs_lock:
                    ci_entry = self.server.ci_jobs.get(jid)
                    if isinstance(ci_entry, dict) and ci_entry.get("status") == "running":
                        ev = ci_entry.get("cancel_event")
                        if ev is not None and hasattr(ev, "set"):
                            ev.set()
                        ci_entry["status"] = "cancelled"
                        if isinstance(ci_entry.get("progress"), dict):
                            ci_entry["progress"] = {
                                **ci_entry["progress"],
                                "state": "cancelled",
                            }
                        cancelled = True
                self.server.scheduler.enforce_deadlines()
                self._send_json(200, {"ok": cancelled, "id": jid})
                return

            if path.startswith(("/api/v1/lifecycle/", "/api/v1/jobs/")):
                if not is_loopback_host(self.client_address[0]) or session_id == "default":
                    self._send_json(403, {"ok": False, "error_code": "LOCAL_CLIENT_REQUIRED"})
                    return
                data = self._decode_json_object(body, allow_empty=True)
                if path in {
                    "/api/v1/lifecycle/register",
                    "/api/v1/lifecycle/heartbeat",
                    "/api/v1/lifecycle/release",
                }:
                    release = path.endswith("/release")
                    self.server.life.touch(
                        session_id,
                        str(data.get("kind", "eda")),
                        (self.client_address[1], self.server.server_address[1]),
                        release,
                    )
                    if release:
                        self.server.scheduler.cancel(session_id)
                elif path == "/api/v1/jobs/list":
                    self._send_json(200, self._build_jobs_list_payload())
                    return
                else:
                    self._send_json(404, {"ok": False})
                    return
                self._send_json(200, {"ok": True, **self._runtime_snapshot()})
                return

            if path == "/api/v1/telemetry/ingest":
                obs_result = self._handle_telemetry_ingest(body)
                if obs_result.get("ok") is False:
                    obs_status = "failed"
                    obs_error_code = str(obs_result.get("error_code") or "TELEMETRY_INVALID_BATCH")
                return

            if path == "/api/v1/telemetry/config":
                obs_result = self._handle_telemetry_config_post(body)
                return

            if path in _MCP_PATHS:
                if self._should_reject_mcp_post_while_draining(body):
                    obs_status = "failed"
                    obs_error_code = "DAEMON_DRAINING"
                    return
                profile = PCB_PROFILE if path == PCB_MCP_PATH else None
                if self.server.mcp_host is None:
                    obs_status = "failed"
                    obs_error_code = "MCP_HOST_UNAVAILABLE"
                    self._send_json(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        {
                            "ok": False,
                            "error_code": "MCP_HOST_UNAVAILABLE",
                            "error": "MCP Streamable HTTP host is not attached.",
                        },
                        allow_envelope=False,
                    )
                    return
                with self.server.track_active_request():
                    obs_status, obs_result, obs_error_code = self.server.mcp_host.handle_http(
                        self,
                        body=body,
                        profile=profile,
                    )
                return

            if path == "/api/v1/inspect":
                with self.server.track_active_request(), collector.span("inspect_board"):
                    payload = self.server.scheduler.run(
                        session_id, "inspect", lambda: self._handle_inspect(body),
                        "interactive", resource="parse",
                    )
                    obs_result = {
                        "ok": True,
                        "board_token_prefix": str(payload.get("board_token", ""))[:12],
                    }
                    counts = (payload.get("board_summary") or {}).get("counts") or {}
                    telemetry_props = {
                        "layers_bucket": bucket_count(counts.get("copper_layers")),
                        "nets_bucket": bucket_count(counts.get("nets")),
                        "pads_bucket": bucket_count(counts.get("pads")),
                        "vias_bucket": bucket_count(counts.get("vias")),
                        "traces_bucket": bucket_count(counts.get("traces")),
                        "cache_hit": bool(payload.get("cache_hit", False)),
                    }
                return

            if path == "/api/v1/topology/extract":
                with self.server.track_active_request(), collector.span("topology_extract"):
                    counts, hit = self.server.scheduler.run(
                        session_id, "topology", lambda: self._handle_topology_extract(body),
                        "interactive", resource="parse",
                    )
                    obs_result = {"ok": True, "cache_hit": hit}
                    telemetry_props = {
                        "nodes_bucket": bucket_count(counts["core_nodes"]),
                        "edges_bucket": bucket_count(counts["edges"]),
                        "paths_bucket": bucket_count(counts["data_paths"]),
                        "cache_hit": hit,
                    }
                return

            if path == "/api/v1/pinout/extract":
                with self.server.track_active_request(), collector.span("pinout_extract"):
                    payload = self.server.scheduler.run(
                        session_id, "pinout", lambda: self._handle_pinout_extract(body, query),
                        "interactive", resource="parse",
                    )
                    obs_result = {
                        "ok": True,
                        "pinout_ref": payload.get("project_digest", {}).get("pinout_ref"),
                    }
                    telemetry_props = {
                        "pins_bucket": bucket_count(payload.get("total_pins")),
                    }
                return

            if path == "/api/v1/board/thermal":
                with self.server.track_active_request(), collector.span("thermal_trial"):
                    payload = schedule_read(
                        session_id, "thermal", lambda: self._handle_thermal(body)
                    )
                    obs_result = {"ok": True}
                    self._send_json(HTTPStatus.OK, payload)
                return

            if path == "/api/v1/analyze":
                with self.server.track_active_request(), collector.span("analyze_board"):
                    payload = self._handle_analyze(body)
                    summary_obj = payload.get("summary") or {}
                    obs_result = {
                        "ok": True,
                        "net": summary_obj.get("net"),
                        "worker_isolated": summary_obj.get("worker_isolated"),
                    }
                    telemetry_props = {
                        "layers_bucket": bucket_count(len(payload.get("layers") or ())),
                        "findings_bucket": bucket_count(len(payload.get("findings") or ())),
                        "patches_bucket": bucket_count(len(payload.get("patches") or ())),
                        "worker_isolated": bool(summary_obj.get("worker_isolated", False)),
                        "cache_hit": bool(payload.get("cache_hit", False)),
                    }
                return

            if path in {"/api/v1/what-if", "/api/what-if"}:
                with self.server.track_active_request(), collector.span("what_if"):
                    payload = schedule_read(
                        session_id, "what_if", lambda: self._handle_what_if(body), "interactive"
                    )
                    obs_result = {
                        "ok": True,
                        "net": payload.get("net"),
                        "injected_vias_count": payload.get("injected_vias_count"),
                        "applied_patches_count": payload.get("applied_patches_count"),
                        "widened_traces_count": payload.get("widened_traces_count"),
                    }
                    telemetry_props = {
                        "injected_vias_bucket": bucket_count(payload.get("injected_vias_count")),
                        "applied_patches_bucket": bucket_count(
                            payload.get("applied_patches_count")
                        ),
                        "widened_traces_bucket": bucket_count(payload.get("widened_traces_count")),
                    }
                return

            from eprjphys.naming import BOARD_STUDIES

            if path == "/api/v1/results/page":
                self._handle_result_page(self._decode_json_object(body))
                obs_result = {"ok": True}
                return

            studies = {f"/api/v1/{cmd.domain}/{cmd.study}": cmd.study for cmd in BOARD_STUDIES}
            studies["/api/v1/signal/channel"] = "channel"
            if path in studies:
                action = studies[path]
                with self.server.track_active_request(), collector.span(action):
                    self._handle_board_study(body, action)
                    obs_result = {"ok": True}
                return

            if path in {"/api/v1/impedance", "/api/impedance"}:
                with self.server.track_active_request(), collector.span("scan_impedance"):
                    payload = self._handle_impedance(body)
                    obs_result = {
                        "ok": True,
                        "scanned_nets_count": payload.get("scanned_nets_count"),
                        "violations_count": payload.get("violations_count"),
                    }
                    telemetry_props = {
                        "scanned_nets_bucket": bucket_count(payload.get("scanned_nets_count")),
                        "violations_bucket": bucket_count(payload.get("violations_count")),
                    }
                return

            if path == "/api/v1/gnd-return/identify":
                with self.server.track_active_request(), collector.span("gnd_return_identify"):
                    payload = schedule_read(
                        session_id,
                        "gnd_return_identify",
                        lambda: self._handle_gnd_return_identify(body),
                        "interactive",
                    )
                    obs_result = {
                        "ok": True,
                        "gnd_net": payload.get("primary_gnd_net"),
                        "aggressors_count": len(payload.get("aggressors", ())),
                        "victims_count": len(payload.get("victims", ())),
                    }
                    telemetry_props = {
                        "aggressors_bucket": bucket_count(len(payload.get("aggressors", ()))),
                        "victims_bucket": bucket_count(len(payload.get("victims", ()))),
                    }
                return

            if path == "/api/v1/integrity":
                with self.server.track_active_request(), collector.span("integrity"):
                    schedule_read(
                        session_id, "integrity", lambda: self._handle_integrity(body), "interactive"
                    )
                    obs_result = {"ok": True}
                return

            if path == "/api/v1/stitch/map":
                self._handle_stitch_map(self._decode_json_object(body))
                obs_result = {"ok": True}
                return

            if path in {
                "/api/v1/stitch/coverage",
                "/api/v1/stitch/plan",
                "/api/v1/stitch/evaluate",
            }:
                action = path.rsplit("/", 1)[1]
                stage = "stitch_" + action
                data = self._decode_json_object(body)
                with self.server.track_active_request(), collector.span(stage):
                    if data.get("progressive") is True:
                        telemetry_props = self._handle_stitch(data, action)
                    else:
                        telemetry_props = schedule_read(
                            session_id,
                            stage,
                            lambda: self._handle_stitch(data, action),
                            "interactive",
                        )
                    obs_result = {"ok": True, **telemetry_props}
                return

            if path == "/api/v1/gnd-return/scan":
                with self.server.track_active_request(), collector.span("gnd_return_scan"):
                    data = self._decode_json_object(body)
                    payload = self._handle_gnd_return_scan(data)
                    obs_result = {
                        "ok": True,
                        "gnd_net": payload.get("gnd_net"),
                        "cache_hit": payload.get("cache_hit"),
                    }
                    telemetry_props = {
                        "cache_hit": bool(payload.get("cache_hit", False)),
                    }
                return

            if path in {"/api/v1/study/dc-via/preview", "/api/v1/study/return/preview"}:
                dc = path == "/api/v1/study/dc-via/preview"
                stage = "dc_via_study_preview" if dc else "return_study_preview"
                with self.server.track_active_request(), collector.span(stage):
                    payload = schedule_read(
                        session_id, stage, lambda: self._handle_study_preview(body, dc=dc),
                        "interactive",
                    )
                    if not payload["ok"]:
                        obs_status = "failed"
                        obs_error_code = payload["error_code"]
                    telemetry_props = {
                        "study_cache_hit": bool(payload["study_cache_hit"]),
                        "rebuild_required": bool(payload["rebuild_required"]),
                        "candidates_bucket": bucket_count(payload.get("candidate_count", 0)),
                        "frequencies_bucket": bucket_count(len(payload.get("frequencies_hz", []))),
                    }
                    obs_result = {"ok": payload["ok"], **telemetry_props}
                return

            if path in {"/api/v1/recheck", "/api/recheck"}:
                with self.server.track_active_request(), collector.span("recheck_board"):
                    payload = schedule_read(
                        session_id, "recheck", lambda: self._handle_recheck(body), "interactive"
                    )
                    obs_result = {
                        "ok": True,
                        "board_token_prefix": str(payload.get("board_token", ""))[:12],
                    }
                return

            if path in {"/api/v1/report/comparison", "/api/report/comparison"}:
                with self.server.track_active_request(), collector.span("comparison_report"):
                    obs_result = schedule_read(
                        session_id,
                        "对比报告",
                        lambda: self._handle_report_comparison(body),
                        "normal",
                    )
                return

            if path in {"/api/v1/scan-rails", "/api/scan-rails"}:
                with self.server.track_active_request(), collector.span("scan_rails"):
                    data = self._decode_json_object(body)
                    if data.get("progressive") is True:
                        payload = self._handle_scan_rails(data)
                    else:
                        payload = schedule_read(
                            session_id, "scan_rails", lambda: self._handle_scan_rails(data),
                            "interactive",
                        )
                    obs_result = {
                        "ok": True,
                        "scanned_count": payload.get("scanned_count"),
                    }
                    telemetry_props = {
                        "scanned_rails_bucket": bucket_count(payload.get("scanned_count", 0)),
                    }
                return

            if path in {"/api/v1/intent", "/api/intent"}:
                obs_result = self._handle_intent_post(body)
                return

            if path == "/api/v1/cache/clear":
                obs_result = self.server.scheduler.run(
                    session_id, "清除缓存", lambda: self._handle_cache_clear(body), "write"
                )
                return

            if path == "/api/v1/ota/apply":
                obs_result = self._handle_ota_catalog_apply(body)
                return

            if path == "/api/v1/ota/rollback":
                obs_result = self._handle_ota_catalog_rollback()
                return

            if path == "/api/v1/ota/sync":
                obs_result = self._handle_ota_catalog_sync(body)
                return

            if path == "/api/v1/sessions/register":
                obs_result = self._handle_session_register(body)
                return

            if path == "/api/v1/sessions/heartbeat":
                obs_result = self._handle_session_heartbeat(body)
                return

            if path == "/api/v1/sessions/context":
                obs_result = self._handle_session_context(body)
                return

            if path == "/api/v1/sessions/disconnect":
                obs_result = self._handle_session_disconnect(body)
                return

            if path == "/api/v1/sessions/dispatch":
                obs_result = self._handle_session_dispatch(body)
                return

            if path == "/api/v1/sessions/complete":
                obs_result = self._handle_session_complete(body)
                return

            if path in _GATE_CHECK_ROUTES:
                stage = "gate_" + path.rsplit("/", 1)[-1]
                if stage in {"gate_padcheck", "gate_dfm"}:
                    request = self._decode_json_object(body)
                    if request.get("progressive") is True:
                        from eprjphys.solvers.gate_progress import gate_stages

                        gate = stage[5:]
                        with self._maybe_enforce_session_routing(request):
                            self._start_progressive(
                                "gate/" + gate, gate_stages(gate),
                                lambda job: self._geometry_gate(gate, request, job),
                            )
                        obs_result = {"ok": True, "progressive": True}
                        return
                with self.server.track_active_request(), collector.span(stage):
                    obs_status, obs_result, telemetry_props, obs_error_code = (
                        schedule_read(
                            session_id,
                            stage,
                            lambda: self._dispatch_gate_check(path, body),
                            "interactive",
                        )
                    )
                return

            if path in _VCS_CI_ROUTES:
                data = self._decode_json_object(body, allow_empty=True)
                enabled, ratio = _parse_performance_mode_params(data)
                read = _project_readonly(path, data)
                with performance_budget_scope(enabled, ratio=ratio):
                    obs_status, obs_result, obs_error, obs_error_code = self.server.scheduler.run(
                        session_id,
                        "签核" if path == "/api/v1/ci/run" else "读取工程" if read else "工程事务",
                        lambda: self._dispatch_vcs_or_ci(path, body, collector),
                        "interactive" if read else "write",
                    )
                return

            obs_status = "failed"
            obs_error_code = "NOT_FOUND"
            self._send_error_json(HTTPStatus.NOT_FOUND, f"Unknown endpoint: {path}", "NotFound")
        except JobRejectedError as exc:
            obs_status = "failed"
            obs_error_code = str(exc)
            self._send_json(
                409,
                {
                    "ok": False,
                    "error_code": str(exc),
                    "error": str(exc),
                    "user_title": "本地引擎正忙",
                    "user_message": "当前已有计算或工程事务正在执行，请稍候片刻再重试。",
                    "hints": ["可在底部引擎状态面板中查看或取消正在进行的任务。"],
                    "technical_detail": sanitize_error_text(str(exc), max_chars=400),
                },
            )
        except LargeProjectConfirmRequiredError as exc:
            obs_status = "failed"
            obs_error = exc
            obs_error_code = "LARGE_PROJECT_CONFIRM_REQUIRED"
            self._send_large_project_confirm_required(exc)
        except OverflowError as exc:
            obs_status = "failed"
            obs_error = exc
            obs_error_code = "PAYLOAD_TOO_LARGE"
            self._send_error_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, exc)
        except (VaultAccessDeniedError, VaultDecryptionError) as exc:
            obs_status, obs_error, obs_error_code = "failed", exc, "VAULT_ACCESS_DENIED"
            self._send_json(
                403,
                {
                    "ok": False,
                    "error_code": obs_error_code,
                    "message": VAULT_ACCESS_HINT,
                    "error": VAULT_ACCESS_HINT,
                },
            )
        except BoardTokenNotFoundError as exc:
            obs_status = "failed"
            obs_error = exc
            obs_error_code = "BOARD_TOKEN_NOT_FOUND"
            self._send_error_json(HTTPStatus.NOT_FOUND, exc)
        except EnvelopeError as exc:
            obs_status = "failed"
            obs_error = exc
            obs_error_code = exc.error_code
            env = make_error_envelope(
                exc.error_code,
                sanitize_error_text(exc.detail_message, max_chars=400),
                retry_safe=False,
                phase="request_decode",
                next_action="Send valid JSON inside envelope_json or send a plain JSON object.",
            )
            env["error_type"] = "EnvelopeError"
            env["user_title"] = "请求数据格式异常"
            env["user_message"] = "插件发送的数据格式未能被本地引擎识别，请重试或重新同步当前 PCB。"
            env["hints"] = ["点击「同步并检查」重新读取当前 PCB 工程后再试。"]
            env["technical_detail"] = sanitize_error_text(exc.detail_message, max_chars=800)
            self._send_json(HTTPStatus.BAD_REQUEST, env)
        except LeaseRoutingError as exc:
            obs_status = "failed"
            obs_error = exc
            obs_error_code = exc.code
            payload = exc.to_dict()
            payload["error_type"] = "LeaseRoutingError"
            payload.setdefault("user_title", "工程会话切换中")
            payload.setdefault(
                "user_message",
                "当前本地引擎正在处理其他窗口或工程会话，请稍后重试。",
            )
            payload.setdefault("technical_detail", sanitize_error_text(str(exc), max_chars=800))
            self._send_json(_lease_error_http_status(exc.code), payload)
        except CoordinatorError as exc:
            obs_status = "failed"
            obs_error = exc
            obs_error_code = exc.error_code
            payload = exc.to_envelope()
            payload["error_type"] = "CoordinatorError"
            payload.setdefault("user_title", "本地求解调度异常")
            payload.setdefault(
                "user_message",
                "本地计算调度未能在预期内完成，请稍后重试或降低检查精度。",
            )
            payload.setdefault("technical_detail", sanitize_error_text(str(exc), max_chars=800))
            self._send_json(_coordinator_error_http_status(exc.error_code), payload)
        except SolverWorkerError as exc:
            obs_status = "failed"
            obs_error = exc
            obs_error_code = exc.error_code
            env = make_error_envelope(
                exc.error_code,
                sanitize_error_text(str(exc), max_chars=400),
                retry_safe=exc.error_code in {"SOLVER_WORKER_BUSY", "SOLVER_WORKER_TIMEOUT"},
                phase="solver_worker",
                next_action=(
                    "Reduce grid resolution (increase dx_mm) or increase worker_timeout_ms."
                ),
                details=exc.details or None,
            )
            env["error_type"] = "SolverWorkerError"
            if exc.error_code == "SOLVER_WORKER_TIMEOUT":
                env["user_title"] = "本地计算超时"
                env["user_message"] = "当前板卡求解耗时超出限制，已自动中止以防卡顿。"
                env["hints"] = [
                    "可在「高级」选项中将检查精度调整为「标准 (0.5 mm)」或「快速 (1.0 mm)」。",
                    "也可以先取消「同时评估温升」或「热点区域精算」后重试。",
                ]
            elif exc.error_code == "CANCELLED":
                env["user_title"] = "已取消"
                env["user_message"] = "求解已取消。"
                env["hints"] = []
            elif exc.error_code == "SOLVER_WORKER_BUSY":
                env["user_title"] = "求解进程正忙"
                env["user_message"] = "本地求解引擎正在处理前一个计算任务，请稍候再试。"
                env["hints"] = ["等待当前任务完成后重试，或在引擎面板取消旧任务。"]
            else:
                env["user_title"] = "本地求解计算异常"
                env["user_message"] = "本地求解进程在计算过程中异常退出，请调整精度后重试。"
                env["hints"] = [
                    "尝试将检查精度切换为「快速 (1.0 mm)」后重新检查。",
                    "如持续复现，可展开下方技术详情协助排查。",
                ]
            env["technical_detail"] = sanitize_error_text(str(exc), max_chars=800)
            self._send_json(_worker_error_http_status(exc.error_code), env)
        except (
            BridgeValidationError,
            ValueError,
            TypeError,
            json.JSONDecodeError,
            binascii.Error,
            zipfile.BadZipFile,
        ) as exc:
            obs_status = "failed"
            obs_error = exc
            obs_error_code = "BAD_REQUEST"
            self._send_error_json(HTTPStatus.BAD_REQUEST, exc)
        except Exception as exc:
            obs_status = "failed"
            obs_error = exc
            obs_error_code = "INTERNAL_SERVER_ERROR"
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, exc)
        finally:
            self._decoded_json_cache = None
            self._record_observability(
                f"POST {path}",
                req_id=req_id,
                session_id=session_id,
                args_summary=None,
                collector=collector,
                status=obs_status,
                result=obs_result,
                error=obs_error,
                error_code=obs_error_code,
                telemetry_props=telemetry_props,
            )
            reset_timing_collector(token)

    def do_DELETE(self) -> None:  # noqa: N802
        self._with_vault(self._serve_delete)

    def _serve_delete(self) -> None:
        if self._reject_disallowed_host():
            return
        if self._reject_disallowed_origin():
            return
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        req_id = self._request_id()
        session_id = self._request_session_id()
        collector = TimingCollector(request_id=req_id, path=f"DELETE {path}")
        token = activate_timing_collector(collector)
        self.server.execution_history.start(
            f"DELETE {path}",
            request_id=req_id,
            session_id=session_id,
            args=None,
        )
        obs_status = "completed"
        obs_result: Any = None
        obs_error: BaseException | None = None
        obs_error_code: str | None = None
        self._last_http_status = None
        try:
            if path in _MCP_PATHS and self.server.mcp_host is not None:
                if self.server.draining and not self.headers.get(
                    "Mcp-Session-Id"
                ):
                    self._reject_draining()
                    obs_status = "failed"
                    obs_error_code = "DAEMON_DRAINING"
                    return
                profile = PCB_PROFILE if path == PCB_MCP_PATH else None
                obs_status, obs_result, obs_error_code = self.server.mcp_host.handle_http(
                    self,
                    body=b"",
                    profile=profile,
                )
                return
            obs_status = "failed"
            obs_error_code = "NOT_FOUND"
            self._send_error_json(HTTPStatus.NOT_FOUND, f"Unknown endpoint: {path}", "NotFound")
        except Exception as exc:
            obs_status = "failed"
            obs_error = exc
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, exc)
        finally:
            self._record_observability(
                f"DELETE {path}",
                req_id=req_id,
                session_id=session_id,
                args_summary=None,
                collector=collector,
                status=obs_status,
                result=obs_result,
                error=obs_error,
                error_code=obs_error_code,
            )
            reset_timing_collector(token)
