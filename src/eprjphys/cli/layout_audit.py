"""Command-line interface for layout audit."""

from __future__ import annotations

import json
from pathlib import Path

from eprjphys.cli.ampacity import metal_arguments


def add_arguments(parser):
    parser.add_argument("board", type=Path)
    parser.add_argument(
        "--drc-count", type=int, action="append", dest="drc_counts",
        help="Repeat in time order for one repair target under identical rules. Advice only.",
    )
    parser.add_argument("--baseline", type=Path, help="Earlier layout-audit JSON for this circuit")
    parser.add_argument(
        "--candidate",
        type=Path,
        action="append",
        default=[],
        help="Comparable earlier report, repeatable",
    )
    parser.add_argument("--functional-loop", action="append", default=[], metavar="A.1,B.1,B.2,A.2")
    parser.add_argument(
        "--balanced-vias",
        action="store_true",
        help="Require equal physical via counts on paired main paths",
    )
    parser.add_argument("--pair-max-vias", type=int, help="Maximum physical vias per main path")
    parser.add_argument("--pair-max-skew-mm", type=float)
    parser.add_argument(
        "--search-clearance-mm",
        type=float,
        help="Exploration clearance only. Does not edit or override native rules.",
    )
    parser.add_argument(
        "--keep-clear", action="append", nargs=2, default=[], metavar=("REF", "REF")
    )
    parser.add_argument(
        "--isolate", action="append", nargs=3, default=[], metavar=("NET", "NET", "MM")
    )
    parser.add_argument(
        "--isolation-mm", type=float, help="Default separation for inferred shield domains"
    )
    for limit in ("stretch", "length-mm", "area-mm2"):
        parser.add_argument("--loop-max-" + limit, type=float)
    parser.add_argument("--sensitive", action="append", default=[], metavar="NET")
    parser.add_argument("--emitter", action="append", default=[], metavar="REF")
    parser.add_argument("--sheet", help="Adjacent schematic basename with rating metadata")
    parser.add_argument("--rating", action="append", default=[], metavar="REF=AMPS")
    parser.add_argument("--load", action="append", default=[], metavar="REF=AMPS")
    parser.add_argument("--rise-c", type=float, default=10.0)
    metal_arguments(parser)
    for flag, label in (
        ("signal-pair", ("POS", "NEG")),
        ("trunk", ("FROM", "TO")),
        ("return-path", ("SIGNAL", "RETURN")),
    ):
        parser.add_argument("--" + flag, action="append", nargs=2, default=[], metavar=label)
    for label in ("pair-gap", "unpaired", "stub", "return-gap"):
        parser.add_argument(
            "--" + label + "-mm", type=float, help="Optional route constraint in mm"
        )
    parser.add_argument(
        "--decap-escape-max-mm",
        type=float,
        help="Optional maximum decoupling pad-edge-to-via escape length in mm",
    )
    parser.add_argument(
        "--path", nargs=3, action="append", default=[], metavar=("FROM", "TO", "AMPS")
    )
    parser.add_argument(
        "--local-heating",
        action="store_true",
        help="Add conditional DC copper self-heating evidence for current paths.",
    )
    parser.add_argument("--fab-gap-mm", type=float, default=0.0)
    parser.add_argument("--courtyard-gap-mm", type=float, default=0.0)
    parser.add_argument(
        "--gate",
        action="store_true",
        help="Require saved fills, native and strict DRC, physical and functional evidence.",
    )
    parser.add_argument(
        "--resolutions", type=Path, help="Board-bound evidence manifest for --gate."
    )
    parser.add_argument("--pretty", action="store_true")
    parser.add_argument("--strict", action="store_true")


def _parse_mapping(rows):
    out = {}
    for row in rows:
        ref, sep, value = row.partition("=")
        if not sep or not ref or ref in out:
            raise ValueError("expected unique REF=AMPS")
        out[ref] = value
    return out


def execute(args):
    from eprjphys.services.layout_audit_service import gate_error_report, run_layout_audit

    try:
        ratings = _parse_mapping(args.rating)
        loads = _parse_mapping(args.load)
        layer_um = _parse_mapping(args.layer_um)
    except Exception as exc:
        if not args.gate:
            raise
        report = gate_error_report(exc)
        print(
            json.dumps(
                report,
                ensure_ascii=False,
                indent=2 if args.pretty else None,
                allow_nan=False,
            )
        )
        return int(report["gate"]["exit_code"])

    result = run_layout_audit(
        args.board,
        drc_counts=args.drc_counts,
        baseline=args.baseline,
        candidates=args.candidate,
        functional_loops=args.functional_loop,
        balanced_vias=args.balanced_vias,
        pair_max_vias=args.pair_max_vias,
        pair_max_skew_mm=args.pair_max_skew_mm,
        search_clearance_mm=args.search_clearance_mm,
        keep_clear=args.keep_clear,
        isolate=args.isolate,
        isolation_mm=args.isolation_mm,
        loop_max_stretch=args.loop_max_stretch,
        loop_max_length_mm=args.loop_max_length_mm,
        loop_max_area_mm2=args.loop_max_area_mm2,
        sensitive=args.sensitive,
        emitters=args.emitter,
        sheet=args.sheet,
        ratings=ratings,
        loads=loads,
        rise_c=args.rise_c,
        copper_um=args.copper_um,
        layer_um=layer_um,
        plating_um=args.plating_um,
        signal_pairs=args.signal_pair,
        trunks=args.trunk,
        return_paths=args.return_path,
        pair_gap_mm=args.pair_gap_mm,
        unpaired_mm=args.unpaired_mm,
        stub_mm=args.stub_mm,
        return_gap_mm=args.return_gap_mm,
        decap_escape_max_mm=args.decap_escape_max_mm,
        paths=args.path,
        local_heating=args.local_heating,
        fab_gap_mm=args.fab_gap_mm,
        courtyard_gap_mm=args.courtyard_gap_mm,
        gate=args.gate,
        resolutions=args.resolutions,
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
