"""Clean-slate EprjPhys MCP v2 server factory, ASGI host builder, and standalone stdio runner."""

import argparse
from typing import Any

import anyio
from mcp.server.stdio import stdio_server

from eprjphys.mcp.arguments import add_stdio_options, resolve_dynamic
from eprjphys.mcp.asgi_host import McpAsgiHost
from eprjphys.mcp.context import (
    PCB_PROBES_PROFILE,
    STANDARD_PROFILE,
    McpRuntimeContext,
)
from eprjphys.mcp.design_plan import DesignPlanRunner
from eprjphys.mcp.routers import ALL_DOMAIN_ROUTERS
from eprjphys.mcp.toolsets import EprjPhysMcpServer, McpAppBuilder
from eprjphys.services.macro_service import collect_catalog_read_only_tools
from eprjphys.services.unsafe_service import ApiInvokePolicy


def create_mcp_server(
    *,
    runtime: McpRuntimeContext | None = None,
    profile: str = STANDARD_PROFILE,
    enable_unsafe: bool = False,
    dynamic_toolsets: bool | None = None,
    bridge_server: Any = None,
    telemetry_tracker: Any = None,
) -> EprjPhysMcpServer:
    """Build a configured official `EprjPhysMcpServer` hosting all 14 domain routers."""
    ctx = (
        runtime
        if runtime is not None
        else McpRuntimeContext(
            profile=profile,
            enable_unsafe=enable_unsafe,
            dynamic_toolsets=resolve_dynamic(profile, dynamic_toolsets),
            bridge_server=bridge_server,
            telemetry_tracker=telemetry_tracker,
        )
    )
    if ctx.api_policy is None:
        ctx.api_policy = ApiInvokePolicy()

    app = McpAppBuilder().include_routers(ALL_DOMAIN_ROUTERS).build(ctx)
    if ctx.plan_runner is None:
        ctx.plan_runner = DesignPlanRunner(
            read_only_tools=collect_catalog_read_only_tools(app.catalog)
        )
    return app


def create_bridge_mcp_host(
    bridge_server: Any,
    *,
    enable_unsafe: bool = False,
    dynamic_toolsets: bool = True,
    autostart: bool = True,
) -> McpAsgiHost:
    """Serve the default and fixed MCP routes without duplicating server catalogs."""
    tracker = getattr(bridge_server, "telemetry_tracker", None)
    static_server = create_mcp_server(
        profile=STANDARD_PROFILE,
        enable_unsafe=enable_unsafe,
        dynamic_toolsets=False,
        bridge_server=bridge_server,
        telemetry_tracker=tracker,
    )
    dynamic_server = create_mcp_server(
        profile=STANDARD_PROFILE,
        enable_unsafe=enable_unsafe,
        dynamic_toolsets=True,
        bridge_server=bridge_server,
        telemetry_tracker=tracker,
    )
    probes_server = create_mcp_server(
        profile=PCB_PROBES_PROFILE,
        enable_unsafe=False,
        dynamic_toolsets=False,
        bridge_server=bridge_server,
        telemetry_tracker=tracker,
    )
    return McpAsgiHost(
        dynamic_server if dynamic_toolsets else static_server,
        static_server=static_server,
        dynamic_server=dynamic_server,
        probes_server=probes_server,
        autostart=autostart,
    )


async def run_standalone_stdio_async(
    *,
    profile: str = STANDARD_PROFILE,
    enable_unsafe: bool = False,
    dynamic_toolsets: bool | None = None,
    stdin: anyio.AsyncFile[str] | None = None,
    stdout: anyio.AsyncFile[str] | None = None,
) -> int:
    """Serve an in-process standalone `EprjPhysMcpServer` over MCP `stdio_server`."""
    server = create_mcp_server(
        profile=profile,
        enable_unsafe=enable_unsafe,
        dynamic_toolsets=dynamic_toolsets,
    )
    init_options = server.create_initialization_options()
    async with stdio_server(stdin=stdin, stdout=stdout) as (read_stream, write_stream):
        await server.run(read_stream, write_stream, init_options)
    return 0


def run_standalone_stdio(
    *,
    profile: str = STANDARD_PROFILE,
    enable_unsafe: bool = False,
    dynamic_toolsets: bool | None = None,
) -> int:
    """Synchronous CLI entrypoint running `run_standalone_stdio_async` under AnyIO."""
    return anyio.run(
        lambda: run_standalone_stdio_async(
            profile=profile,
            enable_unsafe=enable_unsafe,
            dynamic_toolsets=dynamic_toolsets,
        )
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m eprjphys.mcp.server",
        allow_abbrev=False,
        description="Run the standalone EprjPhys MCP v2 stdio server.",
    )
    add_stdio_options(parser)
    args = parser.parse_args(argv)
    try:
        dynamic = resolve_dynamic(args.profile, args.dynamic_toolsets)
    except ValueError as exc:
        parser.error(str(exc))
    return run_standalone_stdio(
        profile=args.profile,
        enable_unsafe=args.enable_unsafe,
        dynamic_toolsets=dynamic,
    )


__all__ = [
    "create_bridge_mcp_host",
    "create_mcp_server",
    "main",
    "run_standalone_stdio",
    "run_standalone_stdio_async",
]


if __name__ == "__main__":
    raise SystemExit(main())
