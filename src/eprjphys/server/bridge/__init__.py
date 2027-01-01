"""Modular HTTP bridge implementation decomposed by domain."""

from __future__ import annotations

BRIDGE_SUBMODULES: tuple[str, ...] = (
    "common",
    "cache",
    "workspace",
    "heatmaps",
    "findings",
    "worker",
    "inspect",
    "postprocess",
    "analysis",
    "worker_analysis",
    "studies",
    "vcs_helpers",
    "context",
    "errors",
    "handlers_control",
    "handlers_system",
    "handlers_board",
    "handlers_whatif",
    "handlers_gates",
    "handlers_vcs",
    "handlers_ci",
    "router",
    "handler",
    "server",
)

__all__ = ["BRIDGE_SUBMODULES"]
