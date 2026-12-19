"""Solver adapters for the standard-library-only progress tracker."""

from __future__ import annotations

import time
from contextlib import suppress
from typing import Literal

from eprjphys.core.progressive import current_progressive_tracker
from eprjphys.core.telemetry import bucket_count, get_telemetry_tracker
from eprjphys.solvers.worker_runner import SolverWorkerError, current_cancel, current_deadline


def check_solver_cancelled() -> None:
    """Honor cancel signals and execution deadlines without changing numerical methods."""
    deadline = current_deadline.get()
    if deadline is not None and time.monotonic() >= deadline:
        raise SolverWorkerError("Execution timed out", error_code="SOLVER_WORKER_TIMEOUT")
    signal = current_cancel.get()
    tracker = current_progressive_tracker()
    local = tracker.cancel_event if tracker is not None else None
    if (signal is not None and signal.is_set()) or (local is not None and local.is_set()):
        raise SolverWorkerError("Cancelled", error_code="CANCELLED")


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
