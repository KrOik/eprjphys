"""Command-line interface for ampacity."""

from __future__ import annotations

import hashlib
from pathlib import Path

from eprjphys.solvers.ampacity import (
    positive_float as _positive,
)
from eprjphys.solvers.ampacity import (
    screen_board,
)
from eprjphys.solvers.ampacity import (
    sheet_ratings as _sheet_ratings,
)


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
    parser.add_argument("--strict", action="store_true", help="Return 1 on fail, 2 on unknown.")
    parser.add_argument("--pretty", action="store_true")


def execute(args):
    import json

    from eprjphys.adapters import load_board
    from eprjphys.adapters.jlc_schematic import extract_project_pinout

    def mapping(items):
        result = {}
        for item in items:
            ref, sep, val = item.partition("=")
            if not sep or not ref or ref in result:
                raise ValueError("expected unique REF=AMPS entries")
            result[ref] = _positive(val)
        return result

    from eprjphys.adapters.kicad_project import resolve_source_path as _resolve_source_path

    path = _resolve_source_path(args.board) if args.board.suffix == ".kicad_pro" else args.board
    digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
    board = load_board(args.board)
    descriptions = {}
    if args.sheet:
        sheet = args.board.parent / args.sheet
        if (
            sheet.name != args.sheet
            or sheet.suffix != ".kicad_sch"
            or sheet.resolve().parent != args.board.resolve().parent
            or sheet.is_symlink()
        ):
            raise ValueError("sheet must be a local .kicad_sch basename")
        descriptions = _sheet_ratings(board, sheet)
    pinout = extract_project_pinout(args.board, board=board)
    report = screen_board(
        board,
        ratings=mapping(args.rating),
        loads=mapping(args.load),
        paths=args.path,
        rise_c=args.rise_c,
        copper_um=args.copper_um,
        layer_um=mapping(args.layer_um),
        plating_um=args.plating_um,
        pinout=pinout,
        descriptions=descriptions,
        heating=args.local_heating,
    )
    if digest is not None:
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("board changed during ampacity screen")
        report["board_sha256"] = digest
    print(
        json.dumps(report, ensure_ascii=False, indent=2 if args.pretty else None, allow_nan=False)
    )
    return {"pass": 0, "fail": 1, "unknown": 2}[report["status"]] if args.strict else 0


if __name__ == "__main__":
    import argparse

    cli = argparse.ArgumentParser()
    add_arguments(cli)
    raise SystemExit(execute(cli.parse_args()))
