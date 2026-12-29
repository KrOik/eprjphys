"""Command-line interface for layout audit."""

from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path

from eprjphys.cli.ampacity import metal_arguments
from eprjphys.solvers import (
    ampacity,
    layout_choice,
    layout_gate,
    native_audit,
)
from eprjphys.solvers.assembly_check import check_assembly, read_root
from eprjphys.solvers.copper_loops import check_loops
from eprjphys.solvers.layout_audit import SCHEMA, audit


def add_arguments(parser):
    parser.add_argument("board", type=Path)
    parser.add_argument(
        "--drc-count",
        type=int,
        action="append",
        dest="drc_counts",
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


def _default_clearance(board_path):
    pro = board_path.with_suffix(".kicad_pro")
    if board_path.suffix.lower() != ".kicad_pcb" or not pro.is_file() or pro.is_symlink():
        return None
    try:
        config = json.loads(pro.read_text(encoding="utf-8-sig"))
        rules = config.get("board", {}).get("design_settings", {}).get("rules", {})
        values = [
            rules.get("min_clearance"),
            *(
                r.get("clearance")
                for r in config.get("net_settings", {}).get("classes", [])
                if r.get("name") == "Default"
            ),
        ]
        return max(
            (n for n in values if type(n) in (float, int) and math.isfinite(n) and n > 0),
            default=None,
        )
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _report(args):
    from eprjphys.adapters import load_board
    from eprjphys.adapters.kicad_project import _resolve_source_path

    path = args.board
    if args.resolutions and not args.gate:
        raise ValueError("--resolutions requires --gate")
    if path.suffix.lower() in {".kicad_pcb", ".kicad_pro"} or path.is_dir():
        path = _resolve_source_path(path)
    is_kicad = path.suffix.lower() == ".kicad_pcb"
    if args.sheet and Path(args.sheet).name != args.sheet:
        raise ValueError("expected a local schematic basename")
    inputs = layout_gate.project_hashes(path, args.sheet) if args.gate else {}
    refs = ([args.baseline] if args.baseline else []) + args.candidate
    if len(refs) > 32:
        raise ValueError("at most 32 other candidates")

    def reference_hashes():
        return {f"candidate/{i}": native_audit.sha256(p) for i, p in enumerate(refs, 1)}

    hashes = reference_hashes()
    reports = [json.loads(p.read_text(encoding="utf-8-sig")) for p in refs]
    digest = native_audit.sha256(path)
    board = load_board(path)
    bodies, root, placement = {}, None, {}
    if is_kicad:
        root = read_root(path)
        assembly, bodies = check_assembly(
            root,
            board,
            fab_gap=args.fab_gap_mm,
            courtyard_gap=args.courtyard_gap_mm,
            placement=placement,
        )
    else:
        assembly = dict(
            status="unchecked",
            findings=[],
            coverage={},
            unknown=["no supported nominal fabrication and courtyard source"],
        )
    loops = check_loops(board, root)
    descriptions = {}
    if args.sheet:
        sheet = path.parent / args.sheet
        if (
            sheet.name != args.sheet
            or sheet.suffix != ".kicad_sch"
            or sheet.resolve().parent != path.resolve().parent
            or sheet.is_symlink()
        ):
            raise ValueError("expected a local schematic basename")
        descriptions = ampacity._sheet_ratings(board, sheet)

    def mapping(rows):
        out = {}
        for row in rows:
            ref, _, value = row.partition("=")
            if not ref or ref in out:
                raise ValueError("expected unique REF=AMPS")
            out[ref] = ampacity._positive(value)
        return out

    metal = dict(
        copper_um=args.copper_um, layer_um=mapping(args.layer_um), plating_um=args.plating_um
    )
    routing = dict(
        pairs=args.signal_pair,
        trunks=args.trunk,
        returns=args.return_path,
        gap=args.pair_gap_mm,
        unpaired=args.unpaired_mm,
        stub=args.stub_mm,
        return_gap=args.return_gap_mm,
        balanced_vias=args.balanced_vias,
        max_vias=args.pair_max_vias,
        max_skew=args.pair_max_skew_mm,
        search_clearance=args.search_clearance_mm
        if args.search_clearance_mm is not None
        else _default_clearance(path),
    )
    result = audit(
        board,
        bodies=bodies,
        sensitive=args.sensitive,
        emitters=args.emitter,
        ratings=mapping(args.rating),
        loads=mapping(args.load),
        rise_c=ampacity._positive(args.rise_c),
        descriptions=descriptions,
        assembly=assembly,
        copper_loops=loops,
        placement=placement,
        heating=args.local_heating,
        paths=[(a, b, ampacity._positive(i)) for a, b, i in args.path],
        metal=metal,
        routing=routing,
        space_options=dict(
            keep_clear=args.keep_clear,
            isolate=[[a, b, ampacity._positive(n)] for a, b, n in args.isolate],
            isolation_mm=args.isolation_mm,
        ),
        loop_options=dict(
            loops=args.functional_loop,
            max_length=args.loop_max_length_mm,
            max_area=args.loop_max_area_mm2,
            max_stretch=args.loop_max_stretch,
        ),
        decap_escape_max_mm=args.decap_escape_max_mm,
        baseline=reports[0] if args.baseline else None,
    )
    result["board_sha256"] = digest
    if args.gate:
        if result["ampacity"] is None:
            # Retain the same empty automatic current screen as the standalone
            # CLI. A non-power fragment still requires a documented scope review.
            result["ampacity"] = ampacity.screen_board(
                board,
                rise_c=args.rise_c,
                heating=args.local_heating,
                descriptions=descriptions,
                **metal,
            )
        try:
            if root is None:
                raise ValueError("native cross-check requires KiCad PCB")
            result["native_drc"] = native_audit.native_check(path, root, assembly)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            result["native_drc"] = dict(status="unchecked", failure=str(exc))
    else:
        result["native_drc"] = dict(status="unchecked")
    if reports:
        result["selection"] = layout_choice.select(result, reports)
        if reference_hashes() != hashes:
            raise ValueError("candidate changed during audit")
    if args.gate:
        result["gate"] = layout_gate.evaluate(result, inputs | hashes, resolutions=args.resolutions)
        result["status"] = result["gate"]["status"]
    else:
        result["gate"] = dict(status="unchecked", reason="run --gate before handoff")
    if reports or args.drc_counts is not None:
        from eprjphys.solvers.layout_recovery import review_iteration

        result["recovery"] = review_iteration(
            result, reports[0] if args.baseline else None, drc_counts=args.drc_counts
        )
    if native_audit.sha256(path) != digest or (
        args.gate and inputs != layout_gate.project_hashes(path, args.sheet)
    ):
        raise ValueError("board or project changed during audit")
    return result


def execute(args):
    try:
        result = _report(args)
    except Exception as exc:
        if not args.gate:
            raise
        result = dict(
            schema=SCHEMA,
            status="unchecked",
            gate=dict(
                schema=layout_gate.SCHEMA,
                status="unchecked",
                exit_code=2,
                failure=f"{type(exc).__name__}: {exc}",
            ),
        )
    print(
        json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None, allow_nan=False)
    )
    if args.gate:
        return result["gate"]["exit_code"]
    if args.strict:
        decision = result.get("comparison", {}).get("decision")
        choice = result.get("selection", {})
        if (
            result["findings"]
            or decision in {"keep_baseline", "review_tradeoff", "unsafe_regression"}
            or (choice and (choice["recommended_index"] != 0 or choice["status"] != "selected"))
        ):
            return 1
        if result["unknown"] or decision == "incomplete":
            return 2
    return 0
