"""SDK-native `stdio` <-> Streamable HTTP MCP v2 bridge with daemon ABI handshake.

Zero tool-schema duplication (~150 lines):
1. Calls `daemon.ensure_daemon(..., expected_abi=get_abi_fingerprint())` to start or
   gracefully rollover stale background daemons.
2. Registers a `/api/v1/lifecycle/register` (`kind="mcp"`) lease with a 15s background
   heartbeat task and releases it cleanly on `stdin` EOF or exit.
3. Relays all JSON-RPC requests, responses, and server/client notifications
   (`notifications/progress`, `notifications/cancelled`, `notifications/tools/list_changed`)
   bidirectionally between `mcp.server.stdio.stdio_server` and
   `mcp.client.streamable_http.streamable_http_client`.
"""

import contextlib
import secrets
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import anyio
import httpx2
from mcp.client.streamable_http import streamable_http_client
from mcp.server.stdio import stdio_server
from mcp.shared.inbound import (
    MCP_METHOD_HEADER,
    MCP_NAME_HEADER,
    MCP_PROTOCOL_VERSION_HEADER,
    NAME_BEARING_METHODS,
    encode_header_value,
)
from mcp.shared.message import ClientMessageMetadata, SessionMessage
from mcp_types import JSONRPCRequest, JSONRPCResponse, RequestId

from eprjphys.mcp.asgi_host import (
    DEFAULT_DYNAMIC_MCP_PATH,
    DEFAULT_MCP_PATH,
    DEFAULT_PCB_PROBES_PATH,
)
from eprjphys.mcp.context import PCB_PROBES_PROFILE, STANDARD_PROFILE
from eprjphys.server import daemon
from eprjphys.server.build_info import get_abi_fingerprint

DEFAULT_HEARTBEAT_INTERVAL_S: float = 15.0
DEFAULT_HTTP_CONNECT_TIMEOUT_S: float = 30.0
DEFAULT_HTTP_SSE_READ_TIMEOUT_S: float = 300.0

_CLIENT_RELATIVE_PATH_KEYS: frozenset[str] = frozenset(
    {
        "after_board_path",
        "base_board_path",
        "before_board_path",
        "board_path",
        "carrier_path",
        "input_path",
        "intent_path",
        "log_path",
        "manifest_path",
        "out_dir",
        "out_path",
        "output_html",
        "output_path",
        "output_yaml",
        "plan_path",
        "reference_json",
        "repo_root",
    }
)


def _anchor_client_relative_paths(msg: JSONRPCRequest, client_cwd: Path) -> JSONRPCRequest:
    """Anchor relative file/dir arguments in `tools/call` to the stdio client's `cwd`."""
    if msg.method != "tools/call" or not isinstance(msg.params, Mapping):
        return msg
    raw_args = msg.params.get("arguments")
    if not isinstance(raw_args, Mapping):
        return msg
    updated_args: dict[str, Any] | None = None
    for key, val in raw_args.items():
        if key in _CLIENT_RELATIVE_PATH_KEYS and isinstance(val, str) and val.strip():
            cand = Path(val.strip())
            if not cand.is_absolute() and ".." not in cand.parts:
                if updated_args is None:
                    updated_args = dict(raw_args)
                updated_args[key] = str(client_cwd / cand)
    if updated_args is None:
        return msg
    new_params = dict(msg.params)
    new_params["arguments"] = updated_args
    return JSONRPCRequest(jsonrpc="2.0", id=msg.id, method=msg.method, params=new_params)


async def _post_lifecycle(
    client: httpx2.AsyncClient,
    base_url: str,
    action: str,
    *,
    client_id: str,
) -> None:
    """Best-effort lifecycle register/heartbeat/release against the loopback daemon."""
    url = f"{base_url}/api/v1/lifecycle/{action}"
    with contextlib.suppress(Exception):
        await client.post(
            url,
            json={"kind": "mcp"},
            headers={"X-EprjPhys-Client-Id": client_id},
            timeout=5.0,
        )


async def _heartbeat_loop(
    client: httpx2.AsyncClient,
    base_url: str,
    client_id: str,
    interval_s: float,
) -> None:
    while True:
        await anyio.sleep(interval_s)
        await _post_lifecycle(client, base_url, "heartbeat", client_id=client_id)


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
    dynamic_toolsets: bool = False,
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
    cfg = daemon_config if daemon_config is not None else daemon.DaemonConfig(host=host, port=port)
    if ensure_running:
        target_abi = expected_abi if expected_abi is not None else get_abi_fingerprint()
        await anyio.to_thread.run_sync(
            lambda: daemon.ensure_daemon(
                cfg,
                expected_abi=target_abi,
                check_abi=True,
                drain_timeout_s=drain_timeout_s,
            )
        )

    base_url = cfg.base_url
    if profile == PCB_PROBES_PROFILE:
        mcp_path = DEFAULT_PCB_PROBES_PATH
    elif dynamic_toolsets:
        mcp_path = DEFAULT_DYNAMIC_MCP_PATH
    else:
        mcp_path = DEFAULT_MCP_PATH
    mcp_url = f"{base_url}{mcp_path}"
    tunnel_client_id = f"mcp-stdio-{secrets.token_hex(8)}"

    headers: dict[str, str] = {"X-EprjPhys-Client-Id": tunnel_client_id}
    if extra_headers:
        headers.update({str(k): str(v) for k, v in extra_headers.items()})

    timeout = httpx2.Timeout(
        DEFAULT_HTTP_CONNECT_TIMEOUT_S,
        read=DEFAULT_HTTP_SSE_READ_TIMEOUT_S,
    )

    negotiated_version: list[str | None] = [None]
    init_request_ids: set[RequestId] = set()

    async with httpx2.AsyncClient(
        headers=headers,
        timeout=timeout,
        trust_env=False,
    ) as http_client:
        await _post_lifecycle(http_client, base_url, "register", client_id=tunnel_client_id)
        try:
            client_cwd = Path.cwd()
            async with (
                stdio_server(stdin=stdin, stdout=stdout) as (stdio_read, stdio_write),
                streamable_http_client(
                    mcp_url,
                    http_client=http_client,
                    terminate_on_close=True,
                ) as (http_read, http_write),
                stdio_read,
                stdio_write,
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
                        heartbeat_interval_s,
                    )

                async def _forward_stdio_to_http() -> None:
                    try:
                        async for item in stdio_read:
                            if isinstance(item, Exception):
                                continue
                            rpc_msg = item.message
                            if isinstance(rpc_msg, JSONRPCRequest):
                                rpc_msg = _anchor_client_relative_paths(rpc_msg, client_cwd)
                            if (
                                isinstance(rpc_msg, JSONRPCRequest)
                                and rpc_msg.method == "initialize"
                            ):
                                init_request_ids.add(rpc_msg.id)
                                outbound = SessionMessage(rpc_msg)
                            else:
                                ver = negotiated_version[0] or _extract_envelope_protocol_version(
                                    rpc_msg
                                )
                                if ver:
                                    headers = {MCP_PROTOCOL_VERSION_HEADER: ver}
                                    if isinstance(rpc_msg, JSONRPCRequest):
                                        headers[MCP_METHOD_HEADER] = rpc_msg.method
                                        key = NAME_BEARING_METHODS.get(rpc_msg.method)
                                        if key and isinstance(rpc_msg.params, Mapping):
                                            name = rpc_msg.params.get(key)
                                            if isinstance(name, str):
                                                headers[MCP_NAME_HEADER] = encode_header_value(name)
                                    meta = ClientMessageMetadata(headers=headers)
                                    outbound = SessionMessage(rpc_msg, metadata=meta)
                                else:
                                    outbound = SessionMessage(rpc_msg)
                            await http_write.send(outbound)
                    except (anyio.ClosedResourceError, anyio.BrokenResourceError):
                        pass
                    finally:
                        tg.cancel_scope.cancel()

                async def _forward_http_to_stdio() -> None:
                    try:
                        async for item in http_read:
                            if isinstance(item, Exception):
                                continue
                            rpc_msg = item.message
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
                    except (anyio.ClosedResourceError, anyio.BrokenResourceError):
                        pass
                    finally:
                        tg.cancel_scope.cancel()

                tg.start_soon(_forward_stdio_to_http)
                tg.start_soon(_forward_http_to_stdio)
        finally:
            with anyio.CancelScope(shield=True):
                await _post_lifecycle(
                    http_client,
                    base_url,
                    "release",
                    client_id=tunnel_client_id,
                )

    return 0


def run_stdio_tunnel(
    *,
    host: str = daemon.DEFAULT_DAEMON_HOST,
    port: int = daemon.DEFAULT_DAEMON_PORT,
    profile: str = STANDARD_PROFILE,
    dynamic_toolsets: bool = False,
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
