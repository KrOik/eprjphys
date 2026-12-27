"""Apache SVN-style lock lease mixin for `HardwareRepo` (`locks.json`)."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from eprjphys.core.file_lock import sidecar_write_lock
from eprjphys.vcs.store_errors import (
    LOCKS_SCHEMA_VERSION,
    LockConflictError,
    StaleBaseError,
    VcsError,
)
from eprjphys.vcs.store_io import (
    _atomic_write_json,
    _parse_utc,
    _scopes_conflict,
    _utc_iso,
    _utc_now,
)


class _HardwareRepoLocksMixin:
    """Exclusive lock lease management with TTL expiry and base-SHA conflict detection."""

    locks_file: Path

    def _require_initialized(self) -> None: ...
    def _normalize_target(self, target: str | Path) -> str: ...
    def _try_resolve_head(self) -> str | None: ...
    def _load_commit_by_id(self, commit_id: str) -> dict[str, Any]: ...

    def _read_locks_raw(self) -> list[dict[str, Any]]:
        if not self.locks_file.is_file():
            return []
        payload = json.loads(self.locks_file.read_text(encoding="utf-8-sig"))
        locks = payload.get("locks", [])
        return list(locks) if isinstance(locks, list) else []

    def _write_locks_raw(self, locks: list[dict[str, Any]]) -> None:
        _atomic_write_json(
            self.locks_file,
            {"schema_version": LOCKS_SCHEMA_VERSION, "locks": locks},
        )

    def _is_lock_expired(self, lock: dict[str, Any], now: datetime) -> bool:
        try:
            return _parse_utc(str(lock["expires_at_utc"])) <= now
        except (KeyError, ValueError):
            return True

    def acquire_lock(
        self,
        target: str | Path,
        owner: str,
        *,
        scope: str = "board",
        base_sha256: str | None = None,
        reason: str = "",
        ttl_seconds: int = 3600,
        force: bool = False,
    ) -> dict[str, Any]:
        """Acquire an SVN-style exclusive lease on *target* with optional base-SHA pinning."""
        self._require_initialized()
        clean_owner = owner.strip()
        if not clean_owner:
            raise VcsError("Lock owner must be non-empty.", error_code="VCS_INVALID_OWNER")
        if ttl_seconds <= 0:
            raise VcsError("ttl_seconds must be positive.", error_code="VCS_INVALID_TTL")

        norm_target = self._normalize_target(target)
        norm_scope = scope.strip() or "board"
        with sidecar_write_lock(self.locks_file):
            now = _utc_now()
            locks = self._read_locks_raw()

            remaining: list[dict[str, Any]] = []
            stolen_from: str | None = None
            for existing in locks:
                expired = self._is_lock_expired(existing, now)
                if existing.get("target") != norm_target:
                    remaining.append(existing)
                    continue
                if expired:
                    continue
                if not _scopes_conflict(str(existing.get("scope", "board")), norm_scope):
                    remaining.append(existing)
                    continue
                if existing.get("owner") != clean_owner:
                    if not force:
                        raise LockConflictError(
                            f"Target {norm_target!r} is already locked by "
                            f"{existing.get('owner')!r} "
                            f"until {existing.get('expires_at_utc')}.",
                            lock=existing,
                        )
                    stolen_from = str(existing.get("owner") or "")
                    continue
                # Same owner renewing lock on same target/scope: replace with fresh lease.

            new_lock: dict[str, Any] = {
                "lock_id": f"lock_{uuid.uuid4().hex[:16]}",
                "target": norm_target,
                "owner": clean_owner,
                "scope": norm_scope,
                "base_sha256": base_sha256,
                "reason": reason.strip(),
                "acquired_at_utc": _utc_iso(now),
                "expires_at_utc": _utc_iso(now + timedelta(seconds=int(ttl_seconds))),
                "ttl_seconds": int(ttl_seconds),
            }
            if stolen_from:
                new_lock["stolen_from"] = stolen_from

            remaining.append(new_lock)
            self._write_locks_raw(remaining)
            return dict(new_lock)

    def release_lock(
        self,
        target: str | Path,
        owner: str | None = None,
        *,
        lock_id: str | None = None,
        force: bool = False,
    ) -> dict[str, Any] | None:
        """Release a lock on *target* (or by *lock_id*). Returns released lock or `None`."""
        self._require_initialized()
        norm_target = self._normalize_target(target)
        with sidecar_write_lock(self.locks_file):
            now = _utc_now()
            locks = self._read_locks_raw()

            released: dict[str, Any] | None = None
            kept: list[dict[str, Any]] = []
            for existing in locks:
                is_target = existing.get("target") == norm_target
                is_id_match = lock_id is not None and existing.get("lock_id") == lock_id
                matched = is_id_match if lock_id is not None else is_target
                if not matched or released is not None:
                    kept.append(existing)
                    continue

                if (
                    not force
                    and not self._is_lock_expired(existing, now)
                    and owner is not None
                    and existing.get("owner") != owner.strip()
                ):
                    raise LockConflictError(
                        f"Cannot release lock held by {existing.get('owner')!r} as {owner!r} "
                        "without force=True.",
                        lock=existing,
                    )
                released = dict(existing)

            if released is not None:
                self._write_locks_raw(kept)
            return released

    def list_locks(self, include_expired: bool = False) -> list[dict[str, Any]]:
        """Return active locks (or all locks when `include_expired=True`)."""
        self._require_initialized()
        now = _utc_now()
        out: list[dict[str, Any]] = []
        for lock in self._read_locks_raw():
            expired = self._is_lock_expired(lock, now)
            if expired and not include_expired:
                continue
            item = dict(lock)
            item["expired"] = expired
            out.append(item)
        return out

    def _head_source_sha256_for_target(self, norm_target: str) -> str | None:
        head_id = self._try_resolve_head()
        if not head_id:
            return None
        commit = self._load_commit_by_id(head_id)
        if commit.get("board_relpath") == norm_target:
            return str(commit.get("source_sha256") or "") or None
        return None

    def verify_lock_for_write(
        self,
        target: str | Path,
        owner: str,
        *,
        base_sha256: str | None = None,
        lock_token: str | None = None,
        require_lock: bool = False,
    ) -> dict[str, Any] | None:
        """Verify that *owner* is permitted to write/commit *target* without lock or base drift."""
        self._require_initialized()
        clean_owner = owner.strip()
        norm_target = self._normalize_target(target)
        now = _utc_now()

        active_on_target = [
            lock
            for lock in self._read_locks_raw()
            if lock.get("target") == norm_target and not self._is_lock_expired(lock, now)
        ]

        # Any active lock held by another owner blocks write immediately.
        for lock in active_on_target:
            if lock.get("owner") != clean_owner:
                raise LockConflictError(
                    f"Write blocked: {norm_target!r} is locked by {lock.get('owner')!r} "
                    f"until {lock.get('expires_at_utc')}.",
                    lock=lock,
                )

        matched_lock: dict[str, Any] | None = None
        if lock_token is not None:
            for lock in active_on_target:
                if lock.get("lock_id") == lock_token:
                    matched_lock = lock
                    break
            if matched_lock is None:
                raise LockConflictError(
                    f"Lock token {lock_token!r} is missing, expired, or does not match "
                    f"an active lock on {norm_target!r} for {clean_owner!r}."
                )
        elif active_on_target:
            matched_lock = active_on_target[0]

        head_sha = self._head_source_sha256_for_target(norm_target)

        if matched_lock is None:
            if require_lock:
                raise LockConflictError(
                    f"Write requires an active lock lease on {norm_target!r} held by "
                    f"{clean_owner!r}."
                )
            if base_sha256 is not None and head_sha is not None and base_sha256 != head_sha:
                raise StaleBaseError(
                    f"Base SHA-256 drifted for {norm_target!r}: expected {base_sha256[:12]}, "
                    f"HEAD is {head_sha[:12]}.",
                    expected_sha256=base_sha256,
                    actual_sha256=head_sha,
                )
            return None

        lock_base = matched_lock.get("base_sha256")
        if lock_base and base_sha256 is not None and lock_base != base_sha256:
            raise StaleBaseError(
                f"Base SHA-256 mismatch against lock on {norm_target!r}: "
                f"lock expects {lock_base[:12]}, got {base_sha256[:12]}.",
                expected_sha256=lock_base,
                actual_sha256=base_sha256,
            )
        if lock_base and head_sha is not None and lock_base != head_sha:
            raise StaleBaseError(
                f"HEAD drifted since lock acquisition on {norm_target!r}: "
                f"lock base {lock_base[:12]}, HEAD is {head_sha[:12]}.",
                expected_sha256=lock_base,
                actual_sha256=head_sha,
            )
        if base_sha256 is not None and head_sha is not None and base_sha256 != head_sha:
            raise StaleBaseError(
                f"Base SHA-256 drifted from HEAD on {norm_target!r}: "
                f"expected {base_sha256[:12]}, HEAD is {head_sha[:12]}.",
                expected_sha256=base_sha256,
                actual_sha256=head_sha,
            )

        return dict(matched_lock)


__all__ = ["_HardwareRepoLocksMixin"]
