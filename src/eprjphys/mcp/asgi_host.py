"""ASGI Streamable HTTP host and `BaseHTTPRequestHandler` streaming bridge for MCP v2.

Hosts official `mcp==2.4.0` `StreamableHTTPSessionManager` instances for `/mcp`
and the fixed `/mcp/dynamic`, `/mcp/static`, and `/mcp/pcb-probes` routes inside a dedicated
background `asyncio` event-loop thread owned by `BridgeServer`, enforcing strict
loopback `Origin` validation and clean HTTP/SSE framing.
"""

import asyncio
import contextlib
import hashlib
import json
import queue
import select
import socket
import threading
import urllib.parse
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from typing import Any

from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.server.streamable_http_manager import (
    StreamableHTTPASGIApp,
    StreamableHTTPSessionManager,
)
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types.version import SUPPORTED_PROTOCOL_VERSIONS
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from eprjphys.core.vault_crypto import vault_key_fingerprint
from eprjphys.mcp.constants import (
    CLIENT_BINDING_EXPLICIT_ID_CLAIM,
    DEFAULT_DYNAMIC_MCP_PATH,
    DEFAULT_MCP_PATH,
    DEFAULT_PCB_PROBES_PATH,
    DEFAULT_STATIC_MCP_PATH,
    PCB_PROBES_PROFILE,
    validate_client_info,
)
from eprjphys.mcp.toolsets import EprjPhysMcpServer
from eprjphys.server.build_info import get_abi_fingerprint

ALLOWED_LOOPBACK_HOSTNAMES: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})

_HOP_BY_HOP_HEADERS: frozenset[str] = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)




def is_mcp_origin_allowed(origin: str | None) -> bool:
    """Validate `Origin` header for `/mcp` endpoints to block DNS rebinding & browser CSRF.

    Permits:
    - Omitted or empty `Origin` (non-browser CLI, IDE stdio tunnel, direct `httpx` clients).
    - Explicit `http://` or `https://` loopback origins (`127.0.0.1`, `localhost`, `[::1]`)
      with optional port and no userinfo/path/query/fragment.
    """
    if origin is None:
        return True
    stripped = origin.strip()
    if not stripped:
        return True

    try:
        parsed = urllib.parse.urlsplit(stripped)
        if parsed.port == 0 or parsed.netloc.endswith(":"):
            return False
    except ValueError:
        return False

    if parsed.scheme.lower() not in ("http", "https"):
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return False

    hostname = (parsed.hostname or "").lower()
    return hostname in ALLOWED_LOOPBACK_HOSTNAMES


def _origin_forbidden_body(origin: str | None) -> bytes:
    payload = {
        "ok": False,
        "error_code": "ORIGIN_FORBIDDEN",
        "error": (
            f"Untrusted Origin header {origin!r} rejected on /mcp. Only loopback origins "
            "(127.0.0.1, localhost, [::1]) or non-browser MCP clients without Origin are allowed."
        ),
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


class LoopbackOriginGuardMiddleware:
    """ASGI middleware enforcing strict loopback-only `Origin` validation on all MCP routes."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        peer = scope.get("client")
        headers = scope.get("headers", ())
        client_ids = [v for k, v in headers if k.lower() == b"x-eprjphys-client-id"]
        invalid_source = (
            not peer
            or peer[0] not in ALLOWED_LOOPBACK_HOSTNAMES
            or any(
                k.lower() in (b"forwarded", b"x-forwarded-for", b"x-forwarded-host")
                for k, _ in headers
            )
            or any(
                sum(k.lower() == key for k, _ in headers) > 1
                for key in (b"host", b"mcp-session-id", b"x-eprjphys-client-id")
            )
            or any(
                not v.strip() or len(v) > 128 or not v.decode("latin1").isprintable()
                for v in client_ids
            )
        )
        if invalid_source:
            body = (
                b'{"ok":false,"error_code":"MCP_SOURCE_FORBIDDEN",'
                b'"error":"Direct loopback MCP client required."}'
            )
            await send(
                {
                    "type": "http.response.start",
                    "status": 403,
                    "headers": [(b"content-type", b"application/json")],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        origin_values: list[str] = []
        for raw_k, raw_v in scope.get("headers", ()):
            if raw_k.lower() == b"origin":
                origin_values.append(raw_v.decode("latin-1"))

        if len(origin_values) > 1 or (
            len(origin_values) == 1 and not is_mcp_origin_allowed(origin_values[0])
        ):
            bad_origin = ", ".join(origin_values)
            body = _origin_forbidden_body(bad_origin)
            await send(
                {
                    "type": "http.response.start",
                    "status": int(HTTPStatus.FORBIDDEN),
                    "headers": [
                        (b"content-type", b"application/json; charset=utf-8"),
                        (b"content-length", str(len(body)).encode("ascii")),
                        (b"vary", b"Origin"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body, "more_body": False})
            return

        # Use the SDK's session-owner check to prevent a session migrating across
        # vaults, browser origins, client IDs or local peers. This is a binding,
        # not a bearer credential, and must not replace an upstream identity.
        source = [
            "eprjphys/mcp/session/v1",
            scope["path"],
            peer[0],
            origin_values,
            [v.hex() for v in client_ids],
            vault_key_fingerprint(),
        ]
        binding = hashlib.sha256(json.dumps(source).encode()).hexdigest()
        if scope.get("user") is None:
            scope["user"] = AuthenticatedUser(
                AccessToken(
                    token="",
                    client_id=binding,
                    scopes=[],
                    claims={CLIENT_BINDING_EXPLICIT_ID_CLAIM: bool(client_ids)},
                )
            )
        await self.app(scope, receive, send)


def default_loopback_transport_security() -> TransportSecuritySettings:
    """Build `TransportSecuritySettings` restricting `Host` and `Origin` to local loopback."""
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*", "127.0.0.1", "localhost", "[::1]"],
        allowed_origins=[
            "http://127.0.0.1:*",
            "https://127.0.0.1:*",
            "http://localhost:*",
            "https://localhost:*",
            "http://[::1]:*",
            "https://[::1]:*",
            "http://127.0.0.1",
            "https://127.0.0.1",
            "http://localhost",
            "https://localhost",
            "http://[::1]",
            "https://[::1]",
        ],
    )


def create_mcp_asgi_app(
    server: EprjPhysMcpServer,
    *,
    dynamic_server: EprjPhysMcpServer | None = None,
    static_server: EprjPhysMcpServer | None = None,
    probes_server: EprjPhysMcpServer | None = None,
    mcp_path: str = DEFAULT_MCP_PATH,
    dynamic_path: str = DEFAULT_DYNAMIC_MCP_PATH,
    static_path: str = DEFAULT_STATIC_MCP_PATH,
    probes_path: str = DEFAULT_PCB_PROBES_PATH,
    json_response: bool = False,
    stateless_http: bool = False,
) -> tuple[ASGIApp, list[StreamableHTTPSessionManager]]:
    """Create a Starlette ASGI app hosting the default and fixed MCP routes."""
    security = default_loopback_transport_security()
    managers: list[StreamableHTTPSessionManager] = []
    routes: list[Route] = []

    for path, app in (
        (mcp_path, server),
        (dynamic_path, dynamic_server),
        (static_path, static_server),
        (probes_path, probes_server),
    ):
        if app is None:
            continue
        manager = StreamableHTTPSessionManager(
            app=app,
            json_response=json_response,
            stateless=stateless_http,
            security_settings=security,
        )
        managers.append(manager)
        routes.append(Route(path, endpoint=StreamableHTTPASGIApp(manager)))

    @asynccontextmanager
    async def _lifespan(_app: Starlette) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            for mgr in managers:
                await stack.enter_async_context(mgr.run())
            yield

    from eprjphys import __version__
    from eprjphys.core.sentry_setup import init_sentry, register_environment_resolver

    def _sentry_env() -> str:
        from eprjphys.server.build_info import get_build_info
        from eprjphys.server.release_trust import get_runtime_build_trust

        info = get_build_info()
        trust = get_runtime_build_trust(
            version=str(info.get("version") or __version__),
            build_stamp=str(info.get("build_stamp") or "source"),
        )
        return "development" if trust.is_dev else "production"

    register_environment_resolver(_sentry_env)
    init_sentry(surface="mcp")
    starlette_app = Starlette(routes=routes, lifespan=_lifespan)
    guarded_app: ASGIApp = LoopbackOriginGuardMiddleware(starlette_app)
    return guarded_app, managers


def _is_client_socket_closed(sock: Any) -> bool:
    """Non-blocking check whether the peer closed a live HTTP/SSE TCP socket."""
    if not isinstance(sock, socket.socket):
        return False
    try:
        if sock.fileno() < 0:
            return True
        readable, _, _ = select.select([sock], [], [], 0.0)
        if not readable:
            return False
        data = sock.recv(1, socket.MSG_PEEK)
        return data == b""
    except BlockingIOError:
        return False
    except OSError:
        return True


class McpAsgiHost:
    """Dedicated background `asyncio` loop hosting MCP Streamable HTTP inside `BridgeServer`."""

    def __init__(
        self,
        server: EprjPhysMcpServer,
        *,
        dynamic_server: EprjPhysMcpServer | None = None,
        static_server: EprjPhysMcpServer | None = None,
        probes_server: EprjPhysMcpServer | None = None,
        mcp_path: str = DEFAULT_MCP_PATH,
        dynamic_path: str = DEFAULT_DYNAMIC_MCP_PATH,
        static_path: str = DEFAULT_STATIC_MCP_PATH,
        probes_path: str = DEFAULT_PCB_PROBES_PATH,
        json_response: bool = False,
        stateless_http: bool = False,
        autostart: bool = True,
    ) -> None:
        self.server: EprjPhysMcpServer = server
        self.dynamic_server: EprjPhysMcpServer | None = dynamic_server
        self.static_server: EprjPhysMcpServer | None = static_server
        self.probes_server: EprjPhysMcpServer | None = probes_server
        self.mcp_path: str = mcp_path
        self.dynamic_path: str = dynamic_path
        self.static_path: str = static_path
        self.probes_path: str = probes_path
        self._json_response = bool(json_response)
        self._stateless_http = bool(stateless_http)

        self._asgi_app: ASGIApp | None = None
        self._managers: list[StreamableHTTPSessionManager] = []

        self._lifecycle_lock = threading.RLock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready_event = threading.Event()
        self._startup_error: BaseException | None = None
        self._shutdown_trigger: Callable[[], None] | None = None
        self._closed = False

        self._streams_lock = threading.Lock()
        self._draining = False
        self._active_disconnects: dict[int, tuple[Callable[[], None], bool]] = {}
        self._next_stream_id = 0

        if autostart:
            self.start()

    @property
    def asgi_app(self) -> ASGIApp:
        with self._lifecycle_lock:
            if self._closed:
                raise RuntimeError("McpAsgiHost is closed.")
            app = self._asgi_app
        if app is None:
            self.start()
            with self._lifecycle_lock:
                if self._closed or self._asgi_app is None:
                    raise RuntimeError("McpAsgiHost is closed.")
                app = self._asgi_app
        return app

    @property
    def tool_catalog_sha256(self) -> str:
        return self.server.catalog.tool_catalog_hash()

    @property
    def abi_fingerprint(self) -> str:
        return get_abi_fingerprint()

    @property
    def protocol_versions(self) -> list[str]:
        return list(SUPPORTED_PROTOCOL_VERSIONS)

    def start(self, timeout_s: float = 10.0) -> None:
        """Start the dedicated background `asyncio` loop and enter session manager lifespans."""
        with self._lifecycle_lock:
            if self._closed:
                raise RuntimeError("McpAsgiHost is closed and cannot be restarted.")
            if self._loop is not None and self._thread is not None and self._thread.is_alive():
                return
            if self._thread is None or not self._thread.is_alive():
                self._ready_event.clear()
                self._startup_error = None
                self._asgi_app, self._managers = create_mcp_asgi_app(
                    self.server,
                    dynamic_server=self.dynamic_server,
                    static_server=self.static_server,
                    probes_server=self.probes_server,
                    mcp_path=self.mcp_path,
                    dynamic_path=self.dynamic_path,
                    static_path=self.static_path,
                    probes_path=self.probes_path,
                    json_response=self._json_response,
                    stateless_http=self._stateless_http,
                )

                thread = threading.Thread(
                    target=self._run_loop_thread,
                    name="eprjphys-mcp-asgi",
                    daemon=True,
                )
                self._thread = thread
                thread.start()

        if not self._ready_event.wait(timeout=timeout_s):
            raise TimeoutError(f"McpAsgiHost failed to start within {timeout_s:.1f}s.")
        if self._startup_error is not None:
            raise RuntimeError(f"McpAsgiHost startup failed: {self._startup_error}") from (
                self._startup_error
            )
        with self._lifecycle_lock:
            if self._closed:
                raise RuntimeError("McpAsgiHost is closed and cannot be restarted.")

    def _run_loop_thread(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        async def _host_main() -> None:
            stop_event = asyncio.Event()
            with self._lifecycle_lock:
                self._loop = loop
                self._shutdown_trigger = lambda: loop.call_soon_threadsafe(stop_event.set)
                already_closed = self._closed
            if already_closed:
                self._ready_event.set()
                return
            try:
                async with AsyncExitStack() as stack:
                    for mgr in self._managers:
                        await stack.enter_async_context(mgr.run())
                    self._ready_event.set()
                    await stop_event.wait()
            except BaseException as exc:
                self._startup_error = exc
                self._ready_event.set()

        try:
            loop.run_until_complete(_host_main())
        finally:
            with contextlib.suppress(Exception):
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.run_until_complete(loop.shutdown_asyncgens())
            loop.close()

    def begin_drain(self) -> None:
        """Close idle standalone `GET` SSE listener streams while letting active `POST`s finish."""
        with self._streams_lock:
            self._draining = True
            callbacks = [cb for cb, is_idle_get in self._active_disconnects.values() if is_idle_get]
        for cb in callbacks:
            with contextlib.suppress(Exception):
                cb()

    def close(self, timeout_s: float = 5.0) -> None:
        """Gracefully close open SSE streams, exit ASGI lifespans, and join the loop thread."""
        with self._lifecycle_lock:
            if self._closed:
                return
            self._closed = True
            trigger = self._shutdown_trigger
            thread = self._thread

        with self._streams_lock:
            callbacks = [cb for cb, _ in self._active_disconnects.values()]
            self._active_disconnects.clear()
        for cb in callbacks:
            with contextlib.suppress(Exception):
                cb()

        if trigger is not None:
            with contextlib.suppress(Exception):
                trigger()

        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=max(0.1, float(timeout_s)))

        with self._lifecycle_lock:
            self._loop = None
            self._asgi_app = None
            self._shutdown_trigger = None
            self._thread = None

    def _register_disconnect(
        self,
        callback: Callable[[], None],
        *,
        is_idle_get: bool,
    ) -> int | None:
        with self._streams_lock:
            if is_idle_get and self._draining:
                return None
            self._next_stream_id += 1
            sid = self._next_stream_id
            self._active_disconnects[sid] = (callback, is_idle_get)
            return sid

    def _unregister_disconnect(self, sid: int) -> None:
        with self._streams_lock:
            self._active_disconnects.pop(sid, None)

    def handle_http(
        self,
        handler: BaseHTTPRequestHandler,
        *,
        body: bytes | None = None,
        profile: str | None = None,
    ) -> tuple[str, dict[str, Any], str | None]:
        """Bridge an incoming `BaseHTTPRequestHandler` request (`GET`/`POST`/`DELETE`) to ASGI."""
        with self._lifecycle_lock:
            closed = self._closed
            loop = self._loop
            app = self._asgi_app

        if not closed and (loop is None or app is None):
            try:
                self.start()
            except RuntimeError:
                with self._lifecycle_lock:
                    if not self._closed:
                        raise
            with self._lifecycle_lock:
                closed = self._closed
                loop = self._loop
                app = self._asgi_app

        if closed or loop is None or app is None:
            return self._write_static_json(
                handler,
                int(HTTPStatus.SERVICE_UNAVAILABLE),
                {"ok": False, "error_code": "MCP_HOST_UNAVAILABLE", "error": "MCP host is closed."},
                extra_headers={"Retry-After": "1"},
            )

        origin_values = handler.headers.get_all("Origin") or []
        if len(origin_values) > 1 or (
            len(origin_values) == 1 and not is_mcp_origin_allowed(origin_values[0])
        ):
            bad_origin = ", ".join(origin_values)
            raw_err = _origin_forbidden_body(bad_origin)
            self._write_buffered_response(
                handler,
                int(HTTPStatus.FORBIDDEN),
                [
                    ("Content-Type", "application/json; charset=utf-8"),
                    ("Vary", "Origin"),
                ],
                raw_err,
            )
            return "failed", {"ok": False, "http_status": 403}, "ORIGIN_FORBIDDEN"

        method = str(handler.command or "GET").upper()
        if method == "GET" and self.probes_server is None and profile == PCB_PROBES_PROFILE:
            return self._write_static_json(
                handler,
                int(HTTPStatus.NOT_IMPLEMENTED),
                {
                    "ok": False,
                    "error_code": "PROFILE_UNAVAILABLE",
                    "error": "The pcb-probes MCP endpoint is not configured on this server.",
                },
            )

        request_body = body
        if request_body is None:
            request_body = self._read_request_body(handler)
            if request_body is None:
                return "failed", {"ok": False, "http_status": 413}, "PAYLOAD_TOO_LARGE"

        if method == "POST" and request_body:
            try:
                rpc = json.loads(request_body)
            except (ValueError, RecursionError):
                rpc = None  # SDK returns the appropriate JSON-RPC parse error.
            if isinstance(rpc, dict):
                try:
                    validate_client_info(rpc.get("method"), rpc.get("params"))
                except ValueError as exc:
                    return self._write_static_json(
                        handler,
                        400,
                        {"ok": False, "error_code": "INVALID_MCP_CLIENT", "error": str(exc)},
                    )

        parsed_url = urllib.parse.urlsplit(handler.path)
        effective_path = (
            self.probes_path
            if profile == PCB_PROBES_PROFILE
            else (parsed_url.path.rstrip("/") or self.mcp_path)
        )
        if effective_path == self.probes_path and self.probes_server is None:
            return self._write_static_json(
                handler,
                int(HTTPStatus.NOT_IMPLEMENTED),
                {
                    "ok": False,
                    "error_code": "PROFILE_UNAVAILABLE",
                    "error": "The pcb-probes MCP endpoint is not configured on this server.",
                },
            )

        raw_headers: list[tuple[bytes, bytes]] = []
        for h_key, h_val in handler.headers.items():
            raw_headers.append((h_key.lower().encode("latin-1"), h_val.encode("latin-1")))

        server_addr = getattr(handler.server, "server_address", ("127.0.0.1", 49620))
        client_addr = getattr(handler, "client_address", ("127.0.0.1", 0))
        scope: Scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": effective_path,
            "raw_path": effective_path.encode("utf-8"),
            "query_string": parsed_url.query.encode("latin-1"),
            "root_path": "",
            "headers": raw_headers,
            "client": (str(client_addr[0]), int(client_addr[1])),
            "server": (str(server_addr[0]), int(server_addr[1])),
        }

        event_q: queue.Queue[tuple[str, Any]] = queue.Queue()
        disconnect_lock = threading.Lock()
        disconnect_holder: list[asyncio.Event] = []
        disconnect_requested = False

        def _trigger_disconnect() -> None:
            nonlocal disconnect_requested
            with disconnect_lock:
                disconnect_requested = True
                ev = disconnect_holder[0] if disconnect_holder else None
            if ev is not None and not loop.is_closed():
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(ev.set)

        stream_id = self._register_disconnect(
            _trigger_disconnect,
            is_idle_get=(method == "GET"),
        )
        if stream_id is None:
            return self._write_static_json(
                handler,
                int(HTTPStatus.SERVICE_UNAVAILABLE),
                {
                    "ok": False,
                    "error_code": "DAEMON_DRAINING",
                    "draining": True,
                    "error": "Daemon is draining in-flight requests for rollover; retry shortly.",
                },
                extra_headers={"Retry-After": "1"},
            )

        async def _drive_asgi() -> None:
            disconnect_ev = asyncio.Event()
            with disconnect_lock:
                disconnect_holder.append(disconnect_ev)
                already_disconnected = disconnect_requested
            if already_disconnected:
                disconnect_ev.set()
            request_delivered = False

            async def _receive() -> Message:
                nonlocal request_delivered
                if not request_delivered:
                    request_delivered = True
                    return {
                        "type": "http.request",
                        "body": request_body,
                        "more_body": False,
                    }
                await disconnect_ev.wait()
                return {"type": "http.disconnect"}

            async def _send(message: Message) -> None:
                event_q.put(("msg", message))

            try:
                await app(scope, _receive, _send)
            except BaseException as exc:
                event_q.put(("err", exc))
            finally:
                event_q.put(("done", None))

        try:
            asyncio.run_coroutine_threadsafe(_drive_asgi(), loop)
        except RuntimeError:
            self._unregister_disconnect(stream_id)
            return self._write_static_json(
                handler,
                int(HTTPStatus.SERVICE_UNAVAILABLE),
                {"ok": False, "error_code": "MCP_HOST_STOPPING", "error": "MCP loop is stopping."},
                extra_headers={"Retry-After": "1"},
            )

        status_code = 500
        resp_headers: list[tuple[str, str]] = []
        is_streaming = False
        headers_written = False
        body_chunks: list[bytes] = []
        conn_sock = getattr(handler, "connection", None)

        try:
            while True:
                try:
                    kind, item = event_q.get(timeout=0.15)
                except queue.Empty:
                    if is_streaming and _is_client_socket_closed(conn_sock):
                        _trigger_disconnect()
                        break
                    if self._closed:
                        _trigger_disconnect()
                        break
                    continue

                if kind == "msg":
                    msg_type = item.get("type")
                    if msg_type == "http.response.start":
                        status_code = int(item.get("status", 200))
                        content_type = ""
                        for rk, rv in item.get("headers", ()):
                            k_str = rk.decode("latin-1")
                            v_str = rv.decode("latin-1")
                            if k_str.lower() == "content-type":
                                content_type = v_str.lower()
                            resp_headers.append((k_str, v_str))
                        is_streaming = content_type.startswith("text/event-stream")
                        if is_streaming:
                            self._write_streaming_headers(handler, status_code, resp_headers)
                            headers_written = True
                    elif msg_type == "http.response.body":
                        chunk = bytes(item.get("body", b"") or b"")
                        more_body = bool(item.get("more_body", False))
                        if is_streaming:
                            if not headers_written:
                                self._write_streaming_headers(handler, status_code, resp_headers)
                                headers_written = True
                            if chunk:
                                try:
                                    handler.wfile.write(chunk)
                                    handler.wfile.flush()
                                except (
                                    BrokenPipeError,
                                    ConnectionResetError,
                                    ConnectionAbortedError,
                                    OSError,
                                ):
                                    _trigger_disconnect()
                                    break
                        else:
                            if chunk:
                                body_chunks.append(chunk)
                            if not more_body and not headers_written:
                                self._write_buffered_response(
                                    handler,
                                    status_code,
                                    resp_headers,
                                    b"".join(body_chunks),
                                )
                                headers_written = True
                elif kind == "err":
                    if not headers_written:
                        err_body = json.dumps(
                            {
                                "ok": False,
                                "error_code": "MCP_ASGI_ERROR",
                                "error": "Internal MCP transport error.",
                            },
                            separators=(",", ":"),
                        ).encode("utf-8")
                        status_code = int(HTTPStatus.INTERNAL_SERVER_ERROR)
                        self._write_buffered_response(
                            handler,
                            status_code,
                            [("Content-Type", "application/json; charset=utf-8")],
                            err_body,
                        )
                        headers_written = True
                    break
                elif kind == "done":
                    if not headers_written:
                        self._write_buffered_response(
                            handler,
                            status_code,
                            resp_headers,
                            b"".join(body_chunks),
                        )
                        headers_written = True
                    break
        finally:
            _trigger_disconnect()
            self._unregister_disconnect(stream_id)

        handler._last_http_status = status_code  # type: ignore[attr-defined]
        ok = status_code < 400
        return (
            "completed" if ok else "failed",
            {"ok": ok, "http_status": status_code, "streaming": is_streaming},
            None if ok else f"HTTP_{status_code}",
        )

    def _read_request_body(self, handler: BaseHTTPRequestHandler) -> bytes | None:
        raw_len = (handler.headers.get("Content-Length") or "").strip()
        if not raw_len:
            return b""
        try:
            length = max(0, int(raw_len))
        except ValueError:
            length = 0
        max_bytes = int(getattr(handler.server, "max_body_bytes", 16 * 1024 * 1024))
        if length > max_bytes:
            self._write_static_json(
                handler,
                int(HTTPStatus.REQUEST_ENTITY_TOO_LARGE),
                {
                    "ok": False,
                    "error_code": "PAYLOAD_TOO_LARGE",
                    "error": f"Request body ({length} bytes) exceeds limit ({max_bytes} bytes).",
                },
            )
            return None
        return handler.rfile.read(length) if length > 0 else b""

    def _write_static_json(
        self,
        handler: BaseHTTPRequestHandler,
        status_code: int,
        payload: dict[str, Any],
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[str, dict[str, Any], str | None]:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        hdrs: list[tuple[str, str]] = [("Content-Type", "application/json; charset=utf-8")]
        if extra_headers:
            hdrs.extend(extra_headers.items())
        self._write_buffered_response(handler, status_code, hdrs, raw)
        handler._last_http_status = status_code  # type: ignore[attr-defined]
        ok = status_code < 400
        err_code = str(payload.get("error_code") or f"HTTP_{status_code}") if not ok else None
        return ("completed" if ok else "failed", {"ok": ok, "http_status": status_code}, err_code)

    def _write_buffered_response(
        self,
        handler: BaseHTTPRequestHandler,
        status_code: int,
        headers: list[tuple[str, str]],
        body: bytes,
    ) -> None:
        if status_code >= 400:
            handler.close_connection = True
        try:
            handler.send_response(status_code)
            for k, v in headers:
                low = k.lower()
                if low in _HOP_BY_HOP_HEADERS or low == "content-length":
                    continue
                handler.send_header(k, v)
            effective_body = b"" if status_code in (204, 304) else body
            handler.send_header("Content-Length", str(len(effective_body)))
            if handler.close_connection:
                handler.send_header("Connection", "close")
            handler.end_headers()
            if effective_body:
                handler.wfile.write(effective_body)
            handler.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def _write_streaming_headers(
        self,
        handler: BaseHTTPRequestHandler,
        status_code: int,
        headers: list[tuple[str, str]],
    ) -> None:
        handler.close_connection = True
        try:
            handler.send_response(status_code)
            for k, v in headers:
                low = k.lower()
                if low in _HOP_BY_HOP_HEADERS or low == "content-length":
                    continue
                handler.send_header(k, v)
            handler.send_header("Connection", "close")
            handler.end_headers()
            handler.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass


__all__ = [
    "ALLOWED_LOOPBACK_HOSTNAMES",
    "DEFAULT_DYNAMIC_MCP_PATH",
    "DEFAULT_STATIC_MCP_PATH",
    "DEFAULT_MCP_PATH",
    "DEFAULT_PCB_PROBES_PATH",
    "LoopbackOriginGuardMiddleware",
    "McpAsgiHost",
    "create_mcp_asgi_app",
    "default_loopback_transport_security",
    "is_mcp_origin_allowed",
]
