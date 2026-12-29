"""Shared ContextVar scope for the active local BridgeServer instance."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

_bridge: ContextVar[Any] = ContextVar("workbench_bridge", default=None)


@contextmanager
def bridge_scope(server: Any):
    token = _bridge.set(server)
    try:
        yield
    finally:
        _bridge.reset(token)


def current_bridge() -> Any:
    return _bridge.get()


__all__ = [
    "_bridge",
    "bridge_scope",
    "current_bridge",
]
