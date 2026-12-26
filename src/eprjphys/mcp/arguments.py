"""Transport options shared by the package CLI and standalone MCP entry point."""

from __future__ import annotations

import argparse

from eprjphys.naming import PCB_PROFILE, STANDARD_PROFILE

UNSAFE_HELP = "Expose the gated raw solver and EDA API policy check."


def _boolean(value: str) -> bool:
    if value.lower() not in {"true", "false"}:
        raise argparse.ArgumentTypeError("expected true or false")
    return value.lower() == "true"


def add_boolean_flag(
    parser: argparse.ArgumentParser, flag: str, description: str, *, default: bool | None = False
) -> None:
    """Accept a bare switch and registry-generated explicit true or false values."""
    parser.add_argument(
        flag,
        type=_boolean,
        nargs="?",
        const=True,
        default=default,
        metavar="true|false",
        help=description,
    )


def add_stdio_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--profile",
        choices=(STANDARD_PROFILE, PCB_PROFILE),
        default=STANDARD_PROFILE,
        help="Tool exposure profile. pcb-probes has a fixed read-only list.",
    )
    add_boolean_flag(
        parser,
        "--dynamic-toolsets",
        "Load tool inputs on demand without a list refresh (standard default). "
        "Set false for a static catalog.",
        default=None,
    )
    add_boolean_flag(parser, "--enable-unsafe", UNSAFE_HELP)


def resolve_dynamic(profile: str, option: bool | None) -> bool:
    """Default to dynamic discovery except for the fixed pcb-probes profile."""
    if profile == PCB_PROFILE:
        if option:
            raise ValueError(
                "--profile pcb-probes has a fixed tool list. Use --profile standard "
                "with --dynamic-toolsets or set --dynamic-toolsets false."
            )
        return False
    return True if option is None else option
