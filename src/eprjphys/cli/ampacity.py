"""Command-line interface for ampacity."""

from __future__ import annotations

import json
from pathlib import Path


def metal_arguments(parser):
    parser.add_argument(
        "--copper-um", type=float, help="Global copper thickness override, micrometres"
    )
    parser.add_argument(
        "--layer-um",
        action="append",
        default=[],
        metavar="LAYER=UM",
        help="Measured or specified layer thickness; overrides the global value",
    )
    parser.add_argument(
        "--plating-um", type=float, help="Conditional via wall thickness in micrometres"
    )


def add_arguments(parser):
    parser.add_argument("board", type=Path)
    parser.add_argument("--sheet", help="Adjacent schematic basename for part ratings")
    parser.add_argument("--rating", action="append", default=[], metavar="SOURCE=AMPS")
    parser.add_argument("--load", action="append", default=[], metavar="LOAD=AMPS")
    parser.add_argument(
        "--path", nargs=3, action="append", default=[], metavar=("FROM", "TO", "AMPS")
    )
    parser.add_argument("--rise-c", type=float, default=10.0)
    metal_arguments(parser)
    parser.add_argument(
        "--local-heating",
        action="store_true",
        help="Add a two-mesh, two-terminal incremental heating estimate without changing status.",
    )
    parser.add_argument(
        "--pulse-current",
        type=float,
        default=None,
        help="Opt-in pulse current amplitude in amperes (bypasses 35 A DC correlation cap).",
    )
    parser.add_argument(
        "--pulse-duration-ms",
        type=float,
        default=None,
        help="Opt-in pulse duration in milliseconds.",
    )
    parser.add_argument(
        "--pulse-i2t",
        type=float,
        default=None,
        help="Opt-in explicit pulse action integral I^2*t in A^2*s.",
    )
    parser.add_argument(
        "--pulse-ambient-c",
        type=float,
        default=25.0,
        help="Initial copper temperature in deg C for pulse screening (default: 25.0).",
    )
    parser.add_argument(
        "--pulse-tg-c",
        type=float,
        default=135.0,
        help="FR4 glass-transition temperature Tg in deg C for pulse screening (default: 135.0).",
    )
    parser.add_argument(
        "--no-pulse-coupled",
        action="store_true",
        help="Skip coupled nonlinear rho(T) copper-FR4 transient diffusion (adiabatic bound only).",
    )
    parser.add_argument("--strict", action="store_true", help="Return 1 on fail, 2 on unknown.")
    parser.add_argument("--pretty", action="store_true")


def _parse_mapping(items):
    result = {}
    for item in items:
        ref, sep, val = item.partition("=")
        if not sep or not ref or ref in result:
            raise ValueError("expected unique REF=AMPS entries")
        result[ref] = val
    return result


def execute(args):
    from eprjphys.services.layout_audit_service import run_ampacity_screen

    pulse_duration_s = (
        args.pulse_duration_ms * 1.0e-3 if args.pulse_duration_ms is not None else None
    )
    result = run_ampacity_screen(
        args.board,
        sheet=args.sheet,
        ratings=_parse_mapping(args.rating),
        loads=_parse_mapping(args.load),
        paths=args.path,
        rise_c=args.rise_c,
        copper_um=args.copper_um,
        layer_um=_parse_mapping(args.layer_um),
        plating_um=args.plating_um,
        local_heating=args.local_heating,
        pulse_current_a=args.pulse_current,
        pulse_duration_s=pulse_duration_s,
        pulse_i2t_a2s=args.pulse_i2t,
        pulse_ambient_c=args.pulse_ambient_c,
        pulse_tg_c=args.pulse_tg_c,
        pulse_coupled=not args.no_pulse_coupled,
        strict=args.strict,
    )
    print(
        json.dumps(
            result.report,
            ensure_ascii=False,
            indent=2 if args.pretty else None,
            allow_nan=False,
        )
    )
    return result.exit_code


if __name__ == "__main__":
    import argparse

    cli = argparse.ArgumentParser()
    add_arguments(cli)
    raise SystemExit(execute(cli.parse_args()))
