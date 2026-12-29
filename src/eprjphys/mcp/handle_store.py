"""Backward-compatible re-export shim for `eprjphys.orchestration.handle_store`."""

from __future__ import annotations

from eprjphys.orchestration.handle_store import (
    DEFAULT_EXPIRED_HISTORY_LIMIT,
    DEFAULT_HANDLE_MAX_ENTRIES,
    DEFAULT_HANDLE_TTL_SECONDS,
    HandleRecord,
    HandleStore,
    HandleStoreError,
    handle_recovery_hint,
)

__all__ = [
    "DEFAULT_EXPIRED_HISTORY_LIMIT",
    "DEFAULT_HANDLE_MAX_ENTRIES",
    "DEFAULT_HANDLE_TTL_SECONDS",
    "HandleRecord",
    "HandleStore",
    "HandleStoreError",
    "handle_recovery_hint",
]
