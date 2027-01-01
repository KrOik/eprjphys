"""CLI execution policy and verified loopback MCP transport."""

from __future__ import annotations

import argparse
import contextlib
import importlib
import json
import sys
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from eprjphys.cli.common import (
    DEFAULT_DAEMON_HOST,
    DEFAULT_DAEMON_PORT,
    add_engine_args,
    validate_distinct_outputs,
)

DEFAULT_CLI_HEARTBEAT_INTERVAL_S: float = 15.0

_LAZY_ATTRS: dict[str, tuple[str, str | None]] = {
    "anyio": ("anyio", None),
    "httpx2": ("httpx2", None),
    "ClientSession": ("mcp", "ClientSession"),
    "streamable_http_client": ("mcp.client.streamable_http", "streamable_http_client"),
    "unpack_envelope": ("eprjphys.core.envelope", "unpack_envelope"),
    "dumps_canonical": ("eprjphys.core.payload", "dumps_canonical"),
    "normalize_path_str": ("eprjphys.core.payload", "normalize_path_str"),
    "sanitize_error_text": ("eprjphys.core.payload", "sanitize_error_text"),
    "daemon": ("eprjphys.server.daemon", None),
    "get_abi_fingerprint": ("eprjphys.server.build_info", "get_abi_fingerprint"),
}


def __getattr__(name: str) -> Any:
    target = _LAZY_ATTRS.get(name)
    if target is not None:
        module_name, attr_name = target
        mod = importlib.import_module(module_name)
        value = mod if attr_name is None else getattr(mod, attr_name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_ATTRS))


def _lazy(name: str) -> Any:
    if name in globals():
        return globals()[name]
    return __getattr__(name)


def engine_target(
    args: argparse.Namespace | None,
    *,
    live_required: bool = False,
    prefer_local: bool = False,
) -> tuple[Any | None, bool]:
    """Return the selected endpoint and whether local fallback is allowed before dispatch."""
    mode = getattr(args, "engine", "auto")
    host, port = getattr(args, "host", None), getattr(args, "port", None)
    explicit = host is not None or port is not None
    if mode == "local":
        if explicit:
            raise ValueError("--engine local conflicts with --host or --port.")
        if live_required:
            raise ValueError("This command or selector needs a live daemon. Use --engine daemon.")
        return None, False
    allow_fallback = mode == "auto" and not live_required and not explicit
    if allow_fallback and prefer_local:
        return None, False
    daemon_mod = _lazy("daemon")
    host, port = daemon_mod.validate_loopback_endpoint(
        DEFAULT_DAEMON_HOST if host is None else host,
        DEFAULT_DAEMON_PORT if port is None else port,
    )
    return daemon_mod.DaemonConfig(host=host, port=port, status_timeout_s=2.0), allow_fallback


def tool_payload(result: Any) -> dict[str, Any]:
    """Preserve structured MCP errors, including servers returning JSON in TextContent."""
    data = result.structured_content
    if not isinstance(data, Mapping):
        text = next((b.text for b in result.content if getattr(b, "text", "")), "")
        with contextlib.suppress(ValueError):
            data = json.loads(text)
        if not isinstance(data, Mapping):
            return {
                "ok": False,
                "error_code": "MCP_TOOL_ERROR" if result.is_error else "MCP_INVALID_RESULT",
                "error": _lazy("sanitize_error_text")(
                    text or "MCP returned no structured tool result."
                ),
            }
    payload = dict(data)
    if result.is_error:
        payload["ok"] = False
    if payload.get("ok") is False:
        message = str(payload.get("error") or payload.get("message") or "MCP tool failed")
        if "vault" in message.lower() or "VAULT" in str(payload.get("error_code", "")):
            message += (
                " Check the workspace and vault used to create this board or report. "
                "Use the owning daemon's --host and --port or the matching local vault."
            )
        payload["error"] = message
    return payload


async def _cli_heartbeat_loop(
    client: Any,
    lifecycle_url: str,
    interval_s: float,
) -> None:
    anyio_mod = _lazy("anyio")
    while True:
        await anyio_mod.sleep(interval_s)
        with contextlib.suppress(Exception):
            await client.post(lifecycle_url + "heartbeat", json={"kind": "cli"}, timeout=5)


async def _call_via_daemon_http(
    cfg: Any,
    instance: str,
    tool: str,
    arguments: dict[str, Any],
    *,
    heartbeat_interval_s: float | None = None,
) -> dict[str, Any]:
    anyio_mod = _lazy("anyio")
    httpx2_mod = _lazy("httpx2")
    client_session_cls = _lazy("ClientSession")
    streamable_client = _lazy("streamable_http_client")
    unpack = _lazy("unpack_envelope")
    interval_s = (
        DEFAULT_CLI_HEARTBEAT_INTERVAL_S
        if heartbeat_interval_s is None
        else heartbeat_interval_s
    )
    headers = {
        "X-EprjPhys-Client-Id": "cli-" + uuid.uuid4().hex,
        "X-EprjPhys-Instance-Id": instance,
    }
    async with httpx2_mod.AsyncClient(
        headers=headers,
        timeout=httpx2_mod.Timeout(10.0, read=180.0),
        trust_env=False,
    ) as client:
        lifecycle = cfg.base_url + "/api/v1/lifecycle/"
        try:
            registration = await client.post(
                lifecycle + "register", json={"kind": "cli"}, timeout=10
            )
            registration.raise_for_status()
            lease = unpack(registration.json())
            if lease.get("ok") is not True or lease.get("instance_id") != instance:
                raise RuntimeError("Daemon instance changed during registration.")
            async with anyio_mod.create_task_group() as tg:
                if interval_s > 0:
                    tg.start_soon(_cli_heartbeat_loop, client, lifecycle, interval_s)
                try:
                    async with (
                        streamable_client(
                            cfg.base_url + "/mcp/static",
                            http_client=client,
                            terminate_on_close=True,
                        ) as (read_stream, write_stream),
                        client_session_cls(
                            read_stream, write_stream, validate_tool_results=True
                        ) as session,
                    ):
                        await session.initialize()
                        # Dispatch the canonical command exactly once, including writes.
                        data = tool_payload(await session.call_tool(tool, arguments))
                        if data.get("ok") is False or data.get("truncated") is not True:
                            return data
                        uri = data.get("resource_uri") or data.get("artifact_uri")
                        if not uri:
                            raise ValueError("Truncated MCP result has no artifact URI.")
                        response = await session.read_resource(str(uri))
                        text = (
                            getattr(response.contents[0], "text", "") if response.contents else ""
                        )
                        if not text or not isinstance(full := json.loads(text), dict):
                            raise ValueError("MCP artifact did not contain a JSON object.")
                        return full
                finally:
                    tg.cancel_scope.cancel()
        finally:
            # Registration may have taken effect even if its response was lost.
            # Release only this invocation's unique lease, including on cancellation.
            with anyio_mod.move_on_after(5, shield=True), contextlib.suppress(Exception):
                await client.post(lifecycle + "release", json={"kind": "cli"}, timeout=5)


def _reason(exc: Exception) -> str:
    while isinstance(exc, ExceptionGroup):
        exc = exc.exceptions[0]
    return _lazy("sanitize_error_text")(str(exc) or type(exc).__name__)


def run_daemon(
    cfg: Any,
    tool: str,
    arguments: dict[str, Any],
    *,
    fallback: Callable[[], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Allow automatic local execution only before a tool can possibly be dispatched."""
    daemon_mod = _lazy("daemon")
    target_abi = _lazy("get_abi_fingerprint")()
    try:
        status = daemon_mod.status(cfg)
        if status.state == "offline":
            raise daemon_mod.DaemonError(
                status.error or "Daemon is offline.", code="BRIDGE_OFFLINE"
            )
        try:
            daemon_mod.require_compatible(
                status, cfg, expected_abi=target_abi, check_mcp=False
            )
        except daemon_mod.DaemonError as compat_exc:
            can_auto_switch = (
                compat_exc.code in {"DAEMON_ABI_MISMATCH", "DAEMON_DRAINING"}
                and hasattr(daemon_mod, "_engine_process")
                and daemon_mod._engine_process(status) is not None
                and not daemon_mod.is_running_daemon_newer(status)
            )
            if not can_auto_switch:
                raise
            rollover_cfg = daemon_mod.config_preserving_running_flags(cfg, status)
            status = daemon_mod.ensure_daemon(
                rollover_cfg,
                expected_abi=target_abi,
                drain_timeout_s=5.0,
                defer_if_busy=True,
            )
            daemon_mod.require_compatible(
                status, cfg, expected_abi=target_abi, check_mcp=False
            )
        payload = status.payload or {}
        if not payload.get("mcp_enabled") or payload.get("protocol_version") != 1:
            raise daemon_mod.DaemonError("Daemon requires MCP and lifecycle protocol 1.")
        instance = payload["instance_id"]
    except (daemon_mod.DaemonError, OSError) as exc:
        reason = f"Daemon {cfg.base_url} unavailable. {_reason(exc)}"
        if fallback is not None:
            print(f"{reason} Running locally (--engine auto).", file=sys.stderr)
            return fallback()
        err_out: dict[str, Any] = {
            "ok": False,
            "error_code": getattr(exc, "code", "BRIDGE_OFFLINE"),
            "error": f"{reason} Check daemon status with --host {cfg.host} --port {cfg.port}.",
        }
        details = getattr(exc, "details", None)
        if isinstance(details, dict) and details.get("deferred_rollover_scheduled"):
            err_out["deferred_rollover_scheduled"] = True
        return err_out
    try:
        return _lazy("anyio").run(
            _call_via_daemon_http,
            cfg,
            instance,
            tool,
            arguments,
        )
    except Exception as exc:
        return {
            "ok": False,
            "error_code": "MCP_REQUEST_FAILED",
            "retry_safe": False,
            "error": f"{tool} via {cfg.base_url} failed. {_reason(exc)} "
            "Check daemon and workspace state before retrying.",
        }


def run_shared(
    tool: str,
    local: Any,
    board: Any,
    *,
    cli_args: argparse.Namespace | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    out = kwargs.pop("out_json", None)
    pretty = kwargs.pop("pretty", False)
    if out:
        validate_distinct_outputs(
            [v for v in (board, *kwargs.values()) if isinstance(v, Path)],
            [Path(out)],
        )
    cfg, allow_fallback = engine_target(cli_args, prefer_local=board is None)

    def in_process() -> dict[str, Any]:
        return local(board, **kwargs)

    if cfg is None:
        data = in_process()
    else:
        arguments = {
            k: str(v.resolve()) if isinstance(v, Path) else v
            for k, v in kwargs.items()
            if v is not None and v != []
        }
        if "top_n" in arguments:
            arguments["limit"] = arguments.pop("top_n")
        if board is not None:
            arguments["board_path"] = str(Path(board).resolve())
        arguments["response_detail"] = "full"
        data = run_daemon(cfg, tool, arguments, fallback=in_process if allow_fallback else None)
        data.pop("board_ref", None)
    if out and data.get("ok") is not False:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            _lazy("dumps_canonical")(data, pretty=pretty) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        data["out_json"] = _lazy("normalize_path_str")(out)
    return data


__all__ = [
    "add_engine_args",
    "engine_target",
    "run_daemon",
    "run_shared",
    "tool_payload",
    "validate_distinct_outputs",
]
