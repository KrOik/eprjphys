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

from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.telemetry import get_telemetry_tracker

from .progressive_hooks import check_solver_cancelled
from .worker_runner import SolverWorkerError, current_cancel

_THREAD_ENV = (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "BLIS_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "NUMEXPR_NUM_THREADS",
)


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


def _run_shared(args):
    fn, descriptor, batch = args
    with SharedArrayBundle.attach(descriptor) as shared:
        return fn(shared.views, batch)


def _init_worker(threads):
    for key in _THREAD_ENV:
        os.environ[key] = str(threads)


def _serve(pipe, threads):
    """Warm once, then execute exactly one contiguous band per lease."""
    _init_worker(threads)
    with pipe:
        pipe.send((True, None))
        while True:
            try:
                args = pipe.recv()
            except EOFError:
                return
            try:
                result = _run_shared(args)
            except Exception as exc:
                pipe.send((False, exc))
            else:
                pipe.send((True, result))
                del result
            finally:
                del args


class _ResidentPool:
    """A single lease per host process. Abort only the current sweep.

    Parallel requests queue cancellably rather than independently allocating
    the full machine budget. No stale jobs or shared mappings survive an abort.
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.plan = None
        self.workers = []

    def _stop(self):
        workers, self.workers = self.workers, []
        self.plan = None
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

    def _collect(self, deadline, on_result=None):
        pending = {pipe: i for i, (_, pipe) in enumerate(self.workers)}
        result = [None] * len(pending)
        while pending:
            _check(deadline)
            for pipe in wait(pending, timeout=0.025):
                idx = pending.pop(pipe)
                try:
                    ok, value = pipe.recv()
                except (EOFError, OSError) as exc:
                    raise SolverWorkerError(
                        "Parallel sweep worker exited", error_code="SOLVER_WORKER_EXIT"
                    ) from exc
                if not ok:
                    raise value
                result[idx] = value
                if on_result is not None:
                    on_result(idx, value)
        _check(deadline)
        return result

    def _start(self, plan, deadline):
        if self.plan == plan and all(proc.is_alive() for proc, _ in self.workers):
            return
        self._stop()
        # NumPy/SciPy may already be imported by the time a spawn initializer
        # runs. Pass limits at process creation, restoring the parent's env
        # before any work is submitted. The lifecycle is serialized by lock.
        ctx = mp.get_context("spawn")
        saved = {key: os.environ.get(key) for key in _THREAD_ENV}
        try:
            _init_worker(plan.blas_threads)
            for _ in range(plan.workers):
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
        self._collect(deadline)  # all interpreters and numerical libraries ready
        self.plan = plan

    def run(self, plan, fn, state, batches, deadline, on_result=None):
        while not self.lock.acquire(timeout=0.025):
            _check(deadline)
        try:
            _check(deadline)
            with SharedArrayBundle(state) as shared:
                try:
                    self._start(plan, deadline)
                    for (_, pipe), batch in zip(self.workers, batches, strict=True):
                        _check(deadline)
                        pipe.send((fn, shared.descriptor, batch))
                    return self._collect(deadline, on_result)
                except BaseException:
                    self._stop()
                    raise
        finally:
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
        cpu = self.budget.cpu_threads if self.budget else min(8, os.cpu_count() or 1)
        self.cpu_threads = max(1, min(cpu, max_workers or cpu))

    def plan(self, count: int, work_size: int) -> SweepPlan:
        workers = min(self.cpu_threads, max(1, count))
        if self.budget:
            ram = min(self.budget.memory_limit_mb, self.budget.available_ram_mb)
            # The operator snapshot and primary field output live once, not
            # once per worker. Reserve them before budgeting private LU fill.
            workers = min(workers, max(1, (ram - self.shared_memory_mb) // self.worker_memory_mb))
        hard_stop = self.timeout_s is not None or current_cancel.get() is not None
        if hard_stop or (self.budget and workers > 1 and work_size >= self.process_threshold):
            return SweepPlan("process", workers, self.cpu_threads // workers)
        if workers > 1 and work_size >= self.thread_threshold:
            return SweepPlan("thread", workers, 1)
        return SweepPlan("serial", 1, 1)

    def map_batches(self, fn, state, items, *, work_size, on_batch_done=None):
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
        if timeout is None and self.budget and plan.backend == "process":
            timeout = self.budget.worker_timeout_ms / 1000
        deadline = start + timeout if timeout is not None else None
        _check(deadline)
        n = plan.workers
        batches = [items[i * len(items) // n : (i + 1) * len(items) // n] for i in range(n)]
        if plan.backend == "serial":
            value = fn(state, items)
            if on_batch_done is not None:
                on_batch_done(items, value)
            return [value]
        status = "error"
        try:
            if plan.backend == "process":
                def notify(index, value):
                    on_batch_done(batches[index], value)

                result = _RESIDENT.run(
                    plan, fn, state, batches, deadline,
                    notify if on_batch_done is not None else None,
                )
            else:
                with ThreadPoolExecutor(max_workers=n) as pool:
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
