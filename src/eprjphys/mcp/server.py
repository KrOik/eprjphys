"""Clean-slate EprjPhys MCP v2 server factory, ASGI host builder, and standalone stdio runner."""

import argparse
from typing import Any

import anyio
from mcp.server.stdio import stdio_server

from eprjphys.mcp.asgi_host import McpAsgiHost
from eprjphys.mcp.context import (
    PCB_PROBES_PROFILE,
    STANDARD_PROFILE,
    VALID_PROFILES,
    McpRuntimeContext,
)
from eprjphys.mcp.design_plan import DesignPlanRunner
from eprjphys.mcp.routers import ALL_DOMAIN_ROUTERS
from eprjphys.mcp.toolsets import EprjPhysMcpServer, McpAppBuilder
from eprjphys.services.macro_service import collect_catalog_read_only_tools
from eprjphys.services.unsafe_service import ApiInvokePolicy

_MCP_INSTRUCTIONS: str = (
    "Use canonical `eprjphys_<domain>_<action>` tools. For design recommendations stay read-only. "
    "For visual inspection use `eprjphys_board_sanity` once, then `eprjphys_board_neighborhood` "
    "view=layout with refs or bbox_mm. Use numeric probes for distances and connectivity. "
    "Before routing check `eprjphys_workbench_peers` (or read `eprjphys://peers/online`) and "
    "mirror the current PCB; the extension connects the active PCB automatically without a visible "
    "panel. If offline or TARGET_NOT_READY, retry discovery after a short delay and refresh target "
    "IDs; verify the active PCB and local engine before falling back to fresh single-board .epro2 "
    "exports after edits. Never bypass physics signoff. "
    "For differential or controlled routing use one planner, `eprjphys_remedy_anchors`, "
    "once per group. Omit unfixed width/gap. No client parameter sweeps. "
    "Select one authorized writer when planning. For Gateway-only edits use writer=gateway "
    "and forward only ready_for_gateway execution.actions unchanged to EasyEDA Gateway eda_pcb "
    "after confirming current PCB and rules. For panel edits use writer=panel (default) and "
    "pass all ready_for_panel patch_refs in order to `eprjphys_workbench_orchestrate`. "
    "Keep reserved_nets out of other routing. Never run both, clear routes, hand-draw "
    "differential copper or switch writers on failure. On blocked inspect the cause and "
    "search.recommendations. Retry only on material change. Read back uncertain writes first. "
    "After writes refresh, verify native DRC, impedance and skew per endpoint. Only for excess "
    "skew use `eprjphys_remedy_meander` and authorized panel `eprjphys_workbench_equalize`. "
    "Audit SI and geometry BEFORE DC IR drop: run `eprjphys_board_sanity`, "
    "`eprjphys_signal_exposure`, and `eprjphys_signal_xtalk` first, then `eprjphys_intent_glance` "
    "and `eprjphys_power_solve`. CI passed does not imply release_review.ready. "
    "Reuse `board_ref` (`c_*`) and `patch_ref` (`p_*`) only for "
    "unchanged geometry/BOM. When a large result spills to `eprjphys://artifacts/<id>`, inspect "
    "it or slice a JSON pointer via standard MCP `resources/read` (`eprjphys://artifacts/<id>` or "
    "`eprjphys://artifacts/<id>/slice/<json_pointer>`)."
)


def create_mcp_server(
    *,
    runtime: McpRuntimeContext | None = None,
    profile: str = STANDARD_PROFILE,
    enable_unsafe: bool = False,
    dynamic_toolsets: bool = False,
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
            dynamic_toolsets=dynamic_toolsets,
            bridge_server=bridge_server,
            telemetry_tracker=telemetry_tracker,
        )
    )
    if ctx.api_policy is None:
        ctx.api_policy = ApiInvokePolicy()

    app = (
        McpAppBuilder(instructions=_MCP_INSTRUCTIONS)
        .include_routers(ALL_DOMAIN_ROUTERS)
        .build(ctx)
    )
    if ctx.plan_runner is None:
        ctx.plan_runner = DesignPlanRunner(
            read_only_tools=collect_catalog_read_only_tools(app.catalog)
        )
    return app


def create_bridge_mcp_host(
    bridge_server: Any,
    *,
    enable_unsafe: bool = False,
    dynamic_toolsets: bool = False,
    autostart: bool = True,
) -> McpAsgiHost:
    """Build an `McpAsgiHost` serving `/mcp`, `/mcp/dynamic`, and `/mcp/pcb-probes`."""
    tracker = getattr(bridge_server, "telemetry_tracker", None)
    std_server = create_mcp_server(
        profile=STANDARD_PROFILE,
        enable_unsafe=enable_unsafe,
        dynamic_toolsets=dynamic_toolsets,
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
        std_server,
        dynamic_server=dynamic_server,
        probes_server=probes_server,
        autostart=autostart,
    )


async def run_standalone_stdio_async(
    *,
    profile: str = STANDARD_PROFILE,
    enable_unsafe: bool = False,
    dynamic_toolsets: bool = False,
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
    dynamic_toolsets: bool = False,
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
        description="Run the standalone EprjPhys MCP v2 stdio server.",
    )
    parser.add_argument(
        "--profile",
        choices=sorted(VALID_PROFILES),
        default=STANDARD_PROFILE,
        help="Tool exposure profile ('standard' or 'pcb-probes').",
    )
    parser.add_argument(
        "--dynamic-toolsets",
        action="store_true",
        help="Start with discovery tools and unlock domain toolsets per session.",
    )
    parser.add_argument(
        "--enable-unsafe",
        action="store_true",
        help="Unlock gated raw live-EDA invocation tools.",
    )
    args = parser.parse_args(argv)
    return run_standalone_stdio(
        profile=args.profile,
        enable_unsafe=bool(args.enable_unsafe),
        dynamic_toolsets=bool(args.dynamic_toolsets),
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
