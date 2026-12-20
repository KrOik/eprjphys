"""Opaque, endpoint-specific session identity for per-request MCP transports."""

from contextvars import ContextVar

SESSION_HEADER = "X-EprjPhys-Mcp-Session"
current_session_binding: ContextVar[str | None] = ContextVar(
    "eprjphys_mcp_session_binding", default=None
)
