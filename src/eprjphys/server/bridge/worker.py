"""Isolated persistent subprocess helper for GIL-free large-board tasks."""

from __future__ import annotations

import atexit
import contextlib
import os
import pickle
import queue
import subprocess
import sys
import threading
import time
import zipfile
from concurrent.futures import Future
from typing import Any

from eprjphys.adapters.jlc_schematic import extract_project_pinout
from eprjphys.core.performance_mode import performance_budget_scope
from eprjphys.solvers.layout_review import LayoutCache
from eprjphys.solvers.worker_runner import (
    SolverWorkerError,
    _Win32JobGuard,
    current_cancel,
    current_deadline,
)

from .findings import _run_layout_audit_with_overrides


def _pipe_read_exact(stream: Any, nbytes: int) -> bytes:
    buf = bytearray()
    while len(buf) < nbytes:
        chunk = stream.read(nbytes - len(buf))
        if not chunk:
            return bytes(buf)
        buf.extend(chunk)
    return bytes(buf)


def _subproc_extract_pinout(
    raw_bytes: bytes, safe_name: str, project_name=None, schematic_board=None
) -> Any:
    # A worker cannot infer the selected PCB from a path in the parent's
    # process-local registry. Decline ambiguous legacy calls instead of
    # merging variants; the caller already owns the board for local fallback.
    if not schematic_board:
        return None
    with contextlib.suppress(ValueError, KeyError, OSError, zipfile.BadZipFile):
        pins = extract_project_pinout(
            raw_bytes,
            schematic_board=schematic_board,
            board_loader=lambda: None,
            filename=safe_name,
            project_name=project_name,
            include_pcb_parity=False,
        )
        return pins if pins.source_kind == "jlc_epro2_schematic" else None
    return None


def _large_board_worker_blas_threads(cpu_count: int | None = None) -> int:
    """Cap BLAS threads inside the isolated large-board helper subprocess."""
    cores = os.cpu_count() if cpu_count is None else cpu_count
    return min(2, max(1, (cores or 4) // 4))


def _large_board_worker_creationflags() -> int:
    """Spawn the large-board helper hidden and below-normal priority on Windows."""
    if os.name != "nt":
        return 0
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
        subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0x00004000
    )


def _outer_pool_max_workers(cpu_count: int | None = None) -> int:
    """Conservatively cap outer ThreadPoolExecutor fan-out above nested solver pools."""
    cores = os.cpu_count() if cpu_count is None else cpu_count
    return min(4, max(1, (cores or 4) // 4))


def _large_board_worker_loop() -> None:
    """Isolated single-worker subprocess loop for GIL-free large-board tasks."""
    blas_cap = _large_board_worker_blas_threads()
    for env_key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        existing = os.environ.get(env_key, "").strip()
        if not (existing.isdigit() and 1 <= int(existing) <= blas_cap):
            os.environ[env_key] = str(blas_cap)
    proto_in = sys.stdin.buffer
    proto_out = os.fdopen(os.dup(sys.stdout.fileno()), "wb", buffering=0)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    try:
        while True:
            hdr = _pipe_read_exact(proto_in, 8)
            if len(hdr) < 8:
                break
            nbytes = int.from_bytes(hdr, "little")
            raw = _pipe_read_exact(proto_in, nbytes)
            if len(raw) < nbytes:
                break
            try:
                op, args = pickle.loads(raw)
                if op == "pinout":
                    res = _subproc_extract_pinout(*args)
                elif op == "layout_audit":
                    board, intent, top_n, overrides, perf_enabled, perf_ratio = args
                    review = LayoutCache()
                    with (
                        performance_budget_scope(perf_enabled, ratio=perf_ratio),
                        review.scope(board),
                    ):
                        res = _run_layout_audit_with_overrides(
                            board,
                            intent,
                            top_n=top_n,
                            layout_limit_overrides=overrides,
                        )
                    # Ship measurements, never a second copy of the input board.
                    res = (res, review.snapshot[1:] if review.snapshot else None)
                else:
                    raise ValueError(f"Unsupported worker operation: {op}")
                reply = pickle.dumps((True, res), protocol=5)
            except Exception as exc:
                reply = pickle.dumps((False, f"{type(exc).__name__}: {exc}"), protocol=5)
            proto_out.write(len(reply).to_bytes(8, "little"))
            proto_out.write(reply)
    finally:
        with contextlib.suppress(OSError):
            proto_out.close()


class _LargeBoardWorker:
    """Lazy persistent helper subprocess to overlap Python-bound work across a second GIL."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._job_guard: _Win32JobGuard | None = None
        self._queue: queue.Queue[
            tuple[str, tuple[Any, ...], Future[Any], threading.Event | None, float | None] | None
        ] = queue.Queue()
        self._thread: threading.Thread | None = None

    def _ensure_thread_locked(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(
                target=self._run_loop,
                name="eprjphys-large-board-ipc",
                daemon=True,
            )
            self._thread.start()

    def _ensure_proc_locked(self) -> subprocess.Popen[bytes]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        env = dict(os.environ)
        blas_cap = _large_board_worker_blas_threads()
        for env_key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
            existing = env.get(env_key, "").strip()
            if not (existing.isdigit() and 1 <= int(existing) <= blas_cap):
                env[env_key] = str(blas_cap)
        py_path = os.pathsep.join(p for p in sys.path if p)
        if py_path:
            env["PYTHONPATH"] = (
                f"{py_path}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else py_path
            )
        base = getattr(sys, "_base_executable", None)
        direct_venv = (
            sys.platform == "win32"
            and not getattr(sys, "frozen", False)
            and sys.prefix != sys.base_prefix
            and bool(base)
            and base != sys.executable
        )
        if direct_venv:
            env["__PYVENV_LAUNCHER__"] = sys.executable
        if self._job_guard is not None:
            self._job_guard.close()
            self._job_guard = None
        self._proc = subprocess.Popen(
            [
                base if direct_venv else sys.executable,
                "-u",
                "-c",
                "from eprjphys.server.bridge.worker import _large_board_worker_loop; "
                "_large_board_worker_loop()",
            ],
            creationflags=_large_board_worker_creationflags(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
        )
        self._job_guard = _Win32JobGuard.attach(self._proc, None)
        return self._proc

    @staticmethod
    def _terminate_proc(
        proc: subprocess.Popen[bytes] | None,
        job_guard: _Win32JobGuard | None = None,
        *,
        force: bool = False,
    ) -> None:
        if proc is None:
            if job_guard is not None:
                job_guard.close()
            return
        try:
            with contextlib.suppress(OSError):
                if proc.poll() is None:
                    if job_guard is not None:
                        job_guard.terminate()
                    if force:
                        proc.kill()
                        with contextlib.suppress(subprocess.TimeoutExpired):
                            proc.wait(timeout=0.5)
                    else:
                        proc.terminate()
                        with contextlib.suppress(subprocess.TimeoutExpired):
                            proc.wait(timeout=0.5)
                        if proc.poll() is None:
                            proc.kill()
                            with contextlib.suppress(subprocess.TimeoutExpired):
                                proc.wait(timeout=1.0)
                else:
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        proc.wait(timeout=0.1)
            with contextlib.suppress(OSError, ValueError):
                if proc.stdin is not None:
                    proc.stdin.close()
            with contextlib.suppress(OSError, ValueError):
                if proc.stdout is not None:
                    proc.stdout.close()
        finally:
            if job_guard is not None:
                job_guard.close()

    def _kill_proc_locked(self) -> None:
        proc = self._proc
        guard = self._job_guard
        self._proc = None
        self._job_guard = None
        self._terminate_proc(proc, guard)

    def _call_sync(
        self,
        op: str,
        args: tuple[Any, ...],
        cancel_event: threading.Event | None = None,
        deadline: float | None = None,
    ) -> Any:
        if cancel_event is not None and cancel_event.is_set():
            raise SolverWorkerError("Cancelled", error_code="CANCELLED")
        if deadline is not None and time.monotonic() >= deadline:
            raise SolverWorkerError(
                "Large-board worker timed out", error_code="SOLVER_WORKER_TIMEOUT"
            )
        frame = pickle.dumps((op, args), protocol=5)
        # Hold self._lock only to obtain the helper process; releasing it before
        # blocking pipe I/O guarantees shutdown() can terminate an in-flight call
        # without deadlocking against _pipe_read_exact().
        with self._lock:
            proc = self._ensure_proc_locked()
            job_guard = self._job_guard
        assert proc.stdin is not None and proc.stdout is not None
        done = threading.Event()
        aborted: list[str] = []

        def _abort_now(code: str) -> None:
            if done.is_set():
                return
            aborted.append(code)
            if job_guard is not None:
                job_guard.terminate()
            with contextlib.suppress(OSError):
                if proc.poll() is None:
                    proc.kill()

        def _watch() -> None:
            while True:
                if done.is_set():
                    return
                if cancel_event is not None and cancel_event.is_set():
                    _abort_now("CANCELLED")
                    return
                wait_s = 0.05
                if deadline is not None:
                    rem = deadline - time.monotonic()
                    if rem <= 0.0:
                        _abort_now("SOLVER_WORKER_TIMEOUT")
                        return
                    wait_s = min(wait_s, max(0.005, rem))
                if cancel_event is not None:
                    if cancel_event.wait(wait_s):
                        _abort_now("CANCELLED")
                        return
                elif done.wait(wait_s):
                    return

        watcher: threading.Thread | None = None
        if cancel_event is not None or deadline is not None:
            watcher = threading.Thread(target=_watch, daemon=True)
            watcher.start()
        try:
            proc.stdin.write(len(frame).to_bytes(8, "little"))
            proc.stdin.write(frame)
            proc.stdin.flush()
            hdr = _pipe_read_exact(proc.stdout, 8)
            if len(hdr) < 8:
                raise EOFError("Large-board worker closed pipe")
            nbytes = int.from_bytes(hdr, "little")
            if nbytes > 512 * 1024 * 1024:
                raise ValueError(f"Large-board worker reply too large: {nbytes} bytes")
            raw = _pipe_read_exact(proc.stdout, nbytes)
            if len(raw) < nbytes:
                raise EOFError("Truncated reply from large-board worker")
        except Exception:
            done.set()
            guard_to_close: _Win32JobGuard | None = None
            with self._lock:
                if self._proc is proc:
                    self._proc = None
                    guard_to_close = self._job_guard
                    self._job_guard = None
            self._terminate_proc(proc, guard_to_close, force=bool(aborted))
            if aborted:
                code = aborted[0]
                raise SolverWorkerError(
                    "Large-board worker aborted", error_code=code
                ) from None
            raise
        finally:
            done.set()
            if watcher is not None:
                watcher.join(timeout=0.2)
        ok, payload = pickle.loads(raw)
        if not ok:
            raise RuntimeError(str(payload))
        return payload

    def _run_loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            op, args, fut, cancel_event, deadline = item
            # Mark the transition atomically. Cancelling a pending Future during
            # IPC used to make both set_result and set_exception raise, killing
            # the only queue reader and stranding subsequent submissions.
            if not fut.set_running_or_notify_cancel():
                continue
            try:
                result = self._call_sync(op, args, cancel_event, deadline)
            except BaseException as exc:
                fut.set_exception(exc)
            else:
                fut.set_result(result)
            finally:
                # Release the completed payload before the queue blocks again.
                del item, fut, args
                result = None

    def submit(self, op: str, *args: Any) -> Future[Any]:
        fut: Future[Any] = Future()
        cancel_event = current_cancel.get()
        deadline = current_deadline.get()
        if op == "pinout":
            # Bound legacy pinout requests so they cannot strand layout audits.
            cutoff = time.monotonic() + 15.0
            deadline = cutoff if deadline is None else min(deadline, cutoff)
        with self._lock:
            self._ensure_thread_locked()
            self._queue.put((op, args, fut, cancel_event, deadline))
        return fut

    def shutdown(self) -> None:
        with self._lock:
            proc = self._proc
            guard = self._job_guard
            self._proc = None
            self._job_guard = None
        self._terminate_proc(proc, guard)
        while True:
            try:
                queued = self._queue.get_nowait()
            except queue.Empty:
                break
            if queued is not None:
                _, _, fut, _, _ = queued
                if fut.set_running_or_notify_cancel():
                    fut.set_exception(RuntimeError("Large-board worker shut down"))
        self._queue.put(None)


_LARGE_BOARD_WORKER = _LargeBoardWorker()


atexit.register(_LARGE_BOARD_WORKER.shutdown)
