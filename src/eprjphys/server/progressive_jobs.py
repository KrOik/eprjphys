"""Vault-scoped, bounded snapshots of in-flight bridge computations.

Only JSON deltas and final metadata survive completion. The solver owns its
context; neither request handlers nor boards are retained by the registry.
"""

from __future__ import annotations

import copy
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from eprjphys.core.progressive import (
    ProgressiveTracker,
    StageSpec,
    current_progressive_tracker,
    estimate_analyze_stages,
    estimate_gnd_scan_stages,
    estimate_rail_scan_stages,
    progressive_tracker_scope,
)
from eprjphys.core.vault_crypto import vault_key_fingerprint

from .jobs import JobRejectedError, current_job_heartbeat

__all__ = [
    "ProgressiveJob",
    "ProgressiveJobRegistry",
    "ProgressiveTracker",
    "StageSpec",
    "current_progressive_tracker",
    "job_stages",
    "progressive_tracker_scope",
]


def job_stages(
    kind,
    board,
    *,
    dx_mm,
    budget,
    cache_hits=(),
    coupled=False,
    include_loop_gnd=False,
    roi_zoom=False,
    rail_count=1,
    n_points=33,
    skip_return_path=False,
    skip_board_audits=False,
):
    """Estimate job stages while preserving wire stage ordering and disabled-stage filtering."""
    threads = budget.cpu_threads if budget else 1
    stage_order = {
        "analyze": (
            "grid_roles",
            "dc_ir_vias",
            "safe_current_envelope",
            "thermal_coupled",
            "loop_and_roi",
            "rail_patches",
            "return_path",
            "impedance",
            "layout_audit",
        ),
        "scan-rails": (
            "rails_init",
            "rail_scan",
        ),
        "gnd-return/scan": (
            "mesh_ports",
            "freq_batch",
            "gnd_scan_full",
        ),
    }
    disabled = set()
    if not coupled:
        disabled.add("thermal_coupled")
    if not (include_loop_gnd or roi_zoom):
        disabled.add("loop_and_roi")
    if skip_board_audits or skip_return_path:
        disabled.update(("return_path", "impedance"))
    if skip_board_audits:
        disabled.add("layout_audit")
    estimate = {
        "analyze": estimate_analyze_stages,
        "scan-rails": estimate_rail_scan_stages,
        "gnd-return/scan": estimate_gnd_scan_stages,
    }[kind]
    options = dict(
        dx_mm=dx_mm,
        performance_mode=bool(budget),
        cpu_threads=threads,
        cache_hits=set(cache_hits),
    )
    if kind == "gnd-return/scan":
        options.update(n_points=n_points)
    else:
        options.update(coupled=coupled, include_loop_gnd=include_loop_gnd)
        if kind == "scan-rails":
            options.update(rail_count=rail_count)
        else:
            options.update(roi_zoom=roi_zoom)
    core_specs = {spec.id: spec for spec in estimate(board, **options)}
    return [core_specs[sid] for sid in stage_order[kind] if sid not in disabled]


@dataclass(slots=True)
class ProgressiveJob:
    job_id: str
    kind: str
    vault: str = field(repr=False)
    tracker: Any = field(repr=False)
    cancel_event: threading.Event = field(repr=False)
    owner: str = field(default="", repr=False)
    scheduler_id: str = field(default_factory=lambda: secrets.token_hex(16), repr=False)
    status: str = "queued"
    final_meta: dict | None = None
    error: dict | None = None
    ended: float | None = None
    last_polled: float = field(default=0.0, repr=False)
    cancelled_snapshot: tuple[int, dict] | None = field(default=None, repr=False)
    lock: Any = field(default_factory=threading.RLock, repr=False)

    def check(self):
        if self.cancel_event.is_set():
            raise JobRejectedError("CANCELLED")

    def read_since(self, since_seq, *, copy_frames=True):
        read = getattr(self.tracker, "read_since", None)
        if read is not None:
            if not copy_frames:
                try:
                    return read(since_seq, copy_frames=False)
                except TypeError:
                    pass
            return read(since_seq)
        # Older trackers expose two separate operations. Read the progress
        # first: it must never announce a result before delivering its patch.
        progress = self.tracker.snapshot_progress()
        if not copy_frames:
            try:
                seq, frames = self.tracker.deltas_since(since_seq, copy_frames=False)
                return seq, frames, progress
            except TypeError:
                pass
        seq, frames = self.tracker.deltas_since(since_seq)
        return seq, frames, progress

    def start(self, stage_id, detail_zh=None):
        self.check()
        hb = current_job_heartbeat.get()
        if hb is not None:
            hb()
        self.tracker.start_stage(stage_id, detail_zh)

    def emit(self, item_key, patch, *, stage_id=None, mark_done=False, immutable=False):
        self.check()
        hb = current_job_heartbeat.get()
        if hb is not None:
            hb()
        if immutable:
            try:
                return self.tracker.emit_delta(
                    item_key,
                    patch,
                    stage_id=stage_id,
                    mark_stage_done=mark_done,
                    immutable=True,
                )
            except TypeError:
                pass
        return self.tracker.emit_delta(
            item_key, patch, stage_id=stage_id, mark_stage_done=mark_done
        )

    def publish(self, item_key, patch, *, immutable=False):
        return self.emit(item_key, patch, stage_id=item_key, mark_done=True, immutable=immutable)


def _fingerprint(vault):
    # Accept an already-computed fingerprint for in-process call sites only.
    return vault_key_fingerprint(vault) if vault is None or isinstance(vault, bytes) else vault


class ProgressiveJobRegistry:
    """A single bounded server-local table; do not evict live computations."""

    def __init__(self, capacity=64, ttl_s=120, *, clock=time.monotonic):
        self._lock = threading.RLock()
        self._jobs: OrderedDict[str, ProgressiveJob] = OrderedDict()
        self.capacity = capacity
        self.ttl_s = ttl_s
        self._clock = clock
        self._earliest_expiry: float | None = None

    def __len__(self):
        with self._lock:
            self.prune()
            return len(self._jobs)

    def _note_ended(self, ended_at: float) -> None:
        expiry = ended_at + self.ttl_s
        with self._lock:
            if self._earliest_expiry is None or expiry < self._earliest_expiry:
                self._earliest_expiry = expiry

    def prune(self):
        with self._lock:
            earliest = self._earliest_expiry
            if earliest is None:
                return
            now = self._clock()
            if now < earliest:
                return
            cutoff = now - self.ttl_s
            next_expiry: float | None = None
            for jid, job in list(self._jobs.items()):
                ended = job.ended
                if ended is None:
                    continue
                if ended <= cutoff:
                    del self._jobs[jid]
                else:
                    exp = ended + self.ttl_s
                    if next_expiry is None or exp < next_expiry:
                        next_expiry = exp
            self._earliest_expiry = next_expiry

    def create_job(self, kind, vault, stages, cancel_event=None):
        event = cancel_event or threading.Event()
        tracker = ProgressiveTracker(stages, cancel_event=event)
        job = ProgressiveJob(
            secrets.token_hex(16),
            kind,
            _fingerprint(vault),
            tracker,
            event,
            last_polled=self._clock(),
        )
        with self._lock:
            self.prune()
            if len(self._jobs) >= self.capacity:
                oldest = min(
                    (j for j in self._jobs.values() if j.ended is not None),
                    key=lambda j: j.ended,
                    default=None,
                )
                if oldest is None:
                    raise JobRejectedError("QUEUE_FULL")
                del self._jobs[oldest.job_id]
            self._jobs[job.job_id] = job
        return job

    def _get(self, job_id):
        with self._lock:
            self.prune()
            return self._jobs[job_id]

    def _owned(self, job_id, vault):
        job = self._get(job_id)
        if not secrets.compare_digest(job.vault, _fingerprint(vault)):
            raise KeyError(job_id)
        return job

    def emit_delta(
        self, job_id, item_key, patch, stage_id=None, mark_done=False, *, immutable=False
    ):
        job = self._get(job_id)
        with job.lock:
            if job.ended is not None:
                return None
            job.status = "running"
            return job.emit(
                item_key, patch, stage_id=stage_id, mark_done=mark_done, immutable=immutable
            )

    def update_progress(self, job_id, stage_id, fraction, detail_zh=None, **units):
        job = self._get(job_id)
        hb = current_job_heartbeat.get()
        if hb is not None:
            hb()
        with job.lock:
            if job.ended is None:
                job.status = "running"
                job.tracker.update_subprogress(stage_id, fraction, detail_zh, **units)

    def finish(self, job_id, final_meta, *, immutable=False):
        job = self._get(job_id)
        if immutable:
            owned_meta = dict(final_meta) if isinstance(final_meta, dict) else final_meta
        else:
            owned_meta = copy.deepcopy(final_meta)
        ended_at: float | None = None
        with job.lock:
            if job.ended is None:
                job.check()
                job.tracker.finish()
                job.final_meta = owned_meta
                job.status = "done"
                ended_at = self._clock()
                job.ended = ended_at
        if ended_at is not None:
            self._note_ended(ended_at)

    def fail(self, job_id, error_payload, *, immutable=False):
        job = self._get(job_id)
        if immutable:
            owned_error = dict(error_payload) if isinstance(error_payload, dict) else error_payload
        else:
            owned_error = copy.deepcopy(error_payload)
        ended_at: float | None = None
        with job.lock:
            if job.ended is None:
                job.tracker.fail()
                job.status = "error"
                job.error = owned_error
                ended_at = self._clock()
                job.ended = ended_at
        if ended_at is not None:
            self._note_ended(ended_at)

    def _cancel_job(
        self, job: ProgressiveJob, *, stale_before: float | None = None
    ) -> ProgressiveJob | None:
        ended_at: float | None = None
        with job.lock:
            if stale_before is not None and (
                job.ended is not None or job.last_polled > stale_before
            ):
                return None
            if job.ended is None:
                job.cancel_event.set()
                # A solver can still be unwinding. Freeze the visible cursor
                # and elapsed time, without copying old heatmaps on cancellation.
                seq, _, progress = job.read_since(2**63 - 1)
                job.cancelled_snapshot = seq, progress
                job.status = "cancelled"
                ended_at = self._clock()
                job.ended = ended_at
        if ended_at is not None:
            self._note_ended(ended_at)
        return job

    def cancel(self, job_id, vault):
        job = self._owned(job_id, vault)
        return self._cancel_job(job)

    def cancel_by_scheduler_id(self, scheduler_id, vault):
        fp = _fingerprint(vault)
        target: ProgressiveJob | None = None
        with self._lock:
            for job in self._jobs.values():
                if (
                    job.scheduler_id == scheduler_id
                    and job.ended is None
                    and secrets.compare_digest(job.vault, fp)
                ):
                    target = job
                    break
        return self._cancel_job(target) if target is not None else None

    def cancel_any(self, id_or_scheduler_id: str, vault) -> ProgressiveJob | None:
        """Cancel a live progressive job matching either `job_id` or `scheduler_id`."""
        fp = _fingerprint(vault)
        target: ProgressiveJob | None = None
        with self._lock:
            self.prune()
            direct = self._jobs.get(id_or_scheduler_id)
            if (
                direct is not None
                and direct.ended is None
                and secrets.compare_digest(direct.vault, fp)
            ):
                target = direct
            else:
                for job in self._jobs.values():
                    if (
                        job.scheduler_id == id_or_scheduler_id
                        and job.ended is None
                        and secrets.compare_digest(job.vault, fp)
                    ):
                        target = job
                        break
        return self._cancel_job(target) if target is not None else None

    def cancel_abandoned(self, stale_s=60.0):
        """Cancel live progressive jobs whose clients stopped polling."""
        cutoff = self._clock() - stale_s
        with self._lock:
            candidates = [
                job
                for job in self._jobs.values()
                if job.ended is None and job.last_polled <= cutoff
            ]
        return [cancelled for job in candidates
                if (cancelled := self._cancel_job(job, stale_before=cutoff)) is not None]

    def cancel_all(self):
        """Signal all unfinished work on server shutdown."""
        with self._lock:
            candidates = [job for job in self._jobs.values() if job.ended is None]
        return [self._cancel_job(job) for job in candidates]

    def poll(self, job_id, vault, since_seq=0, *, copy_payload=True):
        if isinstance(since_seq, bool) or not isinstance(since_seq, int) or since_seq < 0:
            raise ValueError("since_seq must be a non-negative integer")
        job = self._owned(job_id, vault)
        with job.lock:
            job.last_polled = self._clock()
            status, meta, error = job.status, job.final_meta, job.error
            cancelled = job.cancelled_snapshot
        # Terminal state is published last. Capture it before reading the stream
        # so a poll can never report done while omitting the last frame.
        if cancelled is None:
            seq, deltas, progress = job.read_since(since_seq, copy_frames=copy_payload)
        else:
            seq, frozen = cancelled
            progress = copy.deepcopy(frozen) if copy_payload else dict(frozen)
            deltas = []
            if since_seq < seq:
                if not copy_payload:
                    try:
                        _, deltas = job.tracker.deltas_since(since_seq, copy_frames=False)
                    except TypeError:
                        _, deltas = job.tracker.deltas_since(since_seq)
                else:
                    _, deltas = job.tracker.deltas_since(since_seq)
                deltas = deltas[: seq - since_seq]
        progress["state"] = status
        if status != "done":
            # A tracker can finish before the worker persists its final
            # cache record and seal. Only the registry can declare 100%.
            progress["percent"] = min(99.9, progress["percent"])
        if status in ("cancelled", "error"):
            progress["eta_ms"] = None
        return dict(
            ok=True,
            job_id=job_id,
            kind=job.kind,
            status=status,
            seq=seq,
            deltas=deltas,
            progress=progress,
            final_meta=copy.deepcopy(meta) if copy_payload else meta,
            error=copy.deepcopy(error) if copy_payload else error,
        )
