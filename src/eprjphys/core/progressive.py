"""Request-local progress, independent of the server and numerical libraries.

Stage weights are nominal work units; prior_ms is the host's predicted time.
Only emit_delta writes to the replay log. In-process callbacks may borrow live
solver objects, e.g. an IR field; they are never serialized or retained here.
"""

from __future__ import annotations

import math
import os
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass
from statistics import median
from typing import Any

_STDLIB_DEEPCOPY = deepcopy


@dataclass(frozen=True, slots=True)
class StageSpec:
    id: str
    label_zh: str
    weight: float
    prior_ms: float
    optional: bool = False

    def __post_init__(self) -> None:
        if not self.id or not all(math.isfinite(x) and x > 0 for x in (self.weight, self.prior_ms)):
            raise ValueError("Expected a named stage with positive finite weight and prior.")


class ThroughputCalibrator:
    """Rolling median of ms per nominal work unit; no board or user identifiers."""

    def __init__(self, window: int = 21):
        if window < 1:
            raise ValueError("window must be positive")
        self._window = window
        self._samples: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def record(self, family: str, elapsed_ms: float, work_units: float = 1.0) -> None:
        if not all(math.isfinite(x) and x > 0 for x in (elapsed_ms, work_units)):
            return
        rate = elapsed_ms / work_units
        if math.isfinite(rate) and rate > 0:
            with self._lock:
                self._samples.setdefault(family, deque(maxlen=self._window)).append(rate)

    def ms_per_unit(self, family: str) -> float | None:
        with self._lock:
            samples = self._samples.get(family)
            return median(samples) if samples else None

    def estimate(
        self,
        family: str,
        work_units: float,
        prior_ms: float | None = None,
    ) -> float | None:
        rate = self.ms_per_unit(family)
        return rate * work_units if rate is not None else prior_ms


_HOST = ThroughputCalibrator()
_HIT = 0.01  # cached stages still participate in state and completion accounting


@dataclass(slots=True)
class _Stage:
    spec: StageSpec
    status: str = "pending"
    started: float | None = None
    ended: float | None = None
    fraction: float | None = None
    detail: str = ""
    done: int | None = None
    total: int | None = None

    def elapsed(self, now: float) -> float:
        if self.started is None:
            return 0.0
        end = self.ended if self.ended is not None else now
        return max(0.0, (end - self.started) * 1000)

    def progress(self, now: float) -> float:
        if self.status in ("done", "skipped"):
            return 1.0
        if self.fraction is not None:
            return self.fraction
        return -0.85 * math.expm1(-self.elapsed(now) / self.spec.prior_ms)


class ProgressiveTracker:
    """One replayable job. The caller owns the lifetime (including replay after finish).

    Times are monotonic; the injected clock, if supplied, returns seconds. Repeated
    terminal notifications are harmless. Nested solvers may use only a subset of
    the outer job's stages: a missing stage is ignored, never silently created.
    """

    def __init__(
        self,
        stages: Iterable[StageSpec],
        *,
        cancel_event: threading.Event | None = None,
        calibrator: ThroughputCalibrator = _HOST,
        clock: Callable[[], float] | None = None,
    ):
        self._stages: dict[str, _Stage] = {}
        for spec in stages:
            if spec.id in self._stages:
                raise ValueError(f"Duplicate stage: {spec.id}")
            self._stages[spec.id] = _Stage(spec)
        self._weight = sum(s.spec.weight for s in self._stages.values())
        self._prior = sum(s.spec.prior_ms for s in self._stages.values())
        self._clock = clock or time.monotonic
        self._start = self._clock()
        self._end: float | None = None
        self._current: str | None = None
        self._state = "pending"
        self._percent = 0.0
        self._eta: float | None = None
        self._last_ms = 0.0
        self._last_percent = 0.0
        self._frames: list[dict[str, Any]] = []
        self._immutable_seqs: set[int] = set()
        self._callbacks: dict[str, dict[object, Callable[[Any], None]]] = {}
        self._lock = threading.RLock()
        self.cancel_event = cancel_event if cancel_event is not None else threading.Event()
        self._calibrator = calibrator

    def has_stage(self, stage_id: str) -> bool:
        return stage_id in self._stages

    def register_callback(
        self,
        event_name: str,
        callback: Callable[[Any], None],
    ) -> Callable[[], None]:
        """Subscribe to a synchronous, read-only, in-process payload, not a wire frame."""
        token = object()
        with self._lock:
            self._callbacks.setdefault(event_name, {})[token] = callback

        def unsubscribe() -> None:
            with self._lock:
                self._callbacks.get(event_name, {}).pop(token, None)

        return unsubscribe

    def emit_solver_event(self, event_name: str, payload: Any) -> None:
        with self._lock:
            listeners = tuple(self._callbacks.get(event_name, {}).values())
        # Callbacks can read progress, emit derived deltas or cancel this job.
        for listener in listeners:
            listener(payload)

    def start_stage(self, stage_id: str, detail_zh: str | None = None) -> None:
        with self._lock:
            stage = self._stages.get(stage_id)
            if stage is None or stage.ended is not None or self._end is not None:
                return
            if stage.started is None:
                stage.started = self._clock()
            stage.status = self._state = "running"
            self._current = stage_id
            if detail_zh is not None:
                stage.detail = detail_zh

    def update_subprogress(
        self,
        stage_id: str,
        fraction: float,
        detail_zh: str | None = None,
        done_units: int | None = None,
        total_units: int | None = None,
    ) -> None:
        if not math.isfinite(fraction):
            raise ValueError("Expected a finite fraction.")
        with self._lock:
            stage = self._stages.get(stage_id)
            if stage is None or stage.ended is not None or self._end is not None:
                return
            if done_units is not None and stage.done is not None and done_units < stage.done:
                return  # out-of-order notice from a concurrent producer
            self.start_stage(stage_id, detail_zh)
            stage.fraction = max(stage.fraction or 0.0, min(1.0, fraction))
            if done_units is not None:
                stage.done = done_units
            if total_units is not None:
                stage.total = total_units

    def _close(self, stage_id: str, status: str, detail: str | None) -> None:
        with self._lock:
            stage = self._stages.get(stage_id)
            if stage is None or stage.ended is not None or self._end is not None:
                return
            now = self._clock()
            stage.status = status
            stage.ended = now
            if detail is not None:
                stage.detail = detail
            if status == "done" and stage.started is not None and stage.spec.weight != _HIT:
                self._calibrator.record(stage_id, stage.elapsed(now), stage.spec.weight)
            if status == "error":
                self._current = stage_id
                self._state, self._end = "error", now
                return
            running = [k for k, s in self._stages.items() if s.status == "running"]
            self._current = running[-1] if running else None
            self._state = "running"
            if all(s.ended is not None for s in self._stages.values()):
                self._state, self._end = "done", now

    def finish_stage(self, stage_id: str, detail_zh: str | None = None) -> None:
        self._close(stage_id, "done", detail_zh)

    def skip_stage(self, stage_id: str, detail_zh: str | None = None) -> None:
        self._close(stage_id, "skipped", detail_zh)

    def fail_stage(self, stage_id: str, detail_zh: str | None = None) -> None:
        self._close(stage_id, "error", detail_zh)

    def finish(self) -> None:
        """Close active stages and mark unvisited ones skipped, e.g. on a cache hit."""
        with self._lock:
            if self._end is not None:
                return
            for key, stage in self._stages.items():
                if stage.status == "running":
                    self.finish_stage(key)
                elif stage.status == "pending":
                    self.skip_stage(key)
            if self._end is None:
                self._state, self._end = "done", self._clock()

    def fail(self, detail_zh: str | None = None) -> None:
        with self._lock:
            if self._end is not None:
                return
            if self._current is not None:
                self.fail_stage(self._current, detail_zh)
            else:
                self._state, self._end = "error", self._clock()

    def emit_delta(
        self,
        item_key: str,
        patch: Mapping[str, Any],
        *,
        stage_id: str | None = None,
        mark_stage_done: bool = False,
        immutable: bool = False,
    ) -> int:
        """Publish an immutable-by-ownership snapshot and optional completion atomically."""
        data = dict(patch) if immutable else deepcopy(dict(patch))
        with self._lock:
            seq = len(self._frames) + 1
            if immutable:
                self._immutable_seqs.add(seq)
            self._frames.append(
                {
                    "seq": seq,
                    "item_key": item_key,
                    "patch": data,
                    "at_ms": (self._clock() - self._start) * 1000,
                }
            )
            if mark_stage_done:
                self.finish_stage(stage_id if stage_id is not None else item_key)
            elif stage_id is not None:
                self.start_stage(stage_id)
            return seq

    def _clone_frames(
        self,
        frames: list[dict[str, Any]],
        immutable_seqs: frozenset[int],
        *,
        copy_frames: bool,
    ) -> list[dict[str, Any]]:
        if not frames:
            return []
        if not copy_frames:
            return [dict(frame) for frame in frames]
        if deepcopy is not _STDLIB_DEEPCOPY and not immutable_seqs:
            return deepcopy(frames)
        if immutable_seqs and all(frame["seq"] in immutable_seqs for frame in frames):
            return [dict(frame) for frame in frames]
        if not immutable_seqs:
            return deepcopy(frames)
        return [
            dict(frame) if frame["seq"] in immutable_seqs else deepcopy(frame)
            for frame in frames
        ]

    def deltas_since(
        self, since_seq: int, *, copy_frames: bool = True
    ) -> tuple[int, list[dict[str, Any]]]:
        with self._lock:
            latest = len(self._frames)
            frames = self._frames[max(0, since_seq) :]
            immutable_seqs = frozenset(self._immutable_seqs)
        return latest, self._clone_frames(frames, immutable_seqs, copy_frames=copy_frames)

    def read_since(
        self, since_seq: int, *, copy_frames: bool = True
    ) -> tuple[int, list[dict[str, Any]], dict[str, Any]]:
        """Poll the frame cursor and progress at one instant, including a terminal frame.

        The log owns each patch after publication and never mutates it. Copy only
        the slice of references under the lock so a large heatmap being serialized
        cannot hold up cancellation or another producer.
        """
        with self._lock:
            latest = len(self._frames)
            frames = self._frames[max(0, since_seq) :]
            immutable_seqs = frozenset(self._immutable_seqs)
            progress = self.snapshot_progress()
        return latest, self._clone_frames(frames, immutable_seqs, copy_frames=copy_frames), progress

    def _estimate(self, elapsed: float, progress: float, measured: float) -> float | None:
        if self._state == "done":
            return 0.0
        if self._state == "error" or not self._weight:
            return None
        prior_rate = self._weight / self._prior
        # Neither skipped stages nor interpolated motion are measured throughput.
        alpha = min(1.0, measured / (0.20 * self._weight)) if elapsed > 0 else 0.0
        rate = prior_rate
        if alpha:
            rate = (1 - alpha) * prior_rate + alpha * measured / elapsed
        raw = max(1.0, (self._weight - progress) / rate)
        if self._eta is None:
            self._eta = raw
        else:
            # A time/progress based filter, not a per-poll multiplier. Re-reading the
            # same snapshot cannot accelerate the countdown. Finish alone sends zero.
            dt = (elapsed - self._last_ms) / 1000
            dp = (self._percent - self._last_percent) / 100
            gain = -math.expm1(-dt - 4 * dp)
            self._eta += gain * min(0.0, raw - self._eta)
        self._last_ms, self._last_percent = elapsed, self._percent
        return self._eta

    def snapshot_progress(self) -> dict[str, Any]:
        with self._lock:
            now = self._end if self._end is not None else self._clock()
            elapsed = (now - self._start) * 1000
            progress = measured = 0.0
            pending = []
            rows = []
            for key, stage in self._stages.items():
                spec = stage.spec
                fraction = stage.progress(now)
                progress += fraction * spec.weight
                if stage.status == "done" or (
                    stage.status == "running" and stage.fraction is not None
                ):
                    measured += fraction * spec.weight
                if stage.status in ("pending", "running"):
                    pending.append(key)
                rows.append(
                    {
                        "id": key,
                        "label_zh": spec.label_zh,
                        "optional": spec.optional,
                        "weight": spec.weight,
                        "prior_ms": spec.prior_ms,
                        "status": stage.status,
                        "started_ms": None
                        if stage.started is None
                        else (stage.started - self._start) * 1000,
                        "ended_ms": None
                        if stage.ended is None
                        else (stage.ended - self._start) * 1000,
                        "elapsed_ms": stage.elapsed(now),
                        "fraction": fraction,
                        "detail_zh": stage.detail,
                        "done_units": stage.done,
                        "total_units": stage.total,
                    }
                )
            if self._state == "done":
                self._percent = 100.0
            elif self._weight:
                self._percent = max(self._percent, min(99.9, 100 * progress / self._weight))
            active = self._stages.get(self._current or "")
            return {
                "state": self._state,
                "percent": round(self._percent, 3),
                "elapsed_ms": elapsed,
                "eta_ms": self._estimate(elapsed, progress, measured),
                "completed_items": sum(
                    s.status in ("done", "skipped") for s in self._stages.values()
                ),
                "total_items": len(rows),
                "current_stage_id": self._current,
                "current_label_zh": active.spec.label_zh if active else "",
                "current_detail_zh": active.detail if active else "",
                "pending_items": pending,
                "stages": rows,
            }


_CURRENT: ContextVar[ProgressiveTracker | None] = ContextVar("progressive_tracker", default=None)


def current_progressive_tracker() -> ProgressiveTracker | None:
    return _CURRENT.get()


@contextmanager
def progressive_tracker_scope(
    tracker: ProgressiveTracker | None,
) -> Iterator[ProgressiveTracker | None]:
    """Bind only while executing this job. Never own or finalize the outer job here."""
    token = _CURRENT.set(tracker)
    try:
        yield tracker
    except BaseException:
        if tracker is not None:
            tracker.fail()
        raise
    finally:
        _CURRENT.reset(token)


def emit_solver_event(event_name: str, payload: Any) -> None:
    tracker = _CURRENT.get()
    if tracker is not None:
        tracker.emit_solver_event(event_name, payload)


@dataclass(frozen=True, slots=True)
class _Work:
    """Nominal ms at a reference CPU; these are priors, never accuracy limits."""

    mesh: float
    dc: float
    geometry: float
    speed: float
    hits: frozenset[str]
    calibrator: ThroughputCalibrator

    def stage(
        self,
        key: str,
        label: str,
        units: float,
        *,
        optional: bool = False,
        cached: str = "",
    ) -> StageSpec:
        if units <= 0 or key in self.hits or (cached and cached in self.hits):
            return StageSpec(key, label, _HIT, _HIT, optional)
        prior = self.calibrator.estimate(key, units) or units
        return StageSpec(key, label, units, max(_HIT, prior), optional)


def _work(
    board_or_counts: Any = None,
    *,
    estimated_grid_cells: int | None = None,
    copper_layers: int | None = None,
    total_primitives: int | None = None,
    dx_mm: float = 0.5,
    performance_mode: bool = False,
    cpu_threads: int | None = None,
    cache_hits: Mapping[str, bool] | Iterable[str] | None = None,
    calibrator: ThroughputCalibrator = _HOST,
) -> _Work:
    """Accept a board, a large-project assessment or scalar counts, without imports."""
    board = board_or_counts

    def value(name: str) -> Any:
        return board.get(name) if isinstance(board, Mapping) else getattr(board, name, None)

    def count(name: str) -> int:
        raw = value(name)
        if callable(raw):
            raw = raw()
        return len(raw) if hasattr(raw, "__len__") else int(raw or 0)

    layers = max(1, copper_layers or count("copper_layers") or 2)
    if total_primitives is None:
        total_primitives = count("total_primitives") or sum(
            count(k) for k in ("traces", "pads", "vias", "polygons")
        )
    cells = estimated_grid_cells or count("estimated_grid_cells")
    if not cells:
        bounds = value("bbox_mm")
        if bounds is None and callable(value("bounding_box_mm")):
            bounds = board.bounding_box_mm()
        if bounds is not None and len(bounds) == 4 and dx_mm > 0:
            x0, y0, x1, y1 = bounds
            cells = layers * math.ceil(abs(x1 - x0) / dx_mm) * math.ceil(abs(y1 - y0) / dx_mm)
    if isinstance(cache_hits, Mapping):
        hits = frozenset(k for k, hit in cache_hits.items() if hit)
    else:
        hits = frozenset(cache_hits or ())
    # Saturating parallel efficiency; serial overhead remains at high thread counts.
    threads = max(1, cpu_threads or os.cpu_count() or 1) if performance_mode else 1
    speed = 1 / (0.15 + 0.85 / threads)
    grid = max(1, cells or 10_000 * layers) / 100_000
    primitives = max(0, total_primitives) / 10_000
    geometry = (5 + 90 * primitives + 4 * layers) / speed
    mesh = 4 + geometry + 80 * grid / speed
    dc = 8 + 155 * grid**1.18 * (1 + 0.04 * layers) / math.sqrt(speed)
    return _Work(mesh, dc, geometry, speed, hits, calibrator)


def estimate_analyze_stages(
    board_or_counts: Any = None,
    *,
    coupled: bool = False,
    include_loop_gnd: bool = False,
    roi_zoom: bool = False,
    **options: Any,
) -> list[StageSpec]:
    """Estimate the interactive analysis, retaining optional stage IDs for the consumer."""
    w = _work(board_or_counts, **options)
    return [
        w.stage("grid_roles", "离散化与端点识别", w.mesh, cached="discretization"),
        w.stage("dc_ir_vias", "冷态压降与过孔载流", w.dc),
        w.stage("safe_current_envelope", "安全载流估算", w.dc * 0.6),
        w.stage("thermal_coupled", "电热耦合", 4 * w.dc * coupled, optional=True),
        w.stage(
            "loop_and_roi",
            "回路与热点精算",
            w.dc * (include_loop_gnd + 1.5 * roi_zoom),
            optional=True,
        ),
        w.stage("rail_patches", "走线修复建议", w.geometry * 0.5, optional=True),
        w.stage("return_path", "跨分割回流", 2 * w.geometry, cached="crossings"),
        w.stage("impedance", "高速阻抗", w.geometry),
        w.stage("layout_audit", "版图体检", w.geometry * 1.5, cached="layout"),
    ]


def estimate_rail_scan_stages(
    board_or_counts: Any = None,
    *,
    rail_count: int = 1,
    coupled: bool = False,
    include_loop_gnd: bool = False,
    **options: Any,
) -> list[StageSpec]:
    w = _work(board_or_counts, **options)
    rails = max(0, rail_count)
    waves = rails / min(max(1, rails), w.speed)
    return [
        w.stage("rails_init", "识别电源轨", w.mesh, cached="discretization"),
        w.stage("rail_scan", "逐路电源分析", w.dc * (1.6 + 4 * coupled + include_loop_gnd) * waves),
    ]


def estimate_gnd_scan_stages(
    board_or_counts: Any = None,
    *,
    n_points: int = 33,
    **options: Any,
) -> list[StageSpec]:
    w = _work(board_or_counts, **options)
    points = max(1, n_points)
    return [
        w.stage("mesh_ports", "地网与端口绑定", w.mesh, cached="discretization"),
        w.stage("freq_batch", "地回流频率扫描", 0.8 * w.dc * points / min(points, w.speed)),
        w.stage("gnd_scan_full", "汇总回流场与耦合", w.geometry + 0.5 * points),
    ]


def estimate_ci_stages(
    board_or_counts: Any = None,
    *,
    rail_count: int = 1,
    coupled: bool = False,
    include_loop_gnd: bool = False,
    roi_zoom: bool = False,
    **options: Any,
) -> list[StageSpec]:
    w = _work(board_or_counts, **options)
    rails = max(0, rail_count)
    physics = w.mesh * w.hits.isdisjoint(("discretization", "grid_roles")) + (
        rails
        / min(max(1, rails), w.speed)
        * w.dc
        * (1.6 + 4 * coupled + include_loop_gnd + 1.5 * roi_zoom)
    )
    physics += w.geometry * (
        2 * w.hits.isdisjoint(("crossings", "return_path"))
        + ("impedance" not in w.hits)
        + 1.5 * w.hits.isdisjoint(("layout", "layout_audit"))
    )
    return [
        w.stage("S0:integrity", "版图完整性", 0.5 * w.geometry),
        w.stage("S1:bom_netlist", "BOM 与网表", w.geometry),
        w.stage("S2:semantic_diff", "语义变更分析", w.geometry, optional=True),
        w.stage("S3:physics", "多物理场分析", physics),
        w.stage("S4:constraints", "项目规则校验", 0.5 * w.geometry),
        w.stage("S5:native_drc", "原生 DRC", 250 + 4 * w.geometry, optional=True),
    ]
