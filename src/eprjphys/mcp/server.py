"""Thin MCP tool definitions exposing only coarse Top-N summaries to upstream agents."""

from __future__ import annotations

from typing import Any

from eprjphys.cli.main import _cmd_bench, _cmd_doctor

TOOL_MANIFEST: tuple[dict[str, Any], ...] = (
    {
        "name": "eprjphys_doctor",
        "description": "Inspect installed solver libraries and lceda-pro CLI version floor.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "eprjphys_self_benchmark",
        "description": "Run built-in 1 oz trace analytical vs FVM electro-thermal verification.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
)


def dispatch_tool(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Dispatch coarse-grained tool calls without leaking raw solver grids."""
    _ = arguments or {}
    if name == "eprjphys_doctor":
        return _cmd_doctor()
    if name == "eprjphys_self_benchmark":
        return _cmd_bench()
    raise KeyError(f"Unknown EprjPhys MCP tool: {name}")
