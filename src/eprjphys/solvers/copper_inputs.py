"""Exact raw copper shared between mounting and layout on a single board."""

from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock

import shapely as sh

_active = ContextVar("study_copper_inputs", default=None)


class CopperInputs:
    """Keep only validated, unmodified polygons, never a solver's repaired or clipped solid."""

    def __init__(self):
        self._shapes = {}
        self._bytes = 0
        self._lock = Lock()

    @contextmanager
    def scope(self, board):
        token = _active.set((board, self))
        try:
            yield
        finally:
            _active.reset(token)

    @staticmethod
    def current(board):
        slot = _active.get()
        return slot[1] if slot and slot[0] is board else None

    def polygon(self, item, fallback):
        # Keep the source alive to prevent id reuse. WKB also isolates GEOS
        # preparation state if both solvers run simultaneously.
        key = id(item)
        with self._lock:
            cached = self._shapes.get(key)
        if cached:
            return sh.from_wkb(cached[1])
        if len(item.exterior_mm) < 3 or any(len(h) < 3 for h in item.holes_mm):
            return fallback(item)
        raw = sh.Polygon(item.exterior_mm, item.holes_mm)
        if raw.is_empty or not raw.is_valid:
            return fallback(item)
        data = sh.to_wkb(raw)
        with self._lock:
            if key not in self._shapes and self._bytes + len(data) <= 16 * 1024**2:
                self._shapes[key] = (item, data)
                self._bytes += len(data)
        return raw
