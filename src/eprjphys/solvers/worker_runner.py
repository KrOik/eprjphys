"""Terminable isolated subprocess runner for heavy solver execution.

CPU-heavy solver execution MUST remain terminable: there is intentionally NO
in-process fallback when worker startup, validation, or execution fails.
"""

from __future__ import annotations

import contextlib
import ctypes
import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from eprjphys.core.performance_mode import (
    BELOW_NORMAL_PRIORITY_CLASS,
    CREATE_NO_WINDOW,
    MAX_SOLVE_SLOTS,
    PerformanceBudget,
    active_solve_count,
    current_performance_budget,
    lower_current_process_priority,
)
from eprjphys.core.telemetry import (
    bucket_count,
    bucket_duration_ms,
    bucket_rss_mb,
    get_telemetry_tracker,
)

from .worker_frame import request_parts, worker_input

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

DEFAULT_MAX_WORKERS: int = 2
MAX_WORKER_INPUT_BYTES: int = 8_000_000
MAX_WORKER_OUTPUT_BYTES: int = 1_800_000
DEFAULT_WORKER_TIMEOUT_MS: int = 10_000
MIN_WORKER_TIMEOUT_MS: int = 1
MAX_WORKER_TIMEOUT_MS: int = 15_000
DEFAULT_MEMORY_LIMIT_MB: int = 1024

_WORKER_MODULE = "eprjphys.solvers.worker_entry"


class SolverWorkerError(RuntimeError):
    """Structured error raised by TerminableSolverRunner."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.details: dict[str, Any] = dict(details) if details is not None else {}


# ---------------------------------------------------------------------------
# Best-effort Windows Job Object memory & process-tree termination helper
# ---------------------------------------------------------------------------

if sys.platform == "win32":
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
    _JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000

    class _JobObjectBasicLimitInformation(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", ctypes.c_uint32),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", ctypes.c_uint32),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", ctypes.c_uint32),
            ("SchedulingClass", ctypes.c_uint32),
        ]

    class _IoCounters(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _JobObjectExtendedLimitInformation(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JobObjectBasicLimitInformation),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]


class _Win32JobGuard:
    """Best-effort Win32 Job Object applying process memory cap and kill-on-close."""

    def __init__(self, handle: int | None) -> None:
        self._handle = handle

    @classmethod
    def attach(cls, proc: subprocess.Popen[bytes], memory_limit_mb: int | None) -> _Win32JobGuard:
        if sys.platform != "win32":
            return cls(None)
        try:
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
            kernel32.CreateJobObjectW.restype = ctypes.c_void_p
            kernel32.SetInformationJobObject.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_void_p,
                ctypes.c_uint32,
            ]
            kernel32.SetInformationJobObject.restype = ctypes.c_int
            kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            kernel32.AssignProcessToJobObject.restype = ctypes.c_int
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_int

            job_handle = kernel32.CreateJobObjectW(None, None)
            if not job_handle:
                return cls(None)

            info = _JobObjectExtendedLimitInformation()
            flags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if memory_limit_mb is not None and memory_limit_mb > 0:
                flags |= _JOB_OBJECT_LIMIT_PROCESS_MEMORY
                info.ProcessMemoryLimit = int(memory_limit_mb) * 1024 * 1024
            info.BasicLimitInformation.LimitFlags = flags

            ok = kernel32.SetInformationJobObject(
                ctypes.c_void_p(job_handle),
                _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
            if not ok:
                kernel32.CloseHandle(ctypes.c_void_p(job_handle))
                return cls(None)

            proc_handle = getattr(proc, "_handle", None)
            if proc_handle is None:
                kernel32.CloseHandle(ctypes.c_void_p(job_handle))
                return cls(None)

            assigned = kernel32.AssignProcessToJobObject(
                ctypes.c_void_p(job_handle),
                ctypes.c_void_p(int(proc_handle)),
            )
            if not assigned:
                kernel32.CloseHandle(ctypes.c_void_p(job_handle))
                return cls(None)
            return cls(int(job_handle))
        except Exception:
            # Best-effort OS integration; never break worker execution if job assignment is denied.
            return cls(None)

    def terminate(self) -> None:
        if sys.platform != "win32" or self._handle is None:
            return
        try:
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            kernel32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            kernel32.TerminateJobObject.restype = ctypes.c_int
            kernel32.TerminateJobObject(ctypes.c_void_p(self._handle), 1)
        except Exception:
            return

    def close(self) -> None:
        if sys.platform != "win32" or self._handle is None:
            return
        handle = self._handle
        self._handle = None
        try:
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_int
            kernel32.CloseHandle(ctypes.c_void_p(handle))
        except Exception:
            return


def validate_worker_timeout_ms(
    timeout_ms: Any,
    *,
    min_timeout_ms: int = MIN_WORKER_TIMEOUT_MS,
    max_timeout_ms: int = MAX_WORKER_TIMEOUT_MS,
) -> int:
    """Validate integer worker timeout in [min_timeout_ms, max_timeout_ms]."""
    if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int):
        raise SolverWorkerError(
            f"Worker timeout must be an integer in [{min_timeout_ms}, {max_timeout_ms}] ms.",
            error_code="INVALID_WORKER_TIMEOUT",
        )
    if timeout_ms < min_timeout_ms or timeout_ms > max_timeout_ms:
        raise SolverWorkerError(
            (
                f"Worker timeout {timeout_ms} ms is outside allowed range "
                f"[{min_timeout_ms}, {max_timeout_ms}] ms."
            ),
            error_code="INVALID_WORKER_TIMEOUT",
        )
    return timeout_ms


def _parse_worker_envelope(stdout_bytes: bytes, max_output_bytes: int) -> Any:
    """Strictly validate `{ok: true, value: ...}` or `{ok: false, error: ...}` JSON envelope."""
    if len(stdout_bytes) > max_output_bytes + 4096:
        raise SolverWorkerError(
            (
                f"Solver worker output exceeded {max_output_bytes} UTF-8 bytes "
                f"({len(stdout_bytes)} bytes)."
            ),
            error_code="SOLVER_RESULT_SIZE_LIMIT",
        )
    try:
        decoded = stdout_bytes.decode("utf-8")
        envelope = json.loads(decoded)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SolverWorkerError(
            f"Solver worker returned invalid JSON envelope: {exc}",
            error_code="SOLVER_WORKER_INVALID_RESULT",
        ) from exc

    if not isinstance(envelope, dict):
        raise SolverWorkerError(
            "Solver worker envelope must be a JSON object.",
            error_code="SOLVER_WORKER_INVALID_RESULT",
        )

    ok_flag = envelope.get("ok")
    if not isinstance(ok_flag, bool):
        raise SolverWorkerError(
            "Solver worker envelope missing boolean 'ok' field.",
            error_code="SOLVER_WORKER_INVALID_RESULT",
        )

    if ok_flag:
        if "value" not in envelope:
            raise SolverWorkerError(
                "Solver worker success envelope missing 'value' field.",
                error_code="SOLVER_WORKER_INVALID_RESULT",
            )
        if len(stdout_bytes) > max_output_bytes:
            raise SolverWorkerError(
                (
                    f"Solver worker output exceeded {max_output_bytes} UTF-8 bytes "
                    f"({len(stdout_bytes)} bytes)."
                ),
                error_code="SOLVER_RESULT_SIZE_LIMIT",
            )
        return envelope["value"]

    error_msg = envelope.get("error")
    if not isinstance(error_msg, str) or not error_msg.strip():
        raise SolverWorkerError(
            "Solver worker failure envelope missing non-empty string 'error' field.",
            error_code="SOLVER_WORKER_INVALID_RESULT",
        )
    error_code = envelope.get("error_code")
    resolved_code = (
        error_code.strip()
        if isinstance(error_code, str) and error_code.strip()
        else "SOLVER_WORKER_ERROR"
    )
    raise SolverWorkerError(error_msg, error_code=resolved_code)


current_cancel = ContextVar("current_cancel", default=None)
current_deadline: ContextVar[float | None] = ContextVar("current_deadline", default=None)


class TerminableSolverRunner:
    """Runs heavy solver actions in isolated, hard-terminable Python subprocesses.

    Enforces:
    - No in-process fallback (missing worker module fails hard).
    - Strict concurrency cap (`max_workers=2`, released ONLY after `proc.wait()`).
    - UTF-8 input cap (`8_000_000` bytes) and output cap (`1_800_000` bytes).
    - Integer-validated timeout in `[1, max_timeout_ms]` with hard `proc.kill()`.
    - Best-effort memory cap (Windows Job Object / POSIX `resource.setrlimit`).
    """

    def __init__(
        self,
        *,
        max_workers: int = DEFAULT_MAX_WORKERS,
        max_input_bytes: int = MAX_WORKER_INPUT_BYTES,
        max_output_bytes: int = MAX_WORKER_OUTPUT_BYTES,
        default_timeout_ms: int = DEFAULT_WORKER_TIMEOUT_MS,
        max_timeout_ms: int = MAX_WORKER_TIMEOUT_MS,
        memory_limit_mb: int | None = DEFAULT_MEMORY_LIMIT_MB,
        python_executable: str | None = None,
        worker_module: str = _WORKER_MODULE,
        plugin_modules: Sequence[str] = (),
        extra_env: Mapping[str, str] | None = None,
    ) -> None:
        if isinstance(max_workers, bool) or not isinstance(max_workers, int) or max_workers < 1:
            raise ValueError("max_workers must be a positive integer.")
        if max_input_bytes < 1:
            raise ValueError("max_input_bytes must be a positive integer.")
        if max_output_bytes < 1:
            raise ValueError("max_output_bytes must be a positive integer.")
        if (
            isinstance(max_timeout_ms, bool)
            or not isinstance(max_timeout_ms, int)
            or max_timeout_ms < 1
        ):
            raise ValueError("max_timeout_ms must be a positive integer.")
        validate_worker_timeout_ms(default_timeout_ms, max_timeout_ms=max_timeout_ms)

        self.max_workers = max_workers
        self.max_input_bytes = max_input_bytes
        self.max_output_bytes = max_output_bytes
        self.default_timeout_ms = default_timeout_ms
        self.max_timeout_ms = max_timeout_ms
        self.memory_limit_mb = memory_limit_mb
        self.python_executable = python_executable or sys.executable
        # Follow CPython's Windows multiprocessing spawn convention (bpo-35797).
        # Start the actual interpreter, not the venv redirector and a grandchild:
        # the Job Object and hard kill now target the solver PID directly.
        base = getattr(sys, "_base_executable", None)
        self._direct_venv = (
            sys.platform == "win32"
            and python_executable is None
            and not getattr(sys, "frozen", False)
            and sys.prefix != sys.base_prefix
            and bool(base)
            and base != sys.executable
        )
        self.worker_module = worker_module
        self.plugin_modules = tuple(plugin_modules)
        self.extra_env = dict(extra_env) if extra_env is not None else {}

        self._lock = threading.Lock()
        self._active_workers = 0

    @property
    def active_workers(self) -> int:
        with self._lock:
            return self._active_workers

    def _verify_worker_packaged(self) -> None:
        if importlib.util.find_spec(self.worker_module) is None:
            raise SolverWorkerError(
                f"Isolated solver worker module {self.worker_module!r} is not available.",
                error_code="SOLVER_WORKER_NOT_PACKAGED",
            )

    def _build_command(
        self,
        *,
        max_input_bytes: int | None = None,
        max_output_bytes: int | None = None,
        memory_limit_mb: int | None = None,
    ) -> list[str]:
        eff_input_bytes = self.max_input_bytes if max_input_bytes is None else max_input_bytes
        eff_output_bytes = self.max_output_bytes if max_output_bytes is None else max_output_bytes
        eff_memory_mb = self.memory_limit_mb if memory_limit_mb is None else memory_limit_mb
        cmd = [
            sys._base_executable if self._direct_venv else self.python_executable,
            "-m",
            self.worker_module,
            "--max-input-bytes",
            str(eff_input_bytes),
            "--max-output-bytes",
            str(eff_output_bytes),
        ]
        if (
            eff_memory_mb is not None
            and eff_memory_mb > 0
            and sys.platform != "win32"
        ):
            cmd.extend(["--memory-limit-mb", str(eff_memory_mb)])
        for mod in self.plugin_modules:
            cmd.extend(["--plugin-module", mod])
        return cmd

    def _build_env(
        self,
        *,
        performance_budget: PerformanceBudget | None = None,
        active_workers: int = 1,
    ) -> dict[str, str]:
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        blas_vars = (
            "OPENBLAS_NUM_THREADS",
            "OMP_NUM_THREADS",
            "MKL_NUM_THREADS",
            "BLIS_NUM_THREADS",
            "VECLIB_MAXIMUM_THREADS",
            "NUMEXPR_NUM_THREADS",
        )
        if performance_budget is not None and performance_budget.enabled:
            if active_solve_count.get() is not None:
                # A child cannot resize its BLAS team when the next job starts.
                slots = min(MAX_SOLVE_SLOTS, performance_budget.solve_slots + 1)
                active_workers = max(active_workers, slots)
            threads_per_worker = max(1, performance_budget.cpu_threads // max(1, active_workers))
            thread_str = str(threads_per_worker)
            for blas_var in blas_vars:
                env[blas_var] = thread_str
        else:
            # Prevent OpenBLAS/OMP/MKL from spawning dozens of thread arenas that blow
            # past Windows Job Object ProcessMemoryLimit on multi-core machines.
            for blas_var in blas_vars:
                env[blas_var] = "1"
        if self._direct_venv:
            env["__PYVENV_LAUNCHER__"] = sys.executable
        if self.extra_env:
            env.update(self.extra_env)
        return env

    def run(
        self,
        plugin_id: str,
        action: str,
        payload: Mapping[str, Any] | None = None,
        *,
        timeout_ms: int | None = None,
        include_fields: bool = False,
        performance_budget: PerformanceBudget | None = None,
    ) -> Any:
        """Execute a solver plugin action in an isolated terminable subprocess."""
        started_ns = time.perf_counter_ns()
        status = "ok"
        error_code: str | None = None
        input_len = 0
        budget = (
            performance_budget
            if performance_budget is not None
            else current_performance_budget()
        )
        if budget is not None and not budget.enabled:
            budget = None

        if budget is not None:
            eff_max_timeout_ms = max(self.max_timeout_ms, budget.worker_timeout_ms)
            eff_default_timeout_ms = max(self.default_timeout_ms, budget.worker_timeout_ms)
            eff_max_input_bytes = max(self.max_input_bytes, budget.max_input_bytes)
            eff_max_output_bytes = max(self.max_output_bytes, budget.max_output_bytes)
            eff_memory_limit_mb = (
                max(self.memory_limit_mb, budget.memory_limit_mb)
                if self.memory_limit_mb is not None
                else None
            )
            eff_max_workers = max(self.max_workers, budget.solve_slots)
        else:
            eff_max_timeout_ms = self.max_timeout_ms
            eff_default_timeout_ms = self.default_timeout_ms
            eff_max_input_bytes = self.max_input_bytes
            eff_max_output_bytes = self.max_output_bytes
            eff_memory_limit_mb = self.memory_limit_mb
            eff_max_workers = self.max_workers

        resolved_timeout_ms = eff_default_timeout_ms if timeout_ms is None else timeout_ms
        try:
            resolved_timeout_ms = validate_worker_timeout_ms(
                resolved_timeout_ms,
                max_timeout_ms=eff_max_timeout_ms,
            )
            from .progressive_hooks import check_solver_cancelled

            check_solver_cancelled()
            self._verify_worker_packaged()

            request = {
                "plugin_id": plugin_id,
                "action": action,
                "payload": {} if payload is None else dict(payload),
                "include_fields": bool(include_fields),
            }
            try:
                parts = request_parts(request)
            except (TypeError, ValueError) as exc:
                raise SolverWorkerError(
                    f"Solver worker payload is not valid JSON: {exc}",
                    error_code="SOLVER_WORKER_INVALID_INPUT",
                ) from exc

            input_len = sum(map(len, parts))
            if input_len > eff_max_input_bytes:
                raise SolverWorkerError(
                    (
                        f"Solver worker input exceeded {eff_max_input_bytes} UTF-8 bytes "
                        f"({input_len} bytes)."
                    ),
                    error_code="SOLVER_INPUT_SIZE_LIMIT",
                )

            with self._lock:
                if self._active_workers >= eff_max_workers:
                    raise SolverWorkerError(
                        f"Solver worker concurrency cap ({eff_max_workers}) reached.",
                        error_code="SOLVER_WORKER_BUSY",
                        details={"max_workers": eff_max_workers},
                    )
                self._active_workers += 1
                slot_active = self._active_workers

            proc: subprocess.Popen[bytes] | None = None
            job_guard: _Win32JobGuard | None = None
            transport = contextlib.ExitStack()
            try:
                try:
                    input_bytes, flags = transport.enter_context(
                        worker_input(
                            parts, input_len, allow_shared=self.worker_module == _WORKER_MODULE
                        )
                    )
                    creationflags = 0
                    if sys.platform == "win32":
                        creationflags = (
                            getattr(subprocess, "CREATE_NO_WINDOW", CREATE_NO_WINDOW)
                            | getattr(
                                subprocess,
                                "BELOW_NORMAL_PRIORITY_CLASS",
                                BELOW_NORMAL_PRIORITY_CLASS,
                            )
                        )
                    check_solver_cancelled()
                    proc = subprocess.Popen(
                        self._build_command(
                            max_input_bytes=eff_max_input_bytes,
                            max_output_bytes=eff_max_output_bytes,
                            memory_limit_mb=eff_memory_limit_mb,
                        ) + flags,
                        creationflags=creationflags,
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        env=self._build_env(
                            performance_budget=budget,
                            active_workers=slot_active,
                        ),
                    )
                except OSError as exc:
                    raise SolverWorkerError(
                        f"Failed to start isolated solver worker subprocess: {exc}",
                        error_code="SOLVER_WORKER_START_FAILED",
                    ) from exc

                job_guard = _Win32JobGuard.attach(proc, eff_memory_limit_mb)
                if job_guard is not None:
                    transport.callback(job_guard.close)
                timeout_s = resolved_timeout_ms / 1000.0
                deadline = current_deadline.get()
                if deadline is not None:
                    timeout_s = min(timeout_s, max(0.0, deadline - time.monotonic()))
                    resolved_timeout_ms = max(1, int(timeout_s * 1000))
                event = current_cancel.get()
                finished = threading.Event()

                def interrupt():
                    while not finished.wait(0.1):
                        if event.is_set():
                            if job_guard is not None:
                                job_guard.terminate()
                            proc.kill()
                            return

                if event is not None:
                    threading.Thread(target=interrupt, daemon=True).start()

                try:
                    stdout_bytes, stderr_bytes = proc.communicate(
                        input=input_bytes,
                        timeout=timeout_s,
                    )
                except subprocess.TimeoutExpired as exc:
                    # Hard kill subprocess & process tree, then wait before releasing slot.
                    if job_guard is not None:
                        job_guard.terminate()
                    proc.kill()
                    try:
                        proc.communicate(timeout=5.0)
                    except Exception:
                        proc.wait()
                    raise SolverWorkerError(
                        f"Solver worker timed out after {resolved_timeout_ms} ms and was killed.",
                        error_code="SOLVER_WORKER_TIMEOUT",
                        details={"timeout_ms": resolved_timeout_ms},
                    ) from exc

                finally:
                    finished.set()
                if event is not None and event.is_set():
                    raise SolverWorkerError("Cancelled", error_code="CANCELLED")
                returncode = proc.returncode
                if returncode != 0:
                    stderr_preview = stderr_bytes.decode("utf-8", errors="replace").strip()[:300]
                    raise SolverWorkerError(
                        (
                            f"Solver worker exited unexpectedly with code {returncode}"
                            + (f": {stderr_preview}" if stderr_preview else ".")
                        ),
                        error_code=f"SOLVER_WORKER_EXIT:{returncode}",
                        details={"exit_code": returncode},
                    )

                return _parse_worker_envelope(stdout_bytes, eff_max_output_bytes)
            finally:
                try:
                    if proc is not None:
                        if proc.poll() is None:
                            if job_guard is not None:
                                job_guard.terminate()
                            proc.kill()
                        proc.wait()
                finally:
                    try:
                        transport.close()
                    finally:
                        # Reap before releasing the concurrency slot.
                        with self._lock:
                            self._active_workers -= 1
        except SolverWorkerError as exc:
            if exc.error_code == "SOLVER_WORKER_TIMEOUT":
                status = "timed_out"
            elif exc.error_code == "CANCELLED":
                status = "cancelled"
            else:
                status = "error"
            error_code = exc.error_code
            raise
        except Exception as exc:
            status = "error"
            error_code = type(exc).__name__
            raise
        finally:
            duration_ms = max(0.0, (time.perf_counter_ns() - started_ns) / 1_000_000.0)
            with contextlib.suppress(Exception):
                get_telemetry_tracker().track(
                    "solver.worker_run",
                    surface="solver",
                    properties={
                        "plugin_id": str(plugin_id),
                        "action": str(action),
                        "include_fields": bool(include_fields),
                        "input_kb_bucket": bucket_count(input_len // 1024),
                        "timeout_bucket": bucket_duration_ms(
                            resolved_timeout_ms
                            if isinstance(resolved_timeout_ms, (int, float))
                            and not isinstance(resolved_timeout_ms, bool)
                            else None
                        ),
                        "peak_rss_mb_bucket": bucket_rss_mb(),
                    },
                    duration_ms=duration_ms,
                    status=status,
                    error_code=error_code,
                )


_DEFAULT_RUNNER: TerminableSolverRunner | None = None
_DEFAULT_RUNNER_LOCK = threading.Lock()


def get_default_solver_runner() -> TerminableSolverRunner:
    """Return the process-wide default TerminableSolverRunner instance."""
    global _DEFAULT_RUNNER
    with _DEFAULT_RUNNER_LOCK:
        if _DEFAULT_RUNNER is None:
            _DEFAULT_RUNNER = TerminableSolverRunner()
        return _DEFAULT_RUNNER


__all__ = [
    "DEFAULT_MAX_WORKERS",
    "DEFAULT_MEMORY_LIMIT_MB",
    "DEFAULT_WORKER_TIMEOUT_MS",
    "MAX_WORKER_INPUT_BYTES",
    "MAX_WORKER_OUTPUT_BYTES",
    "MAX_WORKER_TIMEOUT_MS",
    "MIN_WORKER_TIMEOUT_MS",
    "SolverWorkerError",
    "TerminableSolverRunner",
    "get_default_solver_runner",
    "lower_current_process_priority",
    "validate_worker_timeout_ms",
]
