"""Shared ContextVar scope for the active local BridgeServer instance."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

BRIDGE_CONTEXT: ContextVar[Any] = ContextVar("workbench_bridge", default=None)
_bridge = BRIDGE_CONTEXT


@contextmanager
def bridge_scope(server: Any):
    token = BRIDGE_CONTEXT.set(server)
    try:
        yield
    finally:
        BRIDGE_CONTEXT.reset(token)


def current_bridge() -> Any:
    return BRIDGE_CONTEXT.get()


__all__ = [
    "BRIDGE_CONTEXT",
    "bridge_scope",
    "current_bridge",
]
