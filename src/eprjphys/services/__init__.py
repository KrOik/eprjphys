"""Transport-agnostic domain services shared by the EprjPhys CLI and MCP v2 routers."""

from eprjphys.services import (
    board_service,
    gate_service,
    intent_service,
    kit_service,
    layout_audit_service,
    macro_service,
    power_service,
    remedy_service,
    signal_service,
    unsafe_service,
    vcs_service,
    workbench_service,
)

__all__ = [
    "board_service",
    "gate_service",
    "intent_service",
    "kit_service",
    "layout_audit_service",
    "macro_service",
    "power_service",
    "remedy_service",
    "signal_service",
    "unsafe_service",
    "vcs_service",
    "workbench_service",
]
