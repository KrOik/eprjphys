"""Shared ContextVar scope for the active MCP session identity."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

DEFAULT_SESSION_ID: str = "default"

_session_id: ContextVar[str] = ContextVar("eprjphys_session_id", default=DEFAULT_SESSION_ID)


def current_session_id() -> str:
    """Return the active session identifier, falling back to ``'default'`` when unbound."""
    return _session_id.get()


@contextmanager
def session_scope(session_id: str | None) -> Iterator[str]:
    """Bind ``session_id`` to the current execution context."""
    clean = (session_id or "").strip() or DEFAULT_SESSION_ID
    token = _session_id.set(clean)
    try:
        yield clean
    finally:
        _session_id.reset(token)


__all__ = [
    "DEFAULT_SESSION_ID",
    "current_session_id",
    "session_scope",
]
