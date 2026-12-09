"""Pure solver plugin interface contract for EprjPhys.

This public contract defines only the error hierarchy, immutable metadata,
structural ``SolverPlugin`` protocol, and an empty ``SolverPluginRegistry``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable


class PluginError(RuntimeError):
    """Base error raised by the solver plugin registry and adapters."""

    def __init__(self, message: str, *, error_code: str = "PLUGIN_ERROR") -> None:
        super().__init__(message)
        self.error_code = error_code


class PluginNotFoundError(PluginError, KeyError):
    """Raised when a requested plugin ID is not registered."""

    def __init__(self, plugin_id: str) -> None:
        super().__init__(
            f"Solver plugin {plugin_id!r} is not registered.",
            error_code="PLUGIN_NOT_FOUND",
        )
        self.plugin_id = plugin_id


class PluginActionError(PluginError, ValueError):
    """Raised when a plugin receives an unsupported action or invalid payload."""

    def __init__(self, message: str, *, error_code: str = "PLUGIN_ACTION_UNSUPPORTED") -> None:
        super().__init__(message, error_code=error_code)


@dataclass(frozen=True, slots=True)
class PluginMetadata:
    """Immutable identity descriptor for a registered solver plugin."""

    id: str
    version: str
    display_name: str

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError("PluginMetadata.id must be a non-empty string.")
        if not isinstance(self.version, str) or not self.version.strip():
            raise ValueError("PluginMetadata.version must be a non-empty string.")
        if not isinstance(self.display_name, str) or not self.display_name.strip():
            raise ValueError("PluginMetadata.display_name must be a non-empty string.")


@runtime_checkable
class SolverPlugin(Protocol):
    """Minimal structural contract implemented by all solver plugins."""

    @property
    def metadata(self) -> PluginMetadata: ...

    def execute(self, action: str, payload: Mapping[str, Any]) -> Any: ...


class SolverPluginRegistry:
    """Empty registry decoupling callers from concrete solver implementations."""

    def __init__(self) -> None:
        self._plugins: dict[str, SolverPlugin] = {}

    def register(self, plugin: SolverPlugin, *, replace: bool = False) -> None:
        if not isinstance(plugin, SolverPlugin):
            raise TypeError(f"Expected SolverPlugin instance, got {type(plugin).__name__}.")
        meta = plugin.metadata
        if not isinstance(meta, PluginMetadata):
            raise TypeError(f"Plugin metadata must be PluginMetadata, got {type(meta).__name__}.")
        if not replace and meta.id in self._plugins:
            raise PluginError(
                f"Solver plugin {meta.id!r} is already registered.",
                error_code="PLUGIN_ALREADY_REGISTERED",
            )
        self._plugins[meta.id] = plugin

    def get(self, plugin_id: str) -> SolverPlugin:
        plugin = self._plugins.get(plugin_id)
        if plugin is None:
            raise PluginNotFoundError(plugin_id)
        return plugin

    def has(self, plugin_id: str) -> bool:
        return plugin_id in self._plugins

    def list_plugins(self) -> list[PluginMetadata]:
        return [self._plugins[pid].metadata for pid in sorted(self._plugins)]

    def execute(
        self,
        plugin_id: str,
        action: str,
        payload: Mapping[str, Any] | None = None,
    ) -> Any:
        if not isinstance(action, str) or not action.strip():
            raise PluginActionError(
                "Plugin action must be a non-empty string.",
                error_code="PLUGIN_ACTION_INVALID",
            )
        if payload is not None and not isinstance(payload, Mapping):
            raise PluginActionError(
                f"Plugin payload must be a mapping, got {type(payload).__name__}.",
                error_code="PLUGIN_PAYLOAD_INVALID",
            )
        plugin = self.get(plugin_id)
        return plugin.execute(action, {} if payload is None else payload)


__all__ = [
    "PluginActionError",
    "PluginError",
    "PluginMetadata",
    "PluginNotFoundError",
    "SolverPlugin",
    "SolverPluginRegistry",
]
