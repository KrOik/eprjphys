"""Admission under mixed panel traffic, host pressure and write barriers."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic

from eprjphys.core import performance_mode as perf
from eprjphys.server.jobs import Scheduler
from eprjphys.solvers import parallel_pool


def _wait(scheduler, predicate):
    # A queued request does not wake other waiters until a permit changes.
    deadline = monotonic() + 5
    with scheduler.cv:
        while not predicate():
            assert monotonic() < deadline, scheduler.snapshot()
            scheduler.cv.wait(0.02)


def _run(scheduler, gate, performance=False, resource="solve", lane="interactive"):
    with perf.performance_budget_scope(performance):
        return scheduler.run("panel", resource, lambda: gate.wait(10), lane, resource=resource)


def test_cpu_and_available_memory_bound_the_same_host_budget(monkeypatch):
    monkeypatch.setattr(perf.os, "cpu_count", lambda: 16)
    # 5.5 GiB available minus 2.5 GiB reserved for the host leaves three slots.
    monkeypatch.setattr(perf, "_detect_system_memory_mb", lambda: (16384, 5632))
    assert Scheduler().capacity == 3
    monkeypatch.setattr(perf, "_detect_system_memory_mb", lambda: (32768, 24576))
    assert Scheduler().capacity == 6
    monkeypatch.setattr(perf.os, "cpu_count", lambda: 4)
    assert Scheduler().capacity == 2


def test_ordinary_and_performance_share_ceiling_and_recover_while_queued(monkeypatch):
    free = 3200
    monkeypatch.setattr(perf.os, "cpu_count", lambda: 32)
    monkeypatch.setattr(perf, "_detect_system_memory_mb", lambda: (65536, free))
    scheduler = Scheduler()
    assert scheduler.limits() == dict(normal=2, performance=2, light=4, parse=2)
    gate = Event()
    with ThreadPoolExecutor(12) as pool:
        try:
            normal = [pool.submit(_run, scheduler, gate) for _ in range(3)]
            _wait(scheduler, lambda: len(scheduler.active) == 2 and len(scheduler.waiting) == 1)
            fast = [pool.submit(_run, scheduler, gate, True) for _ in range(7)]
            _wait(scheduler, lambda: len(scheduler.waiting) == 8)
            # No job finishes and no further submission wakes up the queue.
            free = 48000
            _wait(scheduler, lambda: len(scheduler.active) == 8)
            assert scheduler.capacity == 8
            assert sum(not j.performance for j in scheduler.active.values()) == 2
            free = 800
            with scheduler.cv:
                scheduler._sample_at = 0
                assert scheduler.limits() == dict(normal=1, performance=2, light=4, parse=1)
                assert len(scheduler.active) == 8
                assert scheduler._next() is None
                assert all(not j.cancelled.is_set() for j in scheduler.active.values())
        finally:
            gate.set()
        assert all(f.result() for f in normal + fast)


def test_independent_queues_cannot_overtake_write():
    scheduler = Scheduler(capacity=2)
    gate, write, late = Event(), Event(), Event()
    with ThreadPoolExecutor(14) as pool:
        try:
            jobs = [
                pool.submit(_run, scheduler, gate, False, kind)
                for kind in ("solve", "parse", "light")
                for _ in range({"solve": 3, "parse": 3, "light": 5}[kind])
            ]
            _wait(scheduler, lambda: len(scheduler.active) == 8 and len(scheduler.waiting) == 3)
            barrier = pool.submit(_run, scheduler, write, False, "solve", "write")
            _wait(scheduler, lambda: len(scheduler.waiting) == 4)
            query = pool.submit(scheduler.run, "late", "lookup", late.set, resource="light")
            _wait(scheduler, lambda: len(scheduler.waiting) == 5)
            gate.set()
            _wait(scheduler, lambda: any(j.lane == "write" for j in scheduler.active.values()))
            assert not late.is_set()
            assert len(scheduler.active) == 1
        finally:
            gate.set()
            write.set()
        query.result()
        assert late.is_set() and barrier.result() and all(job.result() for job in jobs)


def test_concurrent_sweeps_share_cpu_and_memory(monkeypatch):
    monkeypatch.setattr(perf.os, "cpu_count", lambda: 16)
    monkeypatch.setattr(perf, "_detect_system_memory_mb", lambda: (32768, 8192))
    monkeypatch.setattr(parallel_pool, "_detect_system_memory_mb", lambda: (32768, 8192))
    scheduler = Scheduler(capacity=2)
    gate = Event()
    with ThreadPoolExecutor() as pool:
        first = pool.submit(_run, scheduler, gate)
        try:
            _wait(scheduler, lambda: len(scheduler.active) == 1)
            with perf.performance_budget_scope(True):

                def sweep():
                    executor = parallel_pool.ParallelSweepExecutor(worker_memory_mb=1024)
                    assert executor.cpu_threads == 6
                    assert executor.plan(30, 10_000).workers == 2
                    assert executor.plan(30, 1_000_000).workers == 5

                scheduler.run("panel", "sweep", sweep)
            assert perf.active_solve_count.get() is None
        finally:
            gate.set()
        assert first.result()
