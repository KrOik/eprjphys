"""CLI execution policy and verified loopback MCP transport."""

from __future__ import annotations

import argparse
import contextlib
import json
import secrets
import sys
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import anyio
import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from eprjphys.core.envelope import unpack_envelope
from eprjphys.core.payload import dumps_canonical, normalize_path_str, sanitize_error_text
from eprjphys.mcp.routers import ALL_DOMAIN_ROUTERS
from eprjphys.mcp.session_binding import SESSION_HEADER
from eprjphys.mcp.toolsets import DYNAMIC_DISCOVERY_TOOL_NAMES, KIT_TOOLS_NAME
from eprjphys.server import daemon
from eprjphys.server.build_info import get_abi_fingerprint


def add_engine_args(parser: argparse.ArgumentParser, *, live: bool = False) -> None:
    auto = (
        "Auto uses the daemon for live panels, handles and jobs, and runs file/repo tasks locally."
        if live
        else "Auto tries the shared daemon and warns before running locally if unavailable."
    )
    parser.add_argument(
        "--engine",
        choices=("auto", "local", "daemon"),
        default="auto",
        help=f"{auto} Explicit --host or --port requires the daemon.",
    )
    parser.add_argument(
        "--host", help=f"Loopback daemon host (default {daemon.DEFAULT_DAEMON_HOST})."
    )
    parser.add_argument(
        "--port", type=int, help=f"Loopback daemon port (default {daemon.DEFAULT_DAEMON_PORT})."
    )


def engine_target(
    args: argparse.Namespace | None,
    *,
    live_required: bool = False,
    prefer_local: bool = False,
) -> tuple[daemon.DaemonConfig | None, bool]:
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
    host, port = daemon.validate_loopback_endpoint(
        daemon.DEFAULT_DAEMON_HOST if host is None else host,
        daemon.DEFAULT_DAEMON_PORT if port is None else port,
    )
    return daemon.DaemonConfig(host=host, port=port, status_timeout_s=2.0), allow_fallback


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
                "error": sanitize_error_text(text or "MCP returned no structured tool result."),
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


async def _call_via_daemon_http(
    cfg: daemon.DaemonConfig,
    instance: str,
    tool: str,
    arguments: dict[str, Any],
    dynamic_toolsets: bool,
) -> dict[str, Any]:
    headers = {
        "X-EprjPhys-Client-Id": "cli-" + uuid.uuid4().hex,
        "X-EprjPhys-Instance-Id": instance,
        SESSION_HEADER: secrets.token_hex(32),
    }
    async with httpx2.AsyncClient(
        headers=headers,
        timeout=httpx2.Timeout(10.0, read=180.0),
        trust_env=False,
    ) as client:
        lifecycle = cfg.base_url + "/api/v1/lifecycle/"
        registration = await client.post(lifecycle + "register", json={"kind": "cli"}, timeout=10)
        try:
            registration.raise_for_status()
            lease = unpack_envelope(registration.json())
            if lease.get("ok") is not True or lease.get("instance_id") != instance:
                raise RuntimeError("Daemon instance changed during registration.")
            async with (
                streamable_http_client(
                    cfg.base_url + "/mcp",
                    http_client=client,
                    terminate_on_close=True,
                ) as (read_stream, write_stream),
                ClientSession(read_stream, write_stream, validate_tool_results=True) as session,
            ):
                await session.initialize()
                # Enable before dispatch. Retrying a failed business call could replay a write.
                if dynamic_toolsets and tool not in DYNAMIC_DISCOVERY_TOOL_NAMES:
                    target = next(
                        (
                            reg
                            for router in ALL_DOMAIN_ROUTERS
                            for reg in router.tools
                            if reg.name == tool
                        ),
                        None,
                    )
                    if target is None:
                        raise ValueError(f"Unknown CLI tool: {tool}")
                    toolset = target.meta.toolset
                    enabled = tool_payload(
                        await session.call_tool(
                            KIT_TOOLS_NAME,
                            {"action": "enable", "toolsets": [toolset]},
                        )
                    )
                    if enabled.get("ok") is False:
                        return enabled
                    if toolset not in (enabled.get("enabled_toolsets") or []):
                        raise RuntimeError(f"Daemon did not enable toolset {toolset!r}.")
                data = tool_payload(await session.call_tool(tool, arguments))
                if data.get("ok") is False or data.get("truncated") is not True:
                    return data
                uri = data.get("resource_uri") or data.get("artifact_uri")
                if not uri:
                    raise ValueError("Truncated MCP result has no artifact URI.")
                response = await session.read_resource(str(uri))
                text = getattr(response.contents[0], "text", "") if response.contents else ""
                if not text or not isinstance(full := json.loads(text), dict):
                    raise ValueError("MCP artifact did not contain a JSON object.")
                return full
        finally:
            with contextlib.suppress(Exception):
                await client.post(lifecycle + "release", json={"kind": "cli"}, timeout=5)


def _reason(exc: Exception) -> str:
    while isinstance(exc, ExceptionGroup):
        exc = exc.exceptions[0]
    return sanitize_error_text(str(exc) or type(exc).__name__)


def run_daemon(
    cfg: daemon.DaemonConfig,
    tool: str,
    arguments: dict[str, Any],
    *,
    fallback: Callable[[], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Allow automatic local execution only before a tool can possibly be dispatched."""
    try:
        status = daemon.status(cfg)
        if status.state == "offline":
            raise daemon.DaemonError(status.error or "Daemon is offline.", code="BRIDGE_OFFLINE")
        daemon.require_compatible(status, cfg, expected_abi=get_abi_fingerprint(), check_mcp=False)
        payload = status.payload or {}
        if not payload.get("mcp_enabled") or payload.get("protocol_version") != 1:
            raise daemon.DaemonError("Daemon requires MCP and lifecycle protocol 1.")
        instance = payload["instance_id"]
    except (daemon.DaemonError, OSError) as exc:
        reason = f"Daemon {cfg.base_url} unavailable. {_reason(exc)}"
        if fallback is not None:
            print(f"{reason} Running locally (--engine auto).", file=sys.stderr)
            return fallback()
        return {
            "ok": False,
            "error_code": getattr(exc, "code", "BRIDGE_OFFLINE"),
            "error": f"{reason} Check daemon status with --host {cfg.host} --port {cfg.port}.",
        }
    try:
        return anyio.run(
            _call_via_daemon_http,
            cfg,
            instance,
            tool,
            arguments,
            payload.get("dynamic_toolsets") is True,
        )
    except Exception as exc:
        return {
            "ok": False,
            "error_code": "MCP_REQUEST_FAILED",
            "retry_safe": False,
            "error": f"{tool} via {cfg.base_url} failed. {_reason(exc)} "
            "Check daemon and workspace state before retrying.",
        }


def validate_distinct_outputs(inputs: list[Path], outputs: list[Path]) -> None:
    """Block symlink and hardlink aliases before starting analysis or writing files."""
    seen = [p.resolve() for p in inputs]
    for path in outputs:
        resolved = path.resolve()
        if resolved in seen or (
            resolved.exists() and any(p.exists() and resolved.samefile(p) for p in seen)
        ):
            raise ValueError("Outputs must be distinct from inputs and each other.")
        seen.append(resolved)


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
            dumps_canonical(data, pretty=pretty) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        data["out_json"] = normalize_path_str(out)
    return data
