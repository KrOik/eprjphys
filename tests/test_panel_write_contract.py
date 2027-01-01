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
        assert mailbox.disconnect(peer.client_id) == 1
        reply = future.result(timeout=5.0)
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


def _trigger_uncertain_write_timeout(mailbox, peer, action, *, token="token"):
    data = {"project_uuid": "project", "board_token": token}
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(mailbox.ask, peer, action, {"board_token": token}, timeout=0.08)
        deadline = time.monotonic() + 2.0
        command = None
        while time.monotonic() < deadline:
            command = mailbox.poll(peer, data)
            if command:
                break
            time.sleep(0.005)
        assert command is not None and command["action"] == action
        reply = future.result(timeout=2.0)
    assert reply["ok"] is False
    assert reply["executed"] is None
    assert reply["error_code"] == "EXECUTION_UNCERTAIN"
    return reply


def _complete_panel_command(mailbox, peer, action, args, reply_fields, *, poll_data=None):
    data = (
        poll_data
        if poll_data is not None
        else {"project_uuid": "project", "board_token": "token"}
    )
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(mailbox.ask, peer, action, args, timeout=3)
        deadline = time.monotonic() + 2.0
        command = None
        while time.monotonic() < deadline:
            command = mailbox.poll(peer, data)
            if command:
                break
            time.sleep(0.005)
        assert command is not None and command["action"] == action
        reply = {
            "id": command["id"],
            "document_uuid": peer.document_uuid,
            "project_uuid": "project",
            **reply_fields,
        }
        mailbox.poll(peer, {**data, "workbench_result": reply})
        return future.result(timeout=2.0)


@pytest.mark.parametrize("action", ["orchestrate", "equalize", "restore"])
def test_uncertain_write_timeout_fences_writes_until_mirror_sync(panel, action):
    mailbox, peer = panel
    _trigger_uncertain_write_timeout(mailbox, peer, action)

    with pytest.raises(ValueError, match="Synchronize and replan"):
        mailbox.write_token(peer)
    for write_action in ("orchestrate", "equalize", "restore"):
        with pytest.raises(ValueError, match="Synchronize and replan"):
            mailbox.ask(peer, write_action, {"board_token": "token"}, timeout=0)

    # Read-only actions remain available while the uncertain-write barrier is active.
    for readonly_action, extra in (
        ("current", {}),
        ("mirror", {}),
        ("native", {}),
        ("thresholds", {}),
        ("focus", {"workspace": "summary"}),
        ("zoom", {"x_mm": 1.0, "y_mm": 2.0}),
    ):
        reply = mailbox.ask(peer, readonly_action, extra, timeout=0)
        assert reply["error_code"] == "BRIDGE_OFFLINE"

    # Repeating the tainted token or omitting it in poll heartbeats does not clear the barrier.
    for heartbeat in (
        {"project_uuid": "project", "board_token": "token"},
        {"project_uuid": "project", "board_token": ""},
        {"project_uuid": "project", "board_token": "   "},
        {"project_uuid": "project"},
    ):
        assert mailbox.poll(peer, heartbeat) is None
        with pytest.raises(ValueError, match="Synchronize and replan"):
            mailbox.write_token(peer)

    # Restore heartbeat with tainted token before testing mirror replies.
    mailbox.poll(peer, {"project_uuid": "project", "board_token": "token"})

    # Failed mirror or mirror without a valid board_token does not clear the barrier.
    failed_mirror = _complete_panel_command(
        mailbox, peer, "mirror", {}, {"ok": False, "error": "busy"}
    )
    assert failed_mirror["ok"] is False
    with pytest.raises(ValueError, match="Synchronize and replan"):
        mailbox.write_token(peer)

    empty_token_mirror = _complete_panel_command(
        mailbox, peer, "mirror", {}, {"ok": True, "board_token": ""}
    )
    assert empty_token_mirror["ok"] is True
    with pytest.raises(ValueError, match="Synchronize and replan"):
        mailbox.write_token(peer)

    # Successful mirror with the same deterministic SHA-256 board_token (rolled-back write)
    # clears the barrier and restores normal writes.
    synced = _complete_panel_command(
        mailbox, peer, "mirror", {}, {"ok": True, "board_token": "token"}
    )
    assert synced["ok"] is True
    assert mailbox.write_token(peer) == "token"
    committed = _complete_panel_command(
        mailbox, peer, action, {"board_token": "token"}, {"ok": True, "committed": True}
    )
    assert committed["ok"] is True


def test_uncertain_write_barrier_cleared_by_new_board_token_poll(panel):
    mailbox, peer = panel
    _trigger_uncertain_write_timeout(mailbox, peer, "orchestrate", token="token")
    with pytest.raises(ValueError, match="Synchronize and replan"):
        mailbox.write_token(peer)

    assert mailbox.poll(peer, {"project_uuid": "project", "board_token": "token_v2"}) is None
    assert mailbox.write_token(peer) == "token_v2"
    with pytest.raises(ValueError, match="token"):
        mailbox.ask(peer, "orchestrate", {"board_token": "token"}, timeout=0)
    committed = _complete_panel_command(
        mailbox,
        peer,
        "orchestrate",
        {"board_token": "token_v2"},
        {"ok": True, "committed": True},
        poll_data={"project_uuid": "project", "board_token": "token_v2"},
    )
    assert committed["ok"] is True


def test_uncertain_write_barrier_cleared_on_disconnect_and_isolated_per_panel(panel):
    mailbox, peer = panel
    other_peer = SimpleNamespace(client_id="other_tab", document_uuid="doc", metadata={})
    mailbox.poll(other_peer, {"project_uuid": "project", "board_token": "other_tok"})

    _trigger_uncertain_write_timeout(mailbox, peer, "equalize", token="token")
    with pytest.raises(ValueError, match="Synchronize and replan"):
        mailbox.write_token(peer)
    assert mailbox.write_token(other_peer) == "other_tok"

    assert mailbox.disconnect(peer.client_id) == 0
    mailbox.poll(peer, {"project_uuid": "project", "board_token": "token"})
    assert mailbox.write_token(peer) == "token"


def _build_synthetic_wheel(version: str = "9.9.9") -> tuple[bytes, str]:
    import base64
    import hashlib
    import zipfile

    files: dict[str, bytes] = {
        "eprjphys/__init__.py": f"__version__ = {version!r}\n".encode(),
        "eprjphys/server/__init__.py": b"# server init\n",
        "eprjphys/server/daemon.py": (
            b"# synthetic daemon module padded above minimum wheel threshold\n"
            + (b"# padding line for valid wheel size bounds\n" * 30)
        ),
    }
    dist = f"eprjphys-{version}.dist-info"
    files[f"{dist}/METADATA"] = (
        f"Metadata-Version: 2.1\nName: eprjphys\nVersion: {version}\n"
    ).encode()
    files[f"{dist}/WHEEL"] = (
        b"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    )
    record_lines: list[str] = []
    for path, content in sorted(files.items()):
        b64_sha = (
            base64.urlsafe_b64encode(hashlib.sha256(content).digest())
            .rstrip(b"=")
            .decode("ascii")
        )
        record_lines.append(f"{path},sha256={b64_sha},{len(content)}")
    record_path = f"{dist}/RECORD"
    record_lines.append(f"{record_path},,")
    files[record_path] = ("\n".join(record_lines) + "\n").encode()

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path, content in sorted(files.items()):
            zf.writestr(path, content)
    raw = buf.getvalue()
    return raw, hashlib.sha256(raw).hexdigest()


def test_panel_mailbox_pending_and_uncertain_state_accessors(panel):
    mailbox, peer = panel
    assert mailbox.pending_count() == 0
    assert mailbox.has_uncertain_writes() is False

    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(mailbox.ask, peer, "equalize", {"board_token": "token"}, timeout=10)
        deadline = time.monotonic() + 2.0
        while mailbox.pending_count() == 0 and time.monotonic() < deadline:
            time.sleep(0.005)
        assert mailbox.pending_count() == 1
        assert mailbox.has_uncertain_writes() is False
        cmd = mailbox.poll(peer, {"project_uuid": "project", "board_token": "token"})
        assert cmd is not None
        reply = {
            "id": cmd["id"],
            "document_uuid": peer.document_uuid,
            "project_uuid": "project",
            "ok": True,
        }
        mailbox.poll(peer, {"project_uuid": "project", "board_token": "token", "workbench_result": reply})
        assert future.result(timeout=2.0)["ok"] is True

    assert mailbox.pending_count() == 0
    assert mailbox.has_uncertain_writes() is False

    _trigger_uncertain_write_timeout(mailbox, peer, "equalize", token="token")
    assert mailbox.pending_count() == 0
    assert mailbox.has_uncertain_writes() is True

    synced = _complete_panel_command(mailbox, peer, "mirror", {}, {"ok": True, "board_token": "token"})
    assert synced["ok"] is True
    assert mailbox.has_uncertain_writes() is False

    _trigger_uncertain_write_timeout(mailbox, peer, "restore", token="token")
    assert mailbox.has_uncertain_writes() is True
    assert mailbox.close() == 0
    assert mailbox.has_uncertain_writes() is False


def test_bridge_server_guards_handle_missing_or_none_panel_mailbox():
    import threading

    from eprjphys.server.bridge.server import BridgeServer
    from eprjphys.server.broker_lease import BrokerLeaseManager

    srv = object.__new__(BridgeServer)
    srv.life = SimpleNamespace(lock=threading.RLock(), work_posts=set())
    srv._state_lock = threading.Lock()
    srv._active_request_tokens = set()
    srv._ci_jobs_lock = threading.Lock()
    srv.ci_jobs = {}
    srv.scheduler = SimpleNamespace(counts=lambda: (0, 0, 0))
    srv.solver_runner = SimpleNamespace(active_workers=0)
    srv.coordinator = SimpleNamespace(pending_count=0)
    srv.lease_manager = BrokerLeaseManager()

    # Missing panel_mailbox attribute
    assert srv.pending_requests_count() == 0
    assert srv.has_uncertain_state() is False

    # Explicit None
    srv.panel_mailbox = None
    assert srv.pending_requests_count() == 0
    assert srv.has_uncertain_state() is False

    # Partial test double lacking the new read-only methods
    srv.panel_mailbox = SimpleNamespace(peers=lambda _mgr: [])
    assert srv.pending_requests_count() == 0
    assert srv.has_uncertain_state() is False


@pytest.mark.integration
def test_bridge_guards_and_endpoints_block_during_active_panel_command(tmp_path, monkeypatch):
    import base64
    from unittest.mock import Mock

    from bridge_helpers import http_json_with_headers, running_bridge_server
    from eprjphys.core.vault_crypto import vault_key_scope
    from eprjphys.server import engine_upgrade
    from eprjphys.server.daemon import CONTROL_STOP_HEADER, CONTROL_STOP_VALUE
    from eprjphys.server.engine_upgrade import (
        CONTROL_HEADER,
        CONTROL_UPGRADE_VALUE,
        EngineUpgradeCoordinator,
    )
    from eprjphys.server.managed import service as managed_service

    monkeypatch.setattr(engine_upgrade, "detect_install_kind", lambda *_a, **_kw: "wheel")
    wheel_bytes, wheel_sha = _build_synthetic_wheel(version="9.9.9")
    wheel_b64 = base64.b64encode(wheel_bytes).decode("ascii")

    with running_bridge_server(tmp_path) as (server, base_url):
        launched: list[object] = []
        server.upgrade_coordinator = EngineUpgradeCoordinator(
            server,
            runtime_dir=tmp_path / "rt",
            switcher_spawner=launched.append,
            quiet_window_s=0.0,
        )
        peer = SimpleNamespace(client_id="tab-live", document_uuid="doc-live", metadata={})
        server.panel_mailbox.poll(peer, {"project_uuid": "proj-live", "board_token": "tok-live"})

        def _ask_in_vault():
            with vault_key_scope(server.ephemeral_vault_key):
                return server.panel_mailbox.ask(
                    peer,
                    "equalize",
                    {"board_token": "tok-live"},
                    timeout=10,
                )

        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(_ask_in_vault)
            deadline = time.monotonic() + 2.0
            while server.panel_mailbox.pending_count() == 0 and time.monotonic() < deadline:
                time.sleep(0.005)
            assert server.panel_mailbox.pending_count() == 1

            assert server.pending_requests_count() >= 1
            assert server.is_busy_for_upgrade() is True
            assert server.ota_busy_count() >= 1
            assert server.has_uncertain_state() is False

            code, _, health = http_json_with_headers(f"{base_url}/health")
            assert code == 200
            assert health["pending_requests"] >= 1
            assert health["has_uncertain"] is False

            code, _, status = http_json_with_headers(f"{base_url}/status")
            assert code == 200
            assert status["pending_requests"] >= 1
            assert status["has_uncertain"] is False

            code, _, stop_res = http_json_with_headers(
                f"{base_url}/control/stop",
                method="POST",
                payload={},
                headers={CONTROL_STOP_HEADER: CONTROL_STOP_VALUE},
            )
            assert code == 409
            assert stop_res["error_code"] == "DAEMON_BUSY"
            assert stop_res["pending_requests"] >= 1

            code, _, upg_res = http_json_with_headers(
                f"{base_url}/control/upgrade",
                method="POST",
                payload={
                    "target_version": "9.9.9",
                    "filename": "eprjphys-9.9.9-py3-none-any.whl",
                    "sha256": wheel_sha,
                    "wheel_base64": wheel_b64,
                    "defer_if_busy": True,
                },
                headers={CONTROL_HEADER: CONTROL_UPGRADE_VALUE},
            )
            assert code == 200
            assert upg_res["state"] == "DEFERRED"
            assert launched == []

            # Managed idle shutdown must treat the server as busy and not retire.
            shutdown_spy = Mock()
            monkeypatch.setattr(server, "schedule_shutdown", shutdown_spy)
            monkeypatch.setattr(server.life, "idle_exit", True)
            monkeypatch.setattr(server.life, "retire", lambda busy: not busy)
            managed_service(server)
            shutdown_spy.assert_not_called()

            # Complete the panel command and verify busy state clears.
            cmd = server.panel_mailbox.poll(
                peer, {"project_uuid": "proj-live", "board_token": "tok-live"}
            )
            assert cmd is not None
            server.panel_mailbox.poll(
                peer,
                {
                    "project_uuid": "proj-live",
                    "board_token": "tok-live",
                    "workbench_result": {
                        "id": cmd["id"],
                        "document_uuid": "doc-live",
                        "project_uuid": "proj-live",
                        "ok": True,
                    },
                },
            )
            assert future.result(timeout=5.0)["ok"] is True

        assert server.pending_requests_count() == 0
        assert server.is_busy_for_upgrade() is False


@pytest.mark.integration
@pytest.mark.parametrize(
    ("action", "recovery"),
    [
        ("equalize", "mirror"),
        ("orchestrate", "board_token"),
        ("restore", "disconnect"),
    ],
)
def test_bridge_guards_block_after_uncertain_panel_write_and_recover(
    tmp_path, monkeypatch, action, recovery
):
    import base64
    from unittest.mock import Mock

    from bridge_helpers import http_json_with_headers, running_bridge_server
    from eprjphys.core.vault_crypto import vault_key_scope
    from eprjphys.server import engine_upgrade
    from eprjphys.server.daemon import CONTROL_STOP_HEADER, CONTROL_STOP_VALUE
    from eprjphys.server.engine_upgrade import (
        CONTROL_HEADER,
        CONTROL_UPGRADE_VALUE,
        EngineUpgradeCoordinator,
    )
    from eprjphys.server.managed import service as managed_service

    monkeypatch.setattr(engine_upgrade, "detect_install_kind", lambda *_a, **_kw: "wheel")
    wheel_bytes, wheel_sha = _build_synthetic_wheel(version="9.9.9")
    wheel_b64 = base64.b64encode(wheel_bytes).decode("ascii")

    with running_bridge_server(tmp_path) as (server, base_url):
        launched: list[object] = []
        server.upgrade_coordinator = EngineUpgradeCoordinator(
            server,
            runtime_dir=tmp_path / "rt",
            switcher_spawner=launched.append,
            quiet_window_s=0.0,
        )
        peer = SimpleNamespace(client_id="tab-uncertain", document_uuid="doc", metadata={})
        data = {"project_uuid": "project", "board_token": "token"}
        server.panel_mailbox.poll(peer, data)

        def _ask_timeout():
            with vault_key_scope(server.ephemeral_vault_key):
                return server.panel_mailbox.ask(peer, action, {"board_token": "token"}, timeout=0.08)

        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(_ask_timeout)
            deadline = time.monotonic() + 2.0
            command = None
            while time.monotonic() < deadline:
                command = server.panel_mailbox.poll(peer, data)
                if command:
                    break
                time.sleep(0.005)
            assert command is not None and command["action"] == action
            reply = future.result(timeout=5.0)
        assert reply["ok"] is False
        assert reply["executed"] is None
        assert reply["error_code"] == "EXECUTION_UNCERTAIN"

        assert server.has_uncertain_state() is True
        assert server.is_busy_for_upgrade() is True

        code, _, health = http_json_with_headers(f"{base_url}/health")
        assert code == 200
        assert health["has_uncertain"] is True

        code, _, status = http_json_with_headers(f"{base_url}/status")
        assert code == 200
        assert status["has_uncertain"] is True

        code, _, stop_res = http_json_with_headers(
            f"{base_url}/control/stop",
            method="POST",
            payload={},
            headers={CONTROL_STOP_HEADER: CONTROL_STOP_VALUE},
        )
        assert code == 409
        assert stop_res["error_code"] == "DAEMON_BUSY"
        assert stop_res["has_uncertain"] is True

        code, _, upg_res = http_json_with_headers(
            f"{base_url}/control/upgrade",
            method="POST",
            payload={
                "target_version": "9.9.9",
                "filename": "eprjphys-9.9.9-py3-none-any.whl",
                "sha256": wheel_sha,
                "wheel_base64": wheel_b64,
                "defer_if_busy": True,
            },
            headers={CONTROL_HEADER: CONTROL_UPGRADE_VALUE},
        )
        assert code == 200
        assert upg_res["state"] == "DEFERRED"
        assert launched == []

        # Managed idle shutdown must not retire while panel write is uncertain.
        shutdown_spy = Mock()
        monkeypatch.setattr(server, "schedule_shutdown", shutdown_spy)
        monkeypatch.setattr(server.life, "idle_exit", True)
        monkeypatch.setattr(server.life, "retire", lambda busy: not busy)
        managed_service(server)
        shutdown_spy.assert_not_called()

        # Recover via the parametrized path.
        if recovery == "mirror":
            def _ask_mirror():
                with vault_key_scope(server.ephemeral_vault_key):
                    return server.panel_mailbox.ask(peer, "mirror", {}, timeout=5)

            with ThreadPoolExecutor(1) as pool:
                future = pool.submit(_ask_mirror)
                deadline = time.monotonic() + 2.0
                cmd = None
                while time.monotonic() < deadline:
                    cmd = server.panel_mailbox.poll(peer, data)
                    if cmd:
                        break
                    time.sleep(0.005)
                assert cmd is not None and cmd["action"] == "mirror"
                server.panel_mailbox.poll(
                    peer,
                    {
                        **data,
                        "workbench_result": {
                            "id": cmd["id"],
                            "document_uuid": peer.document_uuid,
                            "project_uuid": "project",
                            "ok": True,
                            "board_token": "token",
                        },
                    },
                )
                assert future.result(timeout=5.0)["ok"] is True
        elif recovery == "board_token":
            assert (
                server.panel_mailbox.poll(peer, {"project_uuid": "project", "board_token": "token_v2"})
                is None
            )
        else:
            assert server.panel_mailbox.disconnect(peer.client_id) == 0

        assert server.has_uncertain_state() is False
        assert server.is_busy_for_upgrade() is False

        code, _, health_after = http_json_with_headers(f"{base_url}/health")
        assert code == 200
        assert health_after["has_uncertain"] is False

        code, _, status_after = http_json_with_headers(f"{base_url}/status")
        assert code == 200
        assert status_after["has_uncertain"] is False

        code, _, stop_after = http_json_with_headers(
            f"{base_url}/control/stop",
            method="POST",
            payload={},
            headers={CONTROL_STOP_HEADER: CONTROL_STOP_VALUE},
        )
        assert code == 200
        assert stop_after["ok"] is True
        assert stop_after["stopping"] is True

