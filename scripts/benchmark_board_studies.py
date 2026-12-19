"""Time read-only PCB checks separately from parsing and response encoding.

Example: python scripts/benchmark_board_studies.py board.epro2 --performance \
    --cases checklist readiness xtalk pdntarget channel padcheck dfm

One JSON record per step. No PCB files, results or net names are exported.
Study result caches are bypassed. Component and section caches may be warm.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from time import perf_counter


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("board", type=Path)
    parser.add_argument("--intent", type=Path)
    parser.add_argument("--net", action="append", help="Signal net (repeat for a pair)")
    parser.add_argument("--performance", action="store_true")
    parser.add_argument(
        "--solver-sequence",
        action="store_true",
        help="Time raw channel/PDN/layout solves in one board session, with intermediate reuse.",
    )
    parser.add_argument(
        "--cases",
        nargs="+",
        default=["checklist", "impedance", "ground-preview"],
        choices=[
            "checklist",
            "readiness",
            "impedance",
            "fabband",
            "channel",
            "channel-eq",
            "channel-limit",
            "layout",
            "xtalk",
            "pdntarget",
            "ground-preview",
            "ground",
            "padcheck",
            "dfm",
        ],
    )
    args = parser.parse_args()
    os.environ["DO_NOT_TRACK"] = "1"
    from contextlib import ExitStack
    from dataclasses import asdict, is_dataclass

    from eprjphys.adapters import load_board
    from eprjphys.core.intent import draft_power_intent_from_board, load_power_intent
    from eprjphys.core.payload import dumps_canonical
    from eprjphys.core.performance_mode import performance_budget_scope
    from eprjphys.pipeline import compute_geometry_hash, identify_board_gnd_noise
    from eprjphys.server.board_studies import study_payload
    from eprjphys.server.http_bridge import _fast_dumps_canonical
    from eprjphys.solvers.board_studies import ChannelCache, run_study
    from eprjphys.solvers.copper_dfm import run_copper_dfm
    from eprjphys.solvers.decap_mounting import MountingCache
    from eprjphys.solvers.impedance import scan_board_impedance
    from eprjphys.solvers.layout_pitfalls import LayoutCache, audit_layout
    from eprjphys.solvers.padcheck_2d import run_padcheck

    def measure(case, solve, *, encode=True):
        start = perf_counter()
        result = solve()
        solved = perf_counter()
        row = {"case": case, "elapsed_s": round(solved - start, 4)}
        if encode:
            if is_dataclass(result):
                result = asdict(result)
            if args.solver_sequence:
                raw = dumps_canonical(
                    {k: v for k, v in result.items() if k != "integrity_seal"}
                ).encode()
                row["sha256"] = hashlib.sha256(raw).hexdigest()
                size = len(raw)
            else:
                size = len(_fast_dumps_canonical(result).encode("utf-8"))
            row.update(encode_s=round(perf_counter() - solved, 4), json_bytes=size)
            row["counts"] = {k: len(v) for k, v in result.items() if isinstance(v, list)}
        print(json.dumps(row, ensure_ascii=False), flush=True)
        return result

    board = measure("load", lambda: load_board(args.board), encode=False)
    digest = measure("hash", lambda: compute_geometry_hash(board), encode=False)
    intent = measure(
        "intent",
        lambda: (
            load_power_intent(args.intent) if args.intent else draft_power_intent_from_board(board)
        ),
        encode=False,
    )

    def run(case):
        if case == "padcheck":
            return run_padcheck(board)
        if case == "dfm":
            return run_copper_dfm(board)
        if case == "impedance":
            return scan_board_impedance(board, nets=args.net).to_compact_dict(top_n=20)
        if case in {"ground-preview", "ground"}:
            return identify_board_gnd_noise(
                board, intent=intent, preview=case == "ground-preview", _geometry_hash=digest
            )
        if case == "layout":
            return audit_layout(board, intent)
        cfg = {}
        if case in {"channel-eq", "channel-limit"}:
            cfg.update(equalization="auto", ctle_max_db=6, dfe_taps=2, rj_ps=0.5)
            if case == "channel-limit":
                cfg["profile_overrides"] = {"min_eye_mv": 130.0}
            case = "channel"
        if case in {"channel", "xtalk", "fabband"} and args.net:
            cfg["nets"] = args.net
        if case == "channel":
            cfg["spectrum"] = False
        if case == "checklist":
            case = "readiness"
            cfg["include_layout"] = False
        if args.solver_sequence and case in {"channel", "pdntarget"}:
            return run_study(board, intent, case, cfg)
        return study_payload(
            board,
            intent,
            case,
            cfg,
            "ext_ui",
            geometry_hash=digest,
            force_refresh=True,
            cache_dir=None,
        )

    with performance_budget_scope(args.performance, ratio=0.95) as budget:
        print(
            json.dumps(
                dict(
                    traces=len(board.traces),
                    pads=len(board.pads),
                    vias=len(board.vias),
                    perf_threads=budget.cpu_threads if budget else None,
                )
            ),
            flush=True,
        )
        with ExitStack() as stack:
            if args.solver_sequence:
                stack.enter_context(ChannelCache().scope(board))
                stack.enter_context(MountingCache().scope(board))
                stack.enter_context(LayoutCache().scope(board))
            for name in args.cases:
                measure(name, lambda name=name: run(name))


if __name__ == "__main__":
    main()
