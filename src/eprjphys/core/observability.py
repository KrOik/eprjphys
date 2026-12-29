"""Zero-PII execution history ring buffer and request-level monotonic timing collector.

Pure Python stdlib module within `eprjphys.core`.
- `ExecutionHistory`: bounded ring buffer (default maxlen=20 per session) that
  preserves redacted/capped scalars, summarizes arrays as `"[N]"` and dicts as
  `"{K}"`, and normalizes business `{ok: False}` results to `state="failed"`.
- `TimingCollector`: request-level monotonic clock (`time.monotonic_ns()` with
  explicit `"monotonic"` or `"wall_fallback"` source), hard 32-bucket cap
  (31 named + `"other"`), strict request-end seal preventing late callbacks
  from polluting sealed or subsequent requests, and `schema_version=1` JSONL export.
"""

from __future__ import annotations

import contextvars
import json
import math
import re
import threading
import time
import uuid
from collections import OrderedDict, deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, TypeVar

EXECUTION_HISTORY_LIMIT: int = 20
ARG_KEY_LIMIT: int = 12
ARG_STRING_LIMIT: int = 80
MESSAGE_LIMIT: int = 500
MAX_SESSIONS: int = 256

TIMING_SCHEMA_VERSION: int = 1
MAX_TIMING_BUCKETS: int = 32
MAX_NAMED_BUCKETS: int = 31
OVERFLOW_BUCKET: str = "other"
MAX_PHASE_METRICS: int = 64
MAX_REQUEST_ID_CHARS: int = 256

ClockSource = Literal["monotonic", "wall_fallback"]
_T = TypeVar("_T")

_WINDOWS_ABS_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/][^\s\"'<>|]+")
_UNC_PATH_RE = re.compile(r"\\\\[A-Za-z0-9._-]+\\[^\s\"'<>|]+")
_FILE_URI_RE = re.compile(r"file://[^\s\"'<>|]+", re.IGNORECASE)
_POSIX_ABS_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_.:])/(?:Users|home|root|tmp|var|etc|opt|mnt|Volumes|private|srv)/[^\s\"'<>|]*"
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_BEARER_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE)
_PRC_ID_RE = re.compile(
    r"(?<![\dA-Za-z])[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?![\dA-Za-z])"
)
_PRC_MOBILE_RE = re.compile(r"(?<![\dA-Za-z.])(?:\+?86[\s-]?)?1[3-9]\d{9}(?![\dA-Za-z.])")

_SENSITIVE_KEY_RE = re.compile(
    r"(?:password|passwd|secret|api[_-]?key|authorization|cookie|credential|private[_-]?key)",
    re.IGNORECASE,
)
_ERROR_CODE_PREFIX_RE = re.compile(r"^([A-Z][A-Z0-9_]{3,})\s*:")
_BUCKET_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.]{0,95}$")

_ACTIVE_TIMING_COLLECTOR: contextvars.ContextVar[TimingCollector | None] = contextvars.ContextVar(
    "eprjphys_active_timing_collector",
    default=None,
)


def redact_pii(text: str) -> str:
    """Redact local filesystem paths, file URIs, emails, bearer tokens, and PRC IDs/mobiles."""
    redacted = _FILE_URI_RE.sub("<redacted_path>", text)
    redacted = _UNC_PATH_RE.sub("<redacted_path>", redacted)
    redacted = _WINDOWS_ABS_PATH_RE.sub("<redacted_path>", redacted)
    redacted = _POSIX_ABS_PATH_RE.sub("<redacted_path>", redacted)
    redacted = _EMAIL_RE.sub("<redacted_email>", redacted)
    redacted = _BEARER_RE.sub("Bearer <redacted>", redacted)
    redacted = _PRC_ID_RE.sub("<redacted_id>", redacted)
    redacted = _PRC_MOBILE_RE.sub("<redacted_phone>", redacted)
    return redacted


def truncate_string(text: str, limit: int) -> str:
    """Cap string length with a trailing ellipsis when exceeding `limit`."""
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


def summarize_args(
    args: Mapping[str, Any] | None,
    *,
    key_limit: int = ARG_KEY_LIMIT,
    string_limit: int = ARG_STRING_LIMIT,
) -> dict[str, Any]:
    """Summarize top-level request arguments without storing PII or container bodies.

    Preserves scalars (`None`, `bool`, finite `int`/`float`, redacted/capped `str`)
    and collapses lists/tuples/sets to `"[N]"` and dicts to `"{K}"`.
    """
    if not isinstance(args, Mapping):
        return {}
    summary: dict[str, Any] = {}
    for idx, (raw_key, value) in enumerate(args.items()):
        if idx >= key_limit:
            break
        key = str(raw_key)
        if _SENSITIVE_KEY_RE.search(key):
            summary[key] = "<redacted>"
            continue
        if value is None:
            summary[key] = None
        elif isinstance(value, bool):
            summary[key] = value
        elif isinstance(value, (int, float)):
            summary[key] = value if math.isfinite(value) else str(value)
        elif isinstance(value, str):
            summary[key] = truncate_string(redact_pii(value), string_limit)
        elif isinstance(value, Path):
            summary[key] = "<redacted_path>"
        elif isinstance(value, (list, tuple, set, frozenset)):
            summary[key] = f"[{len(value)}]"
        elif isinstance(value, Mapping):
            summary[key] = f"{{{len(value)}}}"
        elif isinstance(value, (bytes, bytearray)):
            summary[key] = f"bytes[{len(value)}]"
        else:
            summary[key] = type(value).__name__
    return summary


def _extract_error_code(
    explicit_code: str | None,
    error: BaseException | None,
    result: Any,
) -> str | None:
    if isinstance(explicit_code, str) and explicit_code.strip():
        return explicit_code.strip()

    if error is not None:
        for attr in ("error_code", "code"):
            candidate = getattr(error, attr, None)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()

    if isinstance(result, Mapping):
        for field_name in ("error_code", "errorCode", "code"):
            candidate = result.get(field_name)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
        if result.get("ok") is False:
            for msg_key in ("error", "message"):
                raw_msg = result.get(msg_key)
                if isinstance(raw_msg, str):
                    match = _ERROR_CODE_PREFIX_RE.match(raw_msg.strip())
                    if match:
                        return match.group(1)

    if error is not None:
        match = _ERROR_CODE_PREFIX_RE.match(str(error).strip())
        if match:
            return match.group(1)
    return None


def _extract_error_message(
    state: str,
    error: BaseException | None,
    result: Any,
) -> str | None:
    if error is not None:
        raw = str(error).strip() or type(error).__name__
        return truncate_string(redact_pii(raw), MESSAGE_LIMIT)
    # Never copy informational `message` from successful calls as an error.
    if state != "failed":
        return None
    if isinstance(result, Mapping):
        for key in ("error", "message"):
            val = result.get(key)
            if isinstance(val, str) and val.strip():
                return truncate_string(redact_pii(val.strip()), MESSAGE_LIMIT)
    return None


def _extract_applied_count(result: Any) -> int | None:
    if not isinstance(result, Mapping):
        return None
    for key in ("applied_indices", "appliedIndices"):
        items = result.get(key)
        if isinstance(items, (list, tuple)):
            return len(items)
    for key in ("applied_count", "appliedCount"):
        val = result.get(key)
        if isinstance(val, int) and not isinstance(val, bool):
            return val
    results = result.get("results")
    if isinstance(results, (list, tuple)):
        applied = sum(
            1 for item in results if isinstance(item, Mapping) and item.get("applied") is True
        )
        if applied > 0:
            return applied
    return None


def _measure_result_chars(result: Any) -> int | None:
    if result is None:
        return None
    if isinstance(result, str):
        return len(result)
    try:
        return len(json.dumps(result, separators=(",", ":"), ensure_ascii=False, default=str))
    except Exception:
        return None


@dataclass(slots=True)
class ExecutionRecord:
    """Zero-PII summary record for a single tracked operation."""

    request_id: str
    session_id: str
    operation: str
    state: str  # "running" | "completed" | "failed" | "timed_out" | "uncertain"
    started_at_ns: int
    finished_at_ns: int | None
    duration_ms: float | None
    args_summary: dict[str, Any]
    error_code: str | None = None
    error_message: str | None = None
    applied_count: int | None = None
    result_chars: int | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "request_id": self.request_id,
            "session_id": self.session_id,
            "operation": self.operation,
            "state": self.state,
            "duration_ms": self.duration_ms,
            "args_summary": dict(self.args_summary),
        }
        if self.error_code is not None:
            payload["error_code"] = self.error_code
        if self.error_message is not None:
            payload["error_message"] = self.error_message
        if self.applied_count is not None:
            payload["applied_count"] = self.applied_count
        if self.result_chars is not None:
            payload["result_chars"] = self.result_chars
        return payload


class ExecutionHistory:
    """Thread-safe zero-PII ring buffer of recent executions per session/connection."""

    def __init__(
        self,
        *,
        maxlen: int = EXECUTION_HISTORY_LIMIT,
        max_sessions: int = MAX_SESSIONS,
        clock_ns: Callable[[], int] | None = None,
    ) -> None:
        if maxlen <= 0:
            raise ValueError("maxlen must be positive.")
        if max_sessions <= 0:
            raise ValueError("max_sessions must be positive.")
        self._maxlen = int(maxlen)
        self._max_sessions = int(max_sessions)
        self._clock_ns: Callable[[], int] = clock_ns or time.monotonic_ns
        self._lock = threading.Lock()
        self._sessions: OrderedDict[str, deque[ExecutionRecord]] = OrderedDict()

    @property
    def maxlen(self) -> int:
        return self._maxlen

    def _get_or_create_ring_locked(self, session_id: str) -> deque[ExecutionRecord]:
        ring = self._sessions.get(session_id)
        if ring is not None:
            self._sessions.move_to_end(session_id)
            return ring
        ring = deque(maxlen=self._maxlen)
        self._sessions[session_id] = ring
        while len(self._sessions) > self._max_sessions:
            self._sessions.popitem(last=False)
        return ring

    def start(
        self,
        operation: str,
        *,
        request_id: str | None = None,
        session_id: str = "default",
        args: Mapping[str, Any] | None = None,
    ) -> ExecutionRecord:
        """Register an in-flight execution record in the session ring buffer."""
        req_id = (request_id or uuid.uuid4().hex[:16])[:MAX_REQUEST_ID_CHARS]
        rec = ExecutionRecord(
            request_id=req_id,
            session_id=session_id,
            operation=truncate_string(redact_pii(operation), ARG_STRING_LIMIT),
            state="running",
            started_at_ns=self._clock_ns(),
            finished_at_ns=None,
            duration_ms=None,
            args_summary=summarize_args(args),
        )
        with self._lock:
            ring = self._get_or_create_ring_locked(session_id)
            ring.append(rec)
        return rec

    def finish(
        self,
        request_id: str,
        *,
        session_id: str = "default",
        state: str = "completed",
        result: Any = None,
        error: BaseException | None = None,
        error_code: str | None = None,
    ) -> ExecutionRecord | None:
        """Finalize an existing execution record, normalizing `{ok: False}` to `failed`."""
        now_ns = self._clock_ns()
        resolved_code = _extract_error_code(error_code, error, result)
        final_state = state
        if final_state == "completed" and (
            resolved_code is not None
            or error is not None
            or (isinstance(result, Mapping) and result.get("ok") is False)
        ):
            final_state = "failed"
        resolved_msg = _extract_error_message(final_state, error, result)
        applied_count = _extract_applied_count(result)
        result_chars = _measure_result_chars(result)

        with self._lock:
            ring = self._sessions.get(session_id)
            if ring is None:
                return None
            for rec in reversed(ring):
                if rec.request_id == request_id:
                    rec.state = final_state
                    rec.finished_at_ns = now_ns
                    rec.duration_ms = round(max(0.0, (now_ns - rec.started_at_ns) / 1_000_000.0), 3)
                    rec.error_code = resolved_code
                    rec.error_message = resolved_msg
                    rec.applied_count = applied_count
                    rec.result_chars = result_chars
                    return rec
        return None

    def record(
        self,
        operation: str,
        *,
        session_id: str = "default",
        request_id: str | None = None,
        args: Mapping[str, Any] | None = None,
        state: str = "completed",
        result: Any = None,
        error: BaseException | None = None,
        error_code: str | None = None,
        duration_ms: float | None = None,
    ) -> ExecutionRecord:
        """Record a completed/failed execution in a single call."""
        now_ns = self._clock_ns()
        req_id = (request_id or uuid.uuid4().hex[:16])[:MAX_REQUEST_ID_CHARS]
        resolved_code = _extract_error_code(error_code, error, result)
        final_state = state
        if final_state == "completed" and (
            resolved_code is not None
            or error is not None
            or (isinstance(result, Mapping) and result.get("ok") is False)
        ):
            final_state = "failed"
        resolved_msg = _extract_error_message(final_state, error, result)
        dur = round(max(0.0, float(duration_ms)), 3) if duration_ms is not None else 0.0
        rec = ExecutionRecord(
            request_id=req_id,
            session_id=session_id,
            operation=truncate_string(redact_pii(operation), ARG_STRING_LIMIT),
            state=final_state,
            started_at_ns=now_ns,
            finished_at_ns=now_ns,
            duration_ms=dur,
            args_summary=summarize_args(args),
            error_code=resolved_code,
            error_message=resolved_msg,
            applied_count=_extract_applied_count(result),
            result_chars=_measure_result_chars(result),
        )
        with self._lock:
            ring = self._get_or_create_ring_locked(session_id)
            ring.append(rec)
        return rec

    def entries(
        self,
        session_id: str = "default",
        *,
        newest_first: bool = True,
    ) -> list[ExecutionRecord]:
        """Return buffered records for `session_id` (newest-first by default)."""
        with self._lock:
            ring = self._sessions.get(session_id)
            if ring is None:
                return []
            items = list(ring)
        if newest_first:
            items.reverse()
        return items

    def snapshot(
        self,
        session_id: str = "default",
        *,
        newest_first: bool = True,
    ) -> list[dict[str, Any]]:
        """Return JSON-serializable summary dicts for `session_id`."""
        return [rec.to_dict() for rec in self.entries(session_id, newest_first=newest_first)]

    def sessions(self) -> list[str]:
        with self._lock:
            return list(self._sessions.keys())

    def clear(self, session_id: str | None = None) -> None:
        with self._lock:
            if session_id is None:
                self._sessions.clear()
            else:
                self._sessions.pop(session_id, None)


@dataclass(slots=True)
class _BucketStats:
    calls: int = 0
    completed: int = 0
    failed: int = 0
    elapsed_ms: float = 0.0
    max_elapsed_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "calls": self.calls,
            "completed": self.completed,
            "failed": self.failed,
            "pending": self.calls - self.completed,
            "elapsed_ms": round(self.elapsed_ms, 3),
            "max_elapsed_ms": round(self.max_elapsed_ms, 3),
        }


class TimingSpan:
    """Single operation span bound to one `TimingCollector` instance."""

    __slots__ = ("_bucket", "_collector", "_ended", "_noop", "_start_ns")

    def __init__(
        self,
        collector: TimingCollector | None,
        bucket: str,
        start_ns: int,
        *,
        noop: bool = False,
    ) -> None:
        self._collector = collector
        self._bucket = bucket
        self._start_ns = start_ns
        self._ended = False
        self._noop = noop

    @property
    def bucket(self) -> str:
        return self._bucket

    def end(self, *, failed: bool = False) -> float:
        """Complete this span once. Drops mutation if collector is already sealed."""
        if self._ended:
            return 0.0
        self._ended = True
        if self._noop or self._collector is None:
            return 0.0
        return self._collector._finish_span(self._bucket, self._start_ns, failed=failed)

    def __enter__(self) -> TimingSpan:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Literal[False]:
        self.end(failed=exc_type is not None)
        return False


def _select_clock(
    clock_ns: Callable[[], int] | None,
    clock_source: ClockSource | None,
    use_wall_fallback: bool,
) -> tuple[Callable[[], int], ClockSource]:
    if clock_ns is not None:
        source: ClockSource = clock_source or (
            "wall_fallback" if use_wall_fallback else "monotonic"
        )
        return clock_ns, source
    if use_wall_fallback or clock_source == "wall_fallback":
        return time.time_ns, "wall_fallback"
    try:
        # Verify monotonic_ns is callable and works on this platform.
        time.monotonic_ns()
        return time.monotonic_ns, "monotonic"
    except Exception:
        return time.time_ns, "wall_fallback"


class TimingCollector:
    """Request-level zero-PII monotonic timing collector with strict end-of-request seal."""

    def __init__(
        self,
        request_id: str,
        path: str,
        *,
        clock_ns: Callable[[], int] | None = None,
        clock_source: ClockSource | None = None,
        use_wall_fallback: bool = False,
    ) -> None:
        fn, resolved_source = _select_clock(clock_ns, clock_source, use_wall_fallback)
        self._clock_ns = fn
        self._clock_source: ClockSource = resolved_source
        self._request_id = truncate_string(
            redact_pii(request_id.strip() or "req"),
            MAX_REQUEST_ID_CHARS,
        )
        self._path = truncate_string(redact_pii(path.strip() or "unknown"), ARG_STRING_LIMIT)
        self._started_ns = self._clock_ns()
        self._lock = threading.Lock()
        self._sealed = False
        self._status = "completed"
        self._total_elapsed_ms: float = 0.0
        self._buckets: dict[str, _BucketStats] = {}
        self._phases_ms: dict[str, float] = {}
        self._sealed_record: dict[str, Any] | None = None

    @property
    def request_id(self) -> str:
        return self._request_id

    @property
    def path(self) -> str:
        return self._path

    @property
    def clock_source(self) -> ClockSource:
        return self._clock_source

    @property
    def sealed(self) -> bool:
        with self._lock:
            return self._sealed

    def _resolve_bucket_locked(self, operation: str) -> str:
        label = operation.strip()
        if not label or label == OVERFLOW_BUCKET or not _BUCKET_NAME_RE.match(label):
            return OVERFLOW_BUCKET
        if label in self._buckets:
            return label
        named_count = len(self._buckets) - (1 if OVERFLOW_BUCKET in self._buckets else 0)
        if named_count < MAX_NAMED_BUCKETS:
            return label
        return OVERFLOW_BUCKET

    def start_span(self, operation: str) -> TimingSpan:
        """Start a timed operation span. Returns a no-op span once sealed."""
        with self._lock:
            if self._sealed:
                return TimingSpan(None, OVERFLOW_BUCKET, 0, noop=True)
            bucket = self._resolve_bucket_locked(operation)
            stats = self._buckets.get(bucket)
            if stats is None:
                stats = _BucketStats()
                self._buckets[bucket] = stats
            stats.calls += 1
            start_ns = self._clock_ns()
        return TimingSpan(self, bucket, start_ns)

    def span(self, operation: str) -> TimingSpan:
        """Context-manager alias for `start_span(operation)`."""
        return self.start_span(operation)

    def _finish_span(self, bucket: str, start_ns: int, *, failed: bool) -> float:
        end_ns = self._clock_ns()
        elapsed_ms = max(0.0, (end_ns - start_ns) / 1_000_000.0)
        with self._lock:
            if self._sealed:
                return 0.0
            stats = self._buckets.get(bucket)
            if stats is None:
                return 0.0
            stats.completed += 1
            if failed:
                stats.failed += 1
            stats.elapsed_ms += elapsed_ms
            if elapsed_ms > stats.max_elapsed_ms:
                stats.max_elapsed_ms = elapsed_ms
        return round(elapsed_ms, 3)

    def record_phase(self, phase: str, elapsed_ms: float) -> None:
        """Record a non-negative finite phase duration (ignored after seal)."""
        if not math.isfinite(elapsed_ms) or elapsed_ms < 0.0:
            return
        label = phase.strip()
        if not label or not _BUCKET_NAME_RE.match(label):
            return
        with self._lock:
            if self._sealed:
                return
            if label not in self._phases_ms and len(self._phases_ms) >= MAX_PHASE_METRICS:
                return
            self._phases_ms[label] = round(float(elapsed_ms), 3)

    def bind(self, fn: Callable[..., _T], operation: str) -> Callable[..., _T]:
        """Bind a callable to THIS collector's scope for late-callback isolation."""
        collector = self

        def _wrapped(*args: Any, **kwargs: Any) -> _T:
            span = collector.start_span(operation)
            try:
                result = fn(*args, **kwargs)
            except BaseException:
                span.end(failed=True)
                raise
            failed = isinstance(result, Mapping) and result.get("ok") is False
            span.end(failed=failed)
            return result

        return _wrapped

    def seal(self, *, status: str = "completed") -> dict[str, Any]:
        """Seal this collector so late callbacks cannot mutate it, and return the export dict."""
        end_ns = self._clock_ns()
        with self._lock:
            if not self._sealed:
                self._sealed = True
                valid_statuses = {"completed", "failed", "timed_out"}
                self._status = status if status in valid_statuses else "failed"
                elapsed_ms = max(0.0, (end_ns - self._started_ns) / 1_000_000.0)
                self._total_elapsed_ms = round(elapsed_ms, 3)
                self._sealed_record = self._build_record_locked()
            assert self._sealed_record is not None
            snapshot = json.loads(json.dumps(self._sealed_record))

        if _ACTIVE_TIMING_COLLECTOR.get() is self:
            _ACTIVE_TIMING_COLLECTOR.set(None)
        return snapshot

    def _build_record_locked(self) -> dict[str, Any]:
        operations = {name: stats.to_dict() for name, stats in self._buckets.items()}
        return {
            "schema_version": TIMING_SCHEMA_VERSION,
            "kind": "timing_record",
            "request_id": self._request_id,
            "path": self._path,
            "status": self._status,
            "clock_source": self._clock_source,
            "coverage": "instrumented-calls-only",
            "total_elapsed_ms": self._total_elapsed_ms,
            "phases_ms": dict(self._phases_ms),
            "operations": operations,
        }

    def to_record(self) -> dict[str, Any]:
        """Return the `schema_version=1` record dict, sealing the collector if needed."""
        return self.seal(status=self._status)

    def to_jsonl(self) -> str:
        """Return a single-line `schema_version=1` JSONL record string."""
        return json.dumps(self.to_record(), separators=(",", ":"), ensure_ascii=False)


def get_active_timing_collector() -> TimingCollector | None:
    """Return the active request-scoped `TimingCollector`, or `None` if unsealed/unset."""
    collector = _ACTIVE_TIMING_COLLECTOR.get()
    if collector is not None and collector.sealed:
        return None
    return collector


def activate_timing_collector(
    collector: TimingCollector,
) -> contextvars.Token[TimingCollector | None]:
    """Bind `collector` to the current contextvars execution context."""
    return _ACTIVE_TIMING_COLLECTOR.set(collector)


def reset_timing_collector(token: contextvars.Token[TimingCollector | None]) -> None:
    """Restore the previous contextvars timing collector binding."""
    _ACTIVE_TIMING_COLLECTOR.reset(token)


__all__ = [
    "ARG_KEY_LIMIT",
    "ARG_STRING_LIMIT",
    "EXECUTION_HISTORY_LIMIT",
    "MAX_NAMED_BUCKETS",
    "MAX_PHASE_METRICS",
    "MAX_REQUEST_ID_CHARS",
    "MAX_SESSIONS",
    "MAX_TIMING_BUCKETS",
    "MESSAGE_LIMIT",
    "OVERFLOW_BUCKET",
    "TIMING_SCHEMA_VERSION",
    "ClockSource",
    "ExecutionHistory",
    "ExecutionRecord",
    "TimingCollector",
    "TimingSpan",
    "activate_timing_collector",
    "get_active_timing_collector",
    "redact_pii",
    "reset_timing_collector",
    "summarize_args",
    "truncate_string",
]
