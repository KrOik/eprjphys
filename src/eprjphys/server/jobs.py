"""Bounded, fair local computation queue. Request threads own execution."""

import threading
import time
import uuid
from collections import Counter, deque
from dataclasses import dataclass, field

from eprjphys.core.performance_mode import compute_performance_budget, current_performance_budget
from eprjphys.core.vault_crypto import vault_key_fingerprint
from eprjphys.solvers.worker_runner import current_cancel, current_deadline


class JobRejectedError(RuntimeError):
    pass


@dataclass
class Job:
    client: str
    label: str
    lane: str
    key: str | None
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    created: float = field(default_factory=time.monotonic)
    subscribers: Counter = field(default_factory=Counter)
    cancelled: threading.Event = field(default_factory=threading.Event)
    timed_out: threading.Event = field(default_factory=threading.Event)
    state: str = "QUEUED"
    error: BaseException | None = None
    result: object = None
    vault: str | None = field(default=None, repr=False)
    performance: bool = False
    started: float | None = None
    run_deadline: float | None = None

    def summary(self, owner, position=0):
        return dict(
            id=self.id,
            label=self.label,
            lane=self.lane,
            state=self.state,
            position=position,
            elapsed_s=round(time.monotonic() - self.created, 1),
            mine=bool(self.subscribers[owner]),
            subscribers=sum(self.subscribers.values()),
        )


class Scheduler:
    def __init__(self, capacity=None, *, default_run_timeout_s: float = 180.0):
        # All queues share one admission limit. Leave headroom for the host
        # and account for the memory cost of simultaneous sparse solves.
        self.capacity = capacity or compute_performance_budget().solve_slots
        self.default_run_timeout_s = max(0.0, float(default_run_timeout_s))
        self.cv = threading.Condition()
        self.waiting = []
        self.active = {}
        self.recent = deque(maxlen=12)
        self.turns = {}
        self.streak = 0

    def _enforce_deadlines_locked(self) -> int:
        now = time.monotonic()
        expired = 0
        for job in self.active.values():
            if (
                job.lane != "write"
                and job.run_deadline is not None
                and now >= job.run_deadline
                and not job.timed_out.is_set()
            ):
                job.timed_out.set()
                job.cancelled.set()
                expired += 1
        if expired:
            self.cv.notify_all()
        return expired

    def enforce_deadlines(self) -> int:
        """Signal any active non-write job that exceeded its execution budget."""
        with self.cv:
            return self._enforce_deadlines_locked()

    @property
    def running(self):
        """Oldest running job, for legacy lifecycle callers."""
        with self.cv:
            return next(iter(self.active.values()), None)

    def snapshot(self, owner=""):
        with self.cv:
            return dict(
                queued=len(self.waiting),
                running=len(self.active),
                items=[j.summary(owner) for j in self.active.values()]
                + [j.summary(owner, i + 1) for i, j in enumerate(self.waiting)],
                recent=list(self.recent),
            )

    def cancel(self, owner, job_id=None, *, force=False, check_vault=True):
        changed = False
        with self.cv:
            for job in [*self.active.values(), *self.waiting]:
                if not job or job.lane == "write" or (job_id and job.id != job_id):
                    continue
                # Legacy lifecycle/cancel requests must not bypass the progressive vault check.
                if check_vault and job.vault is not None and job.vault != vault_key_fingerprint():
                    continue
                if force and job_id is not None:
                    job.subscribers.clear()
                    job.cancelled.set()
                    changed = True
                elif job.subscribers.pop(owner, None):
                    changed = True
                    if not job.subscribers:
                        job.cancelled.set()
            self.cv.notify_all()
        return changed

    def _next(self):
        jobs = self.waiting
        if (
            not jobs
            or len(self.active) >= self.capacity
            or any(j.lane == "write" for j in self.active.values())
        ):
            return None
        # A write acts as a barrier. No later requests can overtake it.
        stop = next((i for i, j in enumerate(jobs) if j.lane == "write"), len(jobs))
        if stop == 0:
            return None if self.active else jobs[0]
        jobs = jobs[:stop]
        if self.active:
            jobs = [j for j in jobs if j.performance]
            if not jobs:
                return None
        lower = [j for j in jobs if j.lane != "interactive"]
        high = [j for j in jobs if j.lane == "interactive"]
        if self.streak >= 4 and lower:
            lane = lower[0].lane
        elif high:
            lane = "interactive"
        else:
            lane = "normal" if any(j.lane == "normal" for j in jobs) else jobs[0].lane
        clients = list(dict.fromkeys(j.client for j in jobs if j.lane == lane))
        history = self.turns.get(lane, [])
        chosen = min(clients, key=lambda c: history.index(c) if c in history else -1)
        return next(j for j in jobs if j.lane == lane and j.client == chosen)

    def run(self, owner, label, fn, lane="normal", key=None, *, job_id=None, cancel_event=None):
        # Progressive jobs have individual streams. Share the event with the
        # caller before enqueue, including cancellations racing thread startup.
        if key and (job_id is not None or cancel_event is not None):
            raise ValueError("An individually cancellable job cannot be coalesced.")
        budget = current_performance_budget()
        vault = vault_key_fingerprint()
        with self.cv:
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
                        self.cv.wait_for(
                            lambda shared=shared: (
                                shared.state not in {"QUEUED", "RUNNING"}
                                or not shared.subscribers[owner]
                            )
                        )
                        if not shared.subscribers[owner]:
                            raise JobRejectedError("CANCELLED")
                        if shared.error:
                            raise shared.error
                        return shared.result
            if len(self.waiting) >= 64:
                raise JobRejectedError("QUEUE_FULL")
            job = Job(owner, label, lane, key, performance=budget is not None, vault=vault)
            if job_id is not None:
                job.id = job_id
            if cancel_event is not None:
                job.cancelled = cancel_event
            job.subscribers[owner] += 1
            self.waiting.append(job)
            deadline = job.created + (budget.worker_timeout_ms / 1000 if budget else 90)
            while self._next() is not job:
                self._enforce_deadlines_locked()
                remaining = deadline - time.monotonic()
                if job.cancelled.is_set() or remaining <= 0:
                    break
                self.cv.wait(min(remaining, 0.5))
            self.waiting.remove(job)
            if job.cancelled.is_set() or time.monotonic() >= deadline:
                job.state = "CANCELLED" if job.cancelled.is_set() else "TIMED_OUT"
                job.error = JobRejectedError(job.state)
                self.recent.appendleft(job.summary(""))
                self.cv.notify_all()
                raise job.error
            self.active[job.id] = job
            job.state = "RUNNING"
            job.started = time.monotonic()
            run_limit = budget.worker_timeout_ms / 1000 if budget else self.default_run_timeout_s
            job.run_deadline = (
                job.started + run_limit if lane != "write" and run_limit > 0 else None
            )
            self.streak = self.streak + 1 if lane == "interactive" else 0
            self.turns[lane] = [c for c in self.turns.get(lane, []) if c != owner][-63:] + [owner]
            self.cv.notify_all()
        token = current_cancel.set(job.cancelled if lane != "write" else None)
        deadline_token = current_deadline.set(job.run_deadline if lane != "write" else None)
        try:
            job.result = fn()
        except BaseException as exc:
            job.error = exc
            raise
        finally:
            current_deadline.reset(deadline_token)
            current_cancel.reset(token)
            with self.cv:
                job.state = "FAILED" if job.error else "SUCCEEDED"
                if job.timed_out.is_set() or (
                    job.error and "TIMEOUT" in str(getattr(job.error, "error_code", ""))
                ):
                    job.state = "TIMED_OUT"
                elif job.cancelled.is_set():
                    job.state = "CANCELLED"
                del self.active[job.id]
                self.recent.appendleft(job.summary(""))
                self.cv.notify_all()
        if job.timed_out.is_set():
            raise JobRejectedError("TIMED_OUT")
        if not job.subscribers[owner]:
            raise JobRejectedError("CANCELLED")
        return job.result
