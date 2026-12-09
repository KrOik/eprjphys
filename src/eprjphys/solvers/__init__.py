"""Public solver plugin interface contract."""

from __future__ import annotations

from eprjphys.solvers.plugin_contract import (
    PluginActionError,
    PluginError,
    PluginMetadata,
    PluginNotFoundError,
    SolverPlugin,
    SolverPluginRegistry,
)

__all__ = [
    "PluginActionError",
    "PluginError",
    "PluginMetadata",
    "PluginNotFoundError",
    "SolverPlugin",
    "SolverPluginRegistry",
]
