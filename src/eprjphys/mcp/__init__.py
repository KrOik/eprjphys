"""Thin MCP tool manifest and coarse-grained dispatcher."""

from __future__ import annotations

from eprjphys.mcp.server import (
    TOOL_MANIFEST,
    dispatch_tool,
    dispatch_tool_json,
    dumps_tool_manifest,
    get_tool_manifest,
)

__all__ = [
    "TOOL_MANIFEST",
    "dispatch_tool",
    "dispatch_tool_json",
    "dumps_tool_manifest",
    "get_tool_manifest",
]
