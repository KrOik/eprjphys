"""Lazy MCP runtime composition helpers bridging CLI and BridgeServer without reverse imports."""

from __future__ import annotations

from typing import Any


def create_bridge_mcp_host(
    bridge_server: Any,
    *,
    enable_unsafe: bool = False,
    dynamic_toolsets: bool = True,
    autostart: bool = True,
) -> Any:
    """Build the BridgeServer Streamable HTTP MCP host via `eprjphys.mcp.server`."""
    from eprjphys.mcp.server import create_bridge_mcp_host as _create_bridge_mcp_host

    return _create_bridge_mcp_host(
        bridge_server,
        enable_unsafe=enable_unsafe,
        dynamic_toolsets=dynamic_toolsets,
        autostart=autostart,
    )


def create_mcp_server(*args: Any, **kwargs: Any) -> Any:
    """Build an in-process `EprjPhysMcpServer` via `eprjphys.mcp.server`."""
    from eprjphys.mcp.server import create_mcp_server as _create_mcp_server

    return _create_mcp_server(*args, **kwargs)


def create_mcp_runtime_context(*args: Any, **kwargs: Any) -> Any:
    """Construct an `McpRuntimeContext` via `eprjphys.mcp.context`."""
    from eprjphys.mcp.context import McpRuntimeContext

    return McpRuntimeContext(*args, **kwargs)


def build_live_tool_catalog() -> Any:
    """Construct a `ToolsetCatalog` populated with all canonical MCP domain routers."""
    from eprjphys.mcp.routers import ALL_DOMAIN_ROUTERS
    from eprjphys.mcp.toolsets import ToolsetCatalog

    catalog = ToolsetCatalog()
    for router in ALL_DOMAIN_ROUTERS:
        catalog.register_router(router)
    return catalog


def run_standalone_stdio(*args: Any, **kwargs: Any) -> int:
    """Run the standalone in-process MCP stdio server via `eprjphys.mcp.server`."""
    from eprjphys.mcp.server import run_standalone_stdio as _run_standalone_stdio

    return _run_standalone_stdio(*args, **kwargs)


def run_stdio_tunnel(*args: Any, **kwargs: Any) -> int:
    """Run the thin MCP stdio tunnel via `eprjphys.mcp.stdio_tunnel`."""
    from eprjphys.mcp.stdio_tunnel import run_stdio_tunnel as _run_stdio_tunnel

    return _run_stdio_tunnel(*args, **kwargs)


def wire_bridge_mcp_host_factory() -> None:
    """Register the composition-root MCP host factory with `BridgeServer` if not already set."""
    from eprjphys.server.bridge.server import (
        get_default_mcp_host_factory,
        register_default_mcp_host_factory,
    )

    if get_default_mcp_host_factory() is None:
        register_default_mcp_host_factory(create_bridge_mcp_host)


__all__ = [
    "build_live_tool_catalog",
    "create_bridge_mcp_host",
    "create_mcp_runtime_context",
    "create_mcp_server",
    "run_standalone_stdio",
    "run_stdio_tunnel",
    "wire_bridge_mcp_host_factory",
]
