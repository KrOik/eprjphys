"""Bounded, fair local computation queue. Request threads own execution."""

import threading
import time
import uuid
from collections import Counter, deque
from dataclasses import dataclass, field

from eprjphys.core.vault_crypto import vault_key_fingerprint
from eprjphys.solvers.worker_runner import current_cancel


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
    state: str = "QUEUED"
    error: BaseException | None = None
    result: object = None
    vault: str | None = field(default=None, repr=False)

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
    def __init__(self):
        self.cv = threading.Condition()
        self.waiting = []
        self.running = None
        self.recent = deque(maxlen=12)
        self.turns = {}
        self.streak = 0

    def snapshot(self, owner=""):
        with self.cv:
            return dict(
                queued=len(self.waiting),
                running=int(bool(self.running)),
                items=([self.running.summary(owner)] if self.running else [])
                + [j.summary(owner, i + 1) for i, j in enumerate(self.waiting)],
                recent=list(self.recent),
            )

    def cancel(self, owner, job_id=None):
        changed = False
        with self.cv:
            for job in [self.running, *self.waiting]:
                if not job or job.lane == "write" or (job_id and job.id != job_id):
                    continue
                # Legacy lifecycle/cancel requests must not bypass the progressive vault check.
                if job.vault is not None and job.vault != vault_key_fingerprint():
                    continue
                if job.subscribers.pop(owner, None):
                    changed = True
                    if not job.subscribers:
                        job.cancelled.set()
            self.cv.notify_all()
        return changed

    def _next(self):
        jobs = self.waiting
        if not jobs:
            return None
        # A write acts as a barrier. No later requests can overtake it.
        stop = next((i for i, j in enumerate(jobs) if j.lane == "write"), len(jobs))
        if stop == 0:
            return jobs[0]
        jobs = jobs[:stop]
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
        with self.cv:
            if key:
                # Never reuse results from before an intervening write.
                for shared in reversed([self.running, *self.waiting]):
                    if shared and shared.lane == "write":
                        break
                    if shared and shared.key == key and not shared.cancelled.is_set():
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
            job = Job(owner, label, lane, key)
            if job_id is not None:
                job.id = job_id
            if cancel_event is not None:
                job.cancelled = cancel_event
                job.vault = vault_key_fingerprint()
            job.subscribers[owner] += 1
            self.waiting.append(job)
            while self.running or self._next() is not job:
                remaining = 90 - (time.monotonic() - job.created)
                if job.cancelled.is_set() or remaining <= 0:
                    break
                self.cv.wait(remaining)
            self.waiting.remove(job)
            if job.cancelled.is_set() or time.monotonic() - job.created >= 90:
                job.state = "CANCELLED" if job.cancelled.is_set() else "TIMED_OUT"
                job.error = JobRejectedError(job.state)
                self.recent.appendleft(job.summary(""))
                self.cv.notify_all()
                raise job.error
            self.running = job
            job.state = "RUNNING"
            self.streak = self.streak + 1 if lane == "interactive" else 0
            self.turns[lane] = [c for c in self.turns.get(lane, []) if c != owner][-63:] + [owner]
        token = current_cancel.set(job.cancelled if lane != "write" else None)
        try:
            job.result = fn()
        except BaseException as exc:
            job.error = exc
            raise
        finally:
            current_cancel.reset(token)
            with self.cv:
                job.state = "FAILED" if job.error else "SUCCEEDED"
                if job.cancelled.is_set():
                    job.state = "CANCELLED"
                elif job.error and "TIMEOUT" in str(getattr(job.error, "error_code", "")):
                    job.state = "TIMED_OUT"
                self.running = None
                self.recent.appendleft(job.summary(""))
                self.cv.notify_all()
        if not job.subscribers[owner]:
            raise JobRejectedError("CANCELLED")
        return job.result
