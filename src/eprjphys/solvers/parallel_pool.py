"""Ordered, bounded CPU sweeps over trusted in-process solver state.

This pool is *not* the isolated plugin runner. Only library callables and
locally constructed objects go through multiprocessing. Neither the shared
descriptors nor the Python object metadata are part of a public wire format.
"""

from __future__ import annotations

import atexit
import contextlib
import io
import math
import multiprocessing as mp
import os
import pickle
import threading
import time
import weakref
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
from dataclasses import dataclass
from multiprocessing.connection import wait
from multiprocessing.shared_memory import SharedMemory
from typing import Any

import numpy as np
from threadpoolctl import threadpool_limits

from eprjphys.core.performance_mode import (
    DEFAULT_UI_RAM_HEADROOM_MB,
    active_solve_count,
    current_performance_budget,
    lower_current_process_priority,
)
from eprjphys.core.performance_mode import (
    detect_system_memory_mb as _detect_system_memory_mb,
)
from eprjphys.core.telemetry import get_telemetry_tracker

from .progressive_hooks import check_solver_cancelled
from .worker_runner import SolverWorkerError, current_cancel, current_deadline

_THREAD_ENV = (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "BLIS_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "NUMEXPR_NUM_THREADS",
)


class _SweepThreads:
    """Keep concurrent sparse sweeps from each launching a full BLAS pool."""

    def __init__(self):
        self.lock = threading.Lock()
        self.users = 0
        self.limiter = None

    @contextlib.contextmanager
    def limit(self):
        # BLAS limits are process-wide and apply in BOTH normal and performance
        # modes. Only the last overlapping sweep restores them, even if an earlier
        # sweep is cancelled out of order.
        with self.lock:
            if not self.users:
                self.limiter = threadpool_limits(limits=1, user_api="blas")
            self.users += 1
        try:
            yield
        finally:
            with self.lock:
                self.users -= 1
                if not self.users:
                    limiter = self.limiter
                    self.limiter = None
                    if limiter is not None:
                        limiter.restore_original_limits()


sweep_threads = _SweepThreads()


@dataclass(frozen=True, slots=True)
class _Layout:
    name: str
    metadata: bytes
    spans: tuple[tuple[int, int], ...]


class _PinnedBytes(np.ndarray):
    """An escaping NumPy view must keep the OS mapping alive until its last use."""

    block: SharedMemory


def _pinned_memory(block):
    pin = np.ndarray(block.size, np.uint8, buffer=block.buf).view(_PinnedBytes)
    pin.block = block
    return memoryview(pin)


@dataclass(frozen=True, slots=True)
class _OutputRows:
    name: str
    shape: tuple[int, int]

    def writer(self, start, count):
        # The parent assigns disjoint consecutive rows. A worker never receives
        # a writeable mapping of the input operators.
        data = _pinned_memory(SharedMemory(name=self.name))
        # Windows reports the page-rounded mapping size when attaching by name.
        width = self.shape[1]
        return np.frombuffer(
            data,
            np.complex128,
            count=count * width,
            offset=start * width * np.dtype(np.complex128).itemsize,
        ).reshape(count, width)


@contextlib.contextmanager
def shared_complex_rows(count: int, width: int):
    """Keep whole-board complex results off process pipes and out of pickle.

    The parent sees immutable views. Rows are consumed only after *every*
    worker succeeds, and are discarded unconditionally on cancellation.
    """
    block = SharedMemory(create=True, size=count * width * np.dtype(np.complex128).itemsize)
    try:
        data = _pinned_memory(block).toreadonly()
        yield (
            _OutputRows(block.name, (count, width)),
            np.frombuffer(data, np.complex128).reshape(count, width),
        )
    finally:
        # The backing handle closes with the last row view (_PinnedBytes).
        block.unlink()


def _restore_array(buffer, dtype, shape, order):
    return np.frombuffer(buffer, dtype=dtype).reshape(shape, order=order)


class _ArrayPickler(pickle.Pickler):
    """Keep strided slices out of pickle's writeable, in-band fallback."""

    def reducer_override(self, obj):
        if not isinstance(obj, np.ndarray):
            return NotImplemented
        if obj.dtype.hasobject:
            raise TypeError("Cannot share process-local object pointers.")
        if not (obj.flags.c_contiguous or obj.flags.f_contiguous):
            obj = np.ascontiguousarray(obj)
        order = "C" if obj.flags.c_contiguous else "F"
        return _restore_array, (pickle.PickleBuffer(obj), obj.dtype, obj.shape, order)


class SharedArrayBundle:
    """One aligned, immutable snapshot for an entire batch, including CSR/CSC.

    Protocol 5 keeps the NumPy buffers (including sparse data/indices/indptr)
    out of the object metadata. Copy them *once* into the owner segment. Each
    consumer reconstructs the object graph over read-only views without copies.
    Only the owner unlinks. As with mmap, release views before leaving the scope
    for immediate reclamation, especially on Windows.
    """

    def __init__(self, state: Any):
        buffers = []
        stream = io.BytesIO()
        _ArrayPickler(stream, protocol=5, buffer_callback=buffers.append).dump(state)
        metadata = stream.getvalue()
        spans = []
        size = 0
        for item in buffers:
            start = (size + 63) & ~63
            size = start + item.raw().nbytes
            spans.append((start, size))

        self._block = SharedMemory(create=True, size=max(1, size))
        self._unlink = weakref.finalize(self, self._block.unlink)
        self.descriptor = _Layout(self._block.name, metadata, tuple(spans))
        self._state = None
        try:
            for item, (start, end) in zip(buffers, spans, strict=True):
                self._block.buf[start:end] = item.raw()
        except BaseException:
            self.close()
            raise

    @classmethod
    def attach(cls, descriptor: _Layout) -> SharedArrayBundle:
        result = cls.__new__(cls)
        result._unlink = None
        result._block = SharedMemory(name=descriptor.name)
        result.descriptor = descriptor
        result._state = None
        return result

    @property
    def views(self) -> Any:
        if self._block is None:
            raise RuntimeError("Shared array bundle is closed")
        if self._state is None:
            data = _pinned_memory(self._block).toreadonly()
            # Only metadata constructed by this parent, never bytes from the
            # mapping, HTTP, a plugin, a cache file, or any other external source.
            self._state = pickle.loads(
                self.descriptor.metadata,
                buffers=(data[lo:hi] for lo, hi in self.descriptor.spans),
            )
        return self._state

    def __getitem__(self, name: str) -> Any:
        return self.views[name]

    def unlink(self) -> None:
        if self._unlink is not None:
            self._unlink()

    def close(self) -> None:
        if self._block is None:
            return
        try:
            self.unlink()
        finally:
            if self._state is None:
                self._block.close()
            # When views have been mapped, _PinnedBytes holds the last reference
            # to SharedMemory. Its destructor closes the handle on view release.
            self._state = self._block = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


@dataclass(frozen=True, slots=True)
class SweepPlan:
    backend: str
    workers: int
    blas_threads: int


def _check(deadline):
    check_solver_cancelled()
    if deadline is not None and time.monotonic() >= deadline:
        raise SolverWorkerError("Sweep timed out", error_code="SOLVER_WORKER_TIMEOUT")


def _run_shared(args, emit=None):
    fn, descriptor, batch = args
    with SharedArrayBundle.attach(descriptor) as shared:
        if emit is not None:
            return fn(shared.views, batch, emit)
        return fn(shared.views, batch)


def _set_thread_env(threads):
    value = str(max(1, int(threads)))
    for key in _THREAD_ENV:
        os.environ[key] = value


def _init_worker(threads):
    _set_thread_env(threads)
    lower_current_process_priority()


def _serve(pipe, threads):
    """Warm once, then execute exactly one contiguous band per lease."""
    _init_worker(threads)
    with threadpool_limits(limits=max(1, int(threads)), user_api="blas"), pipe:
        pipe.send((True, None))
        while True:
            try:
                args = pipe.recv()
            except EOFError:
                return
            try:
                if len(args) == 4 and args[3]:
                    result = _run_shared(args[:3], emit=lambda item: pipe.send(("progress", item)))
                else:
                    result = _run_shared(args[:3])
            except Exception as exc:
                pipe.send((False, exc))
            else:
                pipe.send((True, result))
                del result
            finally:
                del args


DEFAULT_POOL_IDLE_TIMEOUT_S: float = 45.0


class _ResidentPool:
    """A single lease per host process. Abort only the current sweep.

    Parallel requests queue cancellably rather than independently allocating
    the full machine budget. No stale jobs or shared mappings survive an abort,
    and idle resident workers are automatically reaped after `idle_timeout_s`.
    """

    def __init__(self, *, idle_timeout_s: float = DEFAULT_POOL_IDLE_TIMEOUT_S):
        self.lock = threading.Lock()
        self.plan = None
        self.workers = []
        self.idle_timeout_s = max(0.0, float(idle_timeout_s))
        self._reaper: threading.Timer | None = None
        self._last_activity: float = 0.0
        self._generation: int = 0

    def _cancel_reaper_locked(self) -> None:
        timer, self._reaper = self._reaper, None
        if timer is not None:
            timer.cancel()

    def _arm_reaper_locked(self) -> None:
        self._cancel_reaper_locked()
        if self.idle_timeout_s <= 0.0 or not self.workers:
            return
        self._last_activity = time.monotonic()
        gen = self._generation
        timer = threading.Timer(self.idle_timeout_s, self._reap_if_idle, args=(gen,))
        timer.daemon = True
        timer.name = "eprjphys-pool-reaper"
        self._reaper = timer
        timer.start()

    def _reap_if_idle(self, expected_gen: int) -> None:
        # Non-blocking acquire: if a sweep holds self.lock, the pool is active
        # and will arm a fresh timer upon completion.
        if not self.lock.acquire(blocking=False):
            return
        try:
            if self._generation != expected_gen or not self.workers:
                return
            if time.monotonic() - self._last_activity + 1e-3 < self.idle_timeout_s:
                return
            self._stop()
        finally:
            self.lock.release()

    def _stop(self):
        self._cancel_reaper_locked()
        self._generation += 1
        workers, self.workers = self.workers, []
        self.plan = None
        self._retire(workers)

    @staticmethod
    def _retire(workers):
        # Kill all first, before joining any. No uninterruptible pool feeder
        # thread or replacement worker can hide a crashed or hung factorization.
        for proc, _ in workers:
            if proc.is_alive():
                proc.kill()
        for proc, pipe in workers:
            pipe.close()
            proc.join()
            proc.close()

    def shutdown(self):
        with self.lock:
            self._stop()

    def _collect(self, deadline, on_result=None, on_progress=None, *, extra=None, start_at=0):
        workers = self.workers[start_at:]
        pending = {pipe: i for i, (_, pipe) in enumerate(workers)}
        pipe_to_proc = {pipe: proc for proc, pipe in workers}
        result = [None] * (len(pending) + (len(extra) if extra else 0))
        # Optional work queue. Only the leasing thread touches the pipes.
        next_batch = len(pending)
        while pending:
            _check(deadline)
            watch: list[Any] = list(pending)
            sentinel_set: set[Any] = set()
            for pipe in pending:
                proc = pipe_to_proc[pipe]
                sentinel = getattr(proc, "sentinel", None)
                if sentinel is not None:
                    watch.append(sentinel)
                    sentinel_set.add(sentinel)
            ready = wait(watch, timeout=0.025)
            for item in ready:
                if item in sentinel_set or item not in pending:
                    continue
                pipe = item
                idx = pending[pipe]
                try:
                    ok, value = pipe.recv()
                except (EOFError, OSError) as exc:
                    pending.pop(pipe, None)
                    raise SolverWorkerError(
                        "Parallel sweep worker exited", error_code="SOLVER_WORKER_EXIT"
                    ) from exc
                if ok == "progress":
                    if on_progress is not None:
                        on_progress(idx, value)
                    continue
                pending.pop(pipe)
                if not ok:
                    raise value
                result[idx] = value
                if on_result is not None:
                    on_result(idx, value)
                if extra and next_batch < len(result):
                    _check(deadline)
                    pending[pipe] = next_batch
                    pipe.send(extra[next_batch - len(self.workers)])
                    next_batch += 1
            for pipe in list(pending):
                proc = pipe_to_proc[pipe]
                if not proc.is_alive():
                    try:
                        has_buffered = pipe.poll(0)
                    except (EOFError, OSError):
                        has_buffered = False
                    if has_buffered:
                        continue
                    pending.pop(pipe, None)
                    raise SolverWorkerError(
                        f"Parallel sweep worker exited unexpectedly (exitcode={proc.exitcode})",
                        error_code="SOLVER_WORKER_EXIT",
                    )
        _check(deadline)
        return result

    def _start(self, plan, deadline):
        # Serial streaming and parallel bands commonly alternate on the same
        # board. Keep compatible interpreters, but immediately retire surplus
        # ones when the CPU or memory budget shrinks. The lease is exclusive.
        if (self.plan is None or self.plan.blas_threads != plan.blas_threads
                or any(not proc.is_alive() for proc, _ in self.workers)):
            self._stop()
        if len(self.workers) > plan.workers:
            self._retire(self.workers[plan.workers:])
            del self.workers[plan.workers:]
        ready = len(self.workers)
        if ready == plan.workers:
            self.plan = plan
            return
        # NumPy/SciPy may already be imported by the time a spawn initializer
        # runs. Pass limits at process creation, restoring the parent's env
        # before any work is submitted. The lifecycle is serialized by lock.
        ctx = mp.get_context("spawn")
        saved = {key: os.environ.get(key) for key in _THREAD_ENV}
        try:
            _set_thread_env(plan.blas_threads)
            for _ in range(ready, plan.workers):
                _check(deadline)
                parent, child = ctx.Pipe()
                proc = ctx.Process(target=_serve, args=(child, plan.blas_threads), daemon=True)
                try:
                    proc.start()
                except BaseException:
                    parent.close()
                    raise
                finally:
                    child.close()
                self.workers.append((proc, parent))
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        self._collect(deadline, start_at=ready)  # only new children send startup messages
        self.plan = plan

    def run(
        self,
        plan,
        fn,
        state,
        batches,
        deadline,
        on_result=None,
        *,
        on_progress=None,
        streaming=False,
    ):
        while not self.lock.acquire(timeout=0.025):
            _check(deadline)
        try:
            self._cancel_reaper_locked()
            self._generation += 1
            _check(deadline)
            with SharedArrayBundle(state) as shared:
                try:
                    self._start(plan, deadline)
                    count = len(self.workers)
                    extra = [(fn, shared.descriptor, batch) for batch in batches[count:]]
                    for (_, pipe), batch in zip(self.workers, batches[:count], strict=True):
                        _check(deadline)
                        msg = (
                            (fn, shared.descriptor, batch, True)
                            if streaming
                            else (fn, shared.descriptor, batch)
                        )
                        pipe.send(msg)
                    return self._collect(deadline, on_result, on_progress=on_progress, extra=extra)
                except BaseException:
                    self._stop()
                    raise
        finally:
            if self.workers:
                self._arm_reaper_locked()
            self.lock.release()


_RESIDENT = _ResidentPool()
atexit.register(_RESIDENT.shutdown)


def _map_batch(fn, batch):
    return [fn(value) for value in batch]


class ParallelSweepExecutor:
    """Dispatch contiguous bands, preserving input order and per-band locality.

    The cost estimate is the number of unknown/frequency pairs. Explicit time
    limits and cancellable jobs require a killable worker even for one band.
    """

    def __init__(
        self,
        *,
        process_threshold=100_000,
        thread_threshold=500,
        max_workers=None,
        timeout_s=None,
        worker_memory_mb=256,
        shared_memory_mb=0,
        max_blas_threads=None,
        uniform_cost=False,
    ):
        self.budget = current_performance_budget()
        self.process_threshold = process_threshold
        self.thread_threshold = thread_threshold
        if timeout_s is not None and (not math.isfinite(timeout_s) or timeout_s < 0):
            raise ValueError("Expected a finite nonnegative sweep timeout.")
        if max_workers is not None and max_workers < 1:
            raise ValueError("Expected at least one worker.")
        self.timeout_s = timeout_s
        self.worker_memory_mb = max(1, int(worker_memory_mb))
        self.shared_memory_mb = max(0, int(shared_memory_mb))
        cpu_total = max(1, os.cpu_count() or 1)
        if self.budget:
            budget_cap = (
                max(1, self.budget.cpu_total_threads - 2)
                if self.budget.cpu_total_threads >= 4
                and self.budget.cpu_threads <= self.budget.cpu_total_threads
                else self.budget.cpu_threads
            )
            cpu = max(1, min(self.budget.cpu_threads, budget_cap))
        else:
            cpu = max(1, min(6, cpu_total // 2 - 1)) if cpu_total >= 4 else 1
        count = active_solve_count.get()
        self.concurrent_solves = max(1, count()) if count else 1
        if self.concurrent_solves > 1:
            host_cpu = self.budget.cpu_threads if self.budget else max(1, cpu_total - 2)
            cpu = min(cpu, max(1, host_cpu // self.concurrent_solves))
        self.cpu_threads = max(1, min(cpu, max_workers or cpu))
        self.max_blas_threads = max(1, max_blas_threads or self.cpu_threads)
        self.uniform_cost = uniform_cost
        # Sample once per executor so plan(), warm-up and dispatch agree. A
        # second solve in the same request can have substantially less room.
        self.available_mb = _detect_system_memory_mb()[1]

    def plan(self, count: int, work_size: int) -> SweepPlan:
        workers = min(self.cpu_threads, max(1, count))
        hard_stop = (
            self.timeout_s is not None
            or current_cancel.get() is not None
            or current_deadline.get() is not None
        )
        ram = self.available_mb
        if self.budget:
            ram = min(ram, self.budget.memory_limit_mb, self.budget.available_ram_mb)
        else:
            ram = max(0, ram - DEFAULT_UI_RAM_HEADROOM_MB)
        if self.concurrent_solves > 1:
            room = max(0, self.available_mb - DEFAULT_UI_RAM_HEADROOM_MB)
            ram = min(ram, room)
            if work_size >= self.process_threshold and hard_stop:
                # Process sweeps lease the same pool exclusively. Reserve space for
                # each other request's mesh/results, not another full set of LU workers.
                ram = max(0, ram - 512 * (self.concurrent_solves - 1))
            else:
                ram //= self.concurrent_solves
        # The operator snapshot and primary field output live once, not
        # once per worker. Reserve them before budgeting private LU fill.
        workers = min(workers, max(1, (ram - self.shared_memory_mb) // self.worker_memory_mb))
        if self.uniform_cost and workers > 1:
            # On a fixed sparse pattern ten factors on seven workers still
            # need two rounds. Five workers finish in two rounds with less LU fill.
            workers = math.ceil(count / math.ceil(count / workers))
        if work_size >= self.process_threshold and (hard_stop or (self.budget and workers > 1)):
            threads = max(1, min(self.max_blas_threads, self.cpu_threads // workers))
            return SweepPlan("process", workers, threads)
        if self.timeout_s is not None:
            # Explicit caller timeout needs a killable worker, never a multi-process storm.
            threads = max(1, min(self.max_blas_threads, self.cpu_threads))
            return SweepPlan("process", 1, threads)
        if workers > 1 and work_size >= self.thread_threshold:
            return SweepPlan("thread", workers, 1)
        return SweepPlan("serial", 1, 1)

    def warm_async(self, count, work_size):
        """Overlap initial spawn with extraction. Never evict an active or warm pool."""
        plan = self.plan(count, work_size)
        if plan.backend != "process" or plan.workers < 2 or _RESIDENT.plan is not None:
            return
        if not _RESIDENT.lock.acquire(blocking=False):
            return
        try:
            if _RESIDENT.workers:
                _RESIDENT.lock.release()
                return
            timeout = self.budget.worker_timeout_ms / 1000 if self.budget else 180.0

            def warm():
                try:
                    _RESIDENT._cancel_reaper_locked()
                    _RESIDENT._generation += 1
                    _RESIDENT._start(plan, time.monotonic() + timeout)
                except Exception:
                    # A speculative start is optional. The ordinary lease
                    # retries, with its own deadline and error reporting.
                    _RESIDENT._stop()
                finally:
                    if _RESIDENT.workers:
                        _RESIDENT._arm_reaper_locked()
                    _RESIDENT.lock.release()

            threading.Thread(
                target=copy_context().run, args=(warm,), daemon=True, name="channel-worker-start"
            ).start()
        except BaseException:
            _RESIDENT.lock.release()
            raise

    def map_batches(self, fn, state, items, *, work_size, on_batch_done=None, chunks_per_worker=1):
        """Notify the parent in completion order but return bands in input order.

        on_batch_done(batch, result) runs on the caller, never in a child or in
        the pickled operator state. It must not re-enter the leased process pool.
        """
        _check(None)
        items = list(items)
        if not items:
            return []
        plan = self.plan(len(items), work_size)
        start = time.monotonic()
        timeout = self.timeout_s
        if timeout is None and plan.backend == "process":
            if self.budget:
                timeout = self.budget.worker_timeout_ms / 1000
            elif current_cancel.get() is not None:
                timeout = 180.0
        deadline = start + timeout if timeout is not None else None
        inherited = current_deadline.get()
        if inherited is not None:
            deadline = inherited if deadline is None else min(deadline, inherited)
        _check(deadline)
        n = plan.workers
        if plan.backend == "process" and chunks_per_worker > 1:
            n = min(len(items), n * chunks_per_worker)
        batches = [items[i * len(items) // n : (i + 1) * len(items) // n] for i in range(n)]
        if plan.backend == "serial":
            # The low-memory plan is one worker with one BLAS thread. Share
            # the process-wide limiter with overlapping threaded sweeps.
            with sweep_threads.limit():
                _check(deadline)
                value = fn(state, items)
            _check(deadline)
            if on_batch_done is not None:
                on_batch_done(items, value)
            return [value]
        status = "error"
        try:
            if plan.backend == "process":

                def notify(index, value):
                    on_batch_done(batches[index], value)

                result = _RESIDENT.run(
                    plan,
                    fn,
                    state,
                    batches,
                    deadline,
                    notify if on_batch_done is not None else None,
                )
            else:
                with sweep_threads.limit(), ThreadPoolExecutor(max_workers=n) as pool:
                    jobs = [pool.submit(copy_context().run, fn, state, batch) for batch in batches]
                    if on_batch_done is None:
                        result = [job.result() for job in jobs]
                    else:
                        indices = {job: i for i, job in enumerate(jobs)}
                        result = [None] * len(jobs)
                        for job in as_completed(jobs):
                            _check(deadline)
                            index = indices[job]
                            result[index] = job.result()
                            on_batch_done(batches[index], result[index])
                        _check(deadline)
            _check(deadline)
            status = "ok"
            return result
        except SolverWorkerError as exc:
            if exc.error_code == "CANCELLED":
                status = "cancelled"
            elif exc.error_code == "SOLVER_WORKER_TIMEOUT":
                status = "timed_out"
            raise
        finally:
            with contextlib.suppress(Exception):
                get_telemetry_tracker().track(
                    "solver.study",
                    surface="solver",
                    properties={"study": "parallel_sweep", "solver_backend": plan.backend},
                    duration_ms=(time.monotonic() - start) * 1000,
                    status=status,
                )

    def run_streaming(self, fn, state, payload, *, on_progress=None):
        """Run a stateful sweep in a single killable worker when cancellation or timeout applies."""
        _check(None)
        hard_stop = (
            self.timeout_s is not None
            or current_cancel.get() is not None
            or current_deadline.get() is not None
        )
        if not hard_stop:
            return fn(state, payload, on_progress)
        start = time.monotonic()
        timeout = self.timeout_s
        if timeout is None:
            timeout = self.budget.worker_timeout_ms / 1000 if self.budget else 180.0
        deadline = start + timeout
        inherited = current_deadline.get()
        if inherited is not None:
            deadline = min(deadline, inherited)
        _check(deadline)
        plan = SweepPlan("process", 1, max(1, min(self.max_blas_threads, self.cpu_threads)))
        status = "error"
        try:
            notify = (lambda _idx, item: on_progress(item)) if on_progress is not None else None
            [result] = _RESIDENT.run(
                plan, fn, state, [payload], deadline, on_progress=notify, streaming=True
            )
            status = "ok"
            return result
        except SolverWorkerError as exc:
            if exc.error_code == "CANCELLED":
                status = "cancelled"
            elif exc.error_code == "SOLVER_WORKER_TIMEOUT":
                status = "timed_out"
            raise
        finally:
            with contextlib.suppress(Exception):
                get_telemetry_tracker().track(
                    "solver.study",
                    surface="solver",
                    properties={"study": "parallel_sweep", "solver_backend": plan.backend},
                    duration_ms=(time.monotonic() - start) * 1000,
                    status=status,
                )

    def map(self, fn, items, *, work_size):
        chunks = self.map_batches(_map_batch, fn, items, work_size=work_size)
        return [item for chunk in chunks for item in chunk]

    @staticmethod
    def shutdown():
        _RESIDENT.shutdown()
