"""Read a single saved PCB for the local pad and copper gates through either client."""

from __future__ import annotations

import math
from pathlib import Path

from .project_cache import Project, read_project


def run_pcb_gate(
    action: str,
    path: Path,
    *,
    pcb_index: int | None = None,
    project: Project | None = None,
    strict: bool = False,
    rules: dict | None = None,
    design: dict | None = None,
    min_score: float | None = None,
) -> dict:
    selected = project.select(pcb_index) if project else read_project(path, pcb_index)
    selected.require_single()
    board = selected.board
    if action == "padcheck":
        from eprjphys.solvers.padcheck_2d import run_padcheck

        report = run_padcheck(board, strict=strict, rules=rules)
    elif action == "dfm":
        from eprjphys.solvers.copper_dfm import run_copper_dfm

        if min_score is not None and (not math.isfinite(min_score) or not 0 <= min_score <= 100):
            raise ValueError("min_score must be between 0 and 100.")
        report = run_copper_dfm(board, rules=rules, design=design, strict=strict)
        if min_score is not None:
            report["min_score"] = min_score
            report["min_score_passed"] = report["summary"]["score"] >= min_score
            if not report["min_score_passed"]:
                report.update(ok=False, verdict="fail")
    else:
        raise ValueError("Expected padcheck or dfm.")
    return {**report, **selected.scope, "board_name": board.name, "board_modified_on_disk": False}
