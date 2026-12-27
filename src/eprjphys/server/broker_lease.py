"""Thread-safe multi-page lease manager and fencing coordinator for EDA windows.

Provides deterministic active/standby election, monotonic ``lease_term`` fencing,
strict multi-page routing (never guessing the active window when multiple EDA
pages are connected), heartbeat/pong TTL eviction that skips peers with pending
or uncertain requests, and per-request routing context propagation.
"""

from __future__ import annotations

import contextvars
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Literal

PeerRole = Literal["active", "standby"]

DEFAULT_CLIENT_TTL_SECONDS: float = 120.0
# The UI polls every 1.8 s. A suspended tab can retain its lease for late
# completions without being treated as an available workbench.
PANEL_FRESH_SECONDS = 15.0
BACKGROUND_ACTIONS = frozenset(("current", "mirror", "native"))
_READ_ACTIONS = BACKGROUND_ACTIONS | {"thresholds", "focus", "zoom"}


@dataclass(frozen=True, slots=True)
class RoutingTarget:
    """Explicit per-call target routing metadata bound via ``ContextVar``."""

    target_client_id: str | None = None
    target_document_uuid: str | None = None


_CURRENT_ROUTING_TARGET: contextvars.ContextVar[RoutingTarget | None] = (
    contextvars.ContextVar("eprjphys_routing_target", default=None)
)


def get_current_routing_target() -> RoutingTarget | None:
    """Return the per-call ``RoutingTarget`` bound in the current context."""
    return _CURRENT_ROUTING_TARGET.get()


@contextmanager
def routing_context(
    *,
    target_client_id: str | None = None,
    target_document_uuid: str | None = None,
) -> Iterator[RoutingTarget]:
    """Bind per-call routing targets for the duration of the context block."""
    target = RoutingTarget(
        target_client_id=_normalize_optional_str(target_client_id),
        target_document_uuid=_normalize_optional_str(target_document_uuid),
    )
    token = _CURRENT_ROUTING_TARGET.set(target)
    try:
        yield target
    finally:
        _CURRENT_ROUTING_TARGET.reset(token)


def _normalize_optional_str(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = str(value).strip()
    return stripped if stripped else None


class LeaseRoutingError(RuntimeError):
    """Actionable error raised when multi-page routing or lease checks refuse dispatch."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retry_safe: bool = True,
        details: dict[str, Any] | None = None,
        status: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_safe = retry_safe
        self.details = dict(details) if details is not None else {}
        self.status = dict(status) if status is not None else None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": False,
            "error_code": self.code,
            "error": self.message,
            "retry_safe": self.retry_safe,
        }
        if self.details:
            payload["details"] = dict(self.details)
        if self.status is not None:
            payload["broker_status"] = dict(self.status)
        return payload


@dataclass(slots=True)
class PeerRecord:
    """Live state of one connected EDA page window."""

    client_id: str
    connected_at: float
    last_seen_at: float
    last_pong_at: float | None = None
    role: PeerRole = "standby"
    is_ready: bool = True
    document_uuid: str | None = None
    document_type: str | None = None
    build_stamp: str | None = None
    bridge_version: str | None = None
    uncertain_request_id: str | None = None
    background_job: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def last_activity_at(self) -> float:
        pong_or_conn = (
            self.last_pong_at if self.last_pong_at is not None else self.connected_at
        )
        return max(self.last_seen_at, pong_or_conn)

    def to_dict(self) -> dict[str, Any]:
        return {
            "client_id": self.client_id,
            "role": self.role,
            "is_ready": self.is_ready,
            "document_uuid": self.document_uuid,
            "document_type": self.document_type,
            "build_stamp": self.build_stamp,
            "bridge_version": self.bridge_version,
            "connected_at": self.connected_at,
            "last_seen_at": self.last_seen_at,
            "last_pong_at": self.last_pong_at,
            "uncertain_request_id": self.uncertain_request_id,
            "background_job": self.background_job,
        }


@dataclass(frozen=True, slots=True)
class RoleBroadcast:
    """Role assignment snapshot emitted whenever election or promotion occurs."""

    lease_term: int
    active_client_id: str | None
    reason: str
    roles: dict[str, PeerRole]


@dataclass(frozen=True, slots=True)
class PendingLeaseRequest:
    """In-flight request pinned to a specific ``(client_id, lease_term)`` fence."""

    request_id: str
    client_id: str
    lease_term: int
    document_uuid: str | None
    started_at: float


@dataclass(frozen=True, slots=True)
class LeaseDispatch:
    """Result of acquiring a fenced lease slot for a request."""

    request_id: str
    client_id: str
    lease_term: int
    role: PeerRole
    document_uuid: str | None
    promoted: bool


@dataclass(frozen=True, slots=True)
class CompletionOutcome:
    """Outcome of a fenced task completion attempt."""

    accepted: bool
    request_id: str
    client_id: str
    lease_term: int
    reason: str
    cleared_uncertain: bool = False
    result: Any = None


class BrokerLeaseManager:
    """Thread-safe active/standby lease and strict multi-page routing coordinator."""

    def __init__(
        self,
        *,
        ttl_seconds: float = DEFAULT_CLIENT_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        on_role_change: Callable[[RoleBroadcast], None] | None = None,
    ) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive.")
        self._ttl_seconds = float(ttl_seconds)
        self._clock = clock
        self._on_role_change = on_role_change

        self._lock = threading.RLock()
        self._peers: dict[str, PeerRecord] = {}
        self._active_client_id: str | None = None
        self._lease_term: int = 0
        self._pending: dict[str, PendingLeaseRequest] = {}
        self._pending_by_client: dict[str, set[str]] = {}
        self._uncertain_terms: dict[str, tuple[str, int]] = {}

    @property
    def lease_term(self) -> int:
        with self._lock:
            return self._lease_term

    @property
    def active_client_id(self) -> str | None:
        with self._lock:
            return self._active_client_id

    @property
    def ttl_seconds(self) -> float:
        return self._ttl_seconds

    def register_peer(
        self,
        client_id: str,
        *,
        document_uuid: str | None = None,
        document_type: str | None = None,
        is_ready: bool = True,
        build_stamp: str | None = None,
        bridge_version: str | None = None,
        connected_at: float | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> tuple[PeerRecord, RoleBroadcast | None]:
        """Register or reconnect a peer window; never kicks existing standby peers."""
        cid = _normalize_optional_str(client_id)
        if cid is None:
            raise ValueError("client_id must be a non-empty string.")

        now = float(self._clock() if connected_at is None else connected_at)
        broadcast: RoleBroadcast | None = None

        with self._lock:
            existing = self._peers.get(cid)
            if existing is not None:
                existing.last_seen_at = now
                if document_uuid is not None:
                    existing.document_uuid = _normalize_optional_str(document_uuid)
                if document_type is not None:
                    existing.document_type = _normalize_optional_str(document_type)
                existing.is_ready = bool(is_ready)
                if build_stamp is not None:
                    existing.build_stamp = build_stamp
                if bridge_version is not None:
                    existing.bridge_version = bridge_version
                if metadata:
                    existing.metadata.update(metadata)
                peer = existing
            else:
                peer = PeerRecord(
                    client_id=cid,
                    connected_at=now,
                    last_seen_at=now,
                    last_pong_at=now,
                    role="standby",
                    is_ready=bool(is_ready),
                    document_uuid=_normalize_optional_str(document_uuid),
                    document_type=_normalize_optional_str(document_type),
                    build_stamp=build_stamp,
                    bridge_version=bridge_version,
                    metadata=dict(metadata) if metadata else {},
                )
                self._peers[cid] = peer

            if self._active_client_id is None or self._active_client_id not in self._peers:
                broadcast = self._elect_active_locked(reason="peer_registered")

        if broadcast is not None and self._on_role_change is not None:
            self._on_role_change(broadcast)
        return peer, broadcast

    def update_peer_context(
        self,
        client_id: str,
        *,
        document_uuid: str | None = None,
        document_type: str | None = None,
        is_ready: bool | None = None,
        background_job: str | None = None,
        clear_background_job: bool = False,
        now: float | None = None,
    ) -> PeerRecord:
        """Update document context / readiness for a connected peer."""
        ts = float(self._clock() if now is None else now)
        with self._lock:
            peer = self._peers.get(client_id)
            if peer is None:
                raise LeaseRoutingError(
                    "TARGET_CLIENT_NOT_FOUND",
                    f"Peer '{client_id}' is not connected.",
                    status=self._status_locked(),
                )
            peer.last_seen_at = ts
            if document_uuid is not None:
                peer.document_uuid = _normalize_optional_str(document_uuid)
            if document_type is not None:
                peer.document_type = _normalize_optional_str(document_type)
            if is_ready is not None:
                peer.is_ready = bool(is_ready)
            if clear_background_job:
                peer.background_job = None
            elif background_job is not None:
                peer.background_job = _normalize_optional_str(background_job)
            return peer

    def heartbeat(
        self,
        client_id: str,
        *,
        now: float | None = None,
        document_uuid: str | None = None,
        document_type: str | None = None,
        is_ready: bool | None = None,
    ) -> PeerRecord:
        """Record a heartbeat from a peer, refreshing its liveness timestamp."""
        ts = float(self._clock() if now is None else now)
        with self._lock:
            peer = self._peers.get(client_id)
            if peer is None:
                raise LeaseRoutingError(
                    "TARGET_CLIENT_NOT_FOUND",
                    f"Peer '{client_id}' is not connected.",
                    status=self._status_locked(),
                )
            peer.last_seen_at = ts
            if document_uuid is not None:
                peer.document_uuid = _normalize_optional_str(document_uuid)
            if document_type is not None:
                peer.document_type = _normalize_optional_str(document_type)
            if is_ready is not None:
                peer.is_ready = bool(is_ready)
            return peer

    def record_pong(self, client_id: str, *, now: float | None = None) -> PeerRecord:
        """Record a transport pong frame for a peer."""
        ts = float(self._clock() if now is None else now)
        with self._lock:
            peer = self._peers.get(client_id)
            if peer is None:
                raise LeaseRoutingError(
                    "TARGET_CLIENT_NOT_FOUND",
                    f"Peer '{client_id}' is not connected.",
                    status=self._status_locked(),
                )
            peer.last_pong_at = ts
            return peer

    def disconnect_peer(
        self,
        client_id: str,
        *,
        reason: str = "peer_disconnected",
    ) -> tuple[list[PendingLeaseRequest], RoleBroadcast | None]:
        """Remove a peer, cancel its pending requests, and re-elect if it was active."""
        cancelled: list[PendingLeaseRequest] = []
        broadcast: RoleBroadcast | None = None

        with self._lock:
            peer = self._peers.pop(client_id, None)
            if peer is None:
                return [], None

            pending_ids = self._pending_by_client.pop(client_id, None)
            if pending_ids:
                for req_id in pending_ids:
                    req = self._pending.pop(req_id, None)
                    if req is not None:
                        cancelled.append(req)

            if peer.uncertain_request_id is not None:
                for rid, (owner, _) in tuple(self._uncertain_terms.items()):
                    if owner == client_id:
                        del self._uncertain_terms[rid]

            if self._active_client_id == client_id:
                self._active_client_id = None
                broadcast = self._elect_active_locked(reason=reason)

        if broadcast is not None and self._on_role_change is not None:
            self._on_role_change(broadcast)
        return cancelled, broadcast

    def evict_expired(self, *, now: float | None = None) -> list[str]:
        """Evict idle peers past TTL, skipping peers with pending or uncertain requests."""
        ts = float(self._clock() if now is None else now)
        evicted: list[str] = []
        broadcast: RoleBroadcast | None = None

        with self._lock:
            candidates = list(self._peers.values())
            for peer in candidates:
                if ts - peer.last_activity_at() <= self._ttl_seconds:
                    continue
                if (
                    self._has_pending_locked(peer.client_id)
                    or peer.uncertain_request_id is not None
                ):
                    continue
                self._peers.pop(peer.client_id, None)
                evicted.append(peer.client_id)

            if evicted and (
                self._active_client_id is None or self._active_client_id not in self._peers
            ):
                self._active_client_id = None
                broadcast = self._elect_active_locked(reason="ttl_eviction")

        if broadcast is not None and self._on_role_change is not None:
            self._on_role_change(broadcast)
        return evicted

    def promote_peer(
        self,
        client_id: str,
        *,
        reason: str = "explicit_target_promotion",
    ) -> RoleBroadcast:
        """Explicitly promote a connected peer to active, bumping ``lease_term``."""
        with self._lock:
            if client_id not in self._peers:
                raise LeaseRoutingError(
                    "TARGET_CLIENT_NOT_FOUND",
                    f"Cannot promote unknown peer '{client_id}'.",
                    status=self._status_locked(),
                )
            broadcast = self._assign_active_locked(client_id, reason=reason)

        if self._on_role_change is not None:
            self._on_role_change(broadcast)
        return broadcast

    def _panel_target_locked(
        self,
        rows: list[dict[str, Any]],
        action: str,
        client: str | None,
        document: str | None,
    ) -> tuple[str | None, str | None]:
        """Narrow a vault-scoped mailbox snapshot without changing generic lease routing."""
        panels = {
            row["client_id"]: row for row in rows
            if row["client_id"] in self._peers
        }
        if client and client not in panels:
            raise LeaseRoutingError(
                "TARGET_CLIENT_NOT_FOUND",
                "Selected client has no workbench in this vault. Refresh workbench peers.",
            )
        if not panels:
            raise LeaseRoutingError(
                "BRIDGE_OFFLINE",
                "Open EprjPhys on the target PCB and connect to the local engine.",
            )
        now = self._clock()
        ready = [
            self._peers[cid] for cid, row in panels.items()
            if (not client or cid == client)
            and row.get("project_uuid") and row.get("document_uuid")
            and row["document_uuid"] == self._peers[cid].document_uuid
            and self._peers[cid].is_ready
            and now - self._peers[cid].last_activity_at() <= PANEL_FRESH_SECONDS
        ]
        if not ready:
            raise LeaseRoutingError(
                "TARGET_NOT_READY",
                "No recent panel heartbeat. Reactivate the PCB tab and refresh workbench peers.",
            )
        if document:
            ready = [peer for peer in ready if peer.document_uuid == document]
            if not ready:
                raise LeaseRoutingError(
                    "TARGET_DOCUMENT_MISMATCH",
                    "No ready panel matches the requested document. Refresh workbench peers.",
                )
        foreground = [p for p in ready if not p.metadata.get("background")]
        if not foreground and action not in BACKGROUND_ACTIONS:
            raise LeaseRoutingError(
                "PANEL_REQUIRED",
                f"'{action}' requires the visible EprjPhys workbench. Open it on the target "
                "PCB and connect to the local engine. Background hosts only support "
                "current, sync and DRC.",
                details={"action": action, "supported_actions": sorted(BACKGROUND_ACTIONS)},
            )
        if client:
            return client, document
        # A host and its UI can overlap briefly. Prefer the UI only on the same
        # board. Never infer a write target by dropping stale/suspended tabs.
        candidates = foreground or ready
        boards = {
            (panels[p.client_id]["project_uuid"], p.document_uuid) for p in ready
        }
        if (
            len(candidates) == 1 and len(boards) == 1
            and (action in _READ_ACTIONS or len(panels) == len(ready))
        ):
            peer = candidates[0]
            return peer.client_id, peer.document_uuid
        raise LeaseRoutingError(
            "TARGET_CLIENT_REQUIRED",
            "Multiple PCB sessions may match. Refresh workbench peers and specify both "
            "target_client_id and target_document_uuid.",
            details={"online_clients": sorted(panels)},
        )

    def _resolve_target_locked(
        self,
        *,
        eff_client_id: str | None,
        eff_doc_uuid: str | None,
        require_ready: bool = True,
        promote_if_standby: bool = True,
        panel_rows: list[dict[str, Any]] | None = None,
        panel_action: str = "current",
    ) -> tuple[PeerRecord, int, bool, RoleBroadcast | None]:
        promoted = False
        broadcast: RoleBroadcast | None = None

        peer_count = len(self._peers)
        if peer_count == 0:
            raise LeaseRoutingError(
                "BRIDGE_OFFLINE",
                "No EDA page is currently connected to the broker.",
                status=self._status_locked(),
            )

        if panel_rows is not None:
            eff_client_id, eff_doc_uuid = self._panel_target_locked(
                panel_rows, panel_action, eff_client_id, eff_doc_uuid
            )

        if peer_count > 1:
            if eff_client_id is None:
                raise LeaseRoutingError(
                    "TARGET_CLIENT_REQUIRED",
                    (
                        f"{peer_count} EDA pages are online. Never guess the active window: "
                        "specify both target_client_id and target_document_uuid."
                    ),
                    details={
                        "online_clients": sorted(self._peers.keys()),
                        "missing_fields": (
                            ["target_client_id", "target_document_uuid"]
                            if eff_doc_uuid is None
                            else ["target_client_id"]
                        ),
                    },
                    status=self._status_locked(),
                )
            peer = self._peers.get(eff_client_id)
            if peer is None:
                raise LeaseRoutingError(
                    "TARGET_CLIENT_NOT_FOUND",
                    (
                        f"Target client '{eff_client_id}' is not connected. "
                        f"Online clients: {sorted(self._peers.keys())}."
                    ),
                    details={
                        "target_client_id": eff_client_id,
                        "online_clients": sorted(self._peers.keys()),
                    },
                    status=self._status_locked(),
                )
            if eff_doc_uuid is None:
                raise LeaseRoutingError(
                    "TARGET_CLIENT_REQUIRED",
                    (
                        f"{peer_count} EDA pages are online. Explicit target_document_uuid "
                        f"is required alongside target_client_id='{eff_client_id}'."
                    ),
                    details={
                        "target_client_id": eff_client_id,
                        "missing_fields": ["target_document_uuid"],
                        "peer_document_uuid": peer.document_uuid,
                    },
                    status=self._status_locked(),
                )
        else:
            if eff_client_id is not None:
                peer = self._peers.get(eff_client_id)
                if peer is None:
                    raise LeaseRoutingError(
                        "TARGET_CLIENT_NOT_FOUND",
                        (
                            f"Target client '{eff_client_id}' is not connected. "
                            f"Online clients: {sorted(self._peers.keys())}."
                        ),
                        details={
                            "target_client_id": eff_client_id,
                            "online_clients": sorted(self._peers.keys()),
                        },
                        status=self._status_locked(),
                    )
            else:
                if self._active_client_id is None or self._active_client_id not in self._peers:
                    broadcast = self._elect_active_locked(reason="route_recovery")
                assert self._active_client_id is not None
                peer = self._peers[self._active_client_id]

        if require_ready and not peer.is_ready:
            raise LeaseRoutingError(
                "TARGET_NOT_READY",
                f"Peer '{peer.client_id}' has not completed readiness handshake.",
                details={"client_id": peer.client_id},
                status=self._status_locked(),
            )

        if peer.uncertain_request_id is not None:
            raise LeaseRoutingError(
                "EXECUTION_UNCERTAIN",
                (
                    f"Peer '{peer.client_id}' is quarantined due to uncertain request "
                    f"'{peer.uncertain_request_id}'. Wait for late completion or reconcile."
                ),
                retry_safe=False,
                details={
                    "client_id": peer.client_id,
                    "uncertain_request_id": peer.uncertain_request_id,
                },
                status=self._status_locked(),
            )

        if eff_doc_uuid is not None and peer.document_uuid != eff_doc_uuid:
            raise LeaseRoutingError(
                "TARGET_DOCUMENT_MISMATCH",
                (
                    f"Target document '{eff_doc_uuid}' does not match peer "
                    f"'{peer.client_id}' active document '{peer.document_uuid}'."
                ),
                details={
                    "target_client_id": peer.client_id,
                    "target_document_uuid": eff_doc_uuid,
                    "actual_document_uuid": peer.document_uuid,
                },
                status=self._status_locked(),
            )

        if promote_if_standby and peer.role != "active":
            broadcast = self._assign_active_locked(
                peer.client_id, reason="explicit_target_promotion"
            )
            promoted = True

        return peer, self._lease_term, promoted, broadcast

    def resolve_target(
        self,
        *,
        target_client_id: str | None = None,
        target_document_uuid: str | None = None,
        require_ready: bool = True,
        promote_if_standby: bool = True,
        panel_rows: list[dict[str, Any]] | None = None,
        panel_action: str = "current",
    ) -> tuple[PeerRecord, int, bool]:
        """Resolve a target peer under strict multi-page routing rules.

        Generic multi-page calls require both IDs. Workbench calls can first
        identify a unique panel from the calling vault's heartbeat snapshot.
        """
        ctx = _CURRENT_ROUTING_TARGET.get()
        eff_client_id = _normalize_optional_str(target_client_id)
        eff_doc_uuid = _normalize_optional_str(target_document_uuid)
        if eff_client_id is None and ctx is not None:
            eff_client_id = ctx.target_client_id
        if eff_doc_uuid is None and ctx is not None:
            eff_doc_uuid = ctx.target_document_uuid

        with self._lock:
            peer, lease_term, promoted, broadcast = self._resolve_target_locked(
                eff_client_id=eff_client_id,
                eff_doc_uuid=eff_doc_uuid,
                require_ready=require_ready,
                promote_if_standby=promote_if_standby,
                panel_rows=panel_rows,
                panel_action=panel_action,
            )

        if broadcast is not None and self._on_role_change is not None:
            self._on_role_change(broadcast)
        return peer, lease_term, promoted

    def begin_request(
        self,
        request_id: str,
        *,
        target_client_id: str | None = None,
        target_document_uuid: str | None = None,
        require_ready: bool = True,
        allow_concurrent: bool = False,
        now: float | None = None,
    ) -> LeaseDispatch:
        """Route and register an in-flight fenced request."""
        rid = _normalize_optional_str(request_id)
        if rid is None:
            raise ValueError("request_id must be a non-empty string.")

        ctx = _CURRENT_ROUTING_TARGET.get()
        eff_client_id = _normalize_optional_str(target_client_id)
        eff_doc_uuid = _normalize_optional_str(target_document_uuid)
        if eff_client_id is None and ctx is not None:
            eff_client_id = ctx.target_client_id
        if eff_doc_uuid is None and ctx is not None:
            eff_doc_uuid = ctx.target_document_uuid

        ts = float(self._clock() if now is None else now)

        with self._lock:
            if rid in self._pending or rid in self._uncertain_terms:
                raise LeaseRoutingError(
                    "DUPLICATE_REQUEST_ID",
                    f"Request '{rid}' is already in flight.",
                    retry_safe=False,
                    status=self._status_locked(),
                )
            peer, lease_term, promoted, broadcast = self._resolve_target_locked(
                eff_client_id=eff_client_id,
                eff_doc_uuid=eff_doc_uuid,
                require_ready=require_ready,
                promote_if_standby=True,
            )
            if not allow_concurrent and self._has_pending_locked(peer.client_id):
                raise LeaseRoutingError(
                    "BRIDGE_BUSY",
                    f"Peer '{peer.client_id}' already has an in-flight request.",
                    retry_safe=True,
                    details={"client_id": peer.client_id},
                    status=self._status_locked(),
                )

            self._pending[rid] = PendingLeaseRequest(
                request_id=rid,
                client_id=peer.client_id,
                lease_term=lease_term,
                document_uuid=peer.document_uuid,
                started_at=ts,
            )
            self._pending_by_client.setdefault(peer.client_id, set()).add(rid)
            dispatch = LeaseDispatch(
                request_id=rid,
                client_id=peer.client_id,
                lease_term=lease_term,
                role=peer.role,
                document_uuid=peer.document_uuid,
                promoted=promoted,
            )

        if broadcast is not None and self._on_role_change is not None:
            self._on_role_change(broadcast)
        return dispatch

    def complete_request(
        self,
        request_id: str,
        *,
        client_id: str,
        lease_term: int,
        result: Any = None,
    ) -> CompletionOutcome:
        """Complete an in-flight (or late uncertain) request only if fence matches.

        Requires exact ``(client_id, lease_term)`` match; stale results are dropped
        without disturbing the live pending request.
        """
        with self._lock:
            pending = self._pending.get(request_id)
            if pending is not None:
                if pending.client_id != client_id or pending.lease_term != lease_term:
                    return CompletionOutcome(
                        accepted=False,
                        request_id=request_id,
                        client_id=client_id,
                        lease_term=lease_term,
                        reason="STALE_LEASE_FENCE",
                    )
                self._pop_pending_locked(request_id)
                peer = self._peers.get(client_id)
                cleared_uncertain = False
                if peer is not None:
                    peer.last_seen_at = float(self._clock())
                    cleared_uncertain = self._clear_uncertain_locked(peer, request_id)
                return CompletionOutcome(
                    accepted=True,
                    request_id=request_id,
                    client_id=client_id,
                    lease_term=lease_term,
                    reason="OK",
                    cleared_uncertain=cleared_uncertain,
                    result=result,
                )

            uncertain = self._uncertain_terms.get(request_id)
            if uncertain is not None:
                expected_client, expected_term = uncertain
                if expected_client != client_id or expected_term != lease_term:
                    return CompletionOutcome(
                        accepted=False,
                        request_id=request_id,
                        client_id=client_id,
                        lease_term=lease_term,
                        reason="STALE_LEASE_FENCE",
                    )
                peer = self._peers.get(client_id)
                if peer is not None:
                    self._clear_uncertain_locked(peer, request_id)
                    peer.last_seen_at = float(self._clock())
                return CompletionOutcome(
                    accepted=True,
                    request_id=request_id,
                    client_id=client_id,
                    lease_term=lease_term,
                    reason="LATE_UNCERTAIN_CLEARED",
                    cleared_uncertain=True,
                    result=result,
                )

            return CompletionOutcome(
                accepted=False,
                request_id=request_id,
                client_id=client_id,
                lease_term=lease_term,
                reason="UNKNOWN_REQUEST",
            )

    def mark_uncertain(self, request_id: str) -> bool:
        """Quarantine the owning peer when a write request times out with unknown outcome."""
        with self._lock:
            pending = self._pop_pending_locked(request_id)
            if pending is None:
                return False
            peer = self._peers.get(pending.client_id)
            if peer is None:
                return False
            peer.uncertain_request_id = request_id
            self._uncertain_terms[request_id] = (pending.client_id, pending.lease_term)
            return True

    def _clear_uncertain_locked(self, peer: PeerRecord, request_id: str) -> bool:
        term = self._uncertain_terms.get(request_id)
        if term is None or term[0] != peer.client_id:
            return False
        del self._uncertain_terms[request_id]
        if peer.uncertain_request_id == request_id:
            peer.uncertain_request_id = next(
                (rid for rid, (owner, _) in self._uncertain_terms.items()
                 if owner == peer.client_id),
                None,
            )
        return True

    def clear_uncertain(self, client_id: str, *, request_id: str | None = None) -> bool:
        """Manually clear quarantine on a peer after operator/client reconciliation."""
        with self._lock:
            peer = self._peers.get(client_id)
            if peer is None or peer.uncertain_request_id is None:
                return False
            rid = peer.uncertain_request_id if request_id is None else request_id
            return self._clear_uncertain_locked(peer, rid)

    def verify_ownership(self, client_id: str, lease_term: int) -> bool:
        """Return True iff ``client_id`` currently holds active lease ``lease_term``."""
        with self._lock:
            peer = self._peers.get(client_id)
            return (
                peer is not None
                and peer.role == "active"
                and self._active_client_id == client_id
                and self._lease_term == lease_term
            )

    def pending_count(self) -> int:
        with self._lock:
            return len(self._pending)

    def has_uncertain_peers(self) -> bool:
        with self._lock:
            return any(
                p.uncertain_request_id is not None or p.background_job is not None
                for p in self._peers.values()
            )

    def panel_rows(self) -> list[dict[str, Any]]:
        """Expose suspended tabs for diagnostics without advertising them as ready."""
        with self._lock:
            now = self._clock()
            ordered = sorted(
                self._peers.values(),
                key=lambda p: (p.connected_at, p.client_id),
            )
            rows: list[dict[str, Any]] = []
            for peer in ordered:
                row = peer.to_dict()
                if now - peer.last_activity_at() > PANEL_FRESH_SECONDS:
                    row["is_ready"] = False
                    row["stale"] = True
                rows.append(row)
            return rows

    def status(self) -> dict[str, Any]:
        with self._lock:
            return self._status_locked()

    def _pop_pending_locked(self, request_id: str) -> PendingLeaseRequest | None:
        pending = self._pending.pop(request_id, None)
        if pending is not None:
            bucket = self._pending_by_client.get(pending.client_id)
            if bucket is not None:
                bucket.discard(request_id)
                if not bucket:
                    self._pending_by_client.pop(pending.client_id, None)
        return pending

    def _has_pending_locked(self, client_id: str) -> bool:
        return bool(self._pending_by_client.get(client_id))

    def _elect_active_locked(self, *, reason: str) -> RoleBroadcast | None:
        if not self._peers:
            self._active_client_id = None
            return None
        winner = min(
            self._peers.values(),
            key=lambda p: (p.connected_at, p.client_id),
        )
        return self._assign_active_locked(winner.client_id, reason=reason)

    def _assign_active_locked(self, client_id: str, *, reason: str) -> RoleBroadcast:
        self._lease_term += 1
        self._active_client_id = client_id
        roles: dict[str, PeerRole] = {}
        for cid, peer in self._peers.items():
            peer.role = "active" if cid == client_id else "standby"
            roles[cid] = peer.role
        return RoleBroadcast(
            lease_term=self._lease_term,
            active_client_id=client_id,
            reason=reason,
            roles=roles,
        )

    def _status_locked(self) -> dict[str, Any]:
        ordered = sorted(
            self._peers.values(),
            key=lambda p: (p.connected_at, p.client_id),
        )
        return {
            "lease_term": self._lease_term,
            "active_client_id": self._active_client_id,
            "peer_count": len(ordered),
            "pending_requests": len(self._pending),
            "has_uncertain": any(
                p.uncertain_request_id is not None or p.background_job is not None
                for p in ordered
            ),
            "peers": [p.to_dict() for p in ordered],
        }


__all__ = [
    "BrokerLeaseManager",
    "CompletionOutcome",
    "DEFAULT_CLIENT_TTL_SECONDS",
    "LeaseDispatch",
    "LeaseRoutingError",
    "PeerRecord",
    "PeerRole",
    "PendingLeaseRequest",
    "RoleBroadcast",
    "RoutingTarget",
    "get_current_routing_target",
    "routing_context",
]
