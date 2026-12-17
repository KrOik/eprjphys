"""Solver adapters for the standard-library-only progress tracker."""

from __future__ import annotations

from contextlib import suppress
from typing import Literal

from eprjphys.core.progressive import current_progressive_tracker
from eprjphys.core.telemetry import bucket_count, get_telemetry_tracker
from eprjphys.solvers.worker_runner import SolverWorkerError, current_cancel


def check_solver_cancelled() -> None:
    """Honor both signals without changing backend selection or numerical methods."""
    signal = current_cancel.get()
    tracker = current_progressive_tracker()
    local = tracker.cancel_event if tracker is not None else None
    if (signal is not None and signal.is_set()) or (local is not None and local.is_set()):
        raise SolverWorkerError("Cancelled", error_code="CANCELLED")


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
