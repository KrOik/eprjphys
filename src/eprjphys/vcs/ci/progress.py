"""Live progress frames for a CI run, with a cost-weighted completion estimate."""

from __future__ import annotations

import contextlib
import copy
from collections.abc import Callable, Sequence
from typing import Any

from eprjphys.vcs.ci.catalog import STAGE_IDS, STAGE_LABELS_ZH
from eprjphys.vcs.ci.context import CiRunContext, StageRun
from eprjphys.vcs.manifest import TargetConfig

# Relative first-run costs in milliseconds. Use only configured stages; a
# missing base avoids both semantic analysis and a second physical solve.
_CI_STAGE_PRIOR_MS = {
    "integrity": 400,
    "bom_netlist": 200,
    "semantic_diff": 600,
    "physics": 6500,
    "constraints": 1000,
    "native_drc": 400,
}


class _CiProgressClock:
    """Per-run weighted clock. Calibrate to the measured rate without ETA jumps."""

    def __init__(
        self,
        config: TargetConfig,
        *,
        has_base: bool,
        stages: Sequence[str] | None = None,
    ) -> None:
        priors = dict(_CI_STAGE_PRIOR_MS)
        if not has_base:
            priors["semantic_diff"] = 10
        else:
            priors["physics"] += 5000
        if config.coupled:
            priors["physics"] += 3500
        if config.include_impedance:
            priors["physics"] += 1000
        stage_names = list(stages) if stages is not None else list(config.stages)
        self.weights = [priors.get(name, 200) for name in stage_names]
        self.total = sum(self.weights) or 1
        self.last_work = 0.0
        self.smoothed_rate = 1.0
        self.last_eta: float | None = None

    def measure(self, elapsed: float, completed: int, fraction: float) -> tuple[int, float | None]:
        if completed >= len(self.weights):
            return 100, None
        work = sum(self.weights[:completed]) + self.weights[completed] * fraction
        share = work / self.total
        # A cheap first stage isn't representative of a large physics solve.
        confidence = min(1.0, share / 0.35)
        # Smooth the measured cost per unit, not wall-clock time. At equal work
        # a slower machine must not receive a shorter forecast. Adjacent finish
        # and start frames represent one observation, not independent samples.
        if work > self.last_work:
            rate = (1 - confidence) + confidence * elapsed / work
            self.smoothed_rate = 0.55 * self.smoothed_rate + 0.45 * rate
            self.last_work = work
        eta = (self.total - work) * self.smoothed_rate
        if self.last_eta is not None:
            eta = min(self.last_eta, eta)
        self.last_eta = eta
        return min(99, round(share * 100)), round(eta, 2)


Review = Callable[
    [list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]],
    tuple[list[dict[str, Any]], list[dict[str, Any]]],
]


class ProgressReporter:
    """Collects stage results and publishes detached previews to an optional observer."""

    def __init__(
        self,
        ctx: CiRunContext,
        *,
        on_progress: Any | None,
        required: frozenset[str],
        review: Review,
        elapsed_ms: Callable[[], float],
        stages: Sequence[str] | None = None,
    ) -> None:
        self.ctx = ctx
        self._stages = list(stages) if stages is not None else list(ctx.target_cfg.stages)
        self.records: list[dict[str, Any]] = []
        self.findings: list[dict[str, Any]] = []
        self._on_progress = on_progress
        self._required = required
        self._review = review
        self._elapsed_ms = elapsed_ms
        self._clock = _CiProgressClock(
            ctx.target_cfg, has_base=ctx.base_path is not None, stages=self._stages
        )
        self._seq = 0
        self._index = 0
        self._stage: StageRun | None = None

    def begin(self, index: int, name: str) -> StageRun:
        self._index = index
        self._stage = StageRun(id=STAGE_IDS.get(name, name), name=name, progress=self.emit)
        self.emit()
        return self._stage

    def finish(self, stage: StageRun, duration_ms: float) -> None:
        self.findings.extend(stage.findings)
        self.records.append(
            {
                "id": stage.id,
                "name": stage.name,
                "label": STAGE_LABELS_ZH.get(stage.name, stage.name),
                "status": stage.status,
                "required": stage.name in self._required,
                "executed": stage.status != "skipped",
                "duration_ms": duration_ms,
                "finding_count": len(stage.findings),
                "metrics": stage.metrics,
                "note": stage.note,
                **stage.extra,
            }
        )
        if self._index + 1 < len(self._stages):
            self.emit(detail="已跳过" if stage.status == "skipped" else "已完成")

    def emit(
        self, fraction: float = 0.0, detail: str = "", *, report: dict[str, Any] | None = None
    ) -> None:
        stage = self._stage
        if not callable(self._on_progress) or stage is None:
            return
        completed = len(self.records)
        running = completed == self._index
        elapsed = report["duration_ms"] if report is not None else round(self._elapsed_ms(), 2)
        percent, eta = self._clock.measure(elapsed, completed, fraction)
        if report is not None:
            partial = report["stages"]
            summary = report["metrics"]
            active = report["findings"]
            waived = report["waived_findings"]
        else:
            partial, summary, active, waived = self._preview(stage, running)
        self._seq += 1
        if not detail:
            detail = "正在执行…" if running else "已完成"
        label = STAGE_LABELS_ZH.get(stage.name, stage.name)
        # Sorted copies keep the report's deterministic rule order intact.
        frame = {
            "state": "done" if report is not None else "running",
            "progress_seq": self._seq,
            "current_stage_index": self._index,
            "total_stages": len(self._stages),
            "current_stage": stage.name,
            "current_stage_id": stage.id,
            "completed_stages": completed,
            "percent": percent,
            "stages": [
                {k: rec[k] for k in ("id", "name", "label", "status", "duration_ms")}
                for rec in partial
            ],
            "elapsed_ms": elapsed,
            "eta_ms": eta,
            "current_detail_zh": f"{stage.id.split(':')[0]} {label} · {detail}",
            "partial_stages": partial,
            "partial_findings": sorted(active, key=lambda f: not f["blocks_signoff"]),
            "partial_waived_findings": waived,
            "partial_metrics": summary,
        }
        # Observers can retain, mutate, or reject a frame without affecting CI.
        with contextlib.suppress(Exception):
            self._on_progress(copy.deepcopy(frame))

    def _preview(
        self, stage: StageRun, running: bool
    ) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        """Grade copies of the results so far; never touch the report's own objects."""
        partial = [dict(rec) for rec in self.records]
        summary = dict(self.ctx.metrics)
        findings = list(self.findings)
        if running:
            findings.extend(stage.findings)
            if stage.name == "physics":
                summary.update({k: v for k, v in stage.metrics.items() if v is not None})
        active, waived = self._review(partial, summary, [dict(f) for f in findings])
        for index in range(len(self.records), len(self._stages)):
            name = self._stages[index]
            current = index == self._index
            partial.append(
                {
                    "id": STAGE_IDS.get(name, name),
                    "name": name,
                    "label": STAGE_LABELS_ZH.get(name, name),
                    "status": "running" if current else "pending",
                    "required": name in self._required,
                    "executed": False,
                    "duration_ms": None,
                    "finding_count": (
                        sum(f.get("stage") == stage.id for f in active) if current else 0
                    ),
                    "metrics": stage.metrics if current else {},
                    "note": "",
                }
            )
        return partial, summary, active, waived
