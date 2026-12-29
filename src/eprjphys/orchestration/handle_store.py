"""Thread-safe HandleStore mapping composite IDs/tuples to short opaque handles.

Issues short ``c_<10hex>`` / ``p_<10hex>`` handles with bounded FIFO capacity,
TTL expiration, composite deduplication, fingerprint & field conflict checks,
and actionable error codes (``HANDLE_NOT_FOUND``, ``HANDLE_EXPIRED``,
``HANDLE_CONFLICT``) so LLMs never hallucinate or transcribe verbose UUID tuples.
"""

from __future__ import annotations

import copy
import json
import re
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from eprjphys.core.vault_crypto import vault_key_fingerprint
from eprjphys.orchestration.session_scope import current_session_id

_OwnerKey = tuple[str, str]


def _current_owner() -> _OwnerKey:
    return (vault_key_fingerprint(), current_session_id())

DEFAULT_HANDLE_MAX_ENTRIES: int = 512
DEFAULT_HANDLE_TTL_SECONDS: float = 1800.0
DEFAULT_EXPIRED_HISTORY_LIMIT: int = 1024

_PREFIX_RE = re.compile(r"^[a-z][a-z0-9]{0,7}$")
_HANDLE_RE = re.compile(r"^[a-z][a-z0-9]{0,7}_[0-9a-f]{10}$")


def handle_recovery_hint(handle: str | None, reason: str | None = None) -> str:
    """Recovery only. Never guess a replacement board or replay an edit."""
    if reason == "route_dispatched":
        return "Do not replay this routing batch. Read back and verify the target PCB."
    if handle and handle.startswith("c_"):
        return (
            "Use eprjphys_board_validate with the original board_path or "
            "eprjphys_workbench_sync with the original target_client_id and target_document_uuid. "
            "Verify the board and use the returned board_ref."
        )
    if handle and handle.startswith("p_"):
        return (
            "Verify the original board and current copper before regenerating patch_refs with "
            "the original preview tool (eprjphys_patch_propose with dry_run=true, "
            "eprjphys_patch_plan_route or eprjphys_patch_plan_length_match). "
            "Review the new patches. Do not replay writes."
        )
    return ""


class HandleStoreError(ValueError):
    """Actionable error raised on handle lookup, expiry, or fingerprint conflict."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        handle: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.handle = handle
        self.executed = False
        self.details = copy.deepcopy(details) if details is not None else {}

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ok": False,
            "error_code": self.code,
            "error": self.message,
            "executed": False,
        }
        if self.handle is not None:
            out["handle"] = self.handle
        if self.details:
            out["details"] = copy.deepcopy(self.details)
        return out


@dataclass(frozen=True, slots=True)
class HandleRecord:
    """Resolved immutable snapshot of a registered handle."""

    handle: str
    prefix: str
    key: Any
    payload: dict[str, Any]
    fingerprint: str | None
    created_at: float
    expires_at: float
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class _HandleEntry:
    handle: str
    prefix: str
    canonical_key: tuple[_OwnerKey, str]
    raw_key: Any
    payload: dict[str, Any]
    fingerprint: str | None
    created_at: float
    expires_at: float
    metadata: dict[str, Any]


def _canonicalize_key(prefix: str, key: Any) -> str:
    try:
        serialized = json.dumps(key, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    except TypeError as exc:
        raise TypeError(f"Handle composite key must be JSON-serializable: {exc}") from exc
    return f"{prefix}:{serialized}"


class HandleStore:
    """Thread-safe bounded store issuing short ``<prefix>_<10hex>`` opaque handles."""

    def __init__(
        self,
        *,
        max_entries: int = DEFAULT_HANDLE_MAX_ENTRIES,
        ttl_seconds: float = DEFAULT_HANDLE_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        expired_history_limit: int = DEFAULT_EXPIRED_HISTORY_LIMIT,
    ) -> None:
        if max_entries <= 0:
            raise ValueError("max_entries must be positive.")
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive.")

        self._max_entries = int(max_entries)
        self._ttl_seconds = float(ttl_seconds)
        self._clock = clock
        self._expired_history_limit = max(1, int(expired_history_limit))

        self._lock = threading.RLock()
        self._by_handle: OrderedDict[str, _HandleEntry] = OrderedDict()
        self._by_canonical: dict[tuple[_OwnerKey, str], str] = {}
        self._expired_handles: OrderedDict[str, tuple[_OwnerKey, str]] = OrderedDict()

    def register(
        self,
        key: Any,
        *,
        prefix: str = "c",
        payload: Mapping[str, Any] | None = None,
        fingerprint: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> str:
        """Register a composite key and return a short ``<prefix>_<10hex>`` handle.

        Re-registering the same ``(prefix, key)`` while unexpired deduplicates
        and returns the existing handle (unless ``fingerprint`` conflicts, in
        which case ``HANDLE_CONFLICT`` is raised).
        """
        if not isinstance(prefix, str) or not _PREFIX_RE.match(prefix):
            raise ValueError(f"Handle prefix must match {_PREFIX_RE.pattern!r}, got {prefix!r}.")
        # Share the capacity bound across vaults/sessions, never the deduplication identity.
        canonical = (_current_owner(), _canonicalize_key(prefix, key))
        payload_dict = copy.deepcopy(dict(payload)) if payload is not None else {}
        meta_dict = copy.deepcopy(dict(metadata)) if metadata is not None else {}

        with self._lock:
            now = float(self._clock())
            self._purge_expired_locked(now)

            existing_handle = self._by_canonical.get(canonical)
            if existing_handle is not None and existing_handle in self._by_handle:
                entry = self._by_handle[existing_handle]
                if (
                    fingerprint is not None
                    and entry.fingerprint is not None
                    and entry.fingerprint != fingerprint
                ):
                    raise HandleStoreError(
                        "HANDLE_CONFLICT",
                        (
                            f"Handle '{existing_handle}' already registered with a different "
                            "fingerprint."
                        ),
                        handle=existing_handle,
                        details={
                            "expected_fingerprint": entry.fingerprint,
                            "provided_fingerprint": fingerprint,
                        },
                    )
                if fingerprint is not None:
                    entry.fingerprint = fingerprint
                if payload_dict:
                    entry.payload.update(payload_dict)
                if meta_dict:
                    entry.metadata.update(meta_dict)
                entry.expires_at = now + self._ttl_seconds
                self._by_handle.move_to_end(existing_handle)
                return existing_handle

            while len(self._by_handle) >= self._max_entries:
                _, evicted_entry = self._by_handle.popitem(last=False)
                self._by_canonical.pop(evicted_entry.canonical_key, None)
                self._record_expired_locked(evicted_entry, reason="evicted")

            handle = self._generate_handle_locked(prefix)
            entry = _HandleEntry(
                handle=handle,
                prefix=prefix,
                canonical_key=canonical,
                raw_key=copy.deepcopy(key),
                payload=payload_dict,
                fingerprint=fingerprint,
                created_at=now,
                expires_at=now + self._ttl_seconds,
                metadata=meta_dict,
            )
            self._by_handle[handle] = entry
            self._by_canonical[canonical] = handle
            self._expired_handles.pop(handle, None)
            return handle

    def resolve(
        self,
        handle: str,
        *,
        expected_prefix: str | None = None,
        expected_fingerprint: str | None = None,
        expected_fields: Mapping[str, Any] | None = None,
    ) -> HandleRecord:
        """Resolve a handle with expiry, prefix, fingerprint, and field conflict checks."""
        if not isinstance(handle, str) or not handle.strip() or not _HANDLE_RE.match(handle):
            raise HandleStoreError(
                "HANDLE_NOT_FOUND",
                (
                    f"Invalid or unknown handle {handle!r}. "
                    "Re-query the source list to get a fresh handle."
                ),
                handle=handle if isinstance(handle, str) else None,
            )

        with self._lock:
            now = float(self._clock())
            self._purge_expired_locked(now)

            owner = _current_owner()
            entry = self._by_handle.get(handle)
            if entry is None or entry.canonical_key[0] != owner:
                expired = self._expired_handles.get(handle)
                if expired is not None and expired[0] == owner:
                    reason = expired[1]
                    raise HandleStoreError(
                        "HANDLE_EXPIRED",
                        (
                            f"Handle '{handle}' has expired ({reason}). "
                            + (handle_recovery_hint(handle, reason) or "Re-run the listing tool.")
                        ),
                        handle=handle,
                        details={"reason": reason},
                    )
                raise HandleStoreError(
                    "HANDLE_NOT_FOUND",
                    (
                        f"Handle '{handle}' was never registered. "
                        + (
                            handle_recovery_hint(handle)
                            or "Use a handle returned by a prior tool call."
                        )
                    ),
                    handle=handle,
                )

            if expected_prefix is not None and entry.prefix != expected_prefix:
                raise HandleStoreError(
                    "HANDLE_CONFLICT",
                    (
                        f"Handle '{handle}' has prefix '{entry.prefix}', "
                        f"expected '{expected_prefix}'."
                    ),
                    handle=handle,
                    details={"expected_prefix": expected_prefix, "actual_prefix": entry.prefix},
                )

            if expected_fingerprint is not None and entry.fingerprint != expected_fingerprint:
                raise HandleStoreError(
                    "HANDLE_CONFLICT",
                    (
                        f"Fingerprint mismatch for handle '{handle}': board/target state changed "
                        "since handle was issued."
                    ),
                    handle=handle,
                    details={
                        "expected_fingerprint": expected_fingerprint,
                        "actual_fingerprint": entry.fingerprint,
                    },
                )

            if expected_fields:
                mismatches: dict[str, dict[str, Any]] = {}
                for field_name, provided_val in expected_fields.items():
                    if provided_val is None:
                        continue
                    if field_name in entry.payload and entry.payload[field_name] != provided_val:
                        mismatches[field_name] = {
                            "handle_value": entry.payload[field_name],
                            "provided_value": provided_val,
                        }
                if mismatches:
                    raise HandleStoreError(
                        "HANDLE_CONFLICT",
                        (
                            f"Explicit arguments conflict with handle '{handle}' "
                            f"for fields: {sorted(mismatches.keys())}."
                        ),
                        handle=handle,
                        details={"mismatches": mismatches},
                    )

            return HandleRecord(
                handle=entry.handle,
                prefix=entry.prefix,
                key=copy.deepcopy(entry.raw_key),
                payload=copy.deepcopy(entry.payload),
                fingerprint=entry.fingerprint,
                created_at=entry.created_at,
                expires_at=entry.expires_at,
                metadata=copy.deepcopy(entry.metadata),
            )

    def expand(
        self,
        arguments: Mapping[str, Any],
        *,
        handle_field: str = "handle",
        expected_prefix: str | None = None,
        fingerprint_field: str | None = None,
    ) -> dict[str, Any]:
        """Validate and expand a handle field into a copied tool-arguments dict.

        Checks for conflicts against any explicit fields already present in
        ``arguments`` (raising ``HANDLE_CONFLICT`` before dispatch), removes
        ``handle_field``, and injects all payload fields from the handle.
        """
        out = copy.deepcopy(dict(arguments))
        raw_handle = out.get(handle_field)
        if raw_handle is None:
            return out
        if not isinstance(raw_handle, str) or not raw_handle.strip():
            raise HandleStoreError(
                "HANDLE_NOT_FOUND",
                f"Argument '{handle_field}' must be a non-empty handle string.",
            )

        expected_fp = (
            str(out[fingerprint_field])
            if fingerprint_field is not None and out.get(fingerprint_field) is not None
            else None
        )
        explicit_fields = {k: v for k, v in out.items() if k != handle_field and v is not None}
        record = self.resolve(
            raw_handle,
            expected_prefix=expected_prefix,
            expected_fingerprint=expected_fp,
            expected_fields=explicit_fields,
        )
        out.pop(handle_field, None)
        for key, val in record.payload.items():
            out[key] = copy.deepcopy(val)
        return out

    def invalidate(self, handle: str, *, reason: str = "invalidated") -> bool:
        """Invalidate an active handle and mark it as expired."""
        with self._lock:
            entry = self._by_handle.get(handle)
            if entry is None or entry.canonical_key[0] != _current_owner():
                return False
            del self._by_handle[handle]
            self._by_canonical.pop(entry.canonical_key, None)
            self._record_expired_locked(entry, reason=reason)
            return True

    def clear(self) -> None:
        with self._lock:
            owner = _current_owner()
            for key, handle in list(self._by_canonical.items()):
                if key[0] == owner:
                    del self._by_handle[handle]
                    del self._by_canonical[key]
            for handle, (entry_owner, _) in list(self._expired_handles.items()):
                if entry_owner == owner:
                    del self._expired_handles[handle]

    def stats(self) -> dict[str, Any]:
        with self._lock:
            self._purge_expired_locked(float(self._clock()))
            owner = _current_owner()
            return {
                "entries": sum(entry_owner == owner for entry_owner, _ in self._by_canonical),
                "max_entries": self._max_entries,
                "ttl_seconds": self._ttl_seconds,
                "expired_tracked": sum(
                    entry_owner == owner for entry_owner, _ in self._expired_handles.values()
                ),
            }

    def __len__(self) -> int:
        with self._lock:
            self._purge_expired_locked(float(self._clock()))
            owner = _current_owner()
            return sum(entry_owner == owner for entry_owner, _ in self._by_canonical)

    def _generate_handle_locked(self, prefix: str) -> str:
        while True:
            candidate = f"{prefix}_{secrets.token_hex(5)}"
            if candidate not in self._by_handle and candidate not in self._expired_handles:
                return candidate

    def _record_expired_locked(self, entry: _HandleEntry, *, reason: str) -> None:
        handle = entry.handle
        self._expired_handles[handle] = (entry.canonical_key[0], reason)
        self._expired_handles.move_to_end(handle)
        while len(self._expired_handles) > self._expired_history_limit:
            self._expired_handles.popitem(last=False)

    def _purge_expired_locked(self, now: float) -> None:
        expired = [h for h, entry in self._by_handle.items() if now >= entry.expires_at]
        for handle in expired:
            entry = self._by_handle.pop(handle)
            self._by_canonical.pop(entry.canonical_key, None)
            self._record_expired_locked(entry, reason="ttl")


__all__ = [
    "DEFAULT_EXPIRED_HISTORY_LIMIT",
    "DEFAULT_HANDLE_MAX_ENTRIES",
    "DEFAULT_HANDLE_TTL_SECONDS",
    "HandleRecord",
    "HandleStore",
    "HandleStoreError",
]
