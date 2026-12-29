"""Tests for per-workspace reentrant locking, cross-project isolation, and pruning."""

from __future__ import annotations

import gc
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from eprjphys.core.vault_crypto import current_vault_key, vault_key_fingerprint
from eprjphys.server import http_bridge as bridge
from eprjphys.server.bridge import workspace as ws_mod
from eprjphys.vcs import lifecycle
from eprjphys.vcs.lifecycle import workspace_lock, workspace_lock_for
from eprjphys.vcs.store import HardwareRepo
from test_vcs_bridge import KICAD_BASE_BOARD, KICAD_HEAD_BOARD, _post_json, _running_bridge


@pytest.fixture(autouse=True)
def local_vault(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "managed"))
    monkeypatch.setenv("EPRJPHYS_LOCAL_VAULT_KEY_PATH", str(tmp_path / "key"))


def test_workspace_lock_for_normalization_reentrancy_and_weak_cleanup(tmp_path):
    ws_a = tmp_path / "ws_a"
    ws_b = tmp_path / "ws_b"
    ws_a.mkdir()
    ws_b.mkdir()

    lock_a1 = workspace_lock_for(ws_a)
    lock_a2 = workspace_lock_for(str(ws_a / "." / ".." / "ws_a"))
    lock_b = workspace_lock_for(ws_b)

    assert lock_a1 is lock_a2
    assert lock_a1 is not lock_b

    # Same thread can re-enter without deadlocking.
    with lock_a1, lock_a2:
        pass

    # Backward-compatibility exports remain intact.
    assert ws_mod._MANAGED_WORKSPACE_LOCK is workspace_lock
    assert bridge._MANAGED_WORKSPACE_LOCK is workspace_lock
    assert bridge.workspace_lock is workspace_lock

    # WeakValueDictionary releases entries once no strong reference remains.
    key_a = os.path.normcase(str(ws_a.resolve()))
    del lock_a1, lock_a2
    gc.collect()
    assert key_a not in lifecycle._WORKSPACE_LOCKS


@pytest.mark.integration
def test_cross_project_isolation_sync_and_commit(tmp_path, monkeypatch):
    """Blocking workspace A inside I/O must not stall workspace B sync or commit."""
    entered_a = threading.Event()
    release_a = threading.Event()
    real_write = ws_mod._write_managed_file

    def slow_write_for_a(target: Path, data: bytes) -> None:
        if target.name == "proj_a.kicad_pcb":
            entered_a.set()
            assert release_a.wait(timeout=5.0), "workspace A hook timed out waiting for release"
        real_write(target, data)

    monkeypatch.setattr(ws_mod, "_write_managed_file", slow_write_for_a)

    with _running_bridge(tmp_path) as url:
        ws_a_result: dict = {}
        ws_a_error: list[BaseException] = []

        def run_a() -> None:
            try:
                ws_a_result.update(
                    ws_mod._sync_managed_workspace(
                        KICAD_BASE_BOARD.encode(),
                        "proj_a.kicad_pcb",
                        project_uuid="proj-a",
                        document_uuid="doc-a",
                        defer_baseline_commit=True,
                    )
                )
            except BaseException as exc:  # pragma: no cover - diagnostic capture
                ws_a_error.append(exc)

        thread_a = threading.Thread(target=run_a, daemon=True)
        thread_a.start()
        assert entered_a.wait(timeout=5.0), "workspace A never entered write hook"

        try:
            # While workspace A holds its lock, workspace B must sync without waiting.
            ws_b = ws_mod._sync_managed_workspace(
                KICAD_BASE_BOARD.encode(),
                "proj_b.kicad_pcb",
                project_uuid="proj-b",
                document_uuid="doc-b",
                defer_baseline_commit=False,
            )
            assert "workspace_error" not in ws_b

            # Modify workspace B and commit via /api/v1/vcs/commit while A is still blocked.
            ws_b2 = ws_mod._sync_managed_workspace(
                KICAD_HEAD_BOARD.encode(),
                "proj_b.kicad_pcb",
                project_uuid="proj-b",
                document_uuid="doc-b",
                defer_baseline_commit=False,
            )
            assert "workspace_error" not in ws_b2

            status, _, data = _post_json(
                url,
                "/api/v1/vcs/commit",
                {
                    "repo_root": ws_b2["repo_root"],
                    "board_path": ws_b2["board_path"],
                    "message": "commit workspace B while A is blocked",
                },
            )
            assert status == 200, data
            assert data.get("ok") is True
            assert data["commit"]["commit_id"]
        finally:
            release_a.set()

        thread_a.join(timeout=5.0)
        assert not thread_a.is_alive()
        assert not ws_a_error
        assert "workspace_error" not in ws_a_result


def test_same_workspace_serialization_and_deferred_baseline_reentrancy(monkeypatch):
    """Concurrent syncs on the same workspace serialize; deferred baseline materializes cleanly."""
    real_write = ws_mod._write_managed_file
    active_count = 0
    max_concurrent = 0
    counter_lock = threading.Lock()

    first_in_write = threading.Event()
    release_first_write = threading.Event()

    def tracked_write(target: Path, data: bytes) -> None:
        nonlocal active_count, max_concurrent
        with counter_lock:
            active_count += 1
            max_concurrent = max(max_concurrent, active_count)
            is_first = not first_in_write.is_set()
            if is_first:
                first_in_write.set()
        try:
            if is_first:
                release_first_write.wait(timeout=5.0)
            real_write(target, data)
        finally:
            with counter_lock:
                active_count -= 1

    monkeypatch.setattr(ws_mod, "_write_managed_file", tracked_write)

    # First sync defers the baseline commit (release immediately so first sync completes).
    release_first_write.set()
    first = ws_mod._sync_managed_workspace(
        KICAD_BASE_BOARD.encode(),
        "same.kicad_pcb",
        project_uuid="proj-same",
        document_uuid="doc-same",
        defer_baseline_commit=True,
    )
    assert "workspace_error" not in first

    # Reset gate for the two concurrent syncs on the same workspace.
    first_in_write.clear()
    release_first_write.clear()

    # Second sync with modified board triggers nested _ensure_managed_baseline
    # while holding workspace_lock_for(ws_dir); also run a concurrent sync on the same workspace.
    def sync_head() -> dict:
        return ws_mod._sync_managed_workspace(
            KICAD_HEAD_BOARD.encode(),
            "same.kicad_pcb",
            project_uuid="proj-same",
            document_uuid="doc-same",
            defer_baseline_commit=True,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(sync_head)
        assert first_in_write.wait(timeout=5.0)
        f2 = pool.submit(sync_head)
        release_first_write.set()
        r1 = f1.result(timeout=10.0)
        r2 = f2.result(timeout=10.0)

    assert "workspace_error" not in r1
    assert "workspace_error" not in r2
    assert max_concurrent == 1

    repo = HardwareRepo(first["repo_root"])
    history = repo.log(limit=5)
    assert len(history) == 1
    assert repo.get_blob(history[0]["raw_blob"]) == KICAD_BASE_BOARD.encode()


def test_pruning_isolation_while_unrelated_workspace_locked():
    """Pruning removes an expired empty workspace even when another workspace holds its lock."""
    root = ws_mod._managed_workspaces_root()
    root.mkdir(parents=True, exist_ok=True)
    fp = vault_key_fingerprint()[:12]

    # Create an active workspace and an expired empty workspace.
    active_ws = ws_mod._sync_managed_workspace(
        KICAD_BASE_BOARD.encode(),
        "active.kicad_pcb",
        project_uuid="proj-active",
        document_uuid="doc-active",
        defer_baseline_commit=False,
    )
    active_path = Path(active_ws["repo_root"])

    expired_path = root / f"project-deadbeef01-{fp}"
    expired_path.mkdir(parents=True, exist_ok=True)
    HardwareRepo(expired_path, vault_key=current_vault_key()).init(encrypted=True)
    old_time = time.time() - 3600
    os.utime(expired_path, (old_time, old_time))

    locked = threading.Event()
    release = threading.Event()

    def hold_active_lock() -> None:
        with workspace_lock_for(active_path):
            locked.set()
            release.wait(timeout=5.0)

    holder = threading.Thread(target=hold_active_lock, daemon=True)
    holder.start()
    assert locked.wait(timeout=5.0)

    try:
        removed = ws_mod._prune_expired_managed_workspaces(ttl_seconds=60.0)
        assert removed == 1
        assert not expired_path.exists()
        assert active_path.is_dir()
    finally:
        release.set()
        holder.join(timeout=5.0)


def test_eight_distinct_workspaces_run_concurrently(monkeypatch):
    """8 concurrent distinct-workspace ops all reach _write_managed_file simultaneously."""
    real_write = ws_mod._write_managed_file
    barrier = threading.Barrier(8, timeout=5.0)
    active = 0
    max_active = 0
    active_lock = threading.Lock()

    def barrier_write(target: Path, data: bytes) -> None:
        nonlocal active, max_active
        with active_lock:
            active += 1
            max_active = max(max_active, active)
        try:
            # All 8 workers must arrive inside _write_managed_file at the same time;
            # any cross-workspace serialization would raise BrokenBarrierError.
            barrier.wait()
            real_write(target, data)
        finally:
            with active_lock:
                active -= 1

    monkeypatch.setattr(ws_mod, "_write_managed_file", barrier_write)

    # Pre-warm vault key so key initialization is already complete.
    current_vault_key()

    def sync_one(idx: int) -> dict:
        return ws_mod._sync_managed_workspace(
            KICAD_BASE_BOARD.encode(),
            f"board_{idx}.kicad_pcb",
            project_uuid=f"proj-{idx}",
            document_uuid=f"doc-{idx}",
            defer_baseline_commit=True,
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(sync_one, range(8)))

    assert all("workspace_error" not in r for r in results)
    assert max_active == 8
