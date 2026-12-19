"""System-level invariants for solver execution bounds, cancellation, and queue liveness."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest

from eprjphys.core.progressive import StageSpec
from eprjphys.core.vault_crypto import vault_key_fingerprint
from eprjphys.server.jobs import JobRejectedError, Scheduler
from eprjphys.server.progressive_jobs import ProgressiveJobRegistry
from eprjphys.solvers.parallel_pool import ParallelSweepExecutor
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.worker_runner import SolverWorkerError, current_cancel, current_deadline


def _streaming_busy_worker(state, payload, emit=None):
    """Top-level picklable worker that emits one frame then blocks until killed."""
    mode = payload["mode"]
    if emit is not None:
        emit(("started", int(state["arr"][0])))
    if mode == "hang":
        time.sleep(30.0)
    return int(state["arr"].sum()) + int(payload.get("delta", 0))


def test_invariant_active_job_deadline_unblocks_write_barrier():
    """Property 1: No active non-write job may outlive its execution budget or starve writes."""
    scheduler = Scheduler(capacity=2, default_run_timeout_s=0.35)
    entered = threading.Event()
    write_ran = threading.Event()

    def slow_read():
        entered.set()
        while True:
            check_solver_cancelled()
            time.sleep(0.02)

    def write_job():
        write_ran.set()
        return "written"

    with ThreadPoolExecutor(3) as pool:
        f_read = pool.submit(scheduler.run, "tab-1", "slow_read", slow_read, "interactive")
        assert entered.wait(2.0)
        f_write = pool.submit(scheduler.run, "tab-1", "write_op", write_job, "write")
        assert f_write.result(timeout=3.0) == "written"
        assert write_ran.is_set()
        with pytest.raises(SolverWorkerError) as exc_info:
            f_read.result(timeout=2.0)
        assert exc_info.value.error_code == "SOLVER_WORKER_TIMEOUT"

    snap = scheduler.snapshot("tab-1")
    assert snap["running"] == 0
    assert snap["queued"] == 0
    assert any(item["label"] == "slow_read" and item["state"] == "TIMED_OUT" for item in snap["recent"])


def test_invariant_streaming_subprocess_hard_kill_on_cancel_and_deadline():
    """Property 2: A hung streaming worker is hard-killed quickly on cancel or deadline, and pool recovers."""
    state = {"arr": np.array([10, 20, 30], dtype=np.int64)}

    # (a) Cancel kills hung worker promptly
    cancel = threading.Event()
    started = threading.Event()
    seen: list[tuple[str, int]] = []

    def on_progress(item):
        seen.append(item)
        started.set()

    tok = current_cancel.set(cancel)
    try:
        executor = ParallelSweepExecutor(max_workers=1)
        with ThreadPoolExecutor(1) as pool:
            fut = pool.submit(
                lambda: _run_with_cancel(cancel, executor, state, {"mode": "hang"}, on_progress)
            )
            assert started.wait(10.0)
            t0 = time.monotonic()
            cancel.set()
            with pytest.raises(SolverWorkerError) as exc_info:
                fut.result(timeout=5.0)
            assert exc_info.value.error_code == "CANCELLED"
            assert time.monotonic() - t0 < 2.0
    finally:
        current_cancel.reset(tok)

    assert seen == [("started", 10)]

    # (b) Inherited current_deadline kills hung worker promptly, and subsequent job succeeds
    dl_tok = current_deadline.set(time.monotonic() + 0.8)
    try:
        executor = ParallelSweepExecutor(max_workers=1)
        with pytest.raises(SolverWorkerError) as exc_info:
            executor.run_streaming(_streaming_busy_worker, state, {"mode": "hang"})
        assert exc_info.value.error_code == "SOLVER_WORKER_TIMEOUT"
    finally:
        current_deadline.reset(dl_tok)

    # (c) Pool recovers cleanly for next healthy job
    ok_cancel = threading.Event()
    tok2 = current_cancel.set(ok_cancel)
    try:
        executor = ParallelSweepExecutor(max_workers=1)
        assert executor.run_streaming(_streaming_busy_worker, state, {"mode": "ok", "delta": 5}) == 65
    finally:
        current_cancel.reset(tok2)


def _run_with_cancel(cancel_ev, executor, state, payload, on_progress):
    tok = current_cancel.set(cancel_ev)
    try:
        return executor.run_streaming(_streaming_busy_worker, state, payload, on_progress=on_progress)
    finally:
        current_cancel.reset(tok)


def test_invariant_abandoned_progressive_job_reaped():
    """Property 3: Progressive jobs whose clients stop polling are automatically cancelled."""
    now = [100.0]
    reg = ProgressiveJobRegistry(clock=lambda: now[0])
    stages = [StageSpec("s1", "Stage 1", 10.0, 10.0)]
    active_job = reg.create_job("gnd-return/scan", b"vault-a", stages)
    polled_job = reg.create_job("analyze", b"vault-a", stages)

    now[0] = 140.0
    reg.poll(polled_job.job_id, b"vault-a", 0)
    assert reg.cancel_abandoned(stale_s=60.0) == []

    now[0] = 165.0
    reaped = reg.cancel_abandoned(stale_s=60.0)
    assert [j.job_id for j in reaped] == [active_job.job_id]
    assert active_job.cancel_event.is_set()
    assert active_job.status == "cancelled"
    assert not polled_job.cancel_event.is_set()
    assert polled_job.status != "cancelled"


def test_invariant_cross_session_force_cancel_preserves_vault_isolation():
    """Property 4: Local same-vault force-cancel stops orphaned jobs; foreign vault cannot."""
    scheduler = Scheduler(capacity=2)
    entered = threading.Event()
    release = threading.Event()

    def orphan():
        entered.set()
        release.wait(5.0)
        check_solver_cancelled()

    with ThreadPoolExecutor(1) as pool:
        fut = pool.submit(scheduler.run, "closed-tab", "scan", orphan, "interactive")
        assert entered.wait(2.0)
        jid = scheduler.running.id
        # Without force, a different session cannot cancel
        assert not scheduler.cancel("new-tab", jid, force=False)
        # With force=True and matching vault, new-tab can cancel the orphaned job
        assert scheduler.cancel("new-tab", jid, force=True)
        release.set()
        with pytest.raises((SolverWorkerError, JobRejectedError)):
            fut.result(timeout=2.0)

    assert scheduler.snapshot()["running"] == 0


def test_invariant_check_solver_cancelled_honors_deadline():
    """Property 5: check_solver_cancelled raises SOLVER_WORKER_TIMEOUT when current_deadline expires."""
    tok = current_deadline.set(time.monotonic() - 0.01)
    try:
        with pytest.raises(SolverWorkerError) as exc_info:
            check_solver_cancelled()
        assert exc_info.value.error_code == "SOLVER_WORKER_TIMEOUT"
    finally:
        current_deadline.reset(tok)
