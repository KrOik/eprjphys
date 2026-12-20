"""Canonical 14-domain MCP v2 router package for EprjPhys.

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) in `routers/*.py`.
"""

from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.routers.board import router as board_router
from eprjphys.mcp.routers.chronicle import router as chronicle_router
from eprjphys.mcp.routers.engine import router as engine_router
from eprjphys.mcp.routers.gate import router as gate_router
from eprjphys.mcp.routers.hallmark import router as hallmark_router
from eprjphys.mcp.routers.intent import router as intent_router
from eprjphys.mcp.routers.kit import router as kit_router
from eprjphys.mcp.routers.macro import router as macro_router
from eprjphys.mcp.routers.power import router as power_router
from eprjphys.mcp.routers.remedy import router as remedy_router
from eprjphys.mcp.routers.signal import router as signal_router
from eprjphys.mcp.routers.telemetry import router as telemetry_router
from eprjphys.mcp.routers.unsafe import router as unsafe_router
from eprjphys.mcp.routers.workbench import router as workbench_router

ALL_DOMAIN_ROUTERS: tuple[DomainRouter, ...] = (
    workbench_router,
    board_router,
    power_router,
    signal_router,
    gate_router,
    remedy_router,
    intent_router,
    chronicle_router,
    hallmark_router,
    kit_router,
    macro_router,
    engine_router,
    telemetry_router,
    unsafe_router,
)

__all__ = [
    "ALL_DOMAIN_ROUTERS",
    "board_router",
    "chronicle_router",
    "engine_router",
    "gate_router",
    "hallmark_router",
    "intent_router",
    "kit_router",
    "macro_router",
    "power_router",
    "remedy_router",
    "signal_router",
    "telemetry_router",
    "unsafe_router",
    "workbench_router",
]
