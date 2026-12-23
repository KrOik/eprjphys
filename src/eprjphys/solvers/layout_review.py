"""Immutable layout measurements and isolated copper for overlapping review passes."""

import multiprocessing as mp
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from types import SimpleNamespace

from eprjphys.core.layout_limits import LAYOUT_LIMITS, use_layout_limits
from eprjphys.core.ota_registry import get_active_ota_snapshot
from eprjphys.core.performance_mode import (
    current_performance_budget,
    lower_current_process_priority,
)

from .layout_copper import CopperAtlas
from .layout_model import LayoutAudit
from .progressive_hooks import check_solver_cancelled

_active = ContextVar("layout_measurements", default=None)


class LayoutCache:
    """Last unrounded measurements for one inspected, immutable board."""

    def __init__(self):
        self.snapshot = None

    def has_board(self, board):
        return self.snapshot is not None and self.snapshot[0] is board

    @contextmanager
    def scope(self, board):
        token = _active.set((board, self))
        try:
            yield
        finally:
            _active.reset(token)

    @staticmethod
    def current(board, intent, explicit):
        active = _active.get()
        if active is None or active[0] is not board:
            return None, None
        # Neck width, protection and decoupling limits can change which
        # routes/cuts are measured. Only pure reporting limits may be replayed.
        dependencies = tuple(
            (
                code,
                limit.enabled,
                limit.value
                if code.startswith(("LAY_DECOUPLING_", "LAY_PROTECTION_", "LAY_POUR_NECK"))
                else None,
            )
            for code, limit in LAYOUT_LIMITS.items()
        )
        return active[1], (
            repr(intent),
            get_active_ota_snapshot().sha256,
            explicit and any(not lim.enabled for lim in LAYOUT_LIMITS.values()),
            dependencies,
        )

    def replay(self, board, key):
        snapshot = self.snapshot
        if not snapshot or snapshot[0] is not board or snapshot[1] != key:
            return None
        _, _, rows, checked, skipped, loops = snapshot
        out = LayoutAudit()
        for code, measured, kw in rows:
            check_solver_cancelled()
            out.record(code, measured, **kw)
        out.checked = checked.copy()
        out.skipped = skipped.copy()
        out.loops = loops
        return deepcopy(out)

    def publish(self, board, key, audit):
        rows = audit._measurements
        del audit._measurements
        if len(rows) <= 50000 and not any(k.endswith("invalid_geometry") for k in audit.skipped):
            saved = deepcopy((rows, audit.checked, audit.skipped, audit.loops))
            check_solver_cancelled()
            self.snapshot = (board, key, *saved)


class _ReviewCopper:
    """Detached GEOS objects. A prepared polygon is never queried from two threads."""

    _pad_geom = CopperAtlas._pad_geom

    def __init__(self, ctx):
        atlas = ctx.copper
        self._pad_shapes = {}
        self.layers = atlas.layers
        self._raw_fill_area_ub = atlas._raw_fill_area_ub
        self.pool = None
        self.fills = set()
        self.pads = {}
        self.planes = {}
        self.solids = {}
        nets = ctx.rails | ctx.grounds
        for key in sorted(atlas.fills):
            check_solver_cancelled()
            if key[0] not in nets:
                continue
            plane = atlas.plane(*key)
            if plane.area < 2.0:
                continue
            self.fills.add(key)
            self.planes[key] = plane
            self.solids[key] = atlas.solid(*key)
            self.pads[key] = atlas.pads.get(key, ())

    def get_pool(self):
        return self.pool

    def plane(self, net, layer):
        return self.planes[net, layer]

    def solid(self, net, layer):
        return self.solids[net, layer]


def _worker_main(pipe):
    from .layout_necks import check_necks, check_spokes

    lower_current_process_priority()
    with pipe:
        ctx, limits, workers = pipe.recv()
        with use_layout_limits(limits), ThreadPoolExecutor(max_workers=workers) as pool:
            ctx.copper.pool = pool
            for check in (check_necks, check_spokes):
                check(ctx)
        pipe.send(ctx.audit)


@contextmanager
def review_worker(enabled):
    """One short-lived process. Import while protection prepares its copper."""
    process = pipe = None
    if (
        enabled
        and not mp.current_process().daemon
        and not str(getattr(sys.modules.get("__main__"), "__file__", "")).startswith("<")
    ):
        ctx = mp.get_context("spawn")
        pipe, child = ctx.Pipe()
        process = ctx.Process(target=_worker_main, args=(child,), daemon=True)
        try:
            process.start()
        except (OSError, RuntimeError):
            pipe.close()
            pipe = process = None
        finally:
            child.close()
    try:
        yield pipe
    finally:
        if pipe is not None:
            pipe.close()
            if process.is_alive():
                process.kill()
            process.join()
            process.close()


def dispatch_review(pipe, ctx, workers):
    # The pipe snapshots just the referenced layers. GEOS prepared state and
    # the routing graph belong exclusively to the caller.
    review = SimpleNamespace(
        rails=ctx.rails,
        grounds=ctx.grounds,
        pads=ctx.pads,
        intent=ctx.intent,
        parts={ref: SimpleNamespace(kind=p.kind) for ref, p in ctx.parts.items()},
        copper=_ReviewCopper(ctx),
        audit=LayoutAudit(),
    )
    if hasattr(ctx.audit, "_measurements"):
        review.audit._measurements = []
    pipe.send((review, dict(LAYOUT_LIMITS.items()), workers))


def receive_review(pipe):
    budget = current_performance_budget()
    deadline = time.monotonic() + (budget.worker_timeout_ms / 1000 if budget else 180)
    while not pipe.poll(0.05):
        check_solver_cancelled()
        if time.monotonic() >= deadline:
            raise TimeoutError("Copper review worker did not respond")
    return pipe.recv()


def merge_review(target, report):
    target.findings.extend(report.findings)
    target.checked.update(report.checked)
    target.skipped.update(report.skipped)
    target.loops.extend(report.loops)
    if hasattr(target, "_measurements"):
        target._measurements.extend(report._measurements)
