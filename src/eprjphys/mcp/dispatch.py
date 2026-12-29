"""Compact MCP entry points for hosts that cache the first tools/list response."""

from collections.abc import Mapping

import mcp.types as types

from eprjphys.mcp.constants import (
    DISPATCH_NAMES as DISPATCH_NAMES,
)
from eprjphys.mcp.constants import (
    KIT_READ_NAME,
    KIT_WRITE_NAME,
)
from eprjphys.mcp.router_base import RegisteredTool


def dispatch_name(tool: RegisteredTool) -> str:
    hints = tool.meta.annotations
    if (
        hints.read_only_hint is True
        and hints.destructive_hint is False
        and tool.meta.lane != "write"
        and not tool.meta.unsafe
    ):
        return KIT_READ_NAME
    return KIT_WRITE_NAME


def make_dispatch_tools(targets: Mapping[str, str]) -> dict[str, types.Tool]:
    """Expose permitted names, leaving each target's full schema on demand."""
    groups: dict[str, list[str]] = {KIT_READ_NAME: [], KIT_WRITE_NAME: []}
    for target, via in targets.items():
        groups[via].append(target)
    result = {}
    for name, names in groups.items():
        if not names:
            continue
        read = name == KIT_READ_NAME
        result[name] = types.Tool(
            name=name,
            description=(
                "Run read-only PCB analysis and queries."
                if read
                else "Run an authorized edit, export or other operation with side effects."
            )
            + " Pass name alone for the input schema. Add arguments to execute. No enable needed.",
            inputSchema={
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "enum": sorted(names),
                        "description": "Exact tool name. Search with eprjphys_kit_tools(query).",
                    },
                    "arguments": {
                        "type": "object",
                        "description": "Target inputs. Use {} to execute without parameters.",
                    },
                },
                "required": ["name"],
                "additionalProperties": False,
            },
            annotations=types.ToolAnnotations(
                readOnlyHint=read,
                destructiveHint=not read,
                idempotentHint=False,
                openWorldHint=True,
            ),
        )
    return result
