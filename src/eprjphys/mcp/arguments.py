"""Transport options shared by the package CLI and standalone MCP entry point."""

from __future__ import annotations

from eprjphys.core.stdio_args import (
    UNSAFE_HELP,
    add_boolean_flag,
    add_stdio_options,
    boolean_flag,
    resolve_dynamic,
)

_boolean = boolean_flag

__all__ = [
    "UNSAFE_HELP",
    "add_boolean_flag",
    "add_stdio_options",
    "boolean_flag",
    "resolve_dynamic",
]
