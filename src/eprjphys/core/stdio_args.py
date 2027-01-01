"""Shared stdio transport argparse helpers for CLI and standalone MCP entry points.

Pure stdlib module depending only on ``eprjphys.naming`` so both ``cli`` and
``mcp`` can share transport flags without violating layer boundaries or slowing
CLI cold start.
"""

from __future__ import annotations

import argparse

from eprjphys import naming

UNSAFE_HELP: str = "Expose the gated raw solver and EDA API policy check."


def boolean_flag(value: str) -> bool:
    if value.lower() not in {"true", "false"}:
        raise argparse.ArgumentTypeError("expected true or false")
    return value.lower() == "true"


def add_boolean_flag(
    parser: argparse.ArgumentParser,
    flag: str,
    description: str,
    *,
    default: bool | None = False,
) -> None:
    """Accept a bare switch and registry-generated explicit true or false values."""
    parser.add_argument(
        flag,
        type=boolean_flag,
        nargs="?",
        const=True,
        default=default,
        metavar="true|false",
        help=description,
    )


def add_stdio_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--profile",
        choices=(naming.STANDARD_PROFILE, naming.PCB_PROFILE),
        default=naming.STANDARD_PROFILE,
        help="Tool exposure profile. pcb-probes has a fixed read-only list.",
    )
    add_boolean_flag(
        parser,
        "--dynamic-toolsets",
        "Load toolsets on demand (standard profile default). Set false for a static catalog.",
        default=None,
    )
    add_boolean_flag(parser, "--enable-unsafe", UNSAFE_HELP)


def resolve_dynamic(profile: str, option: bool | None) -> bool:
    """Default to dynamic discovery except for the fixed pcb-probes profile."""
    if profile == naming.PCB_PROFILE:
        if option:
            raise ValueError(
                "--profile pcb-probes has a fixed tool list. Use --profile standard "
                "with --dynamic-toolsets or set --dynamic-toolsets false."
            )
        return False
    return True if option is None else option


__all__ = [
    "UNSAFE_HELP",
    "add_boolean_flag",
    "add_stdio_options",
    "boolean_flag",
    "resolve_dynamic",
]
