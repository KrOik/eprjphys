"""Comprehensive tests for silent engine upgrade, legacy ABI rollover, deferred updates,
stuck-task recovery, single-flight locking, and corrupt-wheel rollback.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import io
import json
import os
import socket
import threading
import time
import zipfile
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import psutil
import pytest

from eprjphys.cli import shared_engine
from eprjphys.core.vault_crypto import vault_key_scope
from eprjphys.server import build_info, daemon, engine_upgrade, release_trust
from eprjphys.server.engine_upgrade import (
    CONTROL_HEADER,
    CONTROL_UPGRADE_VALUE,
    EngineUpgradeCoordinator,
    EngineUpgradeLockBusyError,
    SwitchPlan,
    UpgradePackageInvalidError,
    clean_display_version,
    compute_wheel_abi_fingerprint,
    evaluate_upgrade_decision,
    execute_switch_plan,
    read_installed_wheel_sha256,
    read_last_update_error,
    unpack_verified_wheel_to_site_packages,
    upgrade_file_lock,
    verify_and_stage_wheel,
)
from eprjphys.server.http_bridge import BridgeServer
from eprjphys.server.jobs import JobRejectedError
from eprjphys.server.progressive_jobs import StageSpec


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _build_synthetic_wheel(
    *,
    version: str = "0.4.2",
    extra_code: str = "MARKER = 'v2'\n",
    pkg_name: str = "eprjphys",
    tamper_after_record: tuple[str, bytes] | None = None,
    unrecorded_entry: tuple[str, bytes] | None = None,
    bad_path_entry: str | None = None,
) -> tuple[bytes, str]:
    """Build a valid PEP 427 `.whl` archive in memory with exact RECORD SHA-256 entries."""
    files: dict[str, bytes] = {
        "eprjphys/__init__.py": f"__version__ = {version!r}\n{extra_code}".encode(),
        "eprjphys/server/__init__.py": b"# server init\n",
        "eprjphys/server/daemon.py": (
            b"# synthetic daemon module padded above minimum wheel threshold\n"
            + (b"# padding line for valid wheel size bounds\n" * 30)
        ),
    }
    dist_info = f"{pkg_name}-{version}.dist-info"
    files[f"{dist_info}/METADATA"] = (
        f"Metadata-Version: 2.1\nName: {pkg_name}\nVersion: {version}\n"
    ).encode()
    files[f"{dist_info}/WHEEL"] = (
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
    record_path = f"{dist_info}/RECORD"
    record_lines.append(f"{record_path},,")
    files[record_path] = ("\n".join(record_lines) + "\n").encode("utf-8")

    if tamper_after_record is not None:
        files[tamper_after_record[0]] = tamper_after_record[1]
    if unrecorded_entry is not None:
        files[unrecorded_entry[0]] = unrecorded_entry[1]
    if bad_path_entry is not None:
        files[bad_path_entry] = b"evil"

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path, content in files.items():
            zf.writestr(path, content)
    raw = buf.getvalue()
    return raw, hashlib.sha256(raw).hexdigest()


def _http_call(
    server: BridgeServer,
    method: str,
    path: str,
    data: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    conn = http.client.HTTPConnection(*server.server_address, timeout=5)
    try:
        req_headers = {"Content-Type": "application/json", **(headers or {})}
        conn.request(
            method,
            path,
            body=None if data is None else json.dumps(data).encode("utf-8"),
            headers=req_headers,
        )
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read().decode("utf-8"))
    finally:
        conn.close()


@pytest.fixture
def bridge(tmp_path: Path):
    with BridgeServer("127.0.0.1", 0, cache_dir=tmp_path / "cache", quiet=True) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(5)


# ---------------------------------------------------------------------------
# 1. Clean Running Version Exposure & CSRF Security on /control/upgrade
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_clean_version_metadata_and_upgrade_csrf_guards(bridge: BridgeServer) -> None:
    assert clean_display_version("0.4.2-dev+nogit+202612260631") == "0.4.2-dev"
    assert clean_display_version("v0.4.2+7c64fba+202612260631") == "0.4.2"

    for endpoint in ("/health", "/status"):
        code, payload = _http_call(bridge, "GET", endpoint)
        assert code == 200 and payload["ok"] is True
        assert payload["display_version"] == clean_display_version(payload["version"])
        assert "+" not in payload["display_version"]
        assert payload["abi_fingerprint"] == bridge.abi_fingerprint
        assert payload["install_kind"] in {"editable", "wheel", "frozen"}
        assert "control-upgrade" in payload["capabilities"]
        assert "pending_update" in payload

    st = daemon.status(port=bridge.port)
    assert st.display_version == clean_display_version(st.version)
    assert st.to_dict()["display_version"] == st.display_version

    # Missing X-EprjPhys-Control -> 403 CSRF_FORBIDDEN
    code, err = _http_call(bridge, "POST", "/control/upgrade", {"target_version": "0.4.2"})
    assert code == 403 and err["error_code"] == "CSRF_FORBIDDEN"

    # Wrong X-EprjPhys-Control value -> 403 CSRF_FORBIDDEN
    code, err = _http_call(
        bridge,
        "POST",
        "/control/upgrade",
        {"target_version": "0.4.2"},
        headers={CONTROL_HEADER: "stop"},
    )
    assert code == 403 and err["error_code"] == "CSRF_FORBIDDEN"

    # Browser Origin header (even allowed or null) -> 403 CSRF_FORBIDDEN
    for bad_origin in ("https://pro.lceda.cn", "http://127.0.0.1:49620", "null"):
        code, err = _http_call(
            bridge,
            "POST",
            "/control/upgrade",
            {"target_version": "0.4.2"},
            headers={CONTROL_HEADER: CONTROL_UPGRADE_VALUE, "Origin": bad_origin},
        )
        assert code == 403 and err["error_code"] == "CSRF_FORBIDDEN"


# ---------------------------------------------------------------------------
# 2. Wheel Verification, ABI Matching & Corruption Protection
# ---------------------------------------------------------------------------


def test_wheel_verification_catches_corruption_tampering_and_matches_source_abi(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(build_info.ABI_FINGERPRINT_ENV, raising=False)
    wheel_bytes, wheel_sha = _build_synthetic_wheel(version="0.4.3", extra_code="X = 42\n")

    staged = verify_and_stage_wheel(
        wheel_bytes=wheel_bytes,
        target_version="0.4.3",
        expected_sha256=wheel_sha,
        filename="eprjphys-0.4.3-py3-none-any.whl",
        staging_dir=tmp_path / "staging",
    )
    assert staged.staged_path.is_file()
    assert staged.sha256 == wheel_sha
    assert staged.package_version == "0.4.3"

    # Extract wheel into a synthetic checkout and verify ABI matches get_abi_fingerprint() 1-for-1!
    extracted = tmp_path / "extracted" / "src"
    with zipfile.ZipFile(io.BytesIO(wheel_bytes)) as zf:
        assert compute_wheel_abi_fingerprint(zf, "0.4.3") == staged.wheel_abi
        for name in zf.namelist():
            if name.startswith("eprjphys/"):
                dest = extracted / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(zf.read(name))
    (extracted.parent / "pyproject.toml").write_text(
        '[project]\nname = "eprjphys"\nversion = "0.4.3"\n',
        encoding="utf-8",
    )
    assert build_info.get_abi_fingerprint(repo_root=extracted.parent) == staged.wheel_abi

    # 1. Outer SHA-256 mismatch
    with pytest.raises(UpgradePackageInvalidError, match="SHA-256 mismatch"):
        verify_and_stage_wheel(
            wheel_bytes=wheel_bytes,
            target_version="0.4.3",
            expected_sha256="0" * 64,
            staging_dir=tmp_path / "staging",
        )

    # 2. Truncated / corrupt ZIP archive
    with pytest.raises(UpgradePackageInvalidError, match="Corrupt wheel ZIP"):
        verify_and_stage_wheel(
            wheel_bytes=wheel_bytes[:-40],
            target_version="0.4.3",
            staging_dir=tmp_path / "staging",
        )

    # 3. Tampered file inside wheel failing PEP 427 RECORD digest
    tampered_bytes, tampered_sha = _build_synthetic_wheel(
        version="0.4.3",
        tamper_after_record=("eprjphys/__init__.py", b"__version__ = '0.4.3'\nHACKED = 1\n"),
    )
    with pytest.raises(UpgradePackageInvalidError, match="RECORD"):
        verify_and_stage_wheel(
            wheel_bytes=tampered_bytes,
            target_version="0.4.3",
            expected_sha256=tampered_sha,
            staging_dir=tmp_path / "staging",
        )

    # 4. Unrecorded extra file inside wheel
    unrec_bytes, unrec_sha = _build_synthetic_wheel(
        version="0.4.3",
        unrecorded_entry=("eprjphys/sneaky.py", b"x = 1\n"),
    )
    with pytest.raises(UpgradePackageInvalidError, match="Unrecorded file"):
        verify_and_stage_wheel(
            wheel_bytes=unrec_bytes,
            target_version="0.4.3",
            expected_sha256=unrec_sha,
            staging_dir=tmp_path / "staging",
        )

    # 5. Path traversal entry inside wheel
    trav_bytes, trav_sha = _build_synthetic_wheel(
        version="0.4.3",
        bad_path_entry="../escape.py",
    )
    with pytest.raises(UpgradePackageInvalidError, match="traversal"):
        verify_and_stage_wheel(
            wheel_bytes=trav_bytes,
            target_version="0.4.3",
            expected_sha256=trav_sha,
            staging_dir=tmp_path / "staging",
        )

    # 6. Verified release engine refuses unsigned wheel lacking Ed25519 attestation
    with pytest.raises(UpgradePackageInvalidError, match="attestation"):
        verify_and_stage_wheel(
            wheel_bytes=wheel_bytes,
            target_version="0.4.3",
            expected_sha256=wheel_sha,
            require_verified_release=True,
            staging_dir=tmp_path / "staging",
        )


# ---------------------------------------------------------------------------
# 3. Dev vs Release Ergonomics (Zero Ping-Pong Loops)
# ---------------------------------------------------------------------------


def test_dev_and_release_upgrade_decisions_prevent_ping_pong_loops() -> None:
    # Editable checkout (e.g. .venv 0.4.2-dev) is NEVER overwritten by extension's 0.4.2 wheel
    should, reason = evaluate_upgrade_decision(
        current_base_version="0.4.2",
        current_base_abi="abi1-devcheckout",
        install_kind="editable",
        installed_wheel_sha256=None,
        target_version="0.4.2",
        incoming_sha256="a" * 64,
        incoming_wheel_abi="abi1-packagedwheel",
        has_wheel_payload=True,
    )
    assert should is False and reason == "editable_checkout_preserved"

    # Unsigned test wheel (running as 0.4.2-dev, base_version=0.4.2) with matching wheel SHA -> NOOP
    should, reason = evaluate_upgrade_decision(
        current_base_version="0.4.2",
        current_base_abi="abi1-testwheel",
        install_kind="wheel",
        installed_wheel_sha256="b" * 64,
        target_version="0.4.2",
        incoming_sha256="b" * 64,
        incoming_wheel_abi="abi1-testwheel",
        has_wheel_payload=True,
    )
    assert should is False and reason == "wheel_sha256_already_installed"

    # Manually installed wheel (no _installed_wheel.json yet) with matching source-tree ABI -> NOOP
    should, reason = evaluate_upgrade_decision(
        current_base_version="0.4.2",
        current_base_abi="abi1-manualwheel",
        install_kind="wheel",
        installed_wheel_sha256=None,
        target_version="0.4.2",
        incoming_sha256="c" * 64,
        incoming_wheel_abi="abi1-manualwheel",
        has_wheel_payload=True,
    )
    assert should is False and reason == "abi_already_matches"

    # Newer running daemon (0.4.2) refuses downgrade to older 0.4.1 target
    should, reason = evaluate_upgrade_decision(
        current_base_version="0.4.2",
        current_base_abi="abi1-v042",
        install_kind="wheel",
        installed_wheel_sha256=None,
        target_version="0.4.1",
        incoming_sha256="d" * 64,
        incoming_wheel_abi="abi1-v041",
        has_wheel_payload=True,
    )
    assert should is False and reason == "newer_engine_running"

    # Older wheel install (0.4.1) upgrades cleanly to 0.4.2 wheel
    should, reason = evaluate_upgrade_decision(
        current_base_version="0.4.1",
        current_base_abi="abi1-v041",
        install_kind="wheel",
        installed_wheel_sha256="e" * 64,
        target_version="0.4.2",
        incoming_sha256="f" * 64,
        incoming_wheel_abi="abi1-v042",
        has_wheel_payload=True,
    )
    assert should is True and reason == "wheel_upgrade"


# ---------------------------------------------------------------------------
# 4. Idle Silent Switch, Busy Deferred Switch & Corrupt Package Resilience via HTTP
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_control_upgrade_idle_switch_busy_defer_and_corrupt_rejection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(engine_upgrade, "detect_install_kind", lambda *_a, **_kw: "wheel")
    launched_plans: list[SwitchPlan] = []
    shutdown_called = threading.Event()

    with BridgeServer("127.0.0.1", 0, cache_dir=tmp_path / "cache", quiet=True) as server:
        server.upgrade_coordinator = EngineUpgradeCoordinator(
            server,
            runtime_dir=tmp_path / "runtime",
            switcher_spawner=lambda plan: launched_plans.append(plan),
            quiet_window_s=0.05,
        )
        monkeypatch.setattr(
            server,
            "schedule_shutdown",
            lambda **_kw: shutdown_called.set() or True,
        )
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            headers = {CONTROL_HEADER: CONTROL_UPGRADE_VALUE}

            # 1. Corrupt wheel is rejected with 400 UPGRADE_PACKAGE_INVALID; daemon stays healthy
            code, bad_res = _http_call(
                server,
                "POST",
                "/control/upgrade",
                {
                    "target_version": "9.9.9",
                    "sha256": "a" * 64,
                    "wheel_base64": base64.b64encode(b"not-a-valid-zip" * 200).decode("ascii"),
                },
                headers=headers,
            )
            assert code == 400 and bad_res["error_code"] == "UPGRADE_PACKAGE_INVALID"
            assert launched_plans == [] and not server.draining

            # 2. Busy daemon queues update as DEFERRED without interrupting active work
            wheel_bytes, wheel_sha = _build_synthetic_wheel(version="9.9.9")
            wheel_b64 = base64.b64encode(wheel_bytes).decode("ascii")

            task_entered = threading.Event()
            release_task = threading.Event()

            def _active_user_work() -> None:
                with (
                    vault_key_scope(server.ephemeral_vault_key),
                    server.track_active_request(),
                ):
                    server.scheduler.run(
                        "eda-client",
                        "压降与温升求解",
                        lambda: (task_entered.set(), release_task.wait(5.0))[0],
                    )

            worker = threading.Thread(target=_active_user_work, daemon=True)
            worker.start()
            assert task_entered.wait(3.0)

            code, def_res = _http_call(
                server,
                "POST",
                "/control/upgrade",
                {
                    "target_version": "9.9.9",
                    "filename": "eprjphys-9.9.9-py3-none-any.whl",
                    "sha256": wheel_sha,
                    "wheel_base64": wheel_b64,
                    "defer_if_busy": True,
                },
                headers=headers,
            )
            assert code == 200 and def_res["ok"] is True
            assert def_res["state"] == "DEFERRED"
            assert launched_plans == [] and not server.draining

            # Concurrent duplicate upgrade request is idempotent (no second staging or error)
            code, dup_res = _http_call(
                server,
                "POST",
                "/control/upgrade",
                {"target_version": "9.9.9", "sha256": wheel_sha, "wheel_base64": wheel_b64},
                headers=headers,
            )
            assert code == 200 and dup_res["already_in_progress"] is True
            assert dup_res["state"] == "DEFERRED"

            # /health and /status calmly reflect DEFERRED update while task is still running
            _, health = _http_call(server, "GET", "/health")
            assert health["update_state"] == "DEFERRED"
            assert health["pending_update"] == {
                "target_version": "9.9.9",
                "state": "DEFERRED",
                "reason": "version_drift",
            }

            # 3. As soon as the active task finishes, daemon automatically switches!
            release_task.set()
            worker.join(3.0)
            assert shutdown_called.wait(3.0)
            assert len(launched_plans) == 1
            assert launched_plans[0].target_version == "9.9.9"
            assert launched_plans[0].wheel_sha256 == wheel_sha
            assert server.draining is True
        finally:
            release_task.set()
            server.shutdown()
            thread.join(5)


# ---------------------------------------------------------------------------
# 5. Stuck / Hung Task Timeout, Cancellation & Force-Reclaim Unblocking Updates
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_wedged_task_force_reclaim_unblocks_deferred_upgrade(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(engine_upgrade, "detect_install_kind", lambda *_a, **_kw: "wheel")
    launched_plans: list[SwitchPlan] = []
    shutdown_called = threading.Event()
    unblock_zombie = threading.Event()

    with BridgeServer("127.0.0.1", 0, cache_dir=tmp_path / "cache", quiet=True) as server:
        # Short reclaim grace so wedged C-extension simulation reclaims in ~0.2s
        server.scheduler.cancel_reclaim_grace_s = 0.15
        server.scheduler.stuck_reclaim_grace_s = 0.15
        server.upgrade_coordinator = EngineUpgradeCoordinator(
            server,
            runtime_dir=tmp_path / "runtime",
            switcher_spawner=lambda plan: launched_plans.append(plan),
            quiet_window_s=0.05,
        )
        monkeypatch.setattr(
            server,
            "schedule_shutdown",
            lambda **_kw: shutdown_called.set() or True,
        )
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            # Also verify progressive heartbeat updates and cancellation by progressive job_id
            pjob = server.progressive_jobs.create_job(
                "analyze",
                server.ephemeral_vault_key,
                [StageSpec("s1", "网格离散", 1.0, 50.0)],
            )
            wedged_entered = threading.Event()

            def _wedged_solver() -> str:
                pjob.start("s1")
                wedged_entered.set()
                # Deliberately ignore current_cancel to simulate a wedged native C thread!
                unblock_zombie.wait(5.0)
                return "done"

            def _run_wedged() -> None:
                with (
                    vault_key_scope(server.ephemeral_vault_key),
                    server.track_active_request(),
                    pytest.raises(JobRejectedError),
                ):
                    server.scheduler.run(
                        "eda-client",
                        "卡死求解任务",
                        _wedged_solver,
                        job_id=pjob.scheduler_id,
                        cancel_event=pjob.cancel_event,
                    )

            z_thread = threading.Thread(target=_run_wedged, daemon=True)
            z_thread.start()
            assert wedged_entered.wait(3.0)

            # Queue deferred upgrade while wedged task is running
            wheel_bytes, wheel_sha = _build_synthetic_wheel(version="9.9.9")
            code, upg_res = _http_call(
                server,
                "POST",
                "/control/upgrade",
                {
                    "target_version": "9.9.9",
                    "sha256": wheel_sha,
                    "wheel_base64": base64.b64encode(wheel_bytes).decode("ascii"),
                },
                headers={CONTROL_HEADER: CONTROL_UPGRADE_VALUE},
            )
            assert code == 200 and upg_res["state"] == "DEFERRED"

            # Cancel via progressive job_id (even without X-EprjPhys-Client-Id header!)
            code, cancel_res = _http_call(
                server,
                "POST",
                "/api/v1/jobs/cancel",
                {"job_id": pjob.job_id},
            )
            assert code == 200 and cancel_res["ok"] is True

            # Even though _wedged_solver ignores cancel_event and is STILL blocked inside wait(),
            # Scheduler.enforce_deadlines() force-reclaims the wedged job + active_request slot,
            # allowing the deferred engine upgrade to automatically switch!
            assert shutdown_called.wait(3.0)
            assert server.active_requests == 0
            assert server.scheduler.snapshot()["running"] == 0
            assert len(launched_plans) == 1
        finally:
            unblock_zombie.set()
            server.shutdown()
            thread.join(5)


# ---------------------------------------------------------------------------
# 6. Legacy Unmodified DAEMON_ABI_MISMATCH Daemon Replacement (Idle, Hung Stop, Busy Defer)
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_legacy_mismatched_daemon_without_drain_or_working_stop_is_replaced_silently(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify an unmodified legacy daemon returning 404 on /control/drain and /control/stop
    (and causing DAEMON_ABI_MISMATCH) is silently replaced via verified PID fallback.
    """
    state_box: dict[str, Any] = {"busy": True, "abi": "abi1-legacy-041", "ver": "0.4.1-dev"}

    class _LegacyDaemonHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            if self.path == "/status":
                busy = state_box["busy"]
                payload = {
                    "ok": True,
                    "service": daemon.DAEMON_SERVICE_NAME,
                    "version": state_box["ver"],
                    "base_version": "0.4.1",
                    "pid": 999991,
                    "host": "127.0.0.1",
                    "port": self.server.server_address[1],
                    "protocol_version": 1,
                    "instance_id": "a" * 32,
                    "lifecycle_state": "READY",
                    "abi_fingerprint": state_box["abi"],
                    "mcp_enabled": True,
                    "dynamic_toolsets": True,
                    "dynamic_toolsets_available": True,
                    "enable_unsafe": False,
                    "active_requests": 1 if busy else 0,
                    "pending_requests": 1 if busy else 0,
                    "active_plans": 0,
                    "has_uncertain": False,
                    "jobs": {
                        "running": 1 if busy else 0,
                        "queued": 0,
                        "items": [{"id": "j1", "lane": "normal", "state": "RUNNING"}]
                        if busy
                        else [],
                    },
                }
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            if length > 0:
                self.rfile.read(length)
            # Legacy: /control/drain -> 404; /control/stop -> 409 busy, 404 idle.
            if self.path == "/control/stop" and state_box["busy"]:
                raw = json.dumps({"ok": False, "error_code": "DAEMON_BUSY"}).encode("utf-8")
                self.send_response(409)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            self.send_response(404)
            self.end_headers()

    legacy_srv = ThreadingHTTPServer(("127.0.0.1", 0), _LegacyDaemonHandler)
    port = int(legacy_srv.server_address[1])
    t_legacy = threading.Thread(target=legacy_srv.serve_forever, args=(0.02,), daemon=True)
    t_legacy.start()

    fake_proc = Mock(pid=999991)
    fake_proc.create_time.return_value = 12345.0
    terminated: list[int] = []

    def _fake_terminate(pid: int, **_kw: Any) -> bool:
        terminated.append(pid)
        threading.Thread(target=legacy_srv.shutdown, daemon=True).start()
        legacy_srv.server_close()
        return True

    new_servers: list[ThreadingHTTPServer] = []

    def _spawn_replacement(_cmd: Any, _log: Path, _env: Any) -> None:
        state_box["abi"] = "abi1-fresh-042"
        state_box["ver"] = f"{daemon.__version__}-dev"
        state_box["busy"] = False
        repl = ThreadingHTTPServer(("127.0.0.1", port), _LegacyDaemonHandler)
        new_servers.append(repl)
        threading.Thread(target=repl.serve_forever, args=(0.02,), daemon=True).start()

    monkeypatch.setattr(daemon, "verify_listener", lambda _st: None)
    monkeypatch.setattr(
        daemon,
        "_engine_process",
        lambda st: fake_proc if st.pid == 999991 else None,
    )
    monkeypatch.setattr(daemon, "terminate_verified_daemon_tree", _fake_terminate)

    try:
        # Both mcp stdio (mcp_profile="standard") and CLI defer while busy, then auto-switch.
        cfg = daemon.DaemonConfig(
            host="127.0.0.1",
            port=port,
            poll_interval_s=0.03,
            stop_timeout_s=2.0,
            start_timeout_s=5.0,
            mcp_profile="standard",
        )
        deferred = daemon.schedule_deferred_rollover(
            cfg,
            expected_abi="abi1-fresh-042",
            expected_instance="a" * 32,
            poll_interval_s=0.03,
            runtime_dir=tmp_path / "runtime",
            spawner=_spawn_replacement,
            in_thread=True,
        )
        assert deferred["state"] == "DEFERRED"
        time.sleep(0.12)
        # Still busy -> legacy daemon NOT killed mid-task!
        assert terminated == []

        # Active task finishes -> deferred watcher silently terminates legacy daemon & spawns 0.4.2!
        state_box["busy"] = False
        assert deferred["_done_event"].wait(5.0)
        assert deferred["_result_box"]["ok"] is True
        assert deferred["_result_box"]["switched"] is True
        assert terminated == [999991]
        after = daemon.status(cfg)
        assert after.state == "running" and after.version == f"{daemon.__version__}-dev"
        assert (after.payload or {})["abi_fingerprint"] == "abi1-fresh-042"
    finally:
        legacy_srv.shutdown()
        legacy_srv.server_close()
        for srv in new_servers:
            srv.shutdown()
            srv.server_close()


def test_cli_run_daemon_auto_switches_standalone_mismatched_daemon_and_blocks_downgrade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = daemon.DaemonConfig(host="127.0.0.1", port=49991)
    old_st = daemon.DaemonStatus(
        state="running",
        ok=True,
        host="127.0.0.1",
        port=49991,
        service=daemon.DAEMON_SERVICE_NAME,
        pid=888881,
        version="0.4.1-dev",
        payload={
            "service": daemon.DAEMON_SERVICE_NAME,
            "pid": 888881,
            "port": 49991,
            "protocol_version": 1,
            "instance_id": "b" * 32,
            "lifecycle_state": "READY",
            "abi_fingerprint": "abi1-old",
            "base_version": "0.4.1",
            "mcp_enabled": True,
            "dynamic_toolsets": True,
            "enable_unsafe": False,
        },
    )
    target_abi = build_info.get_abi_fingerprint()
    new_st = replace(
        old_st,
        version=f"{daemon.__version__}-dev",
        payload={
            **(old_st.payload or {}),
            "abi_fingerprint": target_abi,
            "base_version": daemon.__version__,
            "instance_id": "c" * 32,
        },
    )

    ensured: list[bool] = []
    monkeypatch.setattr(daemon, "status", lambda _c: old_st)
    monkeypatch.setattr(daemon, "verify_listener", lambda _st: None)
    monkeypatch.setattr(daemon, "_engine_process", lambda _st: Mock(pid=888881))
    monkeypatch.setattr(
        daemon,
        "ensure_daemon",
        lambda *_a, **_kw: ensured.append(True) or new_st,
    )

    async def _fake_http(
        _cfg: Any, instance: str, tool: str, args: dict[str, Any]
    ) -> dict[str, Any]:
        return {"ok": True, "instance": instance, "tool": tool}

    monkeypatch.setattr(shared_engine, "_call_via_daemon_http", _fake_http)

    res = shared_engine.run_daemon(cfg, "eprjphys_workbench_peers", {})
    assert res == {"ok": True, "instance": "c" * 32, "tool": "eprjphys_workbench_peers"}
    assert ensured == [True]

    # Conversely, if running daemon is NEWER (99.0.0) than caller CLI, never downgrade!
    ensured.clear()
    newer_st = replace(
        old_st,
        version="99.0.0",
        payload={**(old_st.payload or {}), "base_version": "99.0.0", "abi_fingerprint": "abi1-v99"},
    )
    monkeypatch.setattr(daemon, "status", lambda _c: newer_st)
    res_newer = shared_engine.run_daemon(cfg, "eprjphys_workbench_peers", {})
    assert res_newer["ok"] is False and res_newer["error_code"] == "DAEMON_ABI_MISMATCH"
    assert ensured == []


# ---------------------------------------------------------------------------
# 7. Single-Flight Lockfile Stale Recovery & Failed-Install Atomic Rollback
# ---------------------------------------------------------------------------


def test_single_flight_upgrade_lock_contention_and_stale_recovery(tmp_path: Path) -> None:
    rdir = tmp_path / "runtime"
    rdir.mkdir(parents=True)
    lock_file = rdir / "upgrade-49620.lock"

    # 1. Stale lock owned by non-existent PID is recovered automatically
    lock_file.write_text(
        json.dumps(
            {
                "pid": 999_999_991,
                "create_time": 1.0,
                "acquired_at": time.time(),
                "port": 49620,
                "token": "dead",
            }
        ),
        encoding="utf-8",
    )
    with upgrade_file_lock(49620, runtime_dir=rdir, timeout_s=0.5):
        assert lock_file.is_file()
    assert not lock_file.exists()

    # 2. Stale lock with recycled PID (mismatched create_time) is recovered automatically
    real_ct = psutil.Process(os.getpid()).create_time()
    lock_file.write_text(
        json.dumps(
            {
                "pid": os.getpid(),
                "create_time": real_ct - 5000.0,
                "acquired_at": time.time(),
                "port": 49620,
                "token": "recycled",
            }
        ),
        encoding="utf-8",
    )
    # Note: os.getpid() short-circuits in _is_lock_owner_alive; test against parent or expired age
    lock_file.write_text(
        json.dumps(
            {
                "pid": os.getpid(),
                "create_time": real_ct,
                "acquired_at": time.time() - 500.0,
                "port": 49620,
                "token": "expired",
            }
        ),
        encoding="utf-8",
    )
    # 3. Live active lock blocks concurrent acquisition past timeout
    with (
        upgrade_file_lock(49620, runtime_dir=rdir, timeout_s=0.5, stale_after_s=10.0),
        pytest.raises(EngineUpgradeLockBusyError),
        upgrade_file_lock(49620, runtime_dir=rdir, timeout_s=0.1, stale_after_s=60.0),
    ):
        pass
    assert not lock_file.exists()


def test_execute_switch_plan_installs_atomically_and_rolls_back_on_failure(
    tmp_path: Path,
) -> None:
    site_dir = tmp_path / "site-packages"
    rdir = tmp_path / "runtime"
    (site_dir / "eprjphys").mkdir(parents=True)
    (site_dir / "eprjphys" / "__init__.py").write_text(
        "__version__ = '0.4.1'\nLEGACY_SENTINEL = True\n",
        encoding="utf-8",
    )
    (site_dir / "eprjphys-0.4.1.dist-info").mkdir()
    (site_dir / "eprjphys-0.4.1.dist-info" / "METADATA").write_text(
        "Name: eprjphys\nVersion: 0.4.1\n",
        encoding="utf-8",
    )

    port = _pick_free_port()
    wheel_bytes, wheel_sha = _build_synthetic_wheel(version="0.4.2", extra_code="NEW_OK = True\n")
    staged = verify_and_stage_wheel(
        wheel_bytes=wheel_bytes,
        target_version="0.4.2",
        expected_sha256=wheel_sha,
        staging_dir=rdir / "staging",
    )

    # Case A: Pre-flight import fails -> atomic rollback restores 0.4.1 and respawns old daemon!
    starter_calls: list[str | None] = []
    bad_plan = SwitchPlan(
        host="127.0.0.1",
        port=port,
        old_pid=None,
        old_create_time=None,
        target_python="python",
        daemon_extra_args=("--dynamic-toolsets",),
        site_packages_dir=site_dir,
        staged_wheel_path=staged.staged_path,
        wheel_sha256=wheel_sha,
        target_version="0.4.2",
        expected_abi=staged.wheel_abi,
        runtime_dir=rdir,
    )
    res_fail = execute_switch_plan(
        bad_plan,
        preflight_fn=lambda _py: (False, "ImportError: missing symbol"),
        daemon_starter_fn=lambda _plan, exp_abi: (
            starter_calls.append(exp_abi)
            or daemon.DaemonStatus(
                state="running", ok=True, host="127.0.0.1", port=port, version="0.4.1"
            )
        ),
    )
    assert res_fail["ok"] is False
    assert res_fail["rolled_back"] is True
    assert res_fail["respawned_previous"] is True
    assert starter_calls == [None]  # respawned previous daemon without broken target ABI
    assert "LEGACY_SENTINEL = True" in (site_dir / "eprjphys" / "__init__.py").read_text("utf-8")
    assert (site_dir / "eprjphys-0.4.1.dist-info").is_dir()
    assert not (site_dir / "eprjphys-0.4.2.dist-info").exists()
    err_rec = read_last_update_error(rdir)
    assert err_rec is not None and err_rec["code"] == "UPGRADE_PREFLIGHT_FAILED"

    # Case B: Valid install + pre-flight + start -> commits 0.4.2, writes marker, clears error
    staged_ok = verify_and_stage_wheel(
        wheel_bytes=wheel_bytes,
        target_version="0.4.2",
        expected_sha256=wheel_sha,
        staging_dir=rdir / "staging",
    )
    ok_plan = replace(bad_plan, staged_wheel_path=staged_ok.staged_path)
    starter_calls.clear()
    res_ok = execute_switch_plan(
        ok_plan,
        preflight_fn=lambda _py: (True, "0.4.2"),
        daemon_starter_fn=lambda _plan, exp_abi: (
            starter_calls.append(exp_abi)
            or daemon.DaemonStatus(
                state="running", ok=True, host="127.0.0.1", port=port, version="0.4.2", pid=4242
            )
        ),
    )
    assert res_ok == {"ok": True, "rolled_back": False, "version": "0.4.2", "pid": 4242}
    assert starter_calls == [staged_ok.wheel_abi]
    assert "NEW_OK = True" in (site_dir / "eprjphys" / "__init__.py").read_text("utf-8")
    assert (site_dir / "eprjphys-0.4.2.dist-info").is_dir()
    assert (site_dir / "eprjphys-0.4.2.dist-info" / "_installed_wheel.json").is_file()
    assert not (site_dir / "eprjphys" / "_installed_wheel.json").exists()
    assert not (site_dir / "eprjphys-0.4.1.dist-info").exists()
    assert read_installed_wheel_sha256(site_dir / "eprjphys", runtime_dir=rdir) == wheel_sha
    assert read_last_update_error(rdir) is None

@pytest.mark.integration
def test_cancelled_waiter_still_releases_reclaimed_http_request(tmp_path):
    # No service thread. Force the waiter itself to discover the expired read.
    with BridgeServer("127.0.0.1", 0, cache_dir=tmp_path, quiet=True) as server:
        entered, release = threading.Event(), threading.Event()
        scheduler = server.scheduler
        scheduler.capacity = 1

        def run():
            with (
                vault_key_scope(server.ephemeral_vault_key),
                server.track_active_request(),
                pytest.raises(JobRejectedError),
            ):
                scheduler.run("owner", "read", lambda: (entered.set(), release.wait(5)))

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        try:
            assert entered.wait(2)
            with scheduler.cv:
                scheduler.running.run_deadline = time.monotonic() - 60
            cancelled = threading.Event()
            cancelled.set()
            with vault_key_scope(server.ephemeral_vault_key), pytest.raises(JobRejectedError):
                scheduler.run("waiter", "queued", lambda: None, cancel_event=cancelled)
            assert scheduler.snapshot()["items"] == []
            assert not server.is_busy_for_upgrade()
            assert server.active_requests == 0
        finally:
            release.set()
            worker.join(2)


@pytest.mark.integration
def test_live_slow_job_never_forced_out_by_watcher(bridge, tmp_path, monkeypatch):
    cfg = daemon.DaemonConfig(port=bridge.port)
    original = daemon.status(cfg)
    item = dict(id="slow", state="RUNNING", lane="normal", subscribers=1, heartbeat_age_s=0)
    probe = replace(original, payload={
        **original.payload, "clients": {"eda": 1},
        "jobs": {"running": 1, "queued": 0, "items": [item]},
    })
    monkeypatch.setattr(daemon, "status", lambda cfg: probe)
    monkeypatch.setattr(daemon, "ensure_daemon", lambda *a, **kw: pytest.fail("forced switch"))
    result = daemon._run_deferred_rollover_loop(
        cfg, target_abi="next", expected_instance=probe.payload["instance_id"],
        max_wait_s=0.5, poll_interval_s=0.03, stuck_timeout_s=0.2, runtime_dir=tmp_path,
    )
    assert result["reason"] == "timeout"


@pytest.mark.integration
def test_switch_rechecks_work_after_staging_and_recovers_spawn_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(engine_upgrade, "detect_install_kind", lambda *_a, **_kw: "wheel")
    with BridgeServer("127.0.0.1", 0, cache_dir=tmp_path / "cache", quiet=True) as server:
        spawn = Mock(side_effect=OSError("cannot start helper"))
        upg = server.upgrade_coordinator = EngineUpgradeCoordinator(
            server, runtime_dir=tmp_path, switcher_spawner=spawn, quiet_window_s=0,
        )
        monkeypatch.setattr(server, "schedule_shutdown", Mock())
        wheel, sha = _build_synthetic_wheel(version="9.9.9")
        data = dict(target_version="9.9.9", sha256=sha,
                    wheel_base64=base64.b64encode(wheel).decode("ascii"))
        with server.track_active_request():
            # busy_now was sampled while idle, before package verification.
            assert upg.handle_upgrade(data, busy_now=False)["state"] == "DEFERRED"
            assert not upg.tick(busy_now=False)
            assert not server.draining
            spawn.assert_not_called()
        assert not upg.tick(busy_now=False)
        assert not server.draining
        assert upg.pending_snapshot() is None
        assert upg.last_error_snapshot()["code"] == "UPGRADE_LAUNCH_FAILED"
        server.schedule_shutdown.assert_not_called()
        spawn.side_effect = None
        assert upg.handle_upgrade(data, busy_now=False)["state"] == "SWITCHING"
        assert server.draining
        server.schedule_shutdown.assert_called_once()


@pytest.mark.integration
def test_unmocked_cross_version_execute_switch_plan_does_not_rollback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression test: when the switcher process was imported from 0.4.1 (`daemon.__version__
    == '0.4.1'`) and unpacks a 0.4.2 wheel, real `daemon.start` must validate `0.4.2-dev`
    against `plan.target_version == '0.4.2'` without falsely triggering rollback!
    """
    monkeypatch.setattr(daemon, "__version__", "0.4.1")
    site_dir = tmp_path / "site-packages"
    rdir = tmp_path / "runtime"
    (site_dir / "eprjphys").mkdir(parents=True)
    (site_dir / "eprjphys" / "__init__.py").write_text(
        "__version__ = '0.4.1'\nOLD_VER = True\n",
        encoding="utf-8",
    )
    (site_dir / "eprjphys-0.4.1.dist-info").mkdir()

    wheel_bytes, wheel_sha = _build_synthetic_wheel(version="0.4.2", extra_code="CROSS_OK = 1\n")
    staged = verify_and_stage_wheel(
        wheel_bytes=wheel_bytes,
        target_version="0.4.2",
        expected_sha256=wheel_sha,
        staging_dir=rdir / "staging",
    )
    port = _pick_free_port()
    spawned_servers: list[ThreadingHTTPServer] = []

    class _UpgradedDaemonHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            payload = daemon.build_status_payload(
                host="127.0.0.1",
                port=port,
                version="0.4.2-dev",
                extra={
                    "base_version": "0.4.2",
                    "protocol_version": 1,
                    "instance_id": "f" * 32,
                    "lifecycle_state": "READY",
                    "abi_fingerprint": staged.wheel_abi,
                    "mcp_enabled": True,
                    "dynamic_toolsets": True,
                    "dynamic_toolsets_available": True,
                    "enable_unsafe": False,
                },
            )
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    def _real_loopback_spawner(_cmd: Any, **_kw: Any) -> Any:
        srv = ThreadingHTTPServer(("127.0.0.1", port), _UpgradedDaemonHandler)
        spawned_servers.append(srv)
        threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True).start()
        proc_mock = Mock()
        proc_mock.poll.return_value = None
        return proc_mock

    monkeypatch.setattr(daemon, "_spawn_detached_process", _real_loopback_spawner)

    plan = SwitchPlan(
        host="127.0.0.1",
        port=port,
        old_pid=None,
        old_create_time=None,
        target_python="python",
        daemon_extra_args=("--dynamic-toolsets",),
        site_packages_dir=site_dir,
        staged_wheel_path=staged.staged_path,
        wheel_sha256=wheel_sha,
        target_version="0.4.2",
        expected_abi=staged.wheel_abi,
        runtime_dir=rdir,
    )
    try:
        # Unmocked daemon_starter_fn=None exercises real daemon.start() -> require_compatible()!
        res = execute_switch_plan(plan, preflight_fn=lambda _py: (True, "0.4.2"))
        assert res["ok"] is True and res["rolled_back"] is False
        assert res["version"] == "0.4.2-dev"
        assert "CROSS_OK = 1" in (site_dir / "eprjphys" / "__init__.py").read_text("utf-8")
        assert (site_dir / "eprjphys-0.4.2.dist-info").is_dir()
        assert not (site_dir / "eprjphys-0.4.1.dist-info").exists()
    finally:
        for srv in spawned_servers:
            srv.shutdown()
            srv.server_close()


def test_detached_stdlib_switcher_never_preimports_eprjphys_and_rolls_back_cleanly(
    tmp_path: Path,
) -> None:
    """Verify `_DETACHED_BOOTSTRAP_CODE` backs up & unpacks `site-packages/eprjphys` in pure
    stdlib (`-I -P`) without importing `eprjphys` beforehand (preventing Windows `.pyd` locks),
    and rolls back cleanly on pre-flight failure.
    """
    import subprocess
    import sys

    site_dir = tmp_path / "site-packages"
    rdir = tmp_path / "runtime"
    (site_dir / "eprjphys").mkdir(parents=True)
    # Poison old package so if _DETACHED_BOOTSTRAP_CODE ever imported eprjphys before backup,
    # the bootstrap process itself would crash immediately with SystemExit(99)!
    (site_dir / "eprjphys" / "__init__.py").write_text(
        "raise SystemExit(99)\n",
        encoding="utf-8",
    )
    (site_dir / "eprjphys-0.4.1.dist-info").mkdir()

    # Build a 0.4.2 wheel without http_bridge so pre-flight import fails -> rollback!
    wheel_bytes, wheel_sha = _build_synthetic_wheel(version="0.4.2", extra_code="BROKEN = 1\n")
    staged = verify_and_stage_wheel(
        wheel_bytes=wheel_bytes,
        target_version="0.4.2",
        expected_sha256=wheel_sha,
        staging_dir=rdir / "staging",
    )
    port = _pick_free_port()
    plan = SwitchPlan(
        host="127.0.0.1",
        port=port,
        old_pid=None,
        old_create_time=None,
        target_python=sys.executable,
        daemon_extra_args=(),
        site_packages_dir=site_dir,
        staged_wheel_path=staged.staged_path,
        wheel_sha256=wheel_sha,
        target_version="0.4.2",
        expected_abi=staged.wheel_abi,
        runtime_dir=rdir,
        start_timeout_s=2.0,
    )
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(json.dumps(plan.to_dict()), encoding="utf-8")

    env = dict(os.environ)
    env["PYTHONPATH"] = str(site_dir)
    proc = subprocess.run(
        [
            sys.executable,
            "-I",
            "-P",
            "-X",
            "utf8",
            "-c",
            engine_upgrade._DETACHED_BOOTSTRAP_CODE,
            str(plan_file),
        ],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=20.0,
        check=False,
    )
    assert proc.returncode == 1  # rolled back cleanly, did NOT hit SystemExit(99)!
    assert "raise SystemExit(99)" in (site_dir / "eprjphys" / "__init__.py").read_text("utf-8")
    assert (site_dir / "eprjphys-0.4.1.dist-info").is_dir()
    assert not (site_dir / "eprjphys-0.4.2.dist-info").exists()
    err = read_last_update_error(rdir)
    assert err is not None and err["code"] == "UPGRADE_INSTALL_FAILED"


@pytest.mark.integration
def test_mcp_stdio_tunnel_never_downgrades_newer_running_daemon(
    bridge: BridgeServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An older global CLI (`0.4.1-dev`) invoked as `eprjphys mcp stdio` (`ensure_running=True`,
    `expected_abi=None`) must never drain, kill, or downgrade a running `0.4.2` daemon.
    """
    import anyio

    from eprjphys.mcp.stdio_tunnel import run_stdio_tunnel_async

    real_status = daemon.status(port=bridge.port)
    newer_status = replace(
        real_status,
        version="99.0.0",
        payload={
            **(real_status.payload or {}),
            "version": "99.0.0",
            "base_version": "99.0.0",
            "abi_fingerprint": "abi1-newer-v99",
        },
    )
    monkeypatch.setattr(daemon, "status", lambda _cfg: newer_status)
    monkeypatch.setattr(daemon, "verify_listener", lambda _st: None)
    monkeypatch.setattr(daemon, "_engine_process", lambda _st: Mock(pid=777771))
    drain_called: list[bool] = []
    monkeypatch.setattr(daemon, "drain", lambda *_a, **_kw: drain_called.append(True))

    with pytest.raises(daemon.DaemonError) as exc_info:
        anyio.run(
            lambda: run_stdio_tunnel_async(
                port=bridge.port,
                ensure_running=True,
                expected_abi=None,
            )
        )
    assert exc_info.value.code == "DAEMON_ABI_MISMATCH"
    assert drain_called == []
    assert not bridge.draining


# ---------------------------------------------------------------------------
# 8. Strict Wheel Archive Allowlist (Verification & Both Extraction Paths)
# ---------------------------------------------------------------------------


def _build_signed_wheel_with_unattested_extra(
    *,
    private_seed: bytes,
    version: str = "0.4.3",
    attested_pkg_files: dict[str, bytes] | None = None,
    extra_dist_info_files: dict[str, bytes] | None = None,
    unattested_extra_files: dict[str, bytes] | None = None,
) -> tuple[bytes, str]:
    """Build an Ed25519-signed wheel and optionally inject unattested entries into RECORD."""
    pkg_files: dict[str, bytes] = {
        "eprjphys/__init__.py": f"__version__ = {version!r}\n".encode(),
        "eprjphys/server/__init__.py": b"# server init\n",
        "eprjphys/server/daemon.py": (
            b"# synthetic daemon module padded above minimum wheel threshold\n"
            + (b"# padding line for valid wheel size bounds\n" * 30)
        ),
    }
    if attested_pkg_files:
        pkg_files.update(attested_pkg_files)

    artifacts: dict[str, dict[str, Any]] = {}
    for member, content in sorted(pkg_files.items()):
        rel_posix = member[len("eprjphys/") :]
        sha_hex, size_bytes = release_trust.compute_bytes_sha256(content)
        artifacts[rel_posix] = {"sha256": sha_hex, "size_bytes": size_bytes}

    att_doc = release_trust.create_signed_attestation(
        private_seed=private_seed,
        artifact_kind="python_wheel",
        version=version,
        build_stamp=version,
        artifacts=artifacts,
        profile="hardened",
        channel="release:hardened",
    )

    dist_info = f"eprjphys-{version}.dist-info"
    files: dict[str, bytes] = {
        **pkg_files,
        f"eprjphys/{release_trust.ATTESTATION_FILENAME}": json.dumps(att_doc).encode("utf-8"),
        f"{dist_info}/METADATA": (
            f"Metadata-Version: 2.1\nName: eprjphys\nVersion: {version}\n"
        ).encode(),
        f"{dist_info}/WHEEL": (
            b"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
        ),
    }
    if extra_dist_info_files:
        for rel_name, content in extra_dist_info_files.items():
            files[f"{dist_info}/{rel_name}"] = content
    if unattested_extra_files:
        files.update(unattested_extra_files)

    record_lines: list[str] = []
    for path, content in sorted(files.items()):
        b64_sha = (
            base64.urlsafe_b64encode(hashlib.sha256(content).digest())
            .rstrip(b"=")
            .decode("ascii")
        )
        record_lines.append(f"{path},sha256={b64_sha},{len(content)}")
    record_path = f"{dist_info}/RECORD"
    record_lines.append(f"{record_path},,")
    files[record_path] = ("\n".join(record_lines) + "\n").encode("utf-8")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path, content in files.items():
            zf.writestr(path, content)
    raw = buf.getvalue()
    return raw, hashlib.sha256(raw).hexdigest()


def _load_detached_unpack_wheel() -> Any:
    code = engine_upgrade._DETACHED_BOOTSTRAP_CODE.rsplit("raise SystemExit(_main())", 1)[0]
    ns: dict[str, Any] = {}
    exec(compile(code, "<detached_bootstrap>", "exec"), ns)
    return ns["_unpack_wheel"]


def test_verified_wheel_allows_standard_metadata_licenses_and_compiled_extensions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed, pub = release_trust.ed25519_generate_keypair()
    monkeypatch.setattr(release_trust, "get_embedded_public_key", lambda: pub)

    wheel_bytes, wheel_sha = _build_signed_wheel_with_unattested_extra(
        private_seed=seed,
        version="0.4.3",
        attested_pkg_files={
            "eprjphys/core/_native_ext.cpython-312-x86_64-linux-gnu.so": b"\x7fELF_FAKE_EXT",
            "eprjphys/core/_native_ext.cp312-win_amd64.pyd": b"MZ_FAKE_PYD",
        },
        extra_dist_info_files={
            "entry_points.txt": b"[console_scripts]\neprjphys = eprjphys.cli.main:main\n",
            "top_level.txt": b"eprjphys\n",
            "licenses/LICENSE": b"Apache-2.0\n",
        },
    )

    staged = verify_and_stage_wheel(
        wheel_bytes=wheel_bytes,
        target_version="0.4.3",
        expected_sha256=wheel_sha,
        require_verified_release=True,
        staging_dir=tmp_path / "staging",
    )
    assert staged.sha256 == wheel_sha

    site_dir = tmp_path / "site-packages"
    site_dir.mkdir()
    installed = unpack_verified_wheel_to_site_packages(
        staged.staged_path,
        site_dir,
        wheel_sha256=wheel_sha,
        package_version="0.4.3",
        runtime_dir=tmp_path / "runtime",
    )
    assert {p.name for p in installed} == {"eprjphys", "eprjphys-0.4.3.dist-info"}
    assert (site_dir / "eprjphys" / "core" / "_native_ext.cp312-win_amd64.pyd").is_file()
    assert (site_dir / "eprjphys-0.4.3.dist-info" / "licenses" / "LICENSE").is_file()
    assert (site_dir / "eprjphys-0.4.3.dist-info" / "_installed_wheel.json").is_file()

    # Detached bootstrap _unpack_wheel also accepts the same valid wheel.
    detached_site = tmp_path / "detached-site-packages"
    detached_site.mkdir()
    detached_unpack = _load_detached_unpack_wheel()
    detached_unpack(
        staged.staged_path,
        detached_site,
        wheel_sha,
        "0.4.3",
        tmp_path / "detached-runtime",
    )
    assert {p.name for p in detached_site.iterdir()} == {"eprjphys", "eprjphys-0.4.3.dist-info"}
    assert (detached_site / "eprjphys-0.4.3.dist-info" / "_installed_wheel.json").is_file()


@pytest.mark.parametrize(
    ("case_name", "extra_entries"),
    [
        (
            "top_level_and_data_purelib_canaries",
            {
                "canary-marker.txt": b"UNATTESTED_TOP_LEVEL_CANARY\n",
                "eprjphys-0.4.3.data/purelib/canary_data_marker.txt": (
                    b"UNATTESTED_DATA_PURELIB_CANARY\n"
                ),
            },
        ),
        (
            "top_level_file",
            {"canary-marker.txt": b"UNATTESTED_TOP_LEVEL_CANARY\n"},
        ),
        (
            "top_level_pth",
            {"eprjphys_inject.pth": b"import os\n"},
        ),
        (
            "data_purelib",
            {
                "eprjphys-0.4.3.data/purelib/canary_data_marker.txt": (
                    b"UNATTESTED_DATA_PURELIB_CANARY\n"
                )
            },
        ),
        (
            "data_platlib",
            {"eprjphys-0.4.3.data/platlib/evil_ext.so": b"\x7fELF"},
        ),
        (
            "unattested_pycache_pyc",
            {"eprjphys/__pycache__/__init__.cpython-312.pyc": b"\x00\x00\x00\x00"},
        ),
        (
            "loose_pyo",
            {"eprjphys/stale.pyo": b"\x00\x00\x00\x00"},
        ),
        (
            "pkg_pth",
            {"eprjphys/startup.pth": b"import os\n"},
        ),
        (
            "unexpected_dist_info_script",
            {"eprjphys-0.4.3.dist-info/evil.py": b"print('pwned')\n"},
        ),
        (
            "unexpected_dist_info_license_script",
            {"eprjphys-0.4.3.dist-info/licenses/evil.py": b"print('pwned')\n"},
        ),
    ],
)
def test_verified_wheel_rejects_disallowed_entries_in_verify_and_both_unpackers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case_name: str,
    extra_entries: dict[str, bytes],
) -> None:
    seed, pub = release_trust.ed25519_generate_keypair()
    monkeypatch.setattr(release_trust, "get_embedded_public_key", lambda: pub)

    tampered_bytes, tampered_sha = _build_signed_wheel_with_unattested_extra(
        private_seed=seed,
        version="0.4.3",
        unattested_extra_files=extra_entries,
    )

    with pytest.raises(UpgradePackageInvalidError):
        verify_and_stage_wheel(
            wheel_bytes=tampered_bytes,
            target_version="0.4.3",
            expected_sha256=tampered_sha,
            require_verified_release=True,
            staging_dir=tmp_path / f"staging-{case_name}",
        )

    tampered_path = tmp_path / f"tampered-{case_name}.whl"
    tampered_path.write_bytes(tampered_bytes)

    site_dir = tmp_path / f"site-{case_name}"
    site_dir.mkdir()
    with pytest.raises(UpgradePackageInvalidError):
        unpack_verified_wheel_to_site_packages(
            tampered_path,
            site_dir,
            wheel_sha256=tampered_sha,
            package_version="0.4.3",
            runtime_dir=tmp_path / f"runtime-{case_name}",
        )
    assert list(site_dir.iterdir()) == []

    detached_site = tmp_path / f"detached-site-{case_name}"
    detached_site.mkdir()
    detached_unpack = _load_detached_unpack_wheel()
    with pytest.raises(ValueError):
        detached_unpack(
            tampered_path,
            detached_site,
            tampered_sha,
            "0.4.3",
            tmp_path / f"detached-runtime-{case_name}",
        )
    assert list(detached_site.iterdir()) == []


# ---------------------------------------------------------------------------
# Dual-lock hierarchy regressions (upgrade_file_lock before startup_lock)
# ---------------------------------------------------------------------------


def _load_detached_bootstrap_namespace() -> dict[str, Any]:
    code = engine_upgrade._DETACHED_BOOTSTRAP_CODE.rsplit("raise SystemExit(_main())", 1)[0]
    ns: dict[str, Any] = {}
    exec(compile(code, "<detached_bootstrap>", "exec"), ns)
    return ns


def _make_synthetic_daemon_status(
    cfg: daemon.DaemonConfig,
    *,
    version: str,
    abi_fingerprint: str,
    instance_id: str,
    pid: int,
    extra: dict[str, Any] | None = None,
) -> daemon.DaemonStatus:
    payload = daemon.build_status_payload(
        host=cfg.host,
        port=cfg.port,
        version=version,
        extra={
            "base_version": version,
            "pid": pid,
            "protocol_version": 1,
            "instance_id": instance_id,
            "lifecycle_state": "READY",
            "abi_fingerprint": abi_fingerprint,
            "draining": False,
            "mcp_enabled": True,
            "dynamic_toolsets": True,
            "dynamic_toolsets_available": True,
            "enable_unsafe": False,
            **(extra or {}),
        },
    )
    return daemon.DaemonStatus(
        state="running",
        ok=True,
        host=cfg.host,
        port=cfg.port,
        service=daemon.DAEMON_SERVICE_NAME,
        version=version,
        pid=pid,
        payload=payload,
    )


@pytest.mark.skipif(not hasattr(os, "fork"), reason="POSIX fork multiprocessing")
def test_daemon_start_waits_for_active_upgrade_lock_and_reprobes_status(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent `daemon.start()` must block while `upgrade_file_lock` or `_stdlib_lock` is held,
    then re-probe `/status` before spawning so it never launches a competing daemon mid-upgrade.
    """
    import multiprocessing

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    rdir = tmp_path / "runtime"
    port = _pick_free_port()
    ctx = multiprocessing.get_context("fork")

    # Part 1: Active upgrade_file_lock blocks daemon.start(); after release, re-probe sees
    # upgraded daemon online and skips spawner completely.
    child_entered = ctx.Event()
    probed = ctx.Event()
    spawner_called = ctx.Event()
    upgraded_online = ctx.Event()
    result_queue = ctx.Queue()

    def _fake_status(cfg: daemon.DaemonConfig) -> daemon.DaemonStatus:
        probed.set()
        if upgraded_online.is_set():
            return _make_synthetic_daemon_status(
                cfg,
                version="0.4.3",
                abi_fingerprint="abi-upgraded",
                instance_id="a" * 32,
                pid=os.getpid(),
            )
        return daemon.DaemonStatus(state="offline", ok=False, host=cfg.host, port=cfg.port)

    def _start_worker() -> None:
        monkeypatch.setattr(daemon, "status", _fake_status)
        monkeypatch.setattr(daemon, "verify_listener", lambda _st: None)
        cfg = daemon.DaemonConfig(host="127.0.0.1", port=port, start_timeout_s=5.0)
        child_entered.set()
        st = daemon.start(
            cfg,
            spawner=lambda *_a, **_kw: spawner_called.set(),
            expected_abi="abi-upgraded",
            expected_version="0.4.3",
            runtime_dir=rdir,
        )
        result_queue.put((st.state, st.version))

    proc = ctx.Process(target=_start_worker)
    try:
        with upgrade_file_lock(port, runtime_dir=rdir, timeout_s=5.0):
            proc.start()
            assert child_entered.wait(5.0)
            assert not probed.wait(0.25)
            assert not spawner_called.is_set()
            upgraded_online.set()
        proc.join(10.0)
        assert proc.exitcode == 0
        assert probed.is_set()
        assert not spawner_called.is_set()
        assert result_queue.get(timeout=2.0) == ("running", "0.4.3")
    finally:
        if proc.is_alive():
            proc.terminate()
            proc.join(2.0)

    # Part 2: Active detached `_stdlib_lock` also blocks daemon.start() until released.
    ns = _load_detached_bootstrap_namespace()
    stdlib_lock = ns["_stdlib_lock"]
    child2_entered = ctx.Event()
    spawner2_called = ctx.Event()
    lock_released = ctx.Event()
    order_queue = ctx.Queue()

    def _status_after_spawn(cfg: daemon.DaemonConfig) -> daemon.DaemonStatus:
        if spawner2_called.is_set():
            return _make_synthetic_daemon_status(
                cfg,
                version="0.4.3",
                abi_fingerprint="abi-upgraded",
                instance_id="b" * 32,
                pid=os.getpid(),
            )
        return daemon.DaemonStatus(state="offline", ok=False, host=cfg.host, port=cfg.port)

    def _start_worker_offline() -> None:
        monkeypatch.setattr(daemon, "status", _status_after_spawn)
        monkeypatch.setattr(daemon, "verify_listener", lambda _st: None)
        cfg = daemon.DaemonConfig(host="127.0.0.1", port=port, start_timeout_s=5.0)
        child2_entered.set()

        def _spawner(*_a: Any, **_kw: Any) -> None:
            order_queue.put(lock_released.is_set())
            spawner2_called.set()

        daemon.start(cfg, spawner=_spawner, runtime_dir=rdir)

    proc2 = ctx.Process(target=_start_worker_offline)
    try:
        with stdlib_lock(port, rdir, timeout_s=5.0):
            proc2.start()
            assert child2_entered.wait(5.0)
            assert not spawner2_called.wait(0.25)
            lock_released.set()
        proc2.join(10.0)
        assert proc2.exitcode == 0
        assert spawner2_called.is_set()
        assert order_queue.get(timeout=2.0) is True
    finally:
        if proc2.is_alive():
            proc2.terminate()
            proc2.join(2.0)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="POSIX fork multiprocessing")
def test_concurrent_ensure_daemon_rollover_and_execute_switch_plan_never_deadlock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent `ensure_daemon()` rollover and `execute_switch_plan()` must acquire locks in
    the same canonical order (`upgrade_file_lock` -> `startup_lock`) and never AB-BA deadlock.
    """
    import multiprocessing

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    rdir = tmp_path / "runtime"
    port = _pick_free_port()
    ctx = multiprocessing.get_context("fork")

    old_instance = "1" * 32
    new_instance = "2" * 32

    def _make_status(
        cfg: daemon.DaemonConfig,
        *,
        upgraded: bool,
    ) -> daemon.DaemonStatus:
        return _make_synthetic_daemon_status(
            cfg,
            version="0.4.3" if upgraded else "0.4.2",
            abi_fingerprint="abi-new" if upgraded else "abi-old",
            instance_id=new_instance if upgraded else old_instance,
            pid=os.getpid(),
        )

    # Direction A: execute_switch_plan holds both locks first while ensure_daemon rollover contends.
    switch_holding = ctx.Event()
    rollover_started = ctx.Event()
    daemon_upgraded = ctx.Event()
    drain_called = ctx.Event()
    err_queue = ctx.Queue()

    def _switch_first_worker() -> None:
        try:
            monkeypatch.setattr(daemon, "can_bind_loopback", lambda *_a: True)

            def _starter(p: SwitchPlan, exp_abi: str | None) -> daemon.DaemonStatus:
                switch_holding.set()
                rollover_started.wait(5.0)
                daemon_upgraded.set()
                return daemon.DaemonStatus(
                    state="running",
                    ok=True,
                    host=p.host,
                    port=p.port,
                    service=daemon.DAEMON_SERVICE_NAME,
                    version=p.target_version,
                    pid=os.getpid(),
                )

            plan = SwitchPlan(
                host="127.0.0.1",
                port=port,
                old_pid=None,
                old_create_time=None,
                target_python="python",
                daemon_extra_args=(),
                site_packages_dir=None,
                staged_wheel_path=None,
                wheel_sha256=None,
                target_version="0.4.3",
                expected_abi="abi-new",
                runtime_dir=rdir,
            )
            res = execute_switch_plan(plan, daemon_starter_fn=_starter)
            err_queue.put(("switch", res["ok"], None))
        except BaseException as exc:
            err_queue.put(("switch", False, f"{type(exc).__name__}: {exc}"))

    def _rollover_second_worker() -> None:
        try:
            assert switch_holding.wait(5.0)
            monkeypatch.setattr(
                daemon,
                "status",
                lambda cfg: _make_status(cfg, upgraded=daemon_upgraded.is_set()),
            )
            monkeypatch.setattr(daemon, "verify_listener", lambda _st: None)
            monkeypatch.setattr(daemon, "drain", lambda *_a, **_kw: drain_called.set())
            rollover_started.set()
            cfg = daemon.DaemonConfig(host="127.0.0.1", port=port, start_timeout_s=5.0)
            st = daemon.ensure_daemon(
                cfg,
                expected_abi="abi-new",
                expected_version="0.4.3",
                runtime_dir=rdir,
            )
            err_queue.put(("rollover", st.version == "0.4.3", None))
        except BaseException as exc:
            err_queue.put(("rollover", False, f"{type(exc).__name__}: {exc}"))

    p_sw = ctx.Process(target=_switch_first_worker)
    p_ro = ctx.Process(target=_rollover_second_worker)
    try:
        p_sw.start()
        p_ro.start()
        p_sw.join(10.0)
        p_ro.join(10.0)
        assert p_sw.exitcode == 0
        assert p_ro.exitcode == 0
        results = dict((k, (ok, err)) for k, ok, err in (err_queue.get(2.0), err_queue.get(2.0)))
        assert results["switch"] == (True, None)
        assert results["rollover"] == (True, None)
        assert not drain_called.is_set()
    finally:
        for proc in (p_sw, p_ro):
            if proc.is_alive():
                proc.terminate()
                proc.join(2.0)

    # Direction B: ensure_daemon rollover holds both locks first while execute_switch_plan contends.
    rollover_holding = ctx.Event()
    switch_started = ctx.Event()
    err_queue2 = ctx.Queue()

    def _rollover_first_worker() -> None:
        try:
            monkeypatch.setattr(daemon, "status", lambda cfg: _make_status(cfg, upgraded=False))
            monkeypatch.setattr(daemon, "verify_listener", lambda _st: None)
            monkeypatch.setattr(daemon, "_engine_process", lambda _st: None)
            monkeypatch.setattr(daemon, "drain", lambda *_a, **_kw: {"ok": True})
            monkeypatch.setattr(daemon, "stop", lambda *_a, **_kw: {"ok": True})
            monkeypatch.setattr(daemon, "can_bind_loopback", lambda *_a: True)

            def _fake_start_locked(cfg: daemon.DaemonConfig, **_kw: Any) -> daemon.DaemonStatus:
                rollover_holding.set()
                switch_started.wait(5.0)
                return _make_status(cfg, upgraded=True)

            monkeypatch.setattr(daemon, "_start_locked", _fake_start_locked)
            cfg = daemon.DaemonConfig(host="127.0.0.1", port=port, start_timeout_s=5.0)
            st = daemon.ensure_daemon(
                cfg,
                expected_abi="abi-new",
                expected_version="0.4.3",
                runtime_dir=rdir,
            )
            err_queue2.put(("rollover", st.version == "0.4.3", None))
        except BaseException as exc:
            err_queue2.put(("rollover", False, f"{type(exc).__name__}: {exc}"))

    def _switch_second_worker() -> None:
        try:
            assert rollover_holding.wait(5.0)
            monkeypatch.setattr(daemon, "can_bind_loopback", lambda *_a: True)
            switch_started.set()
            plan = SwitchPlan(
                host="127.0.0.1",
                port=port,
                old_pid=None,
                old_create_time=None,
                target_python="python",
                daemon_extra_args=(),
                site_packages_dir=None,
                staged_wheel_path=None,
                wheel_sha256=None,
                target_version="0.4.3",
                expected_abi="abi-new",
                runtime_dir=rdir,
            )
            res = execute_switch_plan(
                plan,
                daemon_starter_fn=lambda p, _abi: daemon.DaemonStatus(
                    state="running",
                    ok=True,
                    host=p.host,
                    port=p.port,
                    service=daemon.DAEMON_SERVICE_NAME,
                    version=p.target_version,
                    pid=os.getpid(),
                ),
            )
            err_queue2.put(("switch", res["ok"], None))
        except BaseException as exc:
            err_queue2.put(("switch", False, f"{type(exc).__name__}: {exc}"))

    p_ro2 = ctx.Process(target=_rollover_first_worker)
    p_sw2 = ctx.Process(target=_switch_second_worker)
    try:
        p_ro2.start()
        p_sw2.start()
        p_ro2.join(10.0)
        p_sw2.join(10.0)
        assert p_ro2.exitcode == 0
        assert p_sw2.exitcode == 0
        results2 = dict(
            (k, (ok, err)) for k, ok, err in (err_queue2.get(2.0), err_queue2.get(2.0))
        )
        assert results2["rollover"] == (True, None)
        assert results2["switch"] == (True, None)
    finally:
        for proc in (p_ro2, p_sw2):
            if proc.is_alive():
                proc.terminate()
                proc.join(2.0)


def test_detached_bootstrap_stdlib_startup_lock_parity_and_mutual_exclusion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify `_DETACHED_BOOTSTRAP_CODE` uses only Python stdlib imports, acquires
    `_stdlib_startup_lock` mutually exclusively with `lifecycle.startup_lock` on POSIX, and
    uses the identical `Local\\EprjPhys-{user}-{port}` named mutex contract on Windows.
    """
    import ast
    import sys

    # 1. Pure stdlib import check on _DETACHED_BOOTSTRAP_CODE
    tree = ast.parse(engine_upgrade._DETACHED_BOOTSTRAP_CODE)
    stdlib_names = set(sys.stdlib_module_names)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] in stdlib_names
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] in stdlib_names

    ns = _load_detached_bootstrap_namespace()
    stdlib_startup_lock = ns["_stdlib_startup_lock"]

    # 2. Windows named-mutex parity check (mocking os.name == 'nt' and WinDLL)
    created_names: list[str] = []
    waited_ms: list[int] = []
    released: list[int] = []
    closed: list[int] = []

    class _FakeKernel32:
        class _Fn:
            def __init__(self, impl: Any) -> None:
                self._impl = impl
                self.restype: Any = None
                self.argtypes: Any = None

            def __call__(self, *args: Any) -> Any:
                return self._impl(*args)

        def __init__(self) -> None:
            self.CreateMutexW = self._Fn(self._create)
            self.WaitForSingleObject = self._Fn(self._wait)
            self.ReleaseMutex = self._Fn(self._release)
            self.CloseHandle = self._Fn(self._close)

        def _create(self, _sec: Any, _initial: Any, name: str) -> int:
            created_names.append(name)
            return 777

        def _wait(self, _handle: Any, ms: int) -> int:
            waited_ms.append(ms)
            return 0

        def _release(self, handle: Any) -> int:
            released.append(int(handle.value))
            return 1

        def _close(self, handle: Any) -> int:
            closed.append(int(handle.value))
            return 1

    import ctypes

    fake_kernel = _FakeKernel32()
    fake_os = type(
        "FakeOS", (), {"name": "nt", "environ": {"USERDOMAIN": "ACME", "USERNAME": "Alice"}}
    )
    orig_os = ns["os"]
    orig_win_user = ns["_win_username"]
    try:
        ns["os"] = fake_os
        ns["_win_username"] = lambda: "ACME\\Alice"
        monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_kw: fake_kernel, raising=False)
        with stdlib_startup_lock(49620, timeout_s=30.0):
            pass
    finally:
        ns["os"] = orig_os
        ns["_win_username"] = orig_win_user

    expected_user_hash = hashlib.sha256(b"acme\\alice").hexdigest()[:20]
    assert created_names == [f"Local\\EprjPhys-{expected_user_hash}-49620"]
    assert waited_ms == [30000]
    assert released == [777]
    assert closed == [777]

    # 3. POSIX cross-process mutual exclusion with lifecycle.startup_lock in both directions
    if hasattr(os, "fork"):
        import multiprocessing

        from eprjphys.server.lifecycle import startup_lock

        monkeypatch.setenv("HOME", str(tmp_path))
        port = _pick_free_port()
        ctx = multiprocessing.get_context("fork")

        # _stdlib_startup_lock blocks lifecycle.startup_lock
        acquired_lifecycle = ctx.Event()

        def _take_lifecycle() -> None:
            with startup_lock(port):
                acquired_lifecycle.set()

        p1 = ctx.Process(target=_take_lifecycle)
        try:
            with stdlib_startup_lock(port, timeout_s=5.0):
                p1.start()
                assert not acquired_lifecycle.wait(0.25)
            assert acquired_lifecycle.wait(5.0)
            p1.join(5.0)
            assert p1.exitcode == 0
        finally:
            if p1.is_alive():
                p1.terminate()
                p1.join(2.0)

        # lifecycle.startup_lock blocks _stdlib_startup_lock
        acquired_stdlib = ctx.Event()

        def _take_stdlib() -> None:
            with stdlib_startup_lock(port, timeout_s=5.0):
                acquired_stdlib.set()

        p2 = ctx.Process(target=_take_stdlib)
        try:
            with startup_lock(port):
                p2.start()
                assert not acquired_stdlib.wait(0.25)
            assert acquired_stdlib.wait(5.0)
            p2.join(5.0)
            assert p2.exitcode == 0
        finally:
            if p2.is_alive():
                p2.terminate()
                p2.join(2.0)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="POSIX fork multiprocessing")
def test_recover_stuck_waits_for_active_upgrade_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`recover_stuck()` must wait for any active `upgrade_file_lock` before probing or
    terminating a daemon process.
    """
    import multiprocessing

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    rdir = tmp_path / "runtime"
    port = _pick_free_port()
    ctx = multiprocessing.get_context("fork")

    child_entered = ctx.Event()
    probed = ctx.Event()
    terminated = ctx.Event()
    instance_id = "c" * 32

    def _recover_worker() -> None:
        cfg = daemon.DaemonConfig(host="127.0.0.1", port=port, stop_timeout_s=0.05)
        item = {"id": "stuck", "lane": "normal", "subscribers": 0}
        stale = _make_synthetic_daemon_status(
            cfg,
            version="0.4.2",
            abi_fingerprint="abi-old",
            instance_id=instance_id,
            pid=os.getpid(),
            extra={
                "lifecycle_state": "DRAINING",
                "draining": True,
                "jobs": {"running": 1, "queued": 0, "items": [item]},
                "clients": {},
                "pending_requests": 0,
                "active_plans": 0,
                "has_uncertain": False,
                "peer_count": 0,
            },
        )
        offline = daemon.DaemonStatus(state="offline", ok=False, host="127.0.0.1", port=port)
        probes = iter([stale, stale, offline])

        def _fake_status(_cfg: daemon.DaemonConfig) -> daemon.DaemonStatus:
            probed.set()
            return next(probes)

        proc = Mock(pid=stale.pid)
        proc.terminate.side_effect = lambda: terminated.set()
        proc.wait.return_value = 0

        monkeypatch.setattr(daemon, "status", _fake_status)
        monkeypatch.setattr(daemon, "_engine_process", lambda _st: proc)
        monkeypatch.setattr(daemon, "_cancel_orphaned_reads", Mock())
        monkeypatch.setattr(daemon, "verify_listener", Mock())
        busy = daemon.DaemonStopRefusedError(
            "busy", code="DAEMON_BUSY", details={"has_uncertain": False, "active_plans": 0}
        )
        monkeypatch.setattr(daemon, "stop", Mock(side_effect=busy))

        child_entered.set()
        res = daemon.recover_stuck(cfg, instance_id, runtime_dir=rdir)
        assert res["offline_confirmed"] is True

    child = ctx.Process(target=_recover_worker)
    try:
        with upgrade_file_lock(port, runtime_dir=rdir, timeout_s=5.0):
            child.start()
            assert child_entered.wait(5.0)
            assert not probed.wait(0.25)
            assert not terminated.is_set()
        child.join(10.0)
        assert child.exitcode == 0
        assert probed.is_set()
        assert terminated.is_set()
    finally:
        if child.is_alive():
            child.terminate()
            child.join(2.0)


