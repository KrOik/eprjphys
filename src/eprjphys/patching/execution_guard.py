"""Execution uncertainty guard separating read-only timeouts from write timeouts.

Pure stdlib + `eprjphys.core.envelope`.
- Read-only timeouts return `retry_safe=True` without locking the target.
- Write timeouts (or ambiguous write outcomes) enter `EXECUTION_UNCERTAIN`,
  isolate ONLY the affected `target_id`, refuse further writes until explicitly
  cleared/reconciled, and never pretend to cancel an already-dispatched SDK call.
- Deadline checks (`ExecutionDeadline`) only block starting the NEXT operation.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar

from eprjphys.core.envelope import make_error_envelope

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_T = TypeVar("_T")


class ExecutionGuardError(RuntimeError):
    """Structured guard failure carrying an actionable error envelope."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str,
        retry_safe: bool,
        phase: str,
        next_action: str,
        target_id: str | None = None,
        request_id: str | None = None,
        details: dict[str, Any] | None = None,
        executed: bool | None = None,
    ) -> None:
        super().__init__(f"{error_code}: {message}")
        self.detail_message = message
        self.error_code = error_code
        self.retry_safe = retry_safe
        self.phase = phase
        self.next_action = next_action
        self.target_id = target_id
        self.request_id = request_id
        self.details = dict(details) if details is not None else {}
        self.executed = executed

    def to_envelope(self) -> dict[str, Any]:
        merged_details: dict[str, Any] = dict(self.details)
        if self.target_id is not None:
            merged_details.setdefault("target_id", self.target_id)
        if self.request_id is not None:
            merged_details.setdefault("request_id", self.request_id)
        return make_error_envelope(
            self.error_code,
            self.detail_message,
            retry_safe=self.retry_safe,
            phase=self.phase,
            next_action=self.next_action,
            details=merged_details or None,
            executed=self.executed,
        )


class ExecutionTimeoutError(ExecutionGuardError):
    """Raised when a read-only operation times out (`retry_safe=True`, no target lock)."""


class ExecutionUncertainError(ExecutionGuardError):
    """Raised when a write times out or fails ambiguously (`EXECUTION_UNCERTAIN`)."""


class TaskDeadlineExceededError(ExecutionGuardError):
    """Raised when a deadline expires before starting the next operation (`TASK_EXPIRED`)."""


class NativePendingError(ExecutionGuardError):
    """Raised when an earlier native write on the target has not yet settled."""


@dataclass(frozen=True, slots=True)
class UncertaintyRecord:
    """Snapshot describing why a target is currently write-isolated."""

    target_id: str
    request_id: str
    operation: str
    reason: str
    recorded_at_ns: int
    native_pending: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_id": self.target_id,
            "request_id": self.request_id,
            "operation": self.operation,
            "reason": self.reason,
            "native_pending": self.native_pending,
        }


class ExecutionDeadline:
    """Monotonic deadline blocking the next operation without canceling in-flight calls."""

    def __init__(
        self,
        timeout_s: float,
        *,
        clock_ns: Callable[[], int] | None = None,
    ) -> None:
        if timeout_s < 0.0:
            raise ValueError("timeout_s must be non-negative.")
        self._clock_ns: Callable[[], int] = clock_ns or time.monotonic_ns
        self._deadline_ns: int = self._clock_ns() + int(timeout_s * 1_000_000_000)

    def remaining_s(self) -> float:
        return max(0.0, (self._deadline_ns - self._clock_ns()) / 1_000_000_000.0)

    def is_expired(self) -> bool:
        return self._clock_ns() >= self._deadline_ns

    def assert_not_expired(
        self,
        *,
        operation: str = "write",
        read_only: bool = False,
        target_id: str | None = None,
    ) -> None:
        """Refuse starting the next step once deadline has passed."""
        if self.is_expired():
            raise TaskDeadlineExceededError(
                f"Execution deadline expired before starting '{operation}'.",
                error_code="TASK_EXPIRED",
                retry_safe=bool(read_only),
                phase="deadline_check",
                next_action=(
                    "Safe to retry the read-only call with a fresh timeout."
                    if read_only
                    else "Do not start additional writes on this deadline; inspect live state "
                    "and resume explicitly if prior stages partially completed."
                ),
                target_id=target_id,
                executed=False,
                details={"operation": operation, "read_only": read_only},
            )


class ExecutionGuard:
    """Per-target isolation guard separating read-only timeouts from uncertain writes."""

    def __init__(self, *, clock_ns: Callable[[], int] | None = None) -> None:
        self._clock_ns: Callable[[], int] = clock_ns or time.monotonic_ns
        self._lock = threading.RLock()
        self._uncertain: dict[str, UncertaintyRecord] = {}
        self._pending_writes: dict[str, int] = {}

    def is_isolated(self, target_id: str) -> bool:
        with self._lock:
            return target_id in self._uncertain

    def get_uncertainty(self, target_id: str) -> UncertaintyRecord | None:
        with self._lock:
            return self._uncertain.get(target_id)

    def pending_write_count(self, target_id: str) -> int:
        with self._lock:
            return self._pending_writes.get(target_id, 0)

    def is_idle(self, target_id: str | None = None) -> bool:
        with self._lock:
            if target_id is not None:
                return self._pending_writes.get(target_id, 0) == 0
            return all(count == 0 for count in self._pending_writes.values())

    def mark_native_pending(self, target_id: str) -> int:
        """Increment pending native write count for `target_id`."""
        with self._lock:
            count = self._pending_writes.get(target_id, 0) + 1
            self._pending_writes[target_id] = count
            return count

    def release_native_pending(self, target_id: str) -> int:
        """Decrement pending native write count when the underlying call actually settles."""
        with self._lock:
            current = self._pending_writes.get(target_id, 0)
            updated = max(0, current - 1)
            if updated == 0:
                self._pending_writes.pop(target_id, None)
            else:
                self._pending_writes[target_id] = updated
            return updated

    @contextmanager
    def track_native_write(self, target_id: str) -> Iterator[None]:
        """Track an in-flight native write, releasing only when execution settles."""
        self.mark_native_pending(target_id)
        try:
            yield
        finally:
            self.release_native_pending(target_id)

    def assert_read_allowed(
        self,
        target_id: str,
        *,
        deadline: ExecutionDeadline | None = None,
        operation: str = "read",
    ) -> None:
        """Reads remain allowed during write isolation so callers can inspect and reconcile."""
        if deadline is not None:
            deadline.assert_not_expired(operation=operation, read_only=True, target_id=target_id)

    def assert_write_allowed(
        self,
        target_id: str,
        *,
        deadline: ExecutionDeadline | None = None,
        operation: str = "write",
    ) -> None:
        """Reject writes while `target_id` has pending native calls, is isolated, or expired."""
        with self._lock:
            pending = self._pending_writes.get(target_id, 0)
            record = self._uncertain.get(target_id)

        if pending > 0:
            raise NativePendingError(
                f"Target '{target_id}' still has {pending} in-flight native write(s).",
                error_code="NATIVE_CALL_PENDING",
                retry_safe=False,
                phase="preflight",
                next_action="Wait for the in-flight native call to settle before reconciling.",
                target_id=target_id,
                executed=False,
                details={"pending_writes": pending, "operation": operation},
            )
        if record is not None:
            raise ExecutionUncertainError(
                f"Target '{target_id}' is isolated due to uncertain prior write "
                f"'{record.request_id}' ({record.operation}).",
                error_code="EXECUTION_UNCERTAIN",
                retry_safe=False,
                phase="preflight",
                next_action=(
                    "Read back live target state and reconcile before calling clear_uncertainty()."
                ),
                target_id=target_id,
                request_id=record.request_id,
                executed=False,
                details={"uncertainty": record.to_dict(), "blocked_operation": operation},
            )
        if deadline is not None:
            deadline.assert_not_expired(operation=operation, read_only=False, target_id=target_id)

    def record_read_timeout(
        self,
        target_id: str,
        *,
        request_id: str,
        operation: str,
        timeout_s: float | None = None,
    ) -> ExecutionTimeoutError:
        """Create a retry-safe read timeout error without isolating the target."""
        details: dict[str, Any] = {"operation": operation, "read_only": True}
        if timeout_s is not None:
            details["timeout_s"] = timeout_s
        return ExecutionTimeoutError(
            f"Read-only operation '{operation}' timed out on target '{target_id}'.",
            error_code="READ_TIMEOUT",
            retry_safe=True,
            phase="read",
            next_action="Safe to retry the read-only operation; target state was not mutated.",
            target_id=target_id,
            request_id=request_id,
            details=details,
        )

    def record_write_timeout(
        self,
        target_id: str,
        *,
        request_id: str,
        operation: str,
        timeout_s: float | None = None,
        native_pending: bool = False,
    ) -> ExecutionUncertainError:
        """Isolate `target_id` after a write timeout without pretending to cancel the call."""
        reason = (
            f"Write timed out after {timeout_s:.3f}s; underlying call was not canceled."
            if timeout_s is not None
            else "Write timed out; underlying call was not canceled."
        )
        return self.record_write_uncertain(
            target_id,
            request_id=request_id,
            operation=operation,
            reason=reason,
            native_pending=native_pending,
        )

    def record_write_uncertain(
        self,
        target_id: str,
        *,
        request_id: str,
        operation: str,
        reason: str,
        native_pending: bool = False,
    ) -> ExecutionUncertainError:
        """Enter `EXECUTION_UNCERTAIN` and isolate `target_id` until explicitly reconciled."""
        record = UncertaintyRecord(
            target_id=target_id,
            request_id=request_id,
            operation=operation,
            reason=reason,
            recorded_at_ns=self._clock_ns(),
            native_pending=native_pending,
        )
        with self._lock:
            self._uncertain[target_id] = record
        return ExecutionUncertainError(
            f"Write '{operation}' on target '{target_id}' ended in uncertain state: {reason}",
            error_code="EXECUTION_UNCERTAIN",
            retry_safe=False,
            phase="write",
            next_action=(
                "Do not blindly retry; inspect live target state, run reconcile(), "
                "and explicitly clear isolation once state is verified."
            ),
            target_id=target_id,
            request_id=request_id,
            details={"uncertainty": record.to_dict()},
        )

    def clear_uncertainty(
        self,
        target_id: str,
        *,
        expected_request_id: str | None = None,
        reconciled_by: str = "reconcile",
    ) -> bool:
        """Explicitly clear write isolation on `target_id` after reconciliation.

        Refuses with `NativePendingError` if a native write is still in flight.
        If `expected_request_id` is supplied and does not match the active
        uncertainty record, returns `False` without clearing.
        """
        _ = reconciled_by
        with self._lock:
            pending = self._pending_writes.get(target_id, 0)
            if pending > 0:
                raise NativePendingError(
                    f"Cannot clear isolation for '{target_id}' while {pending} native write(s) "
                    "are still pending.",
                    error_code="NATIVE_CALL_PENDING",
                    retry_safe=False,
                    phase="reconcile",
                    next_action="Wait for the in-flight native call to settle, then re-verify.",
                    target_id=target_id,
                    details={"pending_writes": pending},
                )
            record = self._uncertain.get(target_id)
            if record is None:
                return False
            if expected_request_id is not None and record.request_id != expected_request_id:
                return False
            del self._uncertain[target_id]
            return True

    def run_read(
        self,
        target_id: str,
        fn: Callable[[], _T],
        *,
        request_id: str,
        operation: str = "read",
        deadline: ExecutionDeadline | None = None,
        timeout_exceptions: tuple[type[BaseException], ...] = (TimeoutError,),
    ) -> _T:
        """Execute a read-only call; timeouts raise `ExecutionTimeoutError` without locking."""
        self.assert_read_allowed(target_id, deadline=deadline, operation=operation)
        try:
            return fn()
        except timeout_exceptions as exc:
            raise self.record_read_timeout(
                target_id,
                request_id=request_id,
                operation=operation,
            ) from exc

    def run_write(
        self,
        target_id: str,
        fn: Callable[[], _T],
        *,
        request_id: str,
        operation: str = "write",
        deadline: ExecutionDeadline | None = None,
        timeout_exceptions: tuple[type[BaseException], ...] = (TimeoutError,),
        isolate_on_exception: bool = False,
    ) -> _T:
        """Execute a mutating call under isolation and pending-write tracking."""
        self.assert_write_allowed(target_id, deadline=deadline, operation=operation)
        with self.track_native_write(target_id):
            try:
                return fn()
            except timeout_exceptions as exc:
                raise self.record_write_timeout(
                    target_id,
                    request_id=request_id,
                    operation=operation,
                ) from exc
            except ExecutionGuardError:
                raise
            except Exception as exc:
                if isolate_on_exception:
                    raise self.record_write_uncertain(
                        target_id,
                        request_id=request_id,
                        operation=operation,
                        reason=f"{type(exc).__name__}: {exc}",
                    ) from exc
                raise

    def status_snapshot(self) -> dict[str, Any]:
        """Return a serializable diagnostic snapshot of isolated targets and pending writes."""
        with self._lock:
            return {
                "isolated_targets": {
                    target: rec.to_dict() for target, rec in self._uncertain.items()
                },
                "pending_writes": dict(self._pending_writes),
            }


__all__ = [
    "ExecutionDeadline",
    "ExecutionGuard",
    "ExecutionGuardError",
    "ExecutionTimeoutError",
    "ExecutionUncertainError",
    "NativePendingError",
    "TaskDeadlineExceededError",
    "UncertaintyRecord",
]
