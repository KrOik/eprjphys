"""SDK-native `stdio` <-> Streamable HTTP MCP v2 bridge with daemon ABI handshake.

Transport flow:
1. Calls `daemon.ensure_daemon(..., expected_abi=get_abi_fingerprint())` to start or
   reuse a compatible background daemon without restarting shared services.
2. Registers a `/api/v1/lifecycle/register` (`kind="mcp"`) lease with a 15s background
   heartbeat task and releases it cleanly on `stdin` EOF or exit.
3. Relays all JSON-RPC requests, responses, and server/client notifications
   (`notifications/progress`, `notifications/cancelled`, `notifications/tools/list_changed`)
   bidirectionally between `mcp.server.stdio.stdio_server` and
   `mcp.client.streamable_http.streamable_http_client`.
"""

import secrets
from collections.abc import Mapping
from dataclasses import replace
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
from mcp_types.jsonrpc import INVALID_PARAMS, ErrorData, JSONRPCError

from eprjphys.mcp.arguments import resolve_dynamic
from eprjphys.mcp.asgi_host import (
    DEFAULT_DYNAMIC_MCP_PATH,
    DEFAULT_MCP_PATH,
    DEFAULT_PCB_PROBES_PATH,
    DEFAULT_STATIC_MCP_PATH,
    validate_client_info,
)
from eprjphys.mcp.context import PCB_PROBES_PROFILE, STANDARD_PROFILE
from eprjphys.mcp.session_binding import SESSION_HEADER
from eprjphys.server import daemon
from eprjphys.server.build_info import get_abi_fingerprint

DEFAULT_HEARTBEAT_INTERVAL_S: float = 15.0
DEFAULT_HTTP_CONNECT_TIMEOUT_S: float = 30.0
DEFAULT_HTTP_SSE_READ_TIMEOUT_S: float = 300.0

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
    raw_args = msg.params.get("arguments")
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
    new_params["arguments"] = updated_args
    return JSONRPCRequest(jsonrpc="2.0", id=msg.id, method=msg.method, params=new_params)


async def _post_lifecycle(
    client: httpx2.AsyncClient,
    base_url: str,
    action: str,
    *,
    client_id: str,
    instance_id: str | None = None,
) -> None:
    """Confirm registration against the probed instance. Cleanup is best-effort."""
    url = f"{base_url}/api/v1/lifecycle/{action}"
    try:
        response = await client.post(
            url,
            json={"kind": "mcp"},
            headers={"X-EprjPhys-Client-Id": client_id},
            timeout=5.0,
        )
        if action == "register":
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
                expected_abi=target_abi,
                check_abi=True,
                drain_timeout_s=drain_timeout_s,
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
        SESSION_HEADER: secrets.token_hex(32),
    }
    if extra_headers:
        reserved = {
            SESSION_HEADER.lower(),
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
                    agent = None
                    try:
                        async for item in stdio_read:
                            if isinstance(item, Exception):
                                continue
                            rpc_msg = item.message
                            if isinstance(rpc_msg, JSONRPCRequest):
                                try:
                                    info = validate_client_info(rpc_msg.method, rpc_msg.params)
                                    if info is not None:
                                        if agent is not None and agent != info:
                                            raise ValueError(
                                                "MCP clientInfo changed during this stdio session."
                                            )
                                        agent = info
                                    rpc_msg = _anchor_client_relative_paths(rpc_msg, client_cwd)
                                except ValueError as exc:
                                    error = ErrorData(code=INVALID_PARAMS, message=str(exc))
                                    await stdio_write.send(
                                        SessionMessage(
                                            JSONRPCError(jsonrpc="2.0", id=rpc_msg.id, error=error)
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
                    nonlocal relay_failure
                    try:
                        async for item in http_read:
                            if isinstance(item, Exception):
                                raise item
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
                        if not tg.cancel_scope.cancel_called:
                            relay_failure = EOFError("Daemon closed the MCP HTTP stream.")
                    except Exception as exc:
                        # Surface transport failures after AnyIO has unwound the group
                        # and released the lease. JSON-RPC errors above remain messages.
                        if not tg.cancel_scope.cancel_called:
                            relay_failure = exc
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
