"""Clean-slate EprjPhys MCP v2 package."""

from importlib import import_module

_LAZY_EXPORTS = {
    "ArtifactNotFoundError": "eprjphys.mcp.artifacts",
    "ArtifactRecord": "eprjphys.mcp.artifacts",
    "ArtifactResourceStore": "eprjphys.mcp.artifacts",
    "ArtifactSliceError": "eprjphys.mcp.artifacts",
    "ArtifactStoreError": "eprjphys.mcp.artifacts",
    "McpAsgiHost": "eprjphys.mcp.asgi_host",
    "create_mcp_asgi_app": "eprjphys.mcp.asgi_host",
    "is_mcp_origin_allowed": "eprjphys.mcp.asgi_host",
    "PCB_PROBES_PROFILE": "eprjphys.mcp.context",
    "STANDARD_PROFILE": "eprjphys.mcp.context",
    "McpMetricsRegistry": "eprjphys.mcp.context",
    "McpRuntimeContext": "eprjphys.mcp.context",
    "McpSessionState": "eprjphys.mcp.context",
    "ToolExecutionMeta": "eprjphys.mcp.context",
    "current_session_id": "eprjphys.mcp.context",
    "session_scope": "eprjphys.mcp.context",
    "DesignPlanError": "eprjphys.mcp.design_plan",
    "DesignPlanRunner": "eprjphys.mcp.design_plan",
    "compile_plan": "eprjphys.mcp.design_plan",
    "HandleRecord": "eprjphys.mcp.handle_store",
    "HandleStore": "eprjphys.mcp.handle_store",
    "HandleStoreError": "eprjphys.mcp.handle_store",
    "McpToolError": "eprjphys.mcp.middleware",
    "ToolCallContext": "eprjphys.mcp.middleware",
    "execute_tool_pipeline": "eprjphys.mcp.middleware",
    "DomainRouter": "eprjphys.mcp.router_base",
    "RegisteredTool": "eprjphys.mcp.router_base",
    "run_stdio_tunnel": "eprjphys.mcp.stdio_tunnel",
    "run_stdio_tunnel_async": "eprjphys.mcp.stdio_tunnel",
    "EprjPhysMcpServer": "eprjphys.mcp.toolsets",
    "McpAppBuilder": "eprjphys.mcp.toolsets",
    "ToolsetCatalog": "eprjphys.mcp.toolsets",
}


def __getattr__(name: str):
    if name in _LAZY_EXPORTS:
        value = getattr(import_module(_LAZY_EXPORTS[name]), name)
        globals()[name] = value
        return value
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
    "current_session_id",
    "execute_tool_pipeline",
    "is_mcp_origin_allowed",
    "run_standalone_stdio",
    "run_standalone_stdio_async",
    "run_stdio_tunnel",
    "run_stdio_tunnel_async",
    "session_scope",
]
