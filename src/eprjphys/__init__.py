"""EprjPhys public facade package (thin CLI bootstrapper and solver contract)."""

from __future__ import annotations

from eprjphys.solvers.plugin_contract import (
    PluginActionError,
    PluginError,
    PluginMetadata,
    PluginNotFoundError,
    SolverPlugin,
    SolverPluginRegistry,
)

__version__ = "0.1.1"

__all__ = [
    "PluginActionError",
    "PluginError",
    "PluginMetadata",
    "PluginNotFoundError",
    "SolverPlugin",
    "SolverPluginRegistry",
    "__version__",
]
