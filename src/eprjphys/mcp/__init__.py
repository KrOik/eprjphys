"""Thin MCP tool manifest and coarse-grained dispatcher."""

from __future__ import annotations

from eprjphys.mcp.server import TOOL_MANIFEST, dispatch_tool

__all__ = ["TOOL_MANIFEST", "dispatch_tool"]
