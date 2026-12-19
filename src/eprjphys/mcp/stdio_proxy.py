"""Lightweight JSON-RPC 2.0 stdio proxy forwarding to the shared local daemon.

Key guarantees:
- Reads line-delimited JSON-RPC 2.0 requests from ``stdin`` and dispatches them
  concurrently on a bounded worker pool so slow ``tools/call`` requests never
  block ``ping`` or ``tools/list``.
- Auto-starts the local daemon via ``eprjphys.server.daemon.ensure_daemon`` when
  ``auto_start=True`` and NEVER stops or kills the daemon on ``stdin`` EOF.
- Enforces local raw-tool hiding/blocking when ``expose_raw=False`` (returns
  JSON-RPC ``-32602`` with ``data: {"executed": False, "forwarded": False}``
  without forwarding to the daemon, and filters raw tools out of ``tools/list``).
- Tracks ``forwarding_started`` precisely using ``http.client.HTTPConnection``:
  transport failures BEFORE forwarding begins report ``executed: False,
  forwarded: False``; failures AFTER forwarding starts warn of uncertain
  execution and never claim ``executed: False``.
"""

from __future__ import annotations

import http.client
import json
import os
import threading
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

import eprjphys.mcp.pad_probes as pad_probes
from eprjphys.mcp.stdio_framing import (
    ConcreteFraming,
    FramedMessage,
    FramingMode,
    default_stdin_stream,
    default_stdout_stream,
    dispatch_stdio_frames,
    write_stdio_frame,
)
from eprjphys.naming import PCB_MCP_PATH, resolve_mcp_alias
from eprjphys.server.daemon import (
    DEFAULT_DAEMON_HOST,
    DEFAULT_DAEMON_PORT,
    DaemonConfig,
    ensure_daemon,
)

JSONRPC_PARSE_ERROR: int = -32700
JSONRPC_INVALID_REQUEST: int = -32600
JSONRPC_INVALID_PARAMS: int = -32602
JSONRPC_SERVER_ERROR: int = -32000

DEFAULT_RAW_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "api_index",
        "api_search",
        "api_invoke",
        "eda_context",
        "eprjphys_api_index",
        "eprjphys_api_search",
        "eprjphys_api_invoke",
        "eprjphys_raw_solver_invoke",
        "eprjphys_raw_api_invoke",
        "eprjphys_unsafe_kernel",
        "eprjphys_unsafe_edaapi",
    }
)


@dataclass(frozen=True, slots=True)
class StdioProxyConfig:
    """Configuration for ``StdioMcpProxy``."""

    host: str = DEFAULT_DAEMON_HOST
    port: int = DEFAULT_DAEMON_PORT
    mcp_path: str = "/mcp"
    request_timeout_s: float = 135.0
    auto_start: bool = True
    expose_raw: bool = False
    raw_tool_names: frozenset[str] = DEFAULT_RAW_TOOL_NAMES
    max_workers: int = 16
    agent_instructions: str | None = None
    daemon_config: DaemonConfig | None = None
    framing: FramingMode = "auto"
    profile: str = "standard"

    def __post_init__(self) -> None:
        if self.profile not in {"standard", pad_probes.PROFILE}:
            raise ValueError("Unknown MCP profile.")

    def resolved_daemon_config(self) -> DaemonConfig:
        if self.daemon_config is not None:
            return self.daemon_config
        return DaemonConfig(host=self.host, port=self.port)


def _jsonrpc_error(
    req_id: Any,
    code: int,
    message: str,
    *,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    err: dict[str, Any] = {"code": int(code), "message": message}
    if data is not None:
        err["data"] = data
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": err,
    }


class StdioMcpProxy:
    """Non-blocking JSON-RPC 2.0 stdio-to-HTTP proxy for the shared EprjPhys daemon."""

    def __init__(
        self,
        config: StdioProxyConfig | None = None,
        *,
        host: str = DEFAULT_DAEMON_HOST,
        port: int = DEFAULT_DAEMON_PORT,
        auto_start: bool = True,
        expose_raw: bool = False,
        raw_tool_names: Iterable[str] | None = None,
        request_timeout_s: float = 135.0,
        max_workers: int = 16,
        agent_instructions: str | None = None,
        framing: FramingMode = "auto",
        profile: str = "standard",
        ensure_daemon_fn: Callable[[DaemonConfig], Any] | None = None,
    ) -> None:
        if config is not None:
            self._config = config
        else:
            raw_set = (
                frozenset(raw_tool_names) if raw_tool_names is not None else DEFAULT_RAW_TOOL_NAMES
            )
            self._config = StdioProxyConfig(
                host=host,
                port=port,
                request_timeout_s=request_timeout_s,
                auto_start=auto_start,
                expose_raw=expose_raw,
                raw_tool_names=raw_set,
                max_workers=max_workers,
                agent_instructions=agent_instructions,
                framing=framing,
                profile=profile,
            )
        self._lease_id = "mcp-" + uuid.uuid4().hex
        self._lease_done = threading.Event()
        self._lease_started = False
        self._lease_lock = threading.Lock()
        self._ensure_daemon_fn = ensure_daemon_fn if ensure_daemon_fn is not None else ensure_daemon
        self._write_lock = threading.Lock()

    @property
    def config(self) -> StdioProxyConfig:
        return self._config

    def handle_message(self, message: Any) -> dict[str, Any] | None:
        """Process one decoded JSON-RPC 2.0 message and return a response dict (or None)."""
        if not isinstance(message, dict):
            return _jsonrpc_error(
                None,
                JSONRPC_INVALID_REQUEST,
                "Invalid JSON-RPC request: expected JSON object.",
                data={"executed": False, "forwarded": False},
            )

        has_id = "id" in message
        req_id = message.get("id")
        method = message.get("method")
        if not isinstance(method, str) or not method.strip():
            if not has_id:
                return None
            return _jsonrpc_error(
                req_id,
                JSONRPC_INVALID_REQUEST,
                "Invalid JSON-RPC request: missing string 'method'.",
                data={"executed": False, "forwarded": False},
            )

        params = message.get("params")

        if self._config.profile == pad_probes.PROFILE and method == "tools/call":
            name = params.get("name") if isinstance(params, dict) else None
            args = params.get("arguments", {}) if isinstance(params, dict) else {}
            if not isinstance(name, str) or not isinstance(args, dict):
                if not has_id:
                    return None
                return _jsonrpc_error(
                    req_id, JSONRPC_INVALID_PARAMS, "Expected a tool name and argument object.",
                    data={"executed": False, "forwarded": False, "error_code": "INVALID_ARGUMENT"},
                )
            canonical, checked, _ = resolve_mcp_alias(name, args)
            if not pad_probes.profile_allows(canonical, checked):
                if not has_id:
                    return None
                return _jsonrpc_error(
                    req_id, JSONRPC_INVALID_PARAMS,
                    "Unavailable in the read-only pcb-probes profile.",
                    data={
                        "executed": False, "forwarded": False, "error_code": "PROFILE_RESTRICTED"
                    },
                )
            # The daemon may have been launched in another working directory.
            args = dict(args)
            for key in ("board_path", "after_board_path"):
                value = args.get(key)
                if isinstance(value, str) and value.strip():
                    try:
                        args[key] = str(Path(value).resolve())
                    except (ValueError, OSError, RuntimeError):
                        if not has_id:
                            return None
                        return _jsonrpc_error(
                            req_id, JSONRPC_INVALID_PARAMS, f"Cannot resolve {key} locally.",
                            data={"executed": False, "forwarded": False, "field": key},
                        )
            message = {**message, "params": {**params, "arguments": args}}

        # Local policy gate: block raw tools before any network/daemon contact.
        if not self._config.expose_raw and method == "tools/call":
            tool_name = params.get("name") if isinstance(params, dict) else None
            if isinstance(tool_name, str) and tool_name in self._config.raw_tool_names:
                if not has_id:
                    return None
                return _jsonrpc_error(
                    req_id,
                    JSONRPC_INVALID_PARAMS,
                    (
                        f"Tool '{tool_name}' is a raw/escape-hatch tool and is disabled "
                        "(expose_raw=False). Use high-level semantic tools instead."
                    ),
                    data={
                        "executed": False,
                        "forwarded": False,
                        "error_code": "RAW_TOOL_DISABLED",
                        "tool": tool_name,
                    },
                )

        response = self._forward_to_daemon(message, expect_response=has_id)
        if not has_id:
            return None
        if response is None:
            return None

        return self._post_process_response(method, response)

    def handle_line(self, raw_line: str) -> dict[str, Any] | None:
        """Decode one line-delimited JSON-RPC frame and return its response dict."""
        stripped = raw_line.strip()
        if not stripped:
            return None
        try:
            decoded = json.loads(stripped)
        except json.JSONDecodeError as exc:
            return _jsonrpc_error(
                None,
                JSONRPC_PARSE_ERROR,
                f"Parse error: {exc.msg}",
                data={"executed": False, "forwarded": False},
            )
        return self.handle_message(decoded)

    def _lease(self, action):
        conn = http.client.HTTPConnection(self._config.host, self._config.port, timeout=2)
        try:
            conn.request(
                "POST",
                "/api/v1/lifecycle/" + action,
                b'{"kind":"mcp"}',
                {"X-EprjPhys-Client-Id": self._lease_id, "Content-Type": "application/json"},
            )
            conn.getresponse().read()
        except (OSError, http.client.HTTPException):
            pass
        finally:
            conn.close()

    def _keepalive(self):
        while not self._lease_done.wait(15):
            self._lease("heartbeat")

    def serve(
        self,
        stdin: IO[bytes] | IO[str] | None = None,
        stdout: IO[bytes] | IO[str] | None = None,
    ) -> int:
        """Read NDJSON or Content-Length framed JSON-RPC from ``stdin`` and write to ``stdout``.

        Requests execute concurrently in a thread pool so slow ``tools/call``
        invocations do not stall ``ping`` or ``tools/list``. On ``stdin`` EOF,
        waits for in-flight requests to flush and exits cleanly WITHOUT
        stopping or killing the shared daemon.
        """
        in_stream: IO[bytes] | IO[str] = default_stdin_stream() if stdin is None else stdin
        out_stream: IO[bytes] | IO[str] = default_stdout_stream() if stdout is None else stdout
        configured_framing = self._config.framing

        def _reply_framing(detected: ConcreteFraming) -> ConcreteFraming:
            if configured_framing == "auto":
                return detected
            return configured_framing

        def _process_and_write(frame: FramedMessage) -> None:
            if frame.error_message is not None:
                resp: dict[str, Any] | None = _jsonrpc_error(
                    None,
                    JSONRPC_PARSE_ERROR,
                    frame.error_message,
                    data={"executed": False, "forwarded": False},
                )
            elif frame.raw_text is None:
                return
            else:
                resp = self.handle_line(frame.raw_text)
            if resp is None:
                return
            with self._write_lock:
                write_stdio_frame(
                    out_stream,
                    resp,
                    framing=_reply_framing(frame.framing),
                )

        try:
            dispatch_stdio_frames(
                in_stream,
                _process_and_write,
                framing=configured_framing,
                max_workers=self._config.max_workers,
                thread_name_prefix="eprjphys-stdio-proxy",
            )

        finally:
            self._lease_done.set()
            if self._lease_started:
                self._lease("release")
        return 0

    def _forward_to_daemon(
        self,
        message: dict[str, Any],
        *,
        expect_response: bool,
    ) -> dict[str, Any] | None:
        req_id = message.get("id")
        forwarding_started = False

        if self._config.auto_start:
            try:
                cfg = self._config.resolved_daemon_config()
                if self._ensure_daemon_fn is ensure_daemon:
                    ensure_daemon(cfg, env={**os.environ, "EPRJPHYS_MANAGED": "1"})
                else:
                    self._ensure_daemon_fn(cfg)
            except Exception as exc:
                if not expect_response:
                    return None
                return _jsonrpc_error(
                    req_id,
                    JSONRPC_SERVER_ERROR,
                    f"Failed to ensure local EprjPhys daemon before forwarding: {exc}",
                    data={
                        "executed": False,
                        "forwarded": False,
                        "retry_safe": True,
                        "error_code": "DAEMON_UNAVAILABLE",
                    },
                )

        with self._lease_lock:
            if not self._lease_started and self._ensure_daemon_fn is ensure_daemon:
                self._lease_started = True
                self._lease("register")
                threading.Thread(target=self._keepalive, daemon=True).start()

        body = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        conn = http.client.HTTPConnection(
            self._config.host,
            self._config.port,
            timeout=self._config.request_timeout_s,
        )
        try:
            # Phase 1: TCP connect. Failure here guarantees request was NOT forwarded.
            conn.connect()

            # Phase 2: Transmit HTTP POST /mcp; errors after this leave execution uncertain.
            forwarding_started = True
            headers = {
                "Content-Type": "application/json; charset=utf-8",
                "Accept": "application/json",
                "X-EprjPhys-Client-Id": self._lease_id,
                "Content-Length": str(len(body)),
            }
            probes = self._config.profile == pad_probes.PROFILE
            if self._config.expose_raw and not probes:
                headers["X-EprjPhys-Expose-Raw"] = "1"
            conn.request(
                "POST",
                PCB_MCP_PATH if probes else self._config.mcp_path,
                body=body,
                headers=headers,
            )
            resp = conn.getresponse()
            raw_resp = resp.read()
        except Exception as exc:
            if not expect_response:
                return None
            if not forwarding_started:
                return _jsonrpc_error(
                    req_id,
                    JSONRPC_SERVER_ERROR,
                    f"Daemon connection failed before request was forwarded: {exc}",
                    data={
                        "executed": False,
                        "forwarded": False,
                        "retry_safe": True,
                        "error_code": "TRANSPORT_CONNECT_FAILED",
                    },
                )
            return _jsonrpc_error(
                req_id,
                JSONRPC_SERVER_ERROR,
                (
                    f"Transport error after request was forwarded to daemon ({exc}). "
                    "Execution outcome is uncertain; do NOT blindly retry mutating operations."
                ),
                data={
                    "forwarded": True,
                    "execution_uncertain": True,
                    "retry_safe": False,
                    "error_code": "FORWARDED_TRANSPORT_ERROR",
                },
            )
        finally:
            conn.close()

        if not expect_response:
            return None

        if probes and resp.status in (404, 405, 501):
            return _jsonrpc_error(
                req_id, JSONRPC_SERVER_ERROR,
                "The daemon lacks pcb-probes. Use engine standalone --profile pcb-probes "
                "or update the shared engine.",
                data={"error_code": "PROFILE_UNAVAILABLE", "executed": False, "forwarded": True},
            )
        if resp.status == 204 or not raw_resp:
            return None

        try:
            parsed = json.loads(raw_resp.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return _jsonrpc_error(
                req_id,
                JSONRPC_SERVER_ERROR,
                (
                    f"Daemon returned HTTP {resp.status} with non-JSON response after "
                    f"forwarding ({exc}); execution outcome may be uncertain."
                ),
                data={
                    "forwarded": True,
                    "execution_uncertain": True,
                    "retry_safe": False,
                    "http_status": resp.status,
                    "error_code": "INVALID_DAEMON_RESPONSE",
                },
            )

        if resp.status >= 400 and isinstance(parsed, dict) and "jsonrpc" not in parsed:
            err_msg = str(parsed.get("error") or f"Daemon returned HTTP {resp.status}.")
            return _jsonrpc_error(
                req_id,
                JSONRPC_SERVER_ERROR,
                err_msg,
                data={
                    "forwarded": True,
                    "execution_uncertain": resp.status >= 500,
                    "retry_safe": False,
                    "http_status": resp.status,
                },
            )

        if isinstance(parsed, dict):
            return parsed

        return _jsonrpc_error(
            req_id,
            JSONRPC_SERVER_ERROR,
            "Daemon returned non-object JSON-RPC response.",
            data={
                "forwarded": True,
                "execution_uncertain": True,
                "retry_safe": False,
            },
        )

    def _post_process_response(
        self,
        method: str,
        response: dict[str, Any],
    ) -> dict[str, Any]:
        result = response.get("result")
        if not isinstance(result, dict):
            return response

        if self._config.profile == pad_probes.PROFILE and method == "tools/list":
            tools = result.get("tools")
            if (
                not isinstance(tools, list)
                or len(tools) != len(pad_probes.PROFILE_TOOLS)
                or not all(
                    isinstance(t, dict) and isinstance(t.get("name"), str) and not t.get("raw")
                    for t in tools
                )
                or {t["name"] for t in tools} != pad_probes.PROFILE_TOOLS
            ):
                return _jsonrpc_error(
                    response.get("id"), JSONRPC_SERVER_ERROR,
                    "Unexpected tool list. Use engine standalone --profile pcb-probes.",
                    data={"error_code": "PROFILE_UNAVAILABLE", "forwarded": True},
                )

        if not self._config.expose_raw and method == "tools/list":
            tools = result.get("tools")
            if isinstance(tools, list):
                filtered = [
                    tool
                    for tool in tools
                    if not (
                        isinstance(tool, dict)
                        and (
                            tool.get("name") in self._config.raw_tool_names
                            or bool(tool.get("raw", False))
                        )
                    )
                ]
                out = dict(response)
                out_result = dict(result)
                out_result["tools"] = filtered
                out["result"] = out_result
                return out

        if method == "initialize" and self._config.agent_instructions:
            out = dict(response)
            out_result = dict(result)
            existing = out_result.get("instructions")
            if isinstance(existing, str) and existing.strip():
                out_result["instructions"] = (
                    f"{existing.rstrip()}\n\n{self._config.agent_instructions}"
                )
            else:
                out_result["instructions"] = self._config.agent_instructions
            out["result"] = out_result
            return out

        return response


__all__ = [
    "DEFAULT_RAW_TOOL_NAMES",
    "JSONRPC_INVALID_PARAMS",
    "JSONRPC_INVALID_REQUEST",
    "JSONRPC_PARSE_ERROR",
    "JSONRPC_SERVER_ERROR",
    "StdioMcpProxy",
    "StdioProxyConfig",
]
