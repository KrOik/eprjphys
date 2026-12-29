"""Backward-compatible re-export shim for `eprjphys.orchestration.project_cache`."""

from __future__ import annotations

from eprjphys.orchestration.project_cache import (
    _COUNTERS,
    _KICAD,
    _MAX_DC_PORTS,
    _MAX_PORT_BYTES,
    _MAX_REPLIES,
    _MAX_REPLY_BYTES,
    _MAX_SAVED_BYTES,
    _PROJECT_FILES,
    _STATS_LOCK,
    Project,
    _count,
    _documents,
    _selector,
    _snapshot,
    _snapshot_property,
    _source_stamp,
    cache_info,
    clear_projects,
    read_project,
)

__all__ = [
    "Project",
    "cache_info",
    "clear_projects",
    "read_project",
]
