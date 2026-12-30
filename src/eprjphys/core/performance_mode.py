"""Large-project detection and host-calibrated Performance Mode budget engine.

Clean-architecture layer: `core` (must NOT import `adapters`, `solvers`,
`patching`, `report`, `vcs`, `server`, `mcp`, or `cli`).
"""

from __future__ import annotations

import contextlib
import ctypes
import math
import os
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from eprjphys.core.ir import BoardGeometry

# ---------------------------------------------------------------------------
# Shared thresholds & Performance Mode defaults (aligned with frontend guard)
# ---------------------------------------------------------------------------

BELOW_NORMAL_PRIORITY_CLASS: int = 0x00004000
CREATE_NO_WINDOW: int = 0x08000000

LARGE_GRID_CELLS_THRESHOLD: int = 500_000
LARGE_COPPER_LAYERS_THRESHOLD: int = 6
LARGE_PRIMITIVES_THRESHOLD: int = 15_000
LARGE_NETS_THRESHOLD: int = 300

PERFORMANCE_MODE_RATIO: float = 0.75
DEFAULT_PERF_MAX_AC_CELLS: int = 60_000
DEFAULT_UI_RAM_HEADROOM_MB: int = 2560
MAX_SOLVE_SLOTS = 8
# Count only independent top-level jobs, never the threads of a nested sweep.
active_solve_count: ContextVar[Callable[[], int] | None] = ContextVar(
    "active_solve_count", default=None
)
DEFAULT_PERF_MAX_FIELD_CROSSINGS: int = 24
DEFAULT_PERF_WORKER_TIMEOUT_MS: int = 900_000
DEFAULT_PERF_MAX_INPUT_BYTES: int = 64_000_000
DEFAULT_PERF_MAX_OUTPUT_BYTES: int = 32_000_000


def lower_current_process_priority() -> bool:
    """Lower the current process priority on Windows to BELOW_NORMAL_PRIORITY_CLASS.

    Prevents compute-heavy solver child processes from starving interactive host UIs
    (such as EasyEDA Pro / Electron) and Windows DWM. Best-effort on all platforms.
    """
    if sys.platform != "win32":
        return False
    try:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.SetPriorityClass.restype = ctypes.c_int
        handle = kernel32.GetCurrentProcess()
        if not handle:
            return False
        return bool(kernel32.SetPriorityClass(handle, BELOW_NORMAL_PRIORITY_CLASS))
    except Exception:
        return False


def _estimate_grid_cells(
    copper_layers: int,
    span_x_mm: float,
    span_y_mm: float,
    dx_mm: float,
) -> int:
    if copper_layers <= 0 or span_x_mm <= 0.0 or span_y_mm <= 0.0 or dx_mm <= 0.0:
        return 0
    nx = max(1, math.ceil(span_x_mm / dx_mm))
    ny = max(1, math.ceil(span_y_mm / dx_mm))
    return int(copper_layers * nx * ny)


def _cgroup_memory_mb(membership: Path, root: Path) -> tuple[int, int] | None:
    """Find the tightest v2 memory ceiling and remaining space, including parents."""
    try:
        group = next(
            line[3:] for line in membership.read_text().splitlines() if line.startswith("0::/")
        )
    except (OSError, StopIteration, UnicodeError):
        return None
    if ".." in group.split("/"):
        return None
    path = root / group.lstrip("/")
    limits = []
    while True:
        try:
            limit = int((path / "memory.max").read_text())
            used = int((path / "memory.current").read_text())
            limits.append((limit, max(0, limit - used)))
        except (OSError, ValueError):
            pass  # No controller, unlimited ("max"), or unavailable here.
        if path == root:
            break
        path = path.parent
    if not limits:
        return None
    return min(v[0] for v in limits) // 2**20, min(v[1] for v in limits) // 2**20


def detect_system_memory_mb() -> tuple[int, int]:
    """Return `(total_ram_mb, available_ram_mb)` via psutil with safe fallbacks."""
    try:
        import psutil

        vm = psutil.virtual_memory()
        total_mb = max(1024, int(vm.total // (1024 * 1024)))
        avail_mb = max(256, int(vm.available // (1024 * 1024)))
    except Exception:
        total_mb, avail_mb = 8192, 4096
    if sys.platform.startswith("linux"):
        group = _cgroup_memory_mb(Path("/proc/self/cgroup"), Path("/sys/fs/cgroup"))
        if group is not None:
            total_mb = min(total_mb, group[0])
            avail_mb = min(avail_mb, group[1])
    return total_mb, min(avail_mb, total_mb)


_detect_system_memory_mb = detect_system_memory_mb


@dataclass(frozen=True, slots=True)
class LargeProjectAssessment:
    """Result of evaluating whether a PCB project qualifies as a large project."""

    is_large: bool
    estimated_grid_cells: int
    total_primitives: int
    copper_layers: int
    nets: int
    span_mm: tuple[float, float]
    dx_mm: float
    reasons_zh: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        span_x, span_y = self.span_mm
        return {
            "is_large": bool(self.is_large),
            "estimated_grid_cells": int(self.estimated_grid_cells),
            "estimated_grid_cells_0p5mm": _estimate_grid_cells(
                self.copper_layers,
                span_x,
                span_y,
                0.5,
            ),
            "total_primitives": int(self.total_primitives),
            "copper_layers": int(self.copper_layers),
            "nets": int(self.nets),
            "span_mm": [round(float(span_x), 3), round(float(span_y), 3)],
            "dx_mm": round(float(self.dx_mm), 4),
            "reasons_zh": list(self.reasons_zh),
            "thresholds": {
                "grid_cells": LARGE_GRID_CELLS_THRESHOLD,
                "copper_layers": LARGE_COPPER_LAYERS_THRESHOLD,
                "primitives": LARGE_PRIMITIVES_THRESHOLD,
                "nets": LARGE_NETS_THRESHOLD,
            },
        }


@dataclass(frozen=True, slots=True)
class PerformanceBudget:
    """Resolved host CPU/RAM and full-volume solver limits for Performance Mode."""

    enabled: bool
    ratio: float
    cpu_total_threads: int
    cpu_threads: int
    total_ram_mb: int
    available_ram_mb: int
    memory_limit_mb: int
    max_grid_cells: int
    max_ac_cells: int
    max_rails: int | None
    max_field_crossings: int | None
    worker_timeout_ms: int
    max_input_bytes: int
    max_output_bytes: int

    @property
    def solve_slots(self) -> int:
        """Share one host limit between request admission and the worker launcher."""
        # A sparse solve also has inner parallelism and private factorization fill.
        return max(2, min(MAX_SOLVE_SLOTS, self.cpu_threads // 2, self.memory_limit_mb // 1024))

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "ratio": round(float(self.ratio), 4),
            "cpu_total_threads": int(self.cpu_total_threads),
            "cpu_threads": int(self.cpu_threads),
            "perf_cpu_threads": int(self.cpu_threads),
            "solve_slots": self.solve_slots,
            "total_ram_mb": int(self.total_ram_mb),
            "available_ram_mb": int(self.available_ram_mb),
            "memory_limit_mb": int(self.memory_limit_mb),
            "perf_memory_limit_mb": int(self.memory_limit_mb),
            "max_grid_cells": int(self.max_grid_cells),
            "max_ac_cells": int(self.max_ac_cells),
            "max_rails": self.max_rails,
            "max_field_crossings": self.max_field_crossings,
            "worker_timeout_ms": int(self.worker_timeout_ms),
            "max_input_bytes": int(self.max_input_bytes),
            "max_output_bytes": int(self.max_output_bytes),
        }


def assess_large_project(
    board_or_counts: BoardGeometry | Mapping[str, Any],
    *,
    bbox_mm: Sequence[float] | None = None,
    dx_mm: float = 0.5,
) -> LargeProjectAssessment:
    """Evaluate whether a board or summary counts dict qualifies as a large project.

    Triggers `is_large = True` if ANY of the four thresholds is met:
    1. `estimated_grid_cells > 500_000`
    2. `copper_layers >= 6`
    3. `total_primitives >= 15_000`
    4. `nets >= 300`
    """
    try:
        resolved_dx = float(dx_mm)
        if not math.isfinite(resolved_dx) or resolved_dx <= 0.0:
            resolved_dx = 0.5
    except (TypeError, ValueError):
        resolved_dx = 0.5

    resolved_bbox: Sequence[float] | None = bbox_mm
    if isinstance(board_or_counts, Mapping):
        copper_layers = max(0, int(board_or_counts.get("copper_layers") or 0))
        nets = max(0, int(board_or_counts.get("nets") or 0))
        traces = max(0, int(board_or_counts.get("traces") or 0))
        pads = max(0, int(board_or_counts.get("pads") or 0))
        vias = max(0, int(board_or_counts.get("vias") or 0))
        polygons = max(0, int(board_or_counts.get("polygons") or 0))
        raw_total = board_or_counts.get("total_primitives")
        if raw_total is not None:
            total_primitives = max(0, int(raw_total))
        else:
            total_primitives = traces + pads + vias + polygons
        if resolved_bbox is None:
            raw_bbox = board_or_counts.get("bbox_mm")
            if isinstance(raw_bbox, Sequence) and len(raw_bbox) == 4:
                resolved_bbox = raw_bbox
    else:
        copper_fn = getattr(board_or_counts, "copper_layers", None)
        if callable(copper_fn):
            copper_layers = max(0, len(copper_fn()))
        else:
            copper_layers = max(0, int(copper_fn or 0))
        nets = len(getattr(board_or_counts, "nets", ()) or ())
        traces = len(getattr(board_or_counts, "traces", ()) or ())
        pads = len(getattr(board_or_counts, "pads", ()) or ())
        vias = len(getattr(board_or_counts, "vias", ()) or ())
        polygons = len(getattr(board_or_counts, "polygons", ()) or ())
        total_primitives = traces + pads + vias + polygons
        if resolved_bbox is None:
            bbox_fn = getattr(board_or_counts, "bounding_box_mm", None)
            if callable(bbox_fn):
                resolved_bbox = bbox_fn()

    span_x = 0.0
    span_y = 0.0
    if resolved_bbox is not None and len(resolved_bbox) == 4:
        try:
            xmin, ymin, xmax, ymax = (
                float(resolved_bbox[0]),
                float(resolved_bbox[1]),
                float(resolved_bbox[2]),
                float(resolved_bbox[3]),
            )
            if all(math.isfinite(v) for v in (xmin, ymin, xmax, ymax)):
                span_x = max(0.0, xmax - xmin)
                span_y = max(0.0, ymax - ymin)
        except (TypeError, ValueError):
            span_x, span_y = 0.0, 0.0

    estimated_grid_cells = _estimate_grid_cells(copper_layers, span_x, span_y, resolved_dx)

    reasons: list[str] = []
    if estimated_grid_cells > LARGE_GRID_CELLS_THRESHOLD:
        reasons.append(
            f"估算网格规模约 {estimated_grid_cells:,} 单元"
            f"（精度 {resolved_dx:g} mm，超过 {LARGE_GRID_CELLS_THRESHOLD:,} 阈值）"
        )
    if copper_layers >= LARGE_COPPER_LAYERS_THRESHOLD:
        reasons.append(
            f"铜层数为 {copper_layers} 层（≥ {LARGE_COPPER_LAYERS_THRESHOLD} 层复杂多层板）"
        )
    if total_primitives >= LARGE_PRIMITIVES_THRESHOLD:
        reasons.append(
            f"板卡图元总数 {total_primitives:,}（≥ {LARGE_PRIMITIVES_THRESHOLD:,}）"
        )
    if nets >= LARGE_NETS_THRESHOLD:
        reasons.append(f"网络总数 {nets:,}（≥ {LARGE_NETS_THRESHOLD:,}）")

    return LargeProjectAssessment(
        is_large=bool(reasons),
        estimated_grid_cells=estimated_grid_cells,
        total_primitives=total_primitives,
        copper_layers=copper_layers,
        nets=nets,
        span_mm=(span_x, span_y),
        dx_mm=resolved_dx,
        reasons_zh=tuple(reasons),
    )


def compute_performance_budget(
    ratio: float = PERFORMANCE_MODE_RATIO,
    *,
    enabled: bool = True,
) -> PerformanceBudget:
    """Compute host-calibrated CPU/RAM and solver limits with UI headroom."""
    try:
        resolved_ratio = float(ratio)
        if not math.isfinite(resolved_ratio):
            resolved_ratio = PERFORMANCE_MODE_RATIO
    except (TypeError, ValueError):
        resolved_ratio = PERFORMANCE_MODE_RATIO
    resolved_ratio = min(PERFORMANCE_MODE_RATIO, max(0.1, resolved_ratio))

    cpu_total = max(1, int(os.cpu_count() or 4))
    cpu_threads = max(1, math.floor(cpu_total * resolved_ratio))
    if cpu_total >= 4:
        cpu_threads = min(cpu_threads, max(1, cpu_total - 2))

    total_ram_mb, available_ram_mb = _detect_system_memory_mb()
    avail_after_headroom = max(0, available_ram_mb - DEFAULT_UI_RAM_HEADROOM_MB)
    avail_ratio_mb = int(available_ram_mb * resolved_ratio)
    memory_limit_mb = max(
        1024,
        min(int(total_ram_mb * resolved_ratio), avail_ratio_mb, avail_after_headroom),
    )
    usable_ram_mb = max(available_ram_mb, total_ram_mb // 2)
    max_grid_cells = min(
        8_000_000,
        max(2_500_000, int(usable_ram_mb * resolved_ratio * 400)),
    )

    return PerformanceBudget(
        enabled=bool(enabled),
        ratio=resolved_ratio,
        cpu_total_threads=cpu_total,
        cpu_threads=cpu_threads,
        total_ram_mb=total_ram_mb,
        available_ram_mb=available_ram_mb,
        memory_limit_mb=memory_limit_mb,
        max_grid_cells=max_grid_cells,
        max_ac_cells=DEFAULT_PERF_MAX_AC_CELLS,
        max_rails=None,
        max_field_crossings=DEFAULT_PERF_MAX_FIELD_CROSSINGS,
        worker_timeout_ms=DEFAULT_PERF_WORKER_TIMEOUT_MS,
        max_input_bytes=DEFAULT_PERF_MAX_INPUT_BYTES,
        max_output_bytes=DEFAULT_PERF_MAX_OUTPUT_BYTES,
    )


_CURRENT_PERFORMANCE_BUDGET: ContextVar[PerformanceBudget | None] = ContextVar(
    "eprjphys_performance_budget",
    default=None,
)


def current_performance_budget() -> PerformanceBudget | None:
    """Return the active `PerformanceBudget` for the current execution context, or None."""
    budget = _CURRENT_PERFORMANCE_BUDGET.get()
    if budget is not None and budget.enabled:
        return budget
    return None


@contextlib.contextmanager
def performance_budget_scope(
    enabled: bool,
    *,
    ratio: float = PERFORMANCE_MODE_RATIO,
) -> Iterator[PerformanceBudget | None]:
    """Activate (or explicitly clear) a thread/task-local `PerformanceBudget` scope."""
    if enabled:
        budget = compute_performance_budget(ratio=ratio, enabled=True)
        token = _CURRENT_PERFORMANCE_BUDGET.set(budget)
        try:
            yield budget
        finally:
            _CURRENT_PERFORMANCE_BUDGET.reset(token)
    else:
        token = _CURRENT_PERFORMANCE_BUDGET.set(None)
        try:
            yield None
        finally:
            _CURRENT_PERFORMANCE_BUDGET.reset(token)


__all__ = [
    "BELOW_NORMAL_PRIORITY_CLASS",
    "CREATE_NO_WINDOW",
    "DEFAULT_PERF_MAX_AC_CELLS",
    "DEFAULT_PERF_MAX_FIELD_CROSSINGS",
    "DEFAULT_PERF_MAX_INPUT_BYTES",
    "DEFAULT_PERF_MAX_OUTPUT_BYTES",
    "DEFAULT_PERF_WORKER_TIMEOUT_MS",
    "DEFAULT_UI_RAM_HEADROOM_MB",
    "LARGE_COPPER_LAYERS_THRESHOLD",
    "LARGE_GRID_CELLS_THRESHOLD",
    "LARGE_NETS_THRESHOLD",
    "LARGE_PRIMITIVES_THRESHOLD",
    "PERFORMANCE_MODE_RATIO",
    "LargeProjectAssessment",
    "PerformanceBudget",
    "assess_large_project",
    "compute_performance_budget",
    "current_performance_budget",
    "detect_system_memory_mb",
    "lower_current_process_priority",
    "performance_budget_scope",
]
