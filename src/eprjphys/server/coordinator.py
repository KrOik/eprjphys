"""Process-wide thread-safe request coordinator for HTTP bridge and MCP paths.

Provides:
- Single-flight in-flight request coalescing with deep-copy isolation.
- Serial min-interval pacing (start-to-start or completion-to-start for heavy/write paths).
- Bounded queue (`max_pending=8`, `QUEUE_FULL`) and wait timeout
  (`queue_timeout_ms=20_000`, `QUEUE_TIMEOUT`).
- Bounded TTL cache (cap 128, lazy expiry sweep + FIFO eviction) with `copy.deepcopy`
  on BOTH cache write and every read/coalesced return to prevent cross-caller mutation.
- Upstream pressure detection (HTTP 418/429, CloudWAF, RATE_LIMITED, too many requests)
  triggering an exponential global `cooldown_until` without caching or blind retry.
"""

from __future__ import annotations

import copy
import math
import re
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, TypeVar

T = TypeVar("T")

DEFAULT_INTERVAL_MS: int = 1_000
DEFAULT_CACHE_TTL_MS: int = 600_000
DEFAULT_NO_MATCH_TTL_MS: int = 60_000
DEFAULT_MAX_PENDING: int = 8
DEFAULT_QUEUE_TIMEOUT_MS: int = 20_000
DEFAULT_MAX_CACHE_ENTRIES: int = 128
DEFAULT_COOLDOWN_BASE_MS: int = 60_000
DEFAULT_COOLDOWN_MAX_MS: int = 600_000
MAX_EXPLICIT_RETRY_AFTER_MS: int = 3_600_000
MIN_COOLDOWN_MS: int = 1_000

_PRESSURE_REGEX = re.compile(
    r"\b(?:418|429)\b|CloudWAF|访问被拦截|rate.?limit|too many requests",
    re.IGNORECASE,
)
_PRESSURE_STATUS_CODES = frozenset({418, 429, "418", "429"})
_PRESSURE_STATUS_KEYS = ("status", "statusCode", "status_code", "code")
_PRESSURE_TEXT_KEYS = ("error", "message", "body", "detail", "reason")
_PRESSURE_NESTED_KEYS = ("response", "result", "data", "body", "cause", "error")
_PRESSURE_RETRY_KEYS = ("retry_after_ms", "retryAfterMs", "retry_after", "retryAfter")


class CoordinatorError(RuntimeError):
    """Structured error raised by RequestCoordinator."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str,
        retry_after_ms: int | None = None,
        invoked: bool = False,
        retry_safe: bool = True,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.retry_after_ms = retry_after_ms
        self.invoked = invoked
        self.retry_safe = retry_safe

    def to_envelope(self) -> dict[str, Any]:
        env: dict[str, Any] = {
            "ok": False,
            "error": str(self),
            "error_code": self.error_code,
            "invoked": self.invoked,
            "retry_safe": self.retry_safe,
        }
        if self.retry_after_ms is not None:
            env["retry_after_ms"] = self.retry_after_ms
        return env


@dataclass(frozen=True, slots=True)
class PressureDetection:
    """Result of inspecting a value or exception for upstream pressure signals."""

    reason: str
    status_code: int | None = None
    retry_after_ms: int | None = None


def _parse_retry_after_ms(mapping: Mapping[str, Any]) -> int | None:
    for key in _PRESSURE_RETRY_KEYS:
        val = mapping.get(key)
        if val is None or isinstance(val, bool):
            continue
        try:
            num = float(val)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(num) or num <= 0:
            continue
        if key in ("retry_after", "retryAfter"):
            num *= 1000.0
        return int(min(MAX_EXPLICIT_RETRY_AFTER_MS, max(0.0, math.ceil(num))))
    return None


def detect_upstream_pressure(
    obj: Any,
    *,
    max_depth: int = 4,
) -> PressureDetection | None:
    """Inspect a return value or exception (bounded depth, cycle-safe) for 418/429/WAF pressure."""
    seen: dict[int, int] = {}

    def _walk(node: Any, depth: int) -> PressureDetection | None:
        if node is None or depth > max_depth:
            return None

        if isinstance(node, str):
            match = _PRESSURE_REGEX.search(node)
            if match:
                return PressureDetection(reason=match.group(0))
            return None

        if isinstance(node, (int, float, bool, bytes)):
            return None

        obj_id = id(node)
        prev_depth = seen.get(obj_id)
        if prev_depth is not None and prev_depth <= depth:
            return None
        seen[obj_id] = depth

        if isinstance(node, BaseException):
            exc_code = getattr(node, "error_code", None) or getattr(node, "errorCode", None)
            if exc_code == "RATE_LIMITED":
                return PressureDetection(
                    reason="RATE_LIMITED",
                    retry_after_ms=getattr(node, "retry_after_ms", None),
                )
            for attr in _PRESSURE_STATUS_KEYS:
                status_val = getattr(node, attr, None)
                if status_val in _PRESSURE_STATUS_CODES:
                    return PressureDetection(
                        reason=f"HTTP {status_val}",
                        status_code=int(status_val),
                    )
            msg = str(node)
            match = _PRESSURE_REGEX.search(msg)
            if match:
                return PressureDetection(reason=match.group(0))
            for sub in (
                getattr(node, "response", None),
                getattr(node, "result", None),
                node.__cause__,
                node.__context__,
            ):
                found = _walk(sub, depth + 1)
                if found is not None:
                    return found
            for arg in getattr(node, "args", ()):
                if arg is not msg:
                    found = _walk(arg, depth + 1)
                    if found is not None:
                        return found
            return None

        if isinstance(node, Mapping):
            explicit_retry = _parse_retry_after_ms(node)
            err_code = node.get("error_code") or node.get("errorCode")
            if err_code == "RATE_LIMITED":
                return PressureDetection(reason="RATE_LIMITED", retry_after_ms=explicit_retry)

            for key in _PRESSURE_STATUS_KEYS:
                status_val = node.get(key)
                if status_val in _PRESSURE_STATUS_CODES:
                    return PressureDetection(
                        reason=f"HTTP {status_val}",
                        status_code=int(status_val),
                        retry_after_ms=explicit_retry,
                    )

            for key in _PRESSURE_TEXT_KEYS:
                text_val = node.get(key)
                if isinstance(text_val, str):
                    match = _PRESSURE_REGEX.search(text_val)
                    if match:
                        return PressureDetection(
                            reason=match.group(0),
                            retry_after_ms=explicit_retry,
                        )

            for key in _PRESSURE_NESTED_KEYS:
                nested = node.get(key)
                if nested is not None and not isinstance(nested, str):
                    found = _walk(nested, depth + 1)
                    if found is not None:
                        if found.retry_after_ms is None and explicit_retry is not None:
                            return PressureDetection(
                                reason=found.reason,
                                status_code=found.status_code,
                                retry_after_ms=explicit_retry,
                            )
                        return found
            return None

        if isinstance(node, (list, tuple)):
            for item in node[:16]:
                found = _walk(item, depth + 1)
                if found is not None:
                    return found
            return None

        return None

    return _walk(obj, 0)


@dataclass(slots=True)
class _CacheEntry:
    expires_at: float
    value: Any


class _InFlightSlot:
    __slots__ = ("done", "error", "has_value", "value")

    def __init__(self) -> None:
        self.done = threading.Event()
        self.has_value = False
        self.value: Any = None
        self.error: BaseException | None = None


class RequestCoordinator:
    """Thread-safe coordinator with coalescing, serial pacing, TTL cache, and pressure cooldown."""

    def __init__(
        self,
        *,
        interval_ms: int = DEFAULT_INTERVAL_MS,
        completion_to_start: bool = False,
        max_pending: int = DEFAULT_MAX_PENDING,
        queue_timeout_ms: int = DEFAULT_QUEUE_TIMEOUT_MS,
        cache_ttl_ms: int = DEFAULT_CACHE_TTL_MS,
        no_match_ttl_ms: int = DEFAULT_NO_MATCH_TTL_MS,
        max_cache_entries: int = DEFAULT_MAX_CACHE_ENTRIES,
        cooldown_base_ms: int = DEFAULT_COOLDOWN_BASE_MS,
        cooldown_max_ms: int = DEFAULT_COOLDOWN_MAX_MS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if interval_ms < 0:
            raise ValueError("interval_ms must be >= 0.")
        if max_pending < 1:
            raise ValueError("max_pending must be >= 1.")
        if queue_timeout_ms < 1:
            raise ValueError("queue_timeout_ms must be >= 1.")
        if max_cache_entries < 1:
            raise ValueError("max_cache_entries must be >= 1.")
        if cooldown_base_ms < 1:
            raise ValueError("cooldown_base_ms must be >= 1.")
        if cooldown_max_ms < cooldown_base_ms:
            raise ValueError("cooldown_max_ms must be >= cooldown_base_ms.")

        self.interval_ms = int(interval_ms)
        self.completion_to_start = bool(completion_to_start)
        self.max_pending = int(max_pending)
        self.queue_timeout_ms = int(queue_timeout_ms)
        self.cache_ttl_ms = int(cache_ttl_ms)
        self.no_match_ttl_ms = int(no_match_ttl_ms)
        self.max_cache_entries = int(max_cache_entries)
        self.cooldown_base_ms = int(cooldown_base_ms)
        self.cooldown_max_ms = int(cooldown_max_ms)
        self._clock = clock

        self._lock = threading.Lock()
        self._queue_cond = threading.Condition(self._lock)
        self._cache: OrderedDict[str, _CacheEntry] = OrderedDict()
        self._in_flight: dict[str, _InFlightSlot] = {}
        self._pending_count: int = 0
        self._queue: deque[int] = deque()
        self._next_ticket: int = 1
        self._next_start: float = 0.0
        self._cooldown_until: float = 0.0
        self._strikes: int = 0

    @property
    def cooldown_until(self) -> float:
        with self._lock:
            return self._cooldown_until

    @property
    def pending_count(self) -> int:
        with self._lock:
            return self._pending_count

    @property
    def cache_size(self) -> int:
        with self._lock:
            self._sweep_expired_locked(self._clock())
            return len(self._cache)

    def cooldown_remaining_ms(self) -> int:
        with self._lock:
            return self._cooldown_remaining_ms_locked(self._clock())

    def clear_cache(self, *, prefix: str = "") -> None:
        with self._lock:
            for key in list(self._cache):
                if key.startswith(prefix):
                    del self._cache[key]

    def reset_cooldown(self) -> None:
        with self._lock:
            self._cooldown_until = 0.0
            self._strikes = 0

    def _cooldown_remaining_ms_locked(self, now: float) -> int:
        if now >= self._cooldown_until:
            return 0
        return max(1, math.ceil((self._cooldown_until - now) * 1000.0))

    def _sweep_expired_locked(self, now: float) -> None:
        expired = [k for k, entry in self._cache.items() if now >= entry.expires_at]
        for k in expired:
            del self._cache[k]

    def _cache_get_raw_locked(self, key: str, now: float) -> tuple[bool, Any]:
        entry = self._cache.get(key)
        if entry is None:
            return False, None
        if now >= entry.expires_at:
            del self._cache[key]
            return False, None
        return True, entry.value

    def _cache_put_snapshot_locked(
        self, key: str, snapshot: Any, ttl_ms: int, now: float
    ) -> None:
        if ttl_ms <= 0:
            return
        self._sweep_expired_locked(now)
        if key in self._cache:
            del self._cache[key]
        while len(self._cache) >= self.max_cache_entries:
            self._cache.popitem(last=False)
        self._cache[key] = _CacheEntry(
            expires_at=now + (ttl_ms / 1000.0),
            value=snapshot,
        )

    def _record_pressure_locked(
        self,
        detection: PressureDetection,
        now: float,
    ) -> int:
        self._strikes += 1
        exp_factor = 2 ** min(self._strikes - 1, 4)
        backoff_ms = min(self.cooldown_max_ms, self.cooldown_base_ms * exp_factor)
        explicit_ms = detection.retry_after_ms or 0
        cooldown_ms = max(backoff_ms, min(MAX_EXPLICIT_RETRY_AFTER_MS, explicit_ms))
        if self.cooldown_base_ms >= MIN_COOLDOWN_MS:
            cooldown_ms = max(MIN_COOLDOWN_MS, cooldown_ms)
        new_until = now + (cooldown_ms / 1000.0)
        if new_until > self._cooldown_until:
            self._cooldown_until = new_until
        self._queue_cond.notify_all()
        return self._cooldown_remaining_ms_locked(now)

    def _resolve_result_ttl_ms(self, result: Any, requested_ttl_ms: int | None) -> int:
        if requested_ttl_ms is not None:
            return max(0, int(requested_ttl_ms))
        if isinstance(result, Mapping):
            err_code = result.get("error_code") or result.get("errorCode")
            if err_code == "NO_MATCH":
                return self.no_match_ttl_ms
            if result.get("ok") is False:
                return 0
        return self.cache_ttl_ms

    def _remove_ticket_locked(self, ticket: int) -> None:
        try:
            self._queue.remove(ticket)
        except ValueError:
            return
        self._queue_cond.notify_all()

    def execute(
        self,
        key: str | None,
        fn: Callable[[], T],
        *,
        use_cache: bool = True,
        ttl_ms: int | None = None,
        interval_ms: int | None = None,
        completion_to_start: bool | None = None,
        queue_timeout_ms: int | None = None,
    ) -> T:
        """Execute `fn()` with caching, single-flight coalescing, serial pacing, and cooldown.

        Args:
            key: Deduplication & cache key. Pass `None` to bypass caching and coalescing
                while still enforcing serial pacing, queue bounds, and cooldown.
            fn: Zero-argument callable performing the upstream/heavy operation.
            use_cache: Whether to read/write the bounded TTL cache (ignored if `key is None`).
            ttl_ms: Optional per-call cache TTL override in milliseconds.
            interval_ms: Optional per-call pacing interval override in milliseconds.
            completion_to_start: Optional per-call override for completion-to-start spacing.
            queue_timeout_ms: Optional per-call queue wait timeout override in milliseconds.

        Returns:
            A deep copy of the result so callers cannot mutate cached or shared data.
        """
        step_interval_ms = self.interval_ms if interval_ms is None else max(0, int(interval_ms))
        use_cts = (
            self.completion_to_start if completion_to_start is None else bool(completion_to_start)
        )
        timeout_ms = (
            self.queue_timeout_ms if queue_timeout_ms is None else max(1, int(queue_timeout_ms))
        )

        slot: _InFlightSlot | None = None
        is_leader = False
        cached_raw: Any = None
        cache_hit = False

        with self._queue_cond:
            now = self._clock()
            # 1. Cache hit -> copy outside lock to avoid stalling concurrent callers.
            if key is not None and use_cache:
                cache_hit, cached_raw = self._cache_get_raw_locked(key, now)

            if not cache_hit:
                # 2. Single-flight coalescing: join active leader for identical key.
                if key is not None and key in self._in_flight:
                    slot = self._in_flight[key]
                else:
                    # 3. Active upstream pressure cooldown -> fail fast without invoking.
                    remaining_cd = self._cooldown_remaining_ms_locked(now)
                    if remaining_cd > 0:
                        raise CoordinatorError(
                            f"Upstream pressure cooldown active; retry after {remaining_cd} ms.",
                            error_code="RATE_LIMITED",
                            retry_after_ms=remaining_cd,
                            invoked=False,
                            retry_safe=True,
                        )

                    # 4. Pending queue capacity check.
                    if self._pending_count >= self.max_pending:
                        retry_hint = max(1, step_interval_ms * self.max_pending)
                        raise CoordinatorError(
                            f"Request coordinator queue is full ({self.max_pending} pending).",
                            error_code="QUEUE_FULL",
                            retry_after_ms=retry_hint,
                            invoked=False,
                            retry_safe=True,
                        )

                    self._pending_count += 1
                    is_leader = True
                    if key is not None:
                        slot = _InFlightSlot()
                        self._in_flight[key] = slot

        if cache_hit:
            return copy.deepcopy(cached_raw)  # type: ignore[no-any-return]

        if not is_leader:
            assert slot is not None
            slot.done.wait()
            if slot.error is not None:
                raise slot.error
            return copy.deepcopy(slot.value)  # type: ignore[no-any-return]

        # Leader execution path.
        ticket: int | None = None
        holding_gate = False
        invoked = False
        leader_error: BaseException | None = None
        leader_value: Any = None
        has_leader_value = False

        try:
            with self._queue_cond:
                enqueue_time = self._clock()
                deadline = enqueue_time + (timeout_ms / 1000.0)
                ticket = self._next_ticket
                self._next_ticket += 1
                self._queue.append(ticket)

                while True:
                    now = self._clock()
                    remaining_cd = self._cooldown_remaining_ms_locked(now)
                    if remaining_cd > 0:
                        self._remove_ticket_locked(ticket)
                        ticket = None
                        raise CoordinatorError(
                            f"Upstream pressure cooldown active; retry after {remaining_cd} ms.",
                            error_code="RATE_LIMITED",
                            retry_after_ms=remaining_cd,
                            invoked=False,
                            retry_safe=True,
                        )

                    remaining_wait = deadline - now
                    if remaining_wait <= 0:
                        self._remove_ticket_locked(ticket)
                        ticket = None
                        raise CoordinatorError(
                            f"Request waited longer than queue timeout ({timeout_ms} ms).",
                            error_code="QUEUE_TIMEOUT",
                            retry_after_ms=max(1, step_interval_ms),
                            invoked=False,
                            retry_safe=True,
                        )

                    if self._queue[0] != ticket:
                        self._queue_cond.wait(timeout=remaining_wait)
                        continue

                    pace_wait = self._next_start - now
                    if pace_wait > 0:
                        self._queue_cond.wait(timeout=min(pace_wait, remaining_wait))
                        continue

                    # Ready to execute.
                    if use_cts:
                        holding_gate = True
                    else:
                        self._next_start = now + (step_interval_ms / 1000.0)
                        self._remove_ticket_locked(ticket)
                        ticket = None
                    break

            # Invoke target outside coordinator lock.
            invoked = True
            try:
                raw_result = fn()
            except BaseException as exc:
                pressure = detect_upstream_pressure(exc)
                if pressure is not None:
                    with self._queue_cond:
                        cd_ms = self._record_pressure_locked(pressure, self._clock())
                    raise CoordinatorError(
                        f"Upstream pressure detected ({pressure.reason}); cooldown {cd_ms} ms.",
                        error_code="RATE_LIMITED",
                        retry_after_ms=cd_ms,
                        invoked=True,
                        retry_safe=False,
                    ) from exc
                raise

            pressure = detect_upstream_pressure(raw_result)
            if pressure is not None:
                with self._queue_cond:
                    cd_ms = self._record_pressure_locked(pressure, self._clock())
                raise CoordinatorError(
                    f"Upstream pressure detected ({pressure.reason}); cooldown {cd_ms} ms.",
                    error_code="RATE_LIMITED",
                    retry_after_ms=cd_ms,
                    invoked=True,
                    retry_safe=False,
                )

            # Make immutable snapshot outside the lock so deepcopy never holds _queue_cond.
            eff_ttl = (
                self._resolve_result_ttl_ms(raw_result, ttl_ms)
                if (key is not None and use_cache)
                else 0
            )
            snapshot = copy.deepcopy(raw_result) if key is not None else None
            with self._queue_cond:
                self._strikes = 0
                if key is not None and use_cache and eff_ttl > 0:
                    self._cache_put_snapshot_locked(key, snapshot, eff_ttl, self._clock())

            if key is not None:
                leader_value = snapshot
                has_leader_value = True
                return copy.deepcopy(snapshot)  # type: ignore[no-any-return]
            return copy.deepcopy(raw_result)  # type: ignore[no-any-return]
        except BaseException as exc:
            leader_error = exc
            raise
        finally:
            with self._queue_cond:
                if holding_gate and ticket is not None:
                    self._next_start = self._clock() + (step_interval_ms / 1000.0)
                    self._remove_ticket_locked(ticket)
                    ticket = None
                elif ticket is not None:
                    self._remove_ticket_locked(ticket)
                    ticket = None

                self._pending_count = max(0, self._pending_count - 1)
                if key is not None and slot is not None:
                    if self._in_flight.get(key) is slot:
                        del self._in_flight[key]
                    if leader_error is not None:
                        slot.error = leader_error
                    elif has_leader_value:
                        slot.value = leader_value
                        slot.has_value = True
                    slot.done.set()
            _ = invoked

    def execute_envelope(
        self,
        key: str | None,
        fn: Callable[[], dict[str, Any]],
        *,
        use_cache: bool = True,
        ttl_ms: int | None = None,
        interval_ms: int | None = None,
        completion_to_start: bool | None = None,
        queue_timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        """Like `execute()`, returning `{ok: False, error_code, ...}` on CoordinatorError."""
        try:
            return self.execute(
                key,
                fn,
                use_cache=use_cache,
                ttl_ms=ttl_ms,
                interval_ms=interval_ms,
                completion_to_start=completion_to_start,
                queue_timeout_ms=queue_timeout_ms,
            )
        except CoordinatorError as exc:
            return exc.to_envelope()


_DEFAULT_COORDINATOR: RequestCoordinator | None = None
_DEFAULT_COORDINATOR_LOCK = threading.Lock()


def get_default_coordinator() -> RequestCoordinator:
    """Return the process-wide default RequestCoordinator singleton."""
    global _DEFAULT_COORDINATOR
    with _DEFAULT_COORDINATOR_LOCK:
        if _DEFAULT_COORDINATOR is None:
            _DEFAULT_COORDINATOR = RequestCoordinator()
        return _DEFAULT_COORDINATOR


__all__ = [
    "DEFAULT_CACHE_TTL_MS",
    "DEFAULT_COOLDOWN_BASE_MS",
    "DEFAULT_COOLDOWN_MAX_MS",
    "DEFAULT_INTERVAL_MS",
    "DEFAULT_MAX_CACHE_ENTRIES",
    "DEFAULT_MAX_PENDING",
    "DEFAULT_NO_MATCH_TTL_MS",
    "DEFAULT_QUEUE_TIMEOUT_MS",
    "CoordinatorError",
    "PressureDetection",
    "RequestCoordinator",
    "detect_upstream_pressure",
    "get_default_coordinator",
]
