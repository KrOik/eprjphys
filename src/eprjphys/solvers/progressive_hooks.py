"""Solver adapters for the standard-library-only progress tracker."""

from __future__ import annotations

from contextlib import suppress
from typing import Literal

from eprjphys.core.progressive import current_progressive_tracker
from eprjphys.core.telemetry import bucket_count, get_telemetry_tracker
from eprjphys.solvers.worker_runner import check_solver_cancelled as check_solver_cancelled


def study_progress(stage, detail="", done=0, total=0, *, finish=False):
    """Report only to the matching interactive study, also honor CLI/worker cancellation."""
    check_solver_cancelled()
    tracker = current_progressive_tracker()
    if tracker is None or not tracker.has_stage(stage):
        return
    if finish:
        tracker.finish_stage(stage)
    elif total:
        tracker.update_subprogress(stage, done / total, detail, done, total)
    else:
        tracker.start_stage(stage, detail or None)


def record_progress_hook(
    hook: Literal["cold_dc", "thermal_iteration", "mesh_ports", "freq_batch", "rail_scan"],
    units: int,
) -> None:
    """One fixed action and bucket per hook, never the payload or board identifiers."""
    with suppress(Exception):
        telemetry = get_telemetry_tracker()
        if telemetry.is_enabled:
            telemetry.track(
                "solver.study",
                surface="solver",
                status="ok",
                properties={"study": "progressive_" + hook, "items_bucket": bucket_count(units)},
            )
