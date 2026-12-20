"""A bounded single-flight mailbox per connected PCB panel. No executable payloads."""

from __future__ import annotations

import threading
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from eprjphys.core.vault_crypto import vault_key_fingerprint

_bridge = ContextVar("workbench_bridge", default=None)


@contextmanager
def bridge_scope(server):
    token = _bridge.set(server)
    try:
        yield
    finally:
        _bridge.reset(token)


def current_bridge():
    return _bridge.get()


@dataclass
class _Request:
    payload: dict
    event: threading.Event = field(default_factory=threading.Event)
    sent: bool = False
    result: dict | None = None


class PanelMailbox:
    def __init__(self):
        self._lock = threading.Lock()
        self._panels = {}
        self._pending = {}

    def peers(self, manager):
        manager.evict_expired()
        rows = manager.status()["peers"]
        live = {row["client_id"] for row in rows}
        owner = vault_key_fingerprint()
        with self._lock:
            for key in list(self._panels):
                if key[1] not in live:
                    self._panels.pop(key)
            return [
                {**row, **self._panels[(owner, row["client_id"])]}
                for row in rows
                if (owner, row["client_id"]) in self._panels
            ]

    def poll(self, peer, data):
        key = vault_key_fingerprint(), peer.client_id
        with self._lock:
            self._panels[key] = {
                "project_uuid": data.get("project_uuid"),
                "document_uuid": peer.document_uuid,
                "board_token": data.get("board_token"),
                **(
                    {"background": True, "actions": ["current", "mirror", "native"]}
                    if peer.metadata.get("background") else {}
                ),
            }
            request = self._pending.get(key)
            if not request:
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
            request.sent = True
            return request.payload

    def ask(self, peer, action, args, *, timeout=85):
        key = vault_key_fingerprint(), peer.client_id
        with self._lock:
            panel = self._panels.get(key)
            if not panel or not peer.document_uuid or not panel["project_uuid"]:
                raise ValueError("No active PCB on a connected EprjPhys panel in this vault.")
            if (
                panel["document_uuid"] != peer.document_uuid
                or args.get("project_uuid", panel["project_uuid"]) != panel["project_uuid"]
            ):
                raise ValueError("The selected project or document changed. Refresh peers.")
            if key in self._pending:
                raise ValueError("Panel is busy. Await the outstanding command.")
            request = _Request(
                {
                    "id": uuid.uuid4().hex,
                    "action": action,
                    "document_uuid": peer.document_uuid,
                    "project_uuid": panel["project_uuid"],
                    **{
                        k: args[k]
                        for k in (
                            "x_mm",
                            "y_mm",
                            "workspace",
                            "patches",
                            "sync_rules",
                            "diff_pairs",
                            "equal_groups",
                        )
                        if k in args
                    },
                }
            )
            self._pending[key] = request
        try:
            request.event.wait(timeout)
        finally:
            with self._lock:
                self._pending.pop(key, None)
        if not request.result:
            return {
                "ok": False,
                "executed": None if request.sent else False,
                "error_code": "EXECUTION_UNCERTAIN" if request.sent else "BRIDGE_OFFLINE",
                "error": "Panel did not acknowledge. Check current board before retrying.",
            }
        reply = request.result
        if reply.get("ok") is not True:
            return {
                "ok": False,
                "error_code": "PANEL_COMMAND_FAILED",
                "error": str(reply.get("error") or "Panel command failed.")[:300],
            }
        if any(reply.get(k) != request.payload[k] for k in ("document_uuid", "project_uuid")):
            raise ValueError("Panel changed documents during request.")
        return reply
