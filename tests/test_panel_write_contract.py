"""Snapshot binding and ESD data at the live panel command boundary."""

import io
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.middleware import McpToolError
from eprjphys.server.panel import PanelMailbox
from eprjphys.services import intent_service, workbench_service
from eprjphys.solvers import diff_geometry_rules


@pytest.fixture
def panel():
    mailbox = PanelMailbox()
    peer = SimpleNamespace(client_id="tab", document_uuid="doc", metadata={})
    mailbox.poll(peer, {"project_uuid": "project", "board_token": "token"})
    return mailbox, peer


def test_esd_unit_payload_and_allowlist(panel, monkeypatch):
    mailbox, peer = panel
    pair = diff_geometry_rules.EsdPinPair(
        "D1", "USB_P", "1", (-2.54, 0), "2", (2.54, 0), (-2.54, -1.27, 2.54, 1.27)
    )
    monkeypatch.setattr(diff_geometry_rules, "detect_flow_through_esd_pairs", lambda _: [pair])
    mm, mil = workbench_service._extract_esd_pin_pairs_payload(object())
    data = {"project_uuid": "project", "board_token": "token"}
    args = dict(
        **data,
        esd_pin_pairs_mm=mm,
        esd_pin_pairs_mil=mil,
        waive_esd_unrouted=True,
        restore_source="forbidden",
        gateway_ops=["forbidden"],
        action="restore",
    )
    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(mailbox.ask, peer, "orchestrate", args, timeout=3)
        for _ in range(100):
            command = mailbox.poll(peer, data)
            if command:
                break
            time.sleep(0.01)
        assert command
        reply = {**data, "document_uuid": "doc", "id": command["id"], "ok": True}
        mailbox.poll(peer, {"workbench_result": reply, "project_uuid": "project"})
        assert result.result() == reply
    assert command["action"] == "orchestrate"
    assert "gateway_ops" not in command and "restore_source" not in command
    assert command["esd_pin_pairs_mm"][0]["pad_a_mm"] == [-2.54, 0]
    assert command["esd_pin_pairs_mil"][0]["bbox_mil"] == [-100, -50, 100, 50]
    for invalid in (
        {"esd_pin_pairs_mm": mil},
        {"esd_pin_pairs_mil": [{**mil[0], "margin_mil": 5000}]},
        {"esd_pin_pairs_mm": [{**mm[0], "pad_b_mm": [0, float("nan")]}]},
        {"waive_esd_unrouted": "false"},
    ):
        with pytest.raises(ValueError):
            mailbox.ask(peer, "equalize", {**args, **invalid}, timeout=0)


@pytest.mark.parametrize("action", ["restore", "equalize", "orchestrate"])
def test_write_requires_unchanged_token(panel, action):
    mailbox, peer = panel
    token = mailbox.write_token(peer)
    for invalid in ("stale", "", None):
        with pytest.raises(ValueError, match="token"):
            mailbox.ask(peer, action, {"board_token": invalid}, timeout=0)
    # The panel can change after enqueue, before the next heartbeat delivers the command.
    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(mailbox.ask, peer, action, {"board_token": token}, timeout=3)
        for _ in range(100):
            if mailbox._pending:
                break
            time.sleep(0.01)
        assert mailbox.poll(peer, {"project_uuid": "project", "board_token": "new"}) is None
        assert "changed" in result.result()["error"]


def test_background_host_capabilities(panel):
    mailbox, peer = panel
    peer.metadata["background"] = True
    mailbox.poll(peer, {"project_uuid": "project"})
    for action in ("native", "mirror", "current"):
        assert mailbox.ask(peer, action, {}, timeout=0)["error_code"] == "BRIDGE_OFFLINE"
    for action in ("focus", "equalize", "restore"):
        with pytest.raises(ValueError, match="foreground"):
            mailbox.ask(peer, action, {}, timeout=0)


def test_preview_keeps_token_after_workspace_refresh(tmp_path):
    runtime = McpRuntimeContext(log_stream=io.StringIO())
    path = tmp_path / "board.eprj"
    ref = runtime.mint_board_ref(path, metadata={"workspace_token": "old"})
    patches = intent_service.mint_runtime_patch_refs(
        runtime, ref, [{"kind": "meander"}], board_path=path
    )
    runtime.mint_board_ref(path, metadata={"workspace_token": "new"})
    fresh = intent_service.mint_runtime_patch_refs(
        runtime, ref, [{"kind": "meander"}], board_path=path
    )
    assert fresh != patches
    assert workbench_service._resolve_patch_handles(runtime, fresh, "new")[0]
    with pytest.raises(McpToolError, match="Synchronize and replan"):
        workbench_service._resolve_patch_handles(runtime, patches, "new")


@pytest.mark.parametrize(
    ("deliver_first", "expected_code", "expected_executed"),
    [
        (False, "BRIDGE_OFFLINE", False),
        (True, "EXECUTION_UNCERTAIN", None),
    ],
)
def test_disconnect_unblocks_waiting_panel_request_immediately(
    panel, deliver_first, expected_code, expected_executed
):
    mailbox, peer = panel
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(mailbox.ask, peer, "current", {}, timeout=30)
        deadline = time.monotonic() + 2.0
        while not mailbox._pending and time.monotonic() < deadline:
            time.sleep(0.005)
        assert mailbox._pending
        if deliver_first:
            cmd = mailbox.poll(peer, {"project_uuid": "project", "board_token": "token"})
            assert cmd is not None and cmd["action"] == "current"
        t0 = time.monotonic()
        assert mailbox.disconnect(peer.client_id) == 1
        reply = future.result(timeout=2.0)
        elapsed = time.monotonic() - t0
    assert elapsed < 1.0
    assert reply["ok"] is False
    assert reply["error_code"] == expected_code
    assert reply["executed"] is expected_executed


def test_close_unblocks_all_pending_panel_waiters(panel):
    mailbox, peer = panel
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(mailbox.ask, peer, "current", {}, timeout=30)
        deadline = time.monotonic() + 2.0
        while not mailbox._pending and time.monotonic() < deadline:
            time.sleep(0.005)
        assert mailbox.close() == 1
        reply = future.result(timeout=2.0)
    assert reply["ok"] is False
    assert reply["error_code"] == "BRIDGE_OFFLINE"
    assert reply["executed"] is False
