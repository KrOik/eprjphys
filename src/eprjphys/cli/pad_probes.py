"""Command-line spelling for board inspect and fixed-pad DC measurements."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from eprjphys.naming import PAD_PROBES

_FEATURE_KINDS: tuple[str, ...] = ("hull", "keepout", "pad", "via", "track", "fill")
_VIEWS = ("catalog", "pads", "nets", "tiles", "outline", "space", "features", "labels")


class _PoseArgument(argparse.Action):
    """Keep the caller's order when relative and absolute inputs are interleaved."""

    def __call__(self, parser: Any, namespace: Any, values: Any, option_string: Any = None) -> None:
        rows = getattr(namespace, self.dest) or []
        rows.append((self.const, *values))
        setattr(namespace, self.dest, rows)


def register_probes(dom: Any) -> None:
    for cmd in PAD_PROBES:
        if cmd.domain not in dom:
            continue
        p = dom[cmd.domain].add_parser(cmd.action, help=cmd.summary, description=cmd.summary)
        p.add_argument("board", metavar="BOARD_PATH", type=Path)
        p.add_argument(
            "--pcb-index", type=int, help="1-based selection from board inspect --view boards."
        )
        p.add_argument("--config", type=Path, help="JSON options using the same keys as MCP.")
        p.add_argument("--pretty", action="store_true", default=argparse.SUPPRESS)
        detail = p.add_mutually_exclusive_group()
        detail.add_argument(
            "--full",
            dest="detail",
            action="store_const",
            const="full",
            help="Include raw evidence for this query.",
        )
        detail.add_argument(
            "--changes-only",
            dest="detail",
            action="store_const",
            const="changes",
            help="Measures relative to the saved board. Requires moves or a second board.",
        )
        p.add_argument(
            "--pair",
            nargs=2,
            action="append",
            metavar=("FROM", "TO"),
            help="Exact REF.PIN endpoints. Repeat for more pairs.",
        )
        p.add_argument("--after-board", help="Compare identical probes on a second saved PCB.")
        p.add_argument("--after-pcb-index", type=int, help="Select the second board document.")
        if cmd.action == "inspect":
            p.add_argument("--ref", action="append", help="Part reference. Omit all for catalog.")
            p.add_argument(
                "--pad", action="append", help="Exact REF.PIN in pads, plus all pads of --ref."
            )
            p.add_argument(
                "--view",
                choices=("boards", *_VIEWS),
                help="Browse the project or PCB. labels returns free silkscreen text anchors.",
            )
            p.add_argument(
                "--column",
                action="append",
                dest="columns",
                help="Return this directory column. Repeat in order.",
            )
            p.add_argument("--net", action="append", help="Exact net name, repeat as needed.")
            p.add_argument("--search", help="Substring in the selected index.")
            p.add_argument(
                "--kind",
                action="append",
                dest="kinds",
                choices=_FEATURE_KINDS,
                help="Saved features intersecting --bbox-mm. Repeat to combine kinds.",
            )
            p.add_argument("--layer", help="Component face, pad, silkscreen or feature layer.")
            p.add_argument(
                "--bbox-mm",
                type=float,
                nargs=4,
                metavar=("XMIN", "YMIN", "XMAX", "YMAX"),
                help="Select anchors/centers (upper bounds excluded), clip hulls for space, "
                "or intersect a closed window for features.",
            )
            p.add_argument("--tile-mm", type=float, help="Tile pitch for --view tiles.")
            p.add_argument(
                "--include-feature-counts",
                action="store_true",
                default=None,
                help="Count saved objects in the closed --bbox-mm window alongside --view space.",
            )
            p.add_argument("--offset", type=int, help="Resume at page.next_offset.")
            p.add_argument(
                "--move",
                nargs=4,
                action=_PoseArgument,
                metavar=("REF", "DX_MM", "DY_MM", "CCW_DEG"),
                help="Preview rotation then translation. With --after-board, check the "
                "expected pose against saved geometry.",
            )
            for unit in ("mm", "mil"):
                p.add_argument(
                    "--pose-" + unit,
                    dest="move",
                    const="pose_" + unit,
                    nargs=4,
                    action=_PoseArgument,
                    metavar=("REF", "X", "Y", "CCW_DEG"),
                    help=f"Preview or verify an absolute board pose in {unit}, +Y up. "
                    "Use one move or pose per reference.",
                )
            p.add_argument("--radius-mm", type=float, help="Neighborhood radius (default 2 mm).")
            p.add_argument("--clearance-mm", type=float, help="Copper gap screening threshold.")
            p.add_argument(
                "--limit",
                type=int,
                help="Rows per directory page (default 16) or per local part/category "
                "(default 8), from 1 to 200.",
            )
            p.add_argument(
                "--include-routes",
                action="store_true",
                default=None,
                help="Follow copper on the saved board only.",
            )
        else:
            p.add_argument(
                "--current-a", type=float, help="Test current per pair (default 0.01 A)."
            )
            p.add_argument(
                "--source", action="append", help="Source REF.PIN for simultaneous loads."
            )
            p.add_argument(
                "--sink",
                nargs=2,
                action="append",
                metavar=("PAD", "AMPS"),
                help="Load REF.PIN and current. Use with --source instead of --pair.",
            )
            p.add_argument("--dx-mm", type=float, help="Mesh pitch (default 0.15 mm).")
            p.add_argument(
                "--grid-origin-mm",
                type=float,
                nargs=2,
                metavar=("X", "Y"),
                help="Common grid vertex for both saved boards and pitches (default 0 0).",
            )
            p.add_argument(
                "--check-dx-mm", type=float, help="Repeat at this finer pitch for sensitivity."
            )
            p.add_argument(
                "--port-radius-mm",
                type=float,
                help="Circular contact radius at each pad centre in mm. Omit for full pad areas.",
            )
            p.add_argument(
                "--max-grid-cells",
                type=int,
                help="Cell budget per mesh (default 500000, up to 2000000). No auto-coarsening.",
            )
            p.add_argument("--temp-c", type=float, help="Copper temperature (default 25 C).")


def run(args: argparse.Namespace) -> dict[str, Any]:
    from eprjphys.services.board_service import run_probe

    cfg = json.loads(args.config.read_text(encoding="utf-8-sig")) if args.config else {}
    if not isinstance(cfg, dict):
        raise ValueError("Expected JSON object with probe options.")
    flags: dict[str, Any] = dict(
        response_detail=args.detail,
        pcb_index=args.pcb_index,
        after_board_path=args.after_board,
        after_pcb_index=args.after_pcb_index,
    )
    if args.pair:
        flags["pairs"] = [dict(from_pad=a, to_pad=b) for a, b in args.pair]
    if args.command == "inspect":
        flags.update(refs=args.ref, pad_names=args.pad, nets=args.net)
        if args.move:
            flags["moves"] = [
                {"refdes": r, mode: [float(x), float(y), float(rot)]}
                if mode
                else dict(refdes=r, dx_mm=float(x), dy_mm=float(y), rotate_deg=float(rot))
                for mode, r, x, y, rot in args.move
            ]
        keys = (
            "view",
            "columns",
            "kinds",
            "search",
            "layer",
            "bbox_mm",
            "include_feature_counts",
            "tile_mm",
            "offset",
            "radius_mm",
            "clearance_mm",
            "limit",
            "include_routes",
        )
    else:
        flags["sources"] = args.source
        if args.sink:
            flags["sinks"] = [dict(pad=p, current_a=float(i)) for p, i in args.sink]
        keys = (
            "current_a",
            "dx_mm",
            "check_dx_mm",
            "grid_origin_mm",
            "max_grid_cells",
            "temp_c",
            "port_radius_mm",
        )
    flags.update({k: getattr(args, k) for k in keys})
    for key, value in flags.items():
        if value is not None:
            if key in cfg:
                raise ValueError(f"Specify {key} in either --config or CLI flags, not both.")
            cfg[key] = value
    detail = cfg.pop("response_detail", "compact")
    action = "neighborhood" if args.command == "inspect" else args.command
    result, _ = run_probe(action, args.board, cfg, detail=detail)
    if detail != "full" and "baseline" in result:
        from eprjphys.orchestration.compact_views import compact_probe

        return compact_probe(result, changes_only=detail == "changes")
    return result
