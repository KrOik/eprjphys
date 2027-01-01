"""A bounded single-flight mailbox per connected PCB panel. No executable payloads."""

from __future__ import annotations

import math
import threading
import uuid
from dataclasses import dataclass, field

from eprjphys.core.vault_crypto import vault_key_fingerprint
from eprjphys.orchestration.panel_scope import (  # noqa: F401, N811
    BRIDGE_CONTEXT as _bridge,
)
from eprjphys.orchestration.panel_scope import (
    bridge_scope as bridge_scope,
)
from eprjphys.orchestration.panel_scope import (
    current_bridge as current_bridge,
)

_ROUTING = ("equalize", "orchestrate")
_WRITE = (*_ROUTING, "restore")
_ROUTE_FIELDS = (
    "patches",
    "sync_rules",
    "diff_pairs",
    "equal_groups",
    "board_token",
    "waive_esd_unrouted",
    "esd_pin_pairs_mil",
    "esd_pin_pairs_mm",
)
_FIELDS = {
    "current": (),
    "mirror": (),
    "native": (),
    "thresholds": (),
    "focus": ("workspace",),
    "zoom": ("x_mm", "y_mm"),
    "restore": ("expected_source", "restore_source", "board_token", "transaction_id"),
    "equalize": _ROUTE_FIELDS,
    "orchestrate": _ROUTE_FIELDS,
}


def _command_fields(action, args):
    if action not in _FIELDS:
        raise ValueError("Unsupported workbench action.")
    fields = {k: args[k] for k in _FIELDS[action] if k in args}
    if action in _ROUTING:
        for name in ("waive_esd_unrouted", "sync_rules"):
            if name in fields and not isinstance(fields[name], bool):
                raise ValueError(f"{name} must be a boolean.")
        for unit in ("mm", "mil"):
            key = f"esd_pin_pairs_{unit}"
            if key not in fields:
                continue
            pairs = fields[key]
            if not isinstance(pairs, list):
                raise ValueError(f"{key} must be a list.")
            labels = ("refdes", "net", "pin_a", "pin_b")
            sizes = {f"pad_a_{unit}": 2, f"pad_b_{unit}": 2, f"bbox_{unit}": 4}
            for pair in pairs:
                if (
                    not isinstance(pair, dict)
                    or pair.keys() != {*labels, *sizes}
                    or any(not isinstance(pair[k], str) for k in labels)
                    or not pair["net"].strip()
                ):
                    raise ValueError(f"Invalid ESD pin pair in {key}.")
                for name, size in sizes.items():
                    coords = pair[name]
                    if (
                        not isinstance(coords, list)
                        or len(coords) != size
                        or any(type(v) not in (float, int) or not math.isfinite(v) for v in coords)
                    ):
                        raise ValueError(f"Invalid coordinates in {name}.")
    return fields


@dataclass
class _Request:
    payload: dict
    event: threading.Event = field(default_factory=threading.Event)
    sent: bool = False
    result: dict | None = None


class PanelMailbox:
    def __init__(self):
        self._lock = threading.Lock()
        self._state_cond = threading.Condition(self._lock)
        self._panels = {}
        self._pending = {}
        self._uncertain_writes: dict[tuple[str, str], str] = {}

    def pending_count(self) -> int:
        """Return the count of in-flight panel commands across all vaults."""
        with self._lock:
            return len(self._pending)

    def has_uncertain_writes(self) -> bool:
        """Return True if any panel has a timed-out write awaiting reconciliation."""
        with self._lock:
            return bool(self._uncertain_writes)

    def peers(self, manager):
        manager.evict_expired()
        rows = manager.panel_rows()
        live = {row["client_id"] for row in rows}
        owner = vault_key_fingerprint()
        with self._lock:
            for key in list(self._panels):
                if key[1] not in live:
                    self._panels.pop(key, None)
                    self._uncertain_writes.pop(key, None)
                    req = self._pending.pop(key, None)
                    if req is not None:
                        req.event.set()
            return [
                {**row, **self._panels[(owner, row["client_id"])]}
                for row in rows
                if (owner, row["client_id"]) in self._panels
            ]

    def disconnect(self, client_id: str) -> int:
        """Drop a disconnected panel and unblock any in-flight command waiter immediately."""
        woken = 0
        with self._lock:
            for key in [k for k in self._panels if k[1] == client_id]:
                self._panels.pop(key, None)
            for key in [k for k in self._uncertain_writes if k[1] == client_id]:
                self._uncertain_writes.pop(key, None)
            for key in [k for k in self._pending if k[1] == client_id]:
                req = self._pending.pop(key, None)
                if req is not None:
                    req.event.set()
                    woken += 1
            self._state_cond.notify_all()
        return woken

    def close(self) -> int:
        """Unblock all pending panel requests on server shutdown."""
        woken = 0
        with self._lock:
            self._panels.clear()
            self._uncertain_writes.clear()
            for req in self._pending.values():
                req.event.set()
                woken += 1
            self._pending.clear()
            self._state_cond.notify_all()
        return woken

    def poll(self, peer, data):
        key = vault_key_fingerprint(), peer.client_id
        with self._lock:
            polled_token = data.get("board_token")
            tainted_token = self._uncertain_writes.get(key)
            if (
                tainted_token is not None
                and isinstance(polled_token, str)
                and polled_token.strip()
                and polled_token != tainted_token
            ):
                self._uncertain_writes.pop(key, None)
            self._panels[key] = {
                "project_uuid": data.get("project_uuid"),
                "document_uuid": peer.document_uuid,
                "board_token": polled_token,
                **(
                    {"background": True, "actions": ["current", "mirror", "native"]}
                    if peer.metadata.get("background")
                    else {}
                ),
            }
            self._state_cond.notify_all()
            request = self._pending.get(key)
            if not request or request.result is not None:
                return None
            reply = data.get("workbench_result")
            if (
                request.sent
                and isinstance(reply, dict)
                and reply.get("id") == request.payload["id"]
            ):
                request.result = reply
                request.event.set()
            if request.sent:
                return None
            payload = request.payload
            if payload["action"] in _WRITE and (
                key in self._uncertain_writes
                or payload["board_token"] != polled_token
                or payload["document_uuid"] != peer.document_uuid
                or payload["project_uuid"] != data.get("project_uuid")
                or peer.metadata.get("background")
            ):
                request.result = {"ok": False, "error": "PCB changed. Synchronize and replan."}
                request.event.set()
                return None
            request.sent = True
            return request.payload

    def write_token(self, peer, expected=None):
        """Pin the live snapshot before planning, including all rollback retries."""
        key = vault_key_fingerprint(), peer.client_id
        with self._lock:
            panel = self._panels.get(key)
            if not panel or panel.get("background"):
                raise ValueError("Open the foreground EprjPhys panel to edit the PCB.")
            if key in self._uncertain_writes:
                raise ValueError(
                    "Previous PCB write outcome is uncertain. Synchronize and replan."
                )
            token = panel["board_token"]
            if (
                not isinstance(token, str)
                or not token.strip()
                or (expected is not None and token != expected)
            ):
                raise ValueError("PCB token missing or changed. Synchronize and replan.")
            return token

    def ask(self, peer, action, args, *, timeout=85):
        key = vault_key_fingerprint(), peer.client_id
        fields = _command_fields(action, args)
        with self._lock:
            panel = self._panels.get(key)
            if not panel or not peer.document_uuid or not panel["project_uuid"]:
                raise ValueError("No active PCB on a connected EprjPhys panel in this vault.")
            if (
                panel["document_uuid"] != peer.document_uuid
                or args.get("project_uuid", panel["project_uuid"]) != panel["project_uuid"]
            ):
                raise ValueError("The selected project or document changed. Refresh peers.")
            if panel.get("background") and action not in panel["actions"]:
                raise ValueError("Open the foreground EprjPhys panel for this action.")
            if action in _WRITE:
                if key in self._uncertain_writes:
                    raise ValueError(
                        "Previous PCB write outcome is uncertain. Synchronize and replan."
                    )
                if (
                    not isinstance(fields.get("board_token"), str)
                    or not fields["board_token"].strip()
                    or fields["board_token"] != panel["board_token"]
                ):
                    raise ValueError("PCB token missing or changed. Synchronize and replan.")
            if key in self._pending:
                raise ValueError("Panel is busy. Await the outstanding command.")
            request = _Request(
                {
                    "id": uuid.uuid4().hex,
                    "action": action,
                    "document_uuid": peer.document_uuid,
                    "project_uuid": panel["project_uuid"],
                    **fields,
                }
            )
            self._pending[key] = request
            self._state_cond.notify_all()
        try:
            request.event.wait(timeout)
        finally:
            with self._lock:
                if self._pending.get(key) is request:
                    self._pending.pop(key, None)
                reply = request.result
                sent = request.sent
                if not reply and sent and action in _WRITE and key in self._panels:
                    self._uncertain_writes[key] = request.payload["board_token"]
        if not reply:
            return {
                "ok": False,
                "executed": None if sent else False,
                "error_code": "EXECUTION_UNCERTAIN" if sent else "BRIDGE_OFFLINE",
                "error": "Panel did not acknowledge. Check current board before retrying.",
            }
        if reply.get("ok") is not True:
            return {
                "ok": False,
                "error_code": "PANEL_COMMAND_FAILED",
                "error": str(reply.get("error") or "Panel command failed.")[:300],
            }
        if any(reply.get(k) != request.payload[k] for k in ("document_uuid", "project_uuid")):
            raise ValueError("Panel changed documents during request.")
        if action == "mirror":
            board_token = reply.get("board_token")
            if isinstance(board_token, str) and board_token.strip():
                with self._lock:
                    self._uncertain_writes.pop(key, None)
                    panel = self._panels.get(key)
                    if (
                        panel is not None
                        and panel["document_uuid"] == reply["document_uuid"]
                        and panel["project_uuid"] == reply["project_uuid"]
                    ):
                        panel["board_token"] = board_token
        return reply
