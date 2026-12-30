"""SDK-native `stdio` <-> Streamable HTTP MCP v2 bridge with daemon ABI handshake.

Transport flow:
1. Calls `daemon.ensure_daemon(..., expected_abi=get_abi_fingerprint())` to start or
   reuse a compatible background daemon without restarting shared services.
2. Registers a `/api/v1/lifecycle/register` (`kind="mcp"`) lease with a 15s background
   heartbeat task and releases it cleanly on `stdin` EOF or exit.
3. Relays all JSON-RPC requests, responses, and server/client notifications
   (`notifications/progress`, `notifications/cancelled`)
   bidirectionally between `mcp.server.stdio.stdio_server` and
   `mcp.client.streamable_http.streamable_http_client`.
"""

from __future__ import annotations

import codecs
import io
import os
import secrets
import stat
import sys
import threading
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import anyio
import anyio.from_thread
import httpx2

if TYPE_CHECKING:
    from mcp_types import JSONRPCRequest

from eprjphys.mcp.arguments import resolve_dynamic
from eprjphys.mcp.constants import (
    DEFAULT_DYNAMIC_MCP_PATH,
    DEFAULT_MCP_PATH,
    DEFAULT_PCB_PROBES_PATH,
    DEFAULT_STATIC_MCP_PATH,
    DISPATCH_NAMES,
    PCB_PROBES_PROFILE,
    STANDARD_PROFILE,
    validate_client_info,
)
from eprjphys.server import daemon
from eprjphys.server.build_info import get_abi_fingerprint

DEFAULT_HEARTBEAT_INTERVAL_S: float = 15.0
DEFAULT_HTTP_CONNECT_TIMEOUT_S: float = 30.0
DEFAULT_HTTP_SSE_READ_TIMEOUT_S: float = 300.0
def stdio_server(*args, **kwargs):
    from mcp.server.stdio import stdio_server as create
    return create(*args, **kwargs)


def streamable_http_client(*args, **kwargs):
    from mcp.client.streamable_http import streamable_http_client as create
    return create(*args, **kwargs)


_SDK_STDIO_SERVER = stdio_server


class _RelayShutdownError(Exception):
    """Internal signal to unwind `stdio_server` promptly when the HTTP relay fails."""


def _unwrap_relay_error(exc: BaseException) -> Exception | None:
    """Extract the first concrete `Exception` leaf from an exception or exception group."""
    if isinstance(exc, BaseExceptionGroup):
        for sub in exc.exceptions:
            leaf = _unwrap_relay_error(sub)
            if leaf is not None:
                return leaf
        return None
    if isinstance(exc, Exception):
        return exc
    return None


def _stdin_fileno() -> int | None:
    try:
        return sys.stdin.buffer.fileno()
    except (AttributeError, OSError, ValueError, io.UnsupportedOperation):
        return None


def _stdin_chunks(fd: int, stopped: threading.Event) -> Iterator[bytes]:
    """Yield input without leaving an idle descriptor read blocked after relay shutdown."""
    limit = 65536
    mode = os.fstat(fd).st_mode
    if os.name == "nt":
        if stat.S_ISFIFO(mode):
            import _winapi
            import msvcrt

            # Reading only the reported byte count must not block on CRT text-mode
            # CRLF lookahead. Newline normalization is done by the line decoder.
            msvcrt.setmode(fd, os.O_BINARY)
            handle = msvcrt.get_osfhandle(fd)
            while not stopped.is_set():
                try:
                    available, _ = _winapi.PeekNamedPipe(handle, 0)
                except BrokenPipeError:
                    yield b""
                    return
                if available:
                    chunk = os.read(fd, min(available, limit))
                    yield chunk
                    if not chunk:
                        return
                else:
                    stopped.wait(0.05)
            return
    elif stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode) or stat.S_ISCHR(mode):
        import selectors

        with selectors.DefaultSelector() as selector:
            try:
                selector.register(fd, selectors.EVENT_READ)
            except OSError:
                pass
            else:
                while not stopped.is_set():
                    if selector.select(0.05):
                        chunk = os.read(fd, limit)
                        yield chunk
                        if not chunk:
                            return
                return

    while not stopped.is_set():
        chunk = os.read(fd, limit)
        yield chunk
        if not chunk:
            return


@asynccontextmanager
async def _cancellable_process_stdin(
    stdin: anyio.AsyncFile[str] | None,
) -> AsyncIterator[Any]:
    """Provide a cancellable line stream for process stdin without hanging Windows exit.

    `mcp.server.stdio.stdio_server` wraps `sys.stdin` with `anyio.wrap_file()`, whose
    `readline()` runs on a non-daemon AnyIO worker thread with `abandon_on_cancel=False`.
    If the daemon disconnects while stdin remains open, unwinding `stdio_server` blocks
    indefinitely waiting for stdin EOF. Reading a duplicated descriptor on a dedicated
    daemon thread feeding an AnyIO memory stream lets cancellation unwind immediately
    without touching the descriptor under an active Windows UCRT `_read` lock.
    """
    if stdin is not None or stdio_server is not _SDK_STDIO_SERVER:
        yield stdin
        return
    fd = _stdin_fileno()
    if fd is None:
        yield None
        return
    try:
        wire_fd = os.dup(fd)
    except OSError:
        yield None
        return

    send_stream, recv_stream = anyio.create_memory_object_stream[str](64)
    stop_event = threading.Event()

    async with anyio.from_thread.BlockingPortal() as portal:

        def _reader() -> None:
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            buf = ""
            try:
                for chunk in _stdin_chunks(wire_fd, stop_event):
                    if not chunk:
                        tail = decoder.decode(b"", final=True)
                        buf += tail
                        if buf:
                            with suppress(Exception):
                                portal.call(send_stream.send, buf)
                        break
                    buf += decoder.decode(chunk, final=False)
                    while True:
                        nl = buf.find("\n")
                        if nl == -1:
                            break
                        line = buf[: nl + 1]
                        buf = buf[nl + 1 :]
                        if line.endswith("\r\n"):
                            line = line[:-2] + "\n"
                        try:
                            portal.call(send_stream.send, line)
                        except Exception:
                            return
            except OSError:
                pass  # Disconnected or invalid process input.
            finally:
                with suppress(Exception):
                    portal.call(send_stream.aclose)
                with suppress(OSError):
                    os.close(wire_fd)

        thread = threading.Thread(
            target=_reader,
            name="eprjphys-mcp-stdio-stdin",
            daemon=True,
        )
        try:
            thread.start()
        except BaseException:
            os.close(wire_fd)
            raise
        try:
            yield recv_stream
        finally:
            stop_event.set()
            with anyio.CancelScope(shield=True):
                await recv_stream.aclose()
                await portal.stop(cancel_remaining=True)

_CLIENT_RELATIVE_PATH_KEYS: frozenset[str] = frozenset(
    {
        "after_board_path",
        "base_board",
        "base_board_path",
        "base_repo_root",
        "before_board_path",
        "board_path",
        "carrier_path",
        "design_path",
        "dsn_input_path",
        "dsn_output_path",
        "dst_path",
        "gateway_export",
        "input_path",
        "intent_path",
        "log_path",
        "manifest_path",
        "netlist_path",
        "obj_path",
        "out_csv",
        "out_dir",
        "out_html",
        "out_markdown",
        "out_md",
        "out_path",
        "output_html",
        "output_path",
        "output_yaml",
        "plan_path",
        "reference_json",
        "repo_root",
        "ses_input_path",
        "src_path",
    }
)


def _anchor_client_relative_paths(msg: JSONRPCRequest, client_cwd: Path) -> JSONRPCRequest:
    """Anchor relative file/dir arguments in `tools/call` to the stdio client's `cwd`."""
    if msg.method != "tools/call" or not isinstance(msg.params, Mapping):
        return msg
    outer = msg.params.get("arguments")
    if not isinstance(outer, Mapping):
        return msg
    name = msg.params.get("name")
    via = isinstance(name, str) and name in DISPATCH_NAMES
    raw_args = outer.get("arguments") if via else outer
    if not isinstance(raw_args, Mapping):
        return msg

    def anchor(value: Any) -> Any:
        if not isinstance(value, str) or not value.strip():
            return value
        candidate = Path(value.strip())
        if candidate.is_absolute():
            return value
        # Do not resolve or normalize '..': the output policy must still see it.
        anchored = client_cwd / candidate
        if not anchored.is_absolute():
            raise ValueError("Drive-relative paths must use the client's current drive.")
        return str(anchored)

    updated_args = dict(raw_args)
    for key in _CLIENT_RELATIVE_PATH_KEYS.intersection(raw_args):
        updated_args[key] = anchor(raw_args[key])
    # Intent import uses a list of file names; "output" in design objects is a net.
    if isinstance(raw_args.get("inputs"), list):
        updated_args["inputs"] = [anchor(value) for value in raw_args["inputs"]]
        if "output" in raw_args:
            updated_args["output"] = anchor(raw_args["output"])
    config = raw_args.get("config")
    if isinstance(config, Mapping) and "intent_path" in config:
        updated_args["config"] = {**config, "intent_path": anchor(config["intent_path"])}
    # VCS diff accepts either saved boards or commit/branch/tag names.
    if "base" in raw_args and "head" in raw_args:
        for key in ("base", "head"):
            value = raw_args[key]
            if isinstance(value, str) and value.strip():
                candidate = Path(anchor(value))
                if candidate.is_file() or candidate.suffix.lower() in {".epro2", ".eprj", ".eprj3"}:
                    updated_args[key] = str(candidate)
                elif not raw_args.get("repo_root"):
                    # Unqualified VCS refs default to the caller's repository.
                    updated_args["repo_root"] = str(client_cwd)
    if updated_args == raw_args:
        return msg
    new_params = dict(msg.params)
    new_params["arguments"] = {**outer, "arguments": updated_args} if via else updated_args
    from mcp_types import JSONRPCRequest

    return JSONRPCRequest(jsonrpc="2.0", id=msg.id, method=msg.method, params=new_params)


async def _post_lifecycle(
    client: httpx2.AsyncClient,
    base_url: str,
    action: str,
    *,
    client_id: str,
    instance_id: str | None = None,
    timeout_s: float = 5.0,
) -> None:
    """Confirm registration and heartbeats against the pinned instance. Cleanup is best-effort."""
    url = f"{base_url}/api/v1/lifecycle/{action}"
    req_headers = {"X-EprjPhys-Client-Id": client_id}
    if instance_id is not None:
        req_headers["X-EprjPhys-Instance-Id"] = instance_id
    try:
        response = await client.post(
            url,
            json={"kind": "mcp"},
            headers=req_headers,
            timeout=timeout_s,
        )
        if action in {"register", "heartbeat"}:
            response.raise_for_status()
            data = response.json()
            if (
                not isinstance(data, dict)
                or data.get("ok") is not True
                or data.get("instance_id") != instance_id
                or data.get("lifecycle_state") != "READY"
            ):
                raise ValueError("Daemon instance changed or is draining.")
    except (httpx2.HTTPError, ValueError) as exc:
        if action == "register":
            raise daemon.DaemonError(
                f"MCP registration failed at {url}: {exc}", code="MCP_REGISTRATION_FAILED"
            ) from exc
        if action == "heartbeat":
            raise daemon.DaemonError(
                f"MCP heartbeat failed at {url}: {exc}", code="MCP_HEARTBEAT_FAILED"
            ) from exc


async def _heartbeat_loop(
    client: httpx2.AsyncClient,
    base_url: str,
    client_id: str,
    instance_id: str,
    interval_s: float,
) -> None:
    while True:
        await anyio.sleep(interval_s)
        await _post_lifecycle(
            client,
            base_url,
            "heartbeat",
            client_id=client_id,
            instance_id=instance_id,
        )


def _extract_envelope_protocol_version(msg: Any) -> str | None:
    """Extract `_meta['io.modelcontextprotocol/protocolVersion']` or `protocolVersion` if set."""
    params = getattr(msg, "params", None)
    if not isinstance(params, Mapping):
        return None
    meta = params.get("_meta")
    if isinstance(meta, Mapping):
        ver = meta.get("io.modelcontextprotocol/protocolVersion") or meta.get("protocolVersion")
        if isinstance(ver, str) and ver.strip():
            return ver.strip()
    return None


async def run_stdio_tunnel_async(
    *,
    host: str = daemon.DEFAULT_DAEMON_HOST,
    port: int = daemon.DEFAULT_DAEMON_PORT,
    profile: str = STANDARD_PROFILE,
    dynamic_toolsets: bool | None = None,
    daemon_config: daemon.DaemonConfig | None = None,
    ensure_running: bool = True,
    expected_abi: str | None = None,
    drain_timeout_s: float = 10.0,
    heartbeat_interval_s: float = DEFAULT_HEARTBEAT_INTERVAL_S,
    stdin: anyio.AsyncFile[str] | None = None,
    stdout: anyio.AsyncFile[str] | None = None,
    extra_headers: Mapping[str, str] | None = None,
) -> int:
    """Run the bidirectional `stdio` <-> Streamable HTTP relay until `stdin` closes."""
    from mcp.shared.inbound import (
        MCP_METHOD_HEADER,
        MCP_NAME_HEADER,
        MCP_PROTOCOL_VERSION_HEADER,
        NAME_BEARING_METHODS,
        encode_header_value,
    )
    from mcp.shared.message import ClientMessageMetadata, SessionMessage
    from mcp_types import JSONRPCRequest, JSONRPCResponse, RequestId
    from mcp_types.jsonrpc import INTERNAL_ERROR, INVALID_PARAMS, ErrorData, JSONRPCError

    cfg = daemon_config if daemon_config is not None else daemon.DaemonConfig(host=host, port=port)
    if profile not in (STANDARD_PROFILE, PCB_PROBES_PROFILE):
        raise ValueError(f"Unknown MCP profile: {profile!r}")
    if profile == STANDARD_PROFILE:
        configured = cfg.boolean_option("--dynamic-toolsets")
        if dynamic_toolsets is None:
            dynamic_toolsets = configured
        elif dynamic_toolsets != configured:
            flags = ("--dynamic-toolsets",) if dynamic_toolsets else ("--dynamic-toolsets", "false")
            cfg = replace(cfg, extra_args=(*cfg.extra_args, *flags))
    dynamic_toolsets = resolve_dynamic(profile, dynamic_toolsets)
    cfg = replace(cfg, mcp_profile=profile)
    target_abi = expected_abi if expected_abi is not None else get_abi_fingerprint()
    if ensure_running:
        status = await anyio.to_thread.run_sync(
            lambda: daemon.ensure_daemon(
                cfg,
                expected_abi=expected_abi,
                check_abi=True,
                drain_timeout_s=drain_timeout_s,
                defer_if_busy=True,
            )
        )
    else:
        status = await anyio.to_thread.run_sync(daemon.status, cfg)
    await anyio.to_thread.run_sync(
        lambda: daemon.require_compatible(status, cfg, expected_abi=target_abi)
    )
    payload = status.payload or {}
    instance_id = str(payload["instance_id"])
    base_url = cfg.base_url
    if profile == PCB_PROBES_PROFILE:
        mcp_path = DEFAULT_PCB_PROBES_PATH
    elif dynamic_toolsets and payload.get("dynamic_toolsets_available") is True:
        mcp_path = DEFAULT_DYNAMIC_MCP_PATH
    elif not dynamic_toolsets and payload.get("static_toolsets_available") is True:
        mcp_path = DEFAULT_STATIC_MCP_PATH
    else:
        mcp_path = DEFAULT_MCP_PATH
    mcp_url = f"{base_url}{mcp_path}"
    tunnel_client_id = f"mcp-stdio-{secrets.token_hex(8)}"

    headers: dict[str, str] = {
        "X-EprjPhys-Client-Id": tunnel_client_id,
        "X-EprjPhys-Instance-Id": instance_id,
    }
    if extra_headers:
        reserved = {
            "host",
            "origin",
            "x-eprjphys-client-id",
            "x-eprjphys-instance-id",
            "mcp-session-id",
            "forwarded",
            "x-forwarded-for",
            "x-forwarded-host",
        }
        if any(k.strip().lower() in reserved for k in extra_headers):
            raise ValueError("Cannot override stdio tunnel source or session headers.")
        headers.update({str(k): str(v) for k, v in extra_headers.items()})

    timeout = httpx2.Timeout(
        DEFAULT_HTTP_CONNECT_TIMEOUT_S,
        read=DEFAULT_HTTP_SSE_READ_TIMEOUT_S,
    )

    negotiated_version: list[str | None] = [None]
    init_request_ids: set[RequestId] = set()
    pending_request_ids: set[RequestId] = set()
    relay_failure: Exception | None = None

    async with httpx2.AsyncClient(
        headers=headers,
        timeout=timeout,
        trust_env=False,
    ) as http_client:
        try:
            await _post_lifecycle(
                http_client,
                base_url,
                "register",
                client_id=tunnel_client_id,
                instance_id=instance_id,
            )
            client_cwd = Path.cwd()
            try:
                async with (
                    _cancellable_process_stdin(stdin) as tunnel_stdin,
                    stdio_server(stdin=tunnel_stdin, stdout=stdout) as (
                        stdio_read,
                        stdio_write,
                    ),
                    stdio_read,
                    stdio_write,
                ):
                    try:
                        async with (
                            streamable_http_client(
                                mcp_url,
                                http_client=http_client,
                                terminate_on_close=True,
                            ) as (http_read, http_write),
                            http_read,
                            http_write,
                            anyio.create_task_group() as tg,
                        ):
                            if heartbeat_interval_s > 0:
                                tg.start_soon(
                                    _heartbeat_loop,
                                    http_client,
                                    base_url,
                                    tunnel_client_id,
                                    instance_id,
                                    heartbeat_interval_s,
                                )

                            async def _forward_stdio_to_http() -> None:
                                agent = None
                                try:
                                    async for item in stdio_read:
                                        if isinstance(item, Exception):
                                            continue
                                        rpc_msg = item.message
                                        if isinstance(rpc_msg, JSONRPCRequest):
                                            try:
                                                info = validate_client_info(
                                                    rpc_msg.method, rpc_msg.params
                                                )
                                                if info is not None:
                                                    if agent is not None and agent != info:
                                                        raise ValueError(
                                                            "MCP clientInfo changed during "
                                                            "this stdio session."
                                                        )
                                                    agent = info
                                                rpc_msg = _anchor_client_relative_paths(
                                                    rpc_msg, client_cwd
                                                )
                                            except ValueError as exc:
                                                error = ErrorData(
                                                    code=INVALID_PARAMS, message=str(exc)
                                                )
                                                await stdio_write.send(
                                                    SessionMessage(
                                                        JSONRPCError(
                                                            jsonrpc="2.0",
                                                            id=rpc_msg.id,
                                                            error=error,
                                                        )
                                                    )
                                                )
                                                continue
                                        if (
                                            isinstance(rpc_msg, JSONRPCRequest)
                                            and rpc_msg.method == "initialize"
                                        ):
                                            init_request_ids.add(rpc_msg.id)
                                            outbound = SessionMessage(rpc_msg)
                                        else:
                                            ver = (
                                                negotiated_version[0]
                                                or _extract_envelope_protocol_version(rpc_msg)
                                            )
                                            if ver:
                                                req_headers = {MCP_PROTOCOL_VERSION_HEADER: ver}
                                                if isinstance(rpc_msg, JSONRPCRequest):
                                                    req_headers[MCP_METHOD_HEADER] = rpc_msg.method
                                                    key = NAME_BEARING_METHODS.get(rpc_msg.method)
                                                    if key and isinstance(
                                                        rpc_msg.params, Mapping
                                                    ):
                                                        name = rpc_msg.params.get(key)
                                                        if isinstance(name, str):
                                                            req_headers[MCP_NAME_HEADER] = (
                                                                encode_header_value(name)
                                                            )
                                                meta = ClientMessageMetadata(headers=req_headers)
                                                outbound = SessionMessage(rpc_msg, metadata=meta)
                                            else:
                                                outbound = SessionMessage(rpc_msg)
                                        if isinstance(rpc_msg, JSONRPCRequest):
                                            pending_request_ids.add(rpc_msg.id)
                                        await http_write.send(outbound)
                                except (anyio.ClosedResourceError, anyio.BrokenResourceError):
                                    pass
                                finally:
                                    tg.cancel_scope.cancel()

                            async def _forward_http_to_stdio() -> None:
                                nonlocal relay_failure
                                try:
                                    async for item in http_read:
                                        if isinstance(item, Exception):
                                            raise item
                                        rpc_msg = item.message
                                        if isinstance(rpc_msg, (JSONRPCResponse, JSONRPCError)):
                                            pending_request_ids.discard(rpc_msg.id)
                                        if (
                                            isinstance(rpc_msg, JSONRPCResponse)
                                            and rpc_msg.id in init_request_ids
                                        ):
                                            init_request_ids.discard(rpc_msg.id)
                                            if isinstance(rpc_msg.result, Mapping):
                                                proto = rpc_msg.result.get("protocolVersion")
                                                if isinstance(proto, str) and proto.strip():
                                                    negotiated_version[0] = proto.strip()
                                        await stdio_write.send(SessionMessage(rpc_msg))
                                    if not tg.cancel_scope.cancel_called:
                                        relay_failure = EOFError(
                                            "Daemon closed the MCP HTTP stream."
                                        )
                                except Exception as exc:
                                    # Surface transport failures after AnyIO has unwound the group
                                    # and released the lease. JSON-RPC errors above remain messages.
                                    if not tg.cancel_scope.cancel_called:
                                        relay_failure = exc
                                finally:
                                    tg.cancel_scope.cancel()

                            tg.start_soon(_forward_stdio_to_http)
                            tg.start_soon(_forward_http_to_stdio)
                    except Exception as exc:
                        if relay_failure is None:
                            relay_failure = _unwrap_relay_error(exc) or exc

                    if relay_failure is not None:
                        if pending_request_ids:
                            err_msg = (
                                f"MCP HTTP relay failed at {mcp_url} "
                                f"({type(relay_failure).__name__}). "
                                "Check daemon status and reconnect."
                            )
                            with anyio.CancelScope(shield=True), anyio.move_on_after(1.0):
                                for req_id in list(pending_request_ids):
                                    try:
                                        await stdio_write.send(
                                            SessionMessage(
                                                JSONRPCError(
                                                    jsonrpc="2.0",
                                                    id=req_id,
                                                    error=ErrorData(
                                                        code=INTERNAL_ERROR,
                                                        message=err_msg,
                                                    ),
                                                )
                                            )
                                        )
                                    except (
                                        anyio.ClosedResourceError,
                                        anyio.BrokenResourceError,
                                        OSError,
                                    ):
                                        break
                                with suppress(Exception):
                                    await stdio_write.aclose()
                                await anyio.sleep(0.05)
                        raise _RelayShutdownError() from relay_failure
            except _RelayShutdownError:
                pass
        finally:
            if not isinstance(relay_failure, httpx2.ConnectError) and not isinstance(
                getattr(relay_failure, "__cause__", None), httpx2.ConnectError
            ):
                with anyio.CancelScope(shield=True):
                    await _post_lifecycle(
                        http_client,
                        base_url,
                        "release",
                        client_id=tunnel_client_id,
                        timeout_s=2.0 if relay_failure is not None else 5.0,
                    )

    if relay_failure is not None:
        raise daemon.DaemonError(
            f"MCP HTTP relay failed at {mcp_url} ({type(relay_failure).__name__}). "
            "Check daemon status and reconnect.",
            code="MCP_HTTP_RELAY_FAILED",
        ) from relay_failure
    return 0


def run_stdio_tunnel(
    *,
    host: str = daemon.DEFAULT_DAEMON_HOST,
    port: int = daemon.DEFAULT_DAEMON_PORT,
    profile: str = STANDARD_PROFILE,
    dynamic_toolsets: bool | None = None,
    daemon_config: daemon.DaemonConfig | None = None,
    ensure_running: bool = True,
    expected_abi: str | None = None,
    drain_timeout_s: float = 10.0,
    heartbeat_interval_s: float = DEFAULT_HEARTBEAT_INTERVAL_S,
) -> int:
    """Synchronous CLI entrypoint running `run_stdio_tunnel_async` under AnyIO."""
    return anyio.run(
        lambda: run_stdio_tunnel_async(
            host=host,
            port=port,
            profile=profile,
            dynamic_toolsets=dynamic_toolsets,
            daemon_config=daemon_config,
            ensure_running=ensure_running,
            expected_abi=expected_abi,
            drain_timeout_s=drain_timeout_s,
            heartbeat_interval_s=heartbeat_interval_s,
        )
    )


__all__ = [
    "DEFAULT_HEARTBEAT_INTERVAL_S",
    "run_stdio_tunnel",
    "run_stdio_tunnel_async",
]
