"""Clean-slate EprjPhys MCP v2 package."""

from eprjphys.mcp.artifacts import (
    ArtifactNotFoundError,
    ArtifactRecord,
    ArtifactResourceStore,
    ArtifactSliceError,
    ArtifactStoreError,
)
from eprjphys.mcp.asgi_host import McpAsgiHost, create_mcp_asgi_app, is_mcp_origin_allowed
from eprjphys.mcp.context import (
    PCB_PROBES_PROFILE,
    STANDARD_PROFILE,
    McpMetricsRegistry,
    McpRuntimeContext,
    McpSessionState,
    ToolExecutionMeta,
)
from eprjphys.mcp.design_plan import DesignPlanError, DesignPlanRunner, compile_plan
from eprjphys.mcp.handle_store import HandleRecord, HandleStore, HandleStoreError
from eprjphys.mcp.middleware import McpToolError, ToolCallContext, execute_tool_pipeline
from eprjphys.mcp.router_base import DomainRouter, RegisteredTool
from eprjphys.mcp.stdio_tunnel import run_stdio_tunnel, run_stdio_tunnel_async
from eprjphys.mcp.toolsets import EprjPhysMcpServer, McpAppBuilder, ToolsetCatalog


def __getattr__(name: str):
    """Keep CLI imports of project_cache independent of the routers that use board_service."""
    if name == "ALL_DOMAIN_ROUTERS":
        from eprjphys.mcp.routers import ALL_DOMAIN_ROUTERS

        return ALL_DOMAIN_ROUTERS
    if name in {
        "create_bridge_mcp_host",
        "create_mcp_server",
        "run_standalone_stdio",
        "run_standalone_stdio_async",
    }:
        from eprjphys.mcp import server

        return getattr(server, name)
    raise AttributeError(name)


__all__ = [
    "ALL_DOMAIN_ROUTERS",
    "ArtifactNotFoundError",
    "ArtifactRecord",
    "ArtifactResourceStore",
    "ArtifactSliceError",
    "ArtifactStoreError",
    "DesignPlanError",
    "DesignPlanRunner",
    "DomainRouter",
    "EprjPhysMcpServer",
    "HandleRecord",
    "HandleStore",
    "HandleStoreError",
    "McpAppBuilder",
    "McpAsgiHost",
    "McpMetricsRegistry",
    "McpRuntimeContext",
    "McpSessionState",
    "McpToolError",
    "PCB_PROBES_PROFILE",
    "RegisteredTool",
    "STANDARD_PROFILE",
    "ToolCallContext",
    "ToolExecutionMeta",
    "ToolsetCatalog",
    "compile_plan",
    "create_bridge_mcp_host",
    "create_mcp_asgi_app",
    "create_mcp_server",
    "execute_tool_pipeline",
    "is_mcp_origin_allowed",
    "run_standalone_stdio",
    "run_standalone_stdio_async",
    "run_stdio_tunnel",
    "run_stdio_tunnel_async",
]
