"""Core HTTP request handler transport adapter and shared request execution pipeline."""

from __future__ import annotations

import binascii
import contextlib
import hmac
import json
import re
import threading
import uuid
import zipfile
from collections.abc import Callable, Mapping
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
from eprjphys.core.sentry_setup import capture_bridge_exception, start_bridge_span
from eprjphys.core.vault_crypto import VaultDecryptionError, hkdf_sha256, vault_key_scope
from eprjphys.report.summary import translate_bridge_error
from eprjphys.server.broker_lease import LeaseRoutingError, routing_context
from eprjphys.server.coordinator import CoordinatorError
from eprjphys.server.jobs import JobRejectedError, current_request_id
from eprjphys.server.ota import OTA_RESPONSE_HEADERS, is_loopback_host
from eprjphys.solvers.worker_runner import SolverWorkerError

from .common import (
    _CORS_ALLOW_HEADERS,
    _CORS_EXPOSE_HEADERS,
    _GZIP_MIN_BYTES,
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
    _worker_error_http_status,
    has_non_simple_bridge_headers,
    is_null_origin_explicitly_allowed,
    is_opaque_null_origin,
    is_origin_allowed,
    preflight_requests_header,
)
from .context import BridgeRequestContext, RouteRequest, RouteResult
from .router import BRIDGE_ROUTE_TABLE, HttpMethod, RouteSpec


def _controller_factories() -> dict[str, Any]:
    from .handlers_board import BoardController
    from .handlers_control import ControlController
    from .handlers_gates import GateController
    from .handlers_system import SystemController
    from .handlers_vcs import VcsController
    from .handlers_whatif import WhatIfController

    return {
        "board": BoardController,
        "control": ControlController,
        "gates": GateController,
        "system": SystemController,
        "vcs": VcsController,
        "whatif": WhatIfController,
    }

if TYPE_CHECKING:
    from collections.abc import Iterator

    from .server import BridgeServer


class _BridgeRequestHandler(BaseHTTPRequestHandler):
    """Thin HTTP transport adapter delegating requests to the route table and shared pipeline."""

    server: BridgeServer
    protocol_version = "HTTP/1.1"
    timeout = 15
    disable_nagle_algorithm = True
    post_io_timeout_s = 60.0

    def handle_one_request(self) -> None:
        self._body_consumed = False
        self._last_http_status: int | None = None
        self._ctx: BridgeRequestContext | None = None
        # Browsers may abort an idle keep-alive socket between two requests.
        # Only handle disconnects before the next request line has arrived.
        self.raw_requestline = b""
        try:
            super().handle_one_request()
        except (ConnectionAbortedError, ConnectionResetError):
            if self.raw_requestline:
                raise
            self.close_connection = True

    def _request_context(self) -> BridgeRequestContext:
        ctx = getattr(self, "_ctx", None)
        if ctx is None:
            ctx = BridgeRequestContext(self, _controller_factories())
            self._ctx = ctx
        return ctx

    def _build_daemon_status_payload(self) -> dict[str, Any]:
        return self._request_context().system._build_daemon_status_payload()

    def log_message(self, fmt: str, *args: Any) -> None:
        if not self.server.quiet:
            super().log_message(fmt, *args)

    def _normalized_route_path(self) -> str:
        return urlparse(self.path).path.rstrip("/") or "/"

    def _allows_null_origin(self) -> bool:
        return BRIDGE_ROUTE_TABLE.allows_null_origin(self._normalized_route_path())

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
            if preserve_order
            else _fast_dumps_canonical(out_payload)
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

    def _reject_disallowed_origin(self, *, route: RouteSpec | None = None) -> bool:
        """Send 403 and return True when the request's browser ``Origin`` is not allowed."""
        values = self.headers.get_all("Origin") or []
        origin = self.headers.get("Origin")
        raw_path = self._normalized_route_path()
        allow_null = BRIDGE_ROUTE_TABLE.allows_null_origin(raw_path, route=route)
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

    def _reject_control_csrf(self) -> bool:
        """Enforce loopback peer and single X-EprjPhys-Control header on /control/* routes."""
        if (
            is_loopback_host(self.client_address[0])
            and len(self.headers.get_all("X-EprjPhys-Control") or []) == 1
        ):
            return False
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
        return True

    def _drain_request_body_quietly(self) -> None:
        with contextlib.suppress(Exception):
            self._read_body()

    def _make_schedule_read(self, body: bytes) -> Callable[..., Any]:
        def schedule_read(owner: str, label: str, fn: Callable[[], Any], lane: str = "interactive"):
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
                    owner,
                    label,
                    fn,
                    lane,
                    resource="light" if light else "solve",
                    payload=data,
                )

        return schedule_read

    def _map_exception_to_response(
        self,
        exc: Exception,
        ctx: BridgeRequestContext,
        *,
        req_id: str | None = None,
    ) -> RouteResult:
        """Map any bridge exception to its HTTP status, JSON envelope, and observability record."""
        if isinstance(exc, JobRejectedError):
            code = str(exc)
            is_cancel = code == "CANCELLED"
            err_payload: dict[str, Any] = {
                "ok": False,
                "error_code": code,
                "error": "求解已取消。" if is_cancel else code,
                "user_title": "已取消" if is_cancel else "本地引擎正忙",
                "user_message": (
                    "求解已取消。"
                    if is_cancel
                    else "当前已有计算或工程事务正在执行，请稍候片刻再重试。"
                ),
                "hints": [] if is_cancel else ["可在底部引擎状态面板中查看或取消正在进行的任务。"],
                "technical_detail": sanitize_error_text(code, max_chars=400),
            }
            if is_cancel:
                err_payload["run_state"] = "cancelled"
                err_payload["request_id"] = req_id
            self._send_json(409, err_payload)
            return RouteResult(obs_status="failed", obs_error_code=code)
        if isinstance(exc, LargeProjectConfirmRequiredError):
            ctx.board._send_large_project_confirm_required(exc)
            return RouteResult(
                obs_status="failed",
                obs_error=exc,
                obs_error_code="LARGE_PROJECT_CONFIRM_REQUIRED",
            )
        if isinstance(exc, OverflowError):
            self._send_error_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, exc)
            return RouteResult(
                obs_status="failed",
                obs_error=exc,
                obs_error_code="PAYLOAD_TOO_LARGE",
            )
        if isinstance(exc, (VaultAccessDeniedError, VaultDecryptionError)):
            self._send_json(
                403,
                {
                    "ok": False,
                    "error_code": "VAULT_ACCESS_DENIED",
                    "message": VAULT_ACCESS_HINT,
                    "error": VAULT_ACCESS_HINT,
                },
            )
            return RouteResult(
                obs_status="failed",
                obs_error=exc,
                obs_error_code="VAULT_ACCESS_DENIED",
            )
        if isinstance(exc, BoardTokenNotFoundError):
            self._send_error_json(HTTPStatus.NOT_FOUND, exc)
            return RouteResult(
                obs_status="failed",
                obs_error=exc,
                obs_error_code="BOARD_TOKEN_NOT_FOUND",
            )
        if isinstance(exc, EnvelopeError):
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
            return RouteResult(obs_status="failed", obs_error=exc, obs_error_code=exc.error_code)
        if isinstance(exc, LeaseRoutingError):
            payload = exc.to_dict()
            payload["error_type"] = "LeaseRoutingError"
            payload.setdefault("user_title", "工程会话切换中")
            payload.setdefault(
                "user_message",
                "当前本地引擎正在处理其他窗口或工程会话，请稍后重试。",
            )
            payload.setdefault("technical_detail", sanitize_error_text(str(exc), max_chars=800))
            self._send_json(_lease_error_http_status(exc.code), payload)
            return RouteResult(obs_status="failed", obs_error=exc, obs_error_code=exc.code)
        if isinstance(exc, CoordinatorError):
            payload = exc.to_envelope()
            payload["error_type"] = "CoordinatorError"
            payload.setdefault("user_title", "本地求解调度异常")
            payload.setdefault(
                "user_message",
                "本地计算调度未能在预期内完成，请稍后重试或降低检查精度。",
            )
            payload.setdefault("technical_detail", sanitize_error_text(str(exc), max_chars=800))
            self._send_json(_coordinator_error_http_status(exc.error_code), payload)
            return RouteResult(obs_status="failed", obs_error=exc, obs_error_code=exc.error_code)
        if isinstance(exc, SolverWorkerError):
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
            return RouteResult(obs_status="failed", obs_error=exc, obs_error_code=exc.error_code)
        if isinstance(
            exc,
            (
                BridgeValidationError,
                ValueError,
                TypeError,
                json.JSONDecodeError,
                binascii.Error,
                zipfile.BadZipFile,
            ),
        ):
            self._send_error_json(HTTPStatus.BAD_REQUEST, exc)
            return RouteResult(obs_status="failed", obs_error=exc, obs_error_code="BAD_REQUEST")
        self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, exc)
        return RouteResult(
            obs_status="failed",
            obs_error=exc,
            obs_error_code="INTERNAL_SERVER_ERROR",
        )

    def _execute_request(self, method: HttpMethod) -> None:
        """Shared request execution pipeline for GET, POST, and DELETE."""
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        route = BRIDGE_ROUTE_TABLE.match(method, path)
        drain_on_error = route.drain_body_on_error if route is not None else (method == "POST")

        if (
            not BRIDGE_ROUTE_TABLE.is_host_exempt(method, path, route=route)
            and self._reject_disallowed_host()
        ):
            if drain_on_error:
                self._drain_request_body_quietly()
            return

        if (route is None or route.origin_mode != "control_csrf") and (
            self._reject_disallowed_origin(route=route)
        ):
            if drain_on_error:
                self._drain_request_body_quietly()
            return

        query = parse_qs(parsed.query)
        req_id = self._request_id()
        session_id = self._request_session_id()
        operation = f"{method} {path}"
        collector = TimingCollector(request_id=req_id, path=operation)
        token = activate_timing_collector(collector)

        if method == "GET":
            start_args: dict[str, Any] | None = (
                {"query_keys": sorted(query.keys())} if query else None
            )
        elif method == "POST":
            start_args = {
                "content_type": (self.headers.get("Content-Type") or "").split(";")[0].strip()
            }
        else:
            start_args = None

        self.server.execution_history.start(
            operation,
            request_id=req_id,
            session_id=session_id,
            args=start_args,
        )
        self._last_http_status = None
        outcome = RouteResult()
        ctx = self._request_context()
        try:
            if route is None:
                if method == "POST":
                    self._read_body()
                outcome = RouteResult(obs_status="failed", obs_error_code="NOT_FOUND")
                self._send_error_json(
                    HTTPStatus.NOT_FOUND, f"Unknown endpoint: {path}", "NotFound"
                )
            elif route.origin_mode == "control_csrf" and self._reject_control_csrf():
                outcome = RouteResult(obs_status="failed", obs_error_code="CSRF_FORBIDDEN")
            else:
                body = self._read_body() if route.read_body else b""
                req = RouteRequest(
                    method=method,
                    path=path,
                    query=query,
                    body=body,
                    req_id=req_id,
                    session_id=session_id,
                    collector=collector,
                    schedule_read=self._make_schedule_read(body) if method == "POST" else None,
                )
                raw_outcome = route.handler(ctx, req)
                if isinstance(raw_outcome, RouteResult):
                    outcome = raw_outcome
                elif raw_outcome is not None:
                    outcome = RouteResult(obs_result=raw_outcome)
        except Exception as exc:
            outcome = self._map_exception_to_response(exc, ctx, req_id=req_id)
        finally:
            self._decoded_json_cache = None
            self._record_observability(
                operation,
                req_id=req_id,
                session_id=session_id,
                args_summary=None,
                collector=collector,
                status=outcome.obs_status,
                result=outcome.obs_result,
                error=outcome.obs_error,
                error_code=outcome.obs_error_code,
                telemetry_props=outcome.telemetry_props,
            )
            reset_timing_collector(token)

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
            if (
                (not self._body_consumed and (transfer or any(n != "0" for n in lengths)))
                or len(lengths) > 1
                or (transfer and lengths)
            ):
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

    def _with_vault(self, handler: Callable[[], None]) -> None:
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
        self._execute_request("GET")

    def do_POST(self) -> None:  # noqa: N802
        path = self._normalized_route_path()
        route = BRIDGE_ROUTE_TABLE.match("POST", path)
        life = self.server.life
        control = route is not None and route.draining_policy in {"allow_control", "mcp_post"}
        track_work = True if route is None else route.track_work_post
        with life.lock:
            admitted = not life.stopping and (not life.draining or control)
            if admitted:
                life.active += 1
                if track_work:
                    life.work_posts.add(threading.current_thread())
        if not admitted:
            self._request_context().system._reject_draining()
            return
        try:
            if route is None or route.apply_post_io_timeout:
                self.connection.settimeout(self.post_io_timeout_s)
            # Only opt-in solve requests can be cancelled by transport id.
            # Do not propagate this capability into writes, control or CI.
            raw_id = (self.headers.get("X-Request-Id") or "").strip()
            ticket = (
                raw_id
                if (
                    route is not None
                    and route.allow_solve_cancel_ticket
                    and re.fullmatch(r"solve-[A-Za-z0-9-]{1,80}", raw_id)
                )
                else None
            )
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
        self._execute_request("POST")

    def do_DELETE(self) -> None:  # noqa: N802
        self._with_vault(self._serve_delete)

    def _serve_delete(self) -> None:
        self._execute_request("DELETE")
