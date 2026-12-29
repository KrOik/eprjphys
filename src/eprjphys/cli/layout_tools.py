"""CLI for placement, route inspection and creating a new JLC archive."""

from __future__ import annotations

from pathlib import Path

from eprjphys.cli.common import add_pretty_arg


def register(board_sub, action_filter):
    def board_parser(name, description):
        parser = board_sub.add_parser(name, help=description, description=description)
        parser.add_argument("board", type=Path)
        parser.add_argument("--pcb-index", type=int, help="PCB document, starting at 1.")
        add_pretty_arg(parser)
        return parser

    if action_filter in (None, "patterns"):
        p = board_parser("patterns", "Find connection patterns or measure a bound recipe.")
        p.add_argument("--recipe", type=Path, help="JSON with kind, pins and pattern options.")
        p.add_argument("--limit", type=int, default=30, help="Discovery rows (1–200).")
        p.add_argument("--before-board", type=Path, help="Earlier single board, same recipe.")
    if action_filter in (None, "layout-copy"):
        p = board_sub.add_parser(
            "layout-copy", help="Write only to a new single-board .epro2. No native DRC."
        )
        p.add_argument("board", type=Path, help="Saved single-PCB .epro2 source.")
        p.add_argument(
            "--plan",
            type=Path,
            required=True,
            help="Save a full board patterns candidate or a JSON plan with source_sha256.",
        )
        p.add_argument("-o", "--output", type=Path, required=True, help="New .epro2 path.")
        add_pretty_arg(p)
    if action_filter in (None, "route-style"):
        p = board_parser("route-style", "Review routing geometry. No automatic edits or signoff.")
        p.add_argument("--limit", type=int, default=50, help="Finding rows, 0–1000. 0 for counts.")
        p.add_argument(
            "--fragment-mm", type=float, default=0.5, help="Flag shorter straight lines."
        )
        p.add_argument("--diagonal-mm", type=float, default=3.0, help="Long 45 degree lines.")
        p.add_argument(
            "--before-board", type=Path, help="Earlier PCB for DFM and style comparison."
        )
        p.add_argument("--before-pcb-index", type=int, help="Earlier document, starting at 1.")
    if action_filter in (None, "placement-options"):
        p = board_parser("placement-options", "Compare four poses of a two-pad component.")
        p.add_argument("--ref", required=True, help="Footprint reference.")
        p.add_argument(
            "--pair",
            action="append",
            nargs=2,
            metavar=("FROM_PAD", "TO_PAD"),
            help="Same-net REF.PIN pair, starting on the chosen part. Repeat per pad.",
        )
        p.add_argument(
            "--center-mm",
            type=float,
            nargs=2,
            metavar=("X", "Y"),
            help="Trial footprint anchor in mm, Y up. Default: saved anchor.",
        )
        p.add_argument("--gap-mm", type=float, default=0.0, help="Minimum hull gap in mm.")


def run(args):
    from eprjphys.orchestration.project_cache import read_project
    from eprjphys.services.layout_tools import layout_copy, patterns, placement_options, route_style

    if args.command == "layout-copy":
        return layout_copy(args.board, args.plan, args.output)

    project = read_project(args.board, args.pcb_index)
    if args.command == "patterns":
        return patterns(
            project, recipe_path=args.recipe, limit=args.limit, before_board_path=args.before_board
        )
    if args.command == "placement-options":
        return placement_options(
            project,
            ref=args.ref,
            gap_mm=args.gap_mm,
            center_mm=args.center_mm,
            pairs=[dict(from_pad=a, to_pad=b) for a, b in args.pair or ()] or None,
        )
    return route_style(
        project,
        limit=args.limit,
        fragment_mm=args.fragment_mm,
        diagonal_mm=args.diagonal_mm,
        before_board_path=args.before_board,
        before_pcb_index=args.before_pcb_index,
    )
