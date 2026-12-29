"""Bounded, fair local computation queue. Request threads own execution."""

import contextlib
import contextvars
import re
import threading
import time
import uuid
from collections import Counter, OrderedDict, deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from eprjphys.core.payload import sanitize_error_text
from eprjphys.core.performance_mode import (
    DEFAULT_UI_RAM_HEADROOM_MB,
    active_solve_count,
    compute_performance_budget,
    current_performance_budget,
)
from eprjphys.core.vault_crypto import vault_key_fingerprint
from eprjphys.solvers.worker_runner import current_cancel, current_deadline

# A progressive POST returns before its worker starts, so propagate the original
# transport id separately from both the scheduler id and the job timing collector.
current_request_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "scheduler_request_id", default=None
)
current_job_heartbeat: contextvars.ContextVar[Callable[[], None] | None] = contextvars.ContextVar(
    "current_job_heartbeat", default=None
)
current_scheduler_job_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "current_scheduler_job_id", default=None
)


class JobRejectedError(RuntimeError):
    pass


_JOB_ERROR_SECRET_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:x-eprjphys-vault-key|x-eprjphys-session-id|x-eprjphys-control|authorization)\s*[:=]\s*(?:bearer\s+)?[^\s,;\"']+"
    r"|\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"
    r"|\b(?:vault_key|session_id|session_token|access_token|api_key|password|secret)\s*[:=]\s*[^\s,;\"']+"
    r"|\b[a-f0-9]{64}\b"
    r")"
)
_JOB_ERROR_PCB_FILE_RE = re.compile(r"[^\s'\"`<>|]+\.(?:epro2|epcb2|eprj3)\b", re.IGNORECASE)
_MAX_JOB_ERROR_CODE_CHARS = 64
_MAX_JOB_ERROR_SUMMARY_CHARS = 200


def _sanitize_job_error_summary(raw: str) -> str:
    text = sanitize_error_text(raw, max_chars=_MAX_JOB_ERROR_SUMMARY_CHARS)
    text = _JOB_ERROR_SECRET_RE.sub("[REDACTED]", text)
    text = _JOB_ERROR_PCB_FILE_RE.sub("<board-file>", text)
    return " ".join(text.split())


def _extract_sanitized_job_error(state: str, error: BaseException | None) -> tuple[str, str]:
    raw_code = getattr(error, "error_code", None) if error is not None else None
    if isinstance(raw_code, str) and raw_code.strip():
        code = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw_code.strip())[:_MAX_JOB_ERROR_CODE_CHARS]
    elif state == "TIMED_OUT":
        code = "TIMED_OUT"
    elif error is not None:
        code = type(error).__name__[:_MAX_JOB_ERROR_CODE_CHARS]
    else:
        code = "JOB_FAILED"

    raw_msg = ""
    if error is not None:
        user_msg = getattr(error, "user_message", None)
        raw_msg = user_msg if isinstance(user_msg, str) and user_msg.strip() else str(error)

    if state == "TIMED_OUT" and (not raw_msg.strip() or raw_msg.strip().upper() == "TIMED_OUT"):
        summary = "计算超时，已自动终止"
    else:
        summary = _sanitize_job_error_summary(raw_msg) if raw_msg.strip() else (
            "计算超时，已自动终止" if state == "TIMED_OUT" else "任务执行失败"
        )
    return code, summary


def _solve_policy(label: str, lane: str, payload: Mapping[str, object]) -> tuple[str, str]:
    """Only short thermal trials may claim the reserved slot, even with a hint."""
    priority = payload.get("priority")
    if priority == "bulk" or payload.get("batch") is True:
        return "normal", "solve"
    if label == "thermal":
        try:
            pitch = float(payload.get("dx_mm", 0.5))
        except (TypeError, ValueError, OverflowError):
            return "normal", "solve"  # Leave validation to the endpoint.
        if (
            payload.get("mesh_check") or payload.get("joule")
            or payload.get("adaptive") or not 0.5 <= pitch <= 5
        ):
            return "normal", "solve"
        # The panel requests the resistance follow-up at normal priority.
        # Let temperature previews overtake it within the reserved resource.
        if priority == "normal":
            return "normal", "fast" if payload.get("stage") == "resistance" else "solve"
        return "fast", "fast"
    if priority == "normal" or label in (
        "integrity", "gnd_return_scan", "scan_rails", "channel", "pdntarget"
    ):
        return "normal", "solve"
    return lane, "solve"


def _replacement_scope(payload: Mapping[str, object]) -> tuple[str, str, str] | None:
    # Job.client and vault are matched separately. Never infer a view from a
    # shared board token, and keep independently requested stages separate.
    board = payload.get("board_token")
    key = payload.get("supersede_key")
    stage = payload.get("stage", "")
    if (
        isinstance(board, str) and board.strip() and isinstance(stage, str)
        and isinstance(key, str) and key.strip() and len(key) <= 128
    ):
        return board, key, stage
    return None


@dataclass
class Job:
    client: str
    label: str
    lane: str
    key: str | None
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    created: float = field(default_factory=time.monotonic)
    subscribers: Counter = field(default_factory=Counter)
    requests: set[tuple[str, str]] = field(default_factory=set, repr=False)
    cancelled: threading.Event = field(default_factory=threading.Event)
    timed_out: threading.Event = field(default_factory=threading.Event)
    state: str = "QUEUED"
    error: BaseException | None = None
    result: object = None
    vault: str | None = field(default=None, repr=False)
    performance: bool = False
    resource: str = "solve"
    started: float | None = None
    run_deadline: float | None = None
    last_heartbeat: float = field(default_factory=time.monotonic)
    cancel_requested_at: float | None = None
    reclaimed: bool = False
    replacement: tuple[str, str, str] | None = field(default=None, repr=False)

    def touch(self) -> None:
        self.last_heartbeat = time.monotonic()

    def summary(
        self,
        owner: str,
        position: int = 0,
        *,
        cancel_grace_s: float = 8.0,
        stuck_grace_s: float = 15.0,
    ) -> dict[str, object]:
        now = time.monotonic()
        cancelling = bool(self.cancelled.is_set() and self.state in {"QUEUED", "RUNNING"})
        stuck_cancel = (
            self.cancel_requested_at is not None
            and (now - self.cancel_requested_at) >= cancel_grace_s
        )
        stuck_deadline = (
            self.run_deadline is not None and now >= (self.run_deadline + stuck_grace_s)
        )
        is_stuck = bool(
            self.state == "RUNNING"
            and self.lane != "write"
            and (stuck_cancel or stuck_deadline)
        )
        data: dict[str, object] = dict(
            id=self.id,
            label=self.label,
            lane=self.lane,
            resource=self.resource,
            state=self.state,
            position=position,
            queue_wait_s=round(max(0.0, (self.started or now) - self.created), 6),
            elapsed_s=round(max(0.0, now - self.created), 1),
            heartbeat_age_s=round(max(0.0, now - self.last_heartbeat), 1),
            cancelling=cancelling,
            is_stuck=is_stuck,
            mine=bool(self.subscribers[owner]),
            subscribers=sum(self.subscribers.values()),
        )
        if self.state in {"FAILED", "TIMED_OUT"}:
            error_code, error_summary = _extract_sanitized_job_error(self.state, self.error)
            data["error_code"] = error_code
            data["error_summary"] = error_summary
        return data


class Scheduler:
    LIGHT_SLOTS = 4
    FAST_SLOTS = 1

    def __init__(
        self,
        capacity=None,
        *,
        max_regular_solves: int | None = None,
        default_run_timeout_s: float = 180.0,
        cancel_reclaim_grace_s: float = 8.0,
        stuck_reclaim_grace_s: float = 15.0,
        on_reclaim: Callable[[Job], None] | None = None,
        on_job_start: Callable[[Job], None] | None = None,
    ):
        # Capacity pins the regular pool. Fast, parse and light have separate permits.
        if max_regular_solves is not None and max_regular_solves < 1:
            raise ValueError("At least one regular solve slot is required.")
        self._fixed_capacity = capacity
        self._max_regular_solves = max_regular_solves
        self._sample_at = 0.0
        self._budget = None
        self.default_run_timeout_s = max(0.0, float(default_run_timeout_s))
        self.cancel_reclaim_grace_s = max(0.05, float(cancel_reclaim_grace_s))
        self.stuck_reclaim_grace_s = max(0.05, float(stuck_reclaim_grace_s))
        self.on_reclaim = on_reclaim
        self.on_job_start = on_job_start
        self.cv = threading.Condition()
        self.waiting = []
        self.active = {}
        self.recent = deque(maxlen=12)
        self._recent_owners: deque[frozenset[str]] = deque(maxlen=12)
        self.turns = {}
        self.streak = 0
        self._early_cancels: OrderedDict[tuple[str, str, str], float] = OrderedDict()

    def _record_recent_locked(self, job: Job) -> None:
        self.recent.appendleft(
            job.summary(
                "",
                cancel_grace_s=self.cancel_reclaim_grace_s,
                stuck_grace_s=self.stuck_reclaim_grace_s,
            )
        )
        owners = {k for k, count in job.subscribers.items() if count > 0}
        if job.client:
            owners.add(job.client)
        self._recent_owners.appendleft(frozenset(owners))

    def _limits(self) -> tuple[int, int, int]:
        """Called under cv. Shrinking only affects new admissions, never running work."""
        if self._fixed_capacity is not None:
            capacity = self._fixed_capacity
            if self._max_regular_solves is not None:
                capacity = min(capacity, self._max_regular_solves)
            return min(2, capacity), capacity, 2
        now = time.monotonic()
        if self._budget is None or now >= self._sample_at:
            self._budget = compute_performance_budget()
            self._sample_at = now + 0.25
        free = self._budget.available_ram_mb
        normal = 1 if free < DEFAULT_UI_RAM_HEADROOM_MB // 2 else 2
        parse = 1 if free < DEFAULT_UI_RAM_HEADROOM_MB else 2
        capacity = self._budget.solve_slots
        if self._max_regular_solves is not None:
            capacity = min(capacity, self._max_regular_solves)
        return normal, capacity, parse

    @property
    def capacity(self):
        with self.cv:
            return self._limits()[1]

    @capacity.setter
    def capacity(self, value):
        with self.cv:
            self._fixed_capacity = value
            self.cv.notify_all()

    def _active_solves(self) -> int:
        with self.cv:
            return sum(j.resource in ("solve", "fast") for j in self.active.values())

    def limits(self) -> dict[str, int]:
        with self.cv:
            normal, performance, parse = self._limits()
            limits = dict(
                normal=normal, performance=performance, parse=parse, light=self.LIGHT_SLOTS
            )
            if self._max_regular_solves is not None:
                limits["fast"] = self.FAST_SLOTS
            return limits

    def _enforce_deadlines_locked(self) -> tuple[int, list[Job]]:
        now = time.monotonic()
        expired = 0
        reclaimed_jobs: list[Job] = []
        for job_id, job in list(self.active.items()):
            if job.lane == "write":
                continue
            if (
                job.run_deadline is not None
                and now >= job.run_deadline
                and not job.timed_out.is_set()
            ):
                job.timed_out.set()
                job.cancelled.set()
                if job.cancel_requested_at is None:
                    job.cancel_requested_at = now
                expired += 1

            if job.cancelled.is_set() and job.cancel_requested_at is None:
                job.cancel_requested_at = now

            cancel_stuck = (
                job.cancel_requested_at is not None
                and (now - job.cancel_requested_at) >= self.cancel_reclaim_grace_s
            )
            deadline_stuck = (
                job.run_deadline is not None
                and now >= (job.run_deadline + self.stuck_reclaim_grace_s)
            )
            if cancel_stuck or deadline_stuck:
                if deadline_stuck:
                    job.timed_out.set()
                job.cancelled.set()
                job.reclaimed = True
                job.state = "TIMED_OUT" if deadline_stuck or job.timed_out.is_set() else "CANCELLED"
                if job.error is None:
                    job.error = JobRejectedError(job.state)
                self.active.pop(job_id, None)
                self._record_recent_locked(job)
                reclaimed_jobs.append(job)
                expired += 1
        if expired:
            self.cv.notify_all()
        return expired, reclaimed_jobs

    def enforce_deadlines(self) -> int:
        """Signal overdue non-write jobs and detach wedged jobs past reclaim grace."""
        with self.cv:
            expired, reclaimed_jobs = self._enforce_deadlines_locked()
        if reclaimed_jobs and self.on_reclaim is not None:
            for job in reclaimed_jobs:
                with contextlib.suppress(Exception):
                    self.on_reclaim(job)
        return expired

    @property
    def running(self):
        """Oldest running job, for legacy lifecycle callers."""
        with self.cv:
            return next(iter(self.active.values()), None)

    def counts(self) -> tuple[int, int, int]:
        """Fast O(1) `(running, queued, total)` count without building job summaries."""
        with self.cv:
            running = len(self.active)
            queued = len(self.waiting)
            return running, queued, running + queued

    def snapshot(self, owner=""):
        with self.cv:
            c_grace = self.cancel_reclaim_grace_s
            s_grace = self.stuck_reclaim_grace_s
            recent_entries = list(self.recent)
            recent_owners = list(self._recent_owners)
            recent = [
                {
                    **entry,
                    "mine": bool(owner and i < len(recent_owners) and owner in recent_owners[i]),
                }
                for i, entry in enumerate(recent_entries)
            ]
            return dict(
                queued=len(self.waiting),
                running=len(self.active),
                items=[
                    j.summary(owner, cancel_grace_s=c_grace, stuck_grace_s=s_grace)
                    for j in self.active.values()
                ]
                + [
                    j.summary(owner, i + 1, cancel_grace_s=c_grace, stuck_grace_s=s_grace)
                    for i, j in enumerate(self.waiting)
                ],
                recent=recent,
            )

    def cancel(self, owner, job_id=None, *, force=False, check_vault=True):
        changed = False
        caller_vault = vault_key_fingerprint() if check_vault else None
        now = time.monotonic()
        with self.cv:
            for job in [*self.active.values(), *self.waiting]:
                if not job or job.lane == "write" or (job_id and job.id != job_id):
                    continue
                # Legacy lifecycle/cancel requests must not bypass the progressive vault check.
                if check_vault and job.vault is not None and job.vault != caller_vault:
                    continue
                if force and job_id is not None:
                    job.subscribers.clear()
                    job.requests.clear()
                    job.cancelled.set()
                    if job.cancel_requested_at is None:
                        job.cancel_requested_at = now
                    changed = True
                elif job.subscribers.pop(owner, None):
                    job.requests = {ticket for ticket in job.requests if ticket[0] != owner}
                    changed = True
                    if not job.subscribers:
                        job.cancelled.set()
                        if job.cancel_requested_at is None:
                            job.cancel_requested_at = now
            if changed:
                self.cv.notify_all()
        return changed

    def cancel_request(self, owner: str, request_id: str) -> bool:
        """Detach only this HTTP subscriber, even if other requests share its job."""
        vault = vault_key_fingerprint()
        ticket = (owner, request_id)
        with self.cv:
            for job in [*self.active.values(), *self.waiting]:
                if job.lane == "write" or job.vault != vault or ticket not in job.requests:
                    continue
                job.requests.remove(ticket)
                if job.subscribers[owner] <= 1:
                    job.subscribers.pop(owner, None)
                else:
                    job.subscribers[owner] -= 1
                if not job.subscribers:
                    job.cancelled.set()
                    job.cancel_requested_at = time.monotonic()
                self.cv.notify_all()
                return True
            # An abort can overtake POST decoding, a cache probe or the thread
            # starting a progressive job. Keep bounded, short-lived tombstones.
            key = (vault, owner, request_id)
            self._early_cancels[key] = time.monotonic() + 60.0
            self._early_cancels.move_to_end(key)
            while len(self._early_cancels) > 256:
                self._early_cancels.popitem(last=False)
            return False

    def _next(self):
        jobs = self.waiting
        if not jobs or any(j.lane == "write" for j in self.active.values()):
            return None
        # A write acts as a barrier. No later requests can overtake it.
        stop = next((i for i, j in enumerate(jobs) if j.lane == "write"), len(jobs))
        if stop == 0:
            return None if self.active else jobs[0]
        normal, performance, parse = self._limits()
        used = Counter(j.resource for j in self.active.values())
        ordinary = sum(j.resource == "solve" and not j.performance for j in self.active.values())

        def eligible(j):
            if j.resource == "fast":
                return used["fast"] < self.FAST_SLOTS
            if j.resource == "light":
                return used["light"] < self.LIGHT_SLOTS
            if j.resource == "parse":
                return used["parse"] < parse
            # Performance slots include ordinary solves. Never add the two limits.
            return used["solve"] < performance and (j.performance or ordinary < normal)

        jobs = [j for j in jobs[:stop] if not j.cancelled.is_set() and eligible(j)]
        if not jobs:
            return None
        fast = [j for j in jobs if j.lane == "fast"]
        lower = [j for j in jobs if j.lane not in ("interactive", "fast")]
        high = [j for j in jobs if j.lane == "interactive"]
        if self.streak >= 4 and lower:
            lane = lower[0].lane
        elif fast:
            lane = "fast"
        elif high:
            lane = "interactive"
        else:
            lane = "normal" if any(j.lane == "normal" for j in jobs) else jobs[0].lane
        clients = list(dict.fromkeys(j.client for j in jobs if j.lane == lane))
        history = self.turns.get(lane, [])
        chosen = min(clients, key=lambda c: history.index(c) if c in history else -1)
        return next(j for j in jobs if j.lane == lane and j.client == chosen)

    def run(
        self,
        owner,
        label,
        fn,
        lane="normal",
        key=None,
        *,
        job_id=None,
        cancel_event=None,
        resource="solve",
        payload: Mapping[str, object] | None = None,
    ):
        if resource not in ("solve", "light", "parse"):
            raise ValueError("Unknown scheduler resource")
        replacement = None
        if resource == "solve" and lane != "write":
            lane, resource = _solve_policy(label, lane, payload or {})
            if resource == "fast" and payload and not key:
                replacement = _replacement_scope(payload)
        # Progressive jobs have individual streams. Share the event with the
        # caller before enqueue, including cancellations racing thread startup.
        if key and (job_id is not None or cancel_event is not None):
            raise ValueError("An individually cancellable job cannot be coalesced.")
        budget = current_performance_budget()
        vault = vault_key_fingerprint()
        request_id = current_request_id.get() if lane != "write" else None
        ticket = (owner, request_id) if request_id else None
        with self.cv:
            if request_id and (
                self._early_cancels.pop((vault, owner, request_id), 0) > time.monotonic()
            ):
                raise JobRejectedError("CANCELLED")
            if key:
                # Never reuse results from before an intervening write.
                for shared in reversed([*self.active.values(), *self.waiting]):
                    if shared and shared.lane == "write":
                        break
                    if (
                        shared.vault == vault
                        and shared.key == key
                        and not shared.cancelled.is_set()
                    ):
                        shared.subscribers[owner] += 1
                        if ticket:
                            shared.requests.add(ticket)
                        self.cv.wait_for(
                            lambda shared=shared: (
                                shared.state not in {"QUEUED", "RUNNING"}
                                or not shared.subscribers[owner]
                                or (ticket and ticket not in shared.requests)
                            )
                        )
                        if not shared.subscribers[owner] or (
                            ticket and ticket not in shared.requests
                        ):
                            raise JobRejectedError("CANCELLED")
                        if shared.error:
                            raise shared.error
                        return shared.result
            # Only replace queued, unshared work after the last write. The
            # original waiter owns removal and terminal state publication.
            if replacement and not (cancel_event is not None and cancel_event.is_set()):
                replaced_any = False
                for prior in reversed(self.waiting):
                    if prior.lane == "write":
                        break
                    if (
                        prior.client == owner
                        and prior.vault == vault
                        and prior.replacement == replacement
                        and not prior.cancelled.is_set()
                    ):
                        prior.cancelled.set()
                        if prior.cancel_requested_at is None:
                            prior.cancel_requested_at = time.monotonic()
                        replaced_any = True
                if replaced_any:
                    self.cv.notify_all()
            if sum(j.resource == resource and not j.cancelled.is_set() for j in self.waiting) >= 64:
                raise JobRejectedError("QUEUE_FULL")
            job = Job(
                owner, label, lane, key, performance=budget is not None,
                vault=vault, resource=resource, replacement=replacement,
            )
            if job_id is not None:
                job.id = job_id
            if cancel_event is not None:
                job.cancelled = cancel_event
            job.subscribers[owner] += 1
            if ticket:
                job.requests.add(ticket)
            self.waiting.append(job)
            deadline = job.created + (budget.worker_timeout_ms / 1000 if budget else 90)
            while self._next() is not job:
                # Check overdue running jobs directly while holding cv; only
                # drop cv to deliver on_reclaim callbacks when a job was wedged.
                _, reclaimed_jobs = self._enforce_deadlines_locked()
                if reclaimed_jobs and self.on_reclaim is not None:
                    self.cv.release()
                    try:
                        for rjob in reclaimed_jobs:
                            with contextlib.suppress(Exception):
                                self.on_reclaim(rjob)
                    finally:
                        self.cv.acquire()
                if self._next() is job:
                    break
                remaining = deadline - time.monotonic()
                if job.cancelled.is_set() or remaining <= 0:
                    break
                next_check = remaining
                now_wait = time.monotonic()
                for active_job in self.active.values():
                    if active_job.lane == "write":
                        continue
                    if active_job.run_deadline is not None:
                        if not active_job.timed_out.is_set():
                            rem_dl = active_job.run_deadline - now_wait
                            next_check = min(next_check, max(0.01, rem_dl))
                        rem_stuck = (
                            active_job.run_deadline + self.stuck_reclaim_grace_s - now_wait
                        )
                        next_check = min(next_check, max(0.01, rem_stuck))
                    if active_job.cancel_requested_at is not None:
                        rem_cancel = (
                            active_job.cancel_requested_at + self.cancel_reclaim_grace_s - now_wait
                        )
                        next_check = min(next_check, max(0.01, rem_cancel))
                if self._fixed_capacity is None:
                    next_check = min(next_check, 0.25)
                self.cv.wait(min(remaining, next_check))
            self.waiting.remove(job)
            if job.cancelled.is_set() or time.monotonic() >= deadline:
                job.state = "CANCELLED" if job.cancelled.is_set() else "TIMED_OUT"
                job.error = JobRejectedError(job.state)
                self._record_recent_locked(job)
                self.cv.notify_all()
                raise job.error
            self.active[job.id] = job
            job.state = "RUNNING"
            job.started = time.monotonic()
            job.last_heartbeat = job.started
            run_limit = budget.worker_timeout_ms / 1000 if budget else self.default_run_timeout_s
            job.run_deadline = (
                job.started + run_limit if lane != "write" and run_limit > 0 else None
            )
            self.streak = self.streak + 1 if lane in ("interactive", "fast") else 0
            self.turns[lane] = [c for c in self.turns.get(lane, []) if c != owner][-63:] + [owner]
            self.cv.notify_all()
        if self.on_job_start is not None:
            with contextlib.suppress(Exception):
                self.on_job_start(job)
        token = current_cancel.set(job.cancelled if lane != "write" else None)
        deadline_token = current_deadline.set(job.run_deadline if lane != "write" else None)
        hb_token = current_job_heartbeat.set(job.touch)
        jid_token = current_scheduler_job_id.set(job.id)
        count_token = active_solve_count.set(
            self._active_solves if resource in ("solve", "fast") else None
        )
        try:
            if resource == "fast":
                # Reuse the reference-counted process-wide BLAS limiter. A
                # nested or overlapping sweep must not restore limits early.
                from eprjphys.solvers.parallel_pool import sweep_threads

                with sweep_threads.limit():
                    job.result = fn()
            else:
                job.result = fn()
        except BaseException as exc:
            job.error = exc
            raise
        finally:
            active_solve_count.reset(count_token)
            current_scheduler_job_id.reset(jid_token)
            current_job_heartbeat.reset(hb_token)
            current_deadline.reset(deadline_token)
            current_cancel.reset(token)
            with self.cv:
                self.active.pop(job.id, None)
                if not job.reclaimed:
                    job.state = "FAILED" if job.error else "SUCCEEDED"
                    if job.timed_out.is_set() or (
                        job.error and "TIMEOUT" in str(getattr(job.error, "error_code", ""))
                    ):
                        job.state = "TIMED_OUT"
                        if job.error is None:
                            job.error = JobRejectedError("TIMED_OUT")
                    elif job.cancelled.is_set():
                        job.state = "CANCELLED"
                        if job.error is None:
                            job.error = JobRejectedError("CANCELLED")
                    self._record_recent_locked(job)
                self.cv.notify_all()
        if job.timed_out.is_set():
            raise JobRejectedError("TIMED_OUT")
        if (job.cancelled.is_set() or not job.subscribers[owner]
                or (ticket and ticket not in job.requests)):
            raise JobRejectedError("CANCELLED")
        return job.result
