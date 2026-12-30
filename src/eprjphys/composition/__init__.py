"""Explicit composition root wiring CLI, HTTP bridge server, and MCP runtime."""

from __future__ import annotations

from eprjphys.composition.mcp_runtime import (
    build_live_tool_catalog,
    create_bridge_mcp_host,
    create_mcp_runtime_context,
    create_mcp_server,
    run_standalone_stdio,
    run_stdio_tunnel,
    wire_bridge_mcp_host_factory,
)

__all__ = [
    "build_live_tool_catalog",
    "create_bridge_mcp_host",
    "create_mcp_runtime_context",
    "create_mcp_server",
    "run_standalone_stdio",
    "run_stdio_tunnel",
    "wire_bridge_mcp_host_factory",
]
