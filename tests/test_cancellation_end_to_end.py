"""End-to-end cancellation tests for CI signoff, 3D collision gate, and VCS diff."""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from typing import Any

import pytest

from eprjphys.server import jobs
from eprjphys.server.bridge import handlers_ci, handlers_gates, handlers_vcs
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.worker_runner import SolverWorkerError, current_cancel
from eprjphys.vcs import ci_runner
from eprjphys.vcs.manifest import default_manifest


def _make_bridge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    server = create_bridge_server(
        host="127.0.0.1", port=0, quiet=True, cache_dir=tmp_path / "cache"
    )
    loop = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    loop.start()
    return server, loop


def _http_post(
    server,
    path: str,
    data: dict[str, Any],
    *,
    client: str = "panel-a",
    request_id: str | None = None,
) -> tuple[int, dict[str, Any]]:
    conn = HTTPConnection(*server.server_address[:2], timeout=10)
    headers = {"Content-Type": "application/json", "X-EprjPhys-Client-Id": client}
    if request_id is not None:
        headers["X-Request-Id"] = request_id
    try:
        conn.request("POST", path, json.dumps(data), headers)
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())
    finally:
        conn.close()


def _http_get(server, path: str, *, client: str = "panel-a") -> tuple[int, dict[str, Any]]:
    conn = HTTPConnection(*server.server_address[:2], timeout=10)
    headers = {"X-EprjPhys-Client-Id": client}
    try:
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())
    finally:
        conn.close()


def test_ci_runner_cancel_event_binds_current_cancel_and_stops_stages(tmp_path, monkeypatch):
    board_file = tmp_path / "demo.epro2"
    board_file.write_bytes(b"fake-board-content")
    manifest = default_manifest(board_path=board_file.name)
    manifest.targets["pr-fast"].stages = ["integrity", "netcheck", "physics"]

    ev = threading.Event()
    ran_stages: list[str] = []

    def stage_integrity(ctx, stage):
        assert current_cancel.get() is ev
        ran_stages.append("integrity")
        ev.set()

    def stage_netcheck(ctx, stage):
        ran_stages.append("netcheck")

    def stage_physics(ctx, stage):
        ran_stages.append("physics")

    monkeypatch.setattr(
        ci_runner,
        "_STAGE_RUNNERS",
        {
            "integrity": stage_integrity,
            "netcheck": stage_netcheck,
            "physics": stage_physics,
        },
    )

    with pytest.raises(SolverWorkerError) as exc_info:
        ci_runner.run_ci_pipeline(
            board_file,
            manifest=manifest,
            target="pr-fast",
            cancel_event=ev,
        )

    assert exc_info.value.error_code == "CANCELLED"
    assert ran_stages == ["integrity"]
    assert current_cancel.get() is None


@pytest.mark.integration
def test_async_ci_run_cancel_stops_pipeline_and_releases_semaphore(tmp_path, monkeypatch):
    board_file = tmp_path / "board.epro2"
    board_file.write_bytes(b"fake-board-content")

    entered = threading.Event()
    finished = threading.Event()
    saw_cancelled = threading.Event()

    def fake_run_ci_pipeline(*args, cancel_event=None, **kwargs):
        assert cancel_event is not None
        token = current_cancel.set(cancel_event)
        try:
            entered.set()
            assert cancel_event.wait(5), "cancel_event was not signaled"
            try:
                check_solver_cancelled()
            except SolverWorkerError as exc:
                if exc.error_code == "CANCELLED":
                    saw_cancelled.set()
                raise
        finally:
            current_cancel.reset(token)
            finished.set()

    monkeypatch.setattr(handlers_ci, "run_ci_pipeline", fake_run_ci_pipeline)
    server, loop = _make_bridge(tmp_path, monkeypatch)
    try:
        status, init_resp = _http_post(
            server,
            "/api/v1/ci/run",
            {"board_path": str(board_file), "target": "pr-fast", "async_job": True},
        )
        assert status == 200
        assert init_resp["ok"] is True
        assert init_resp["status"] == "running"
        job_id = init_resp["job_id"]

        assert entered.wait(5), "async CI job never started"

        cancel_status, cancel_resp = _http_post(
            server,
            "/api/v1/jobs/cancel",
            {"job_id": job_id},
        )
        assert cancel_status == 200
        assert cancel_resp == {"ok": True, "id": job_id}

        assert finished.wait(5), "async CI job did not exit after cancellation"
        assert saw_cancelled.is_set()

        # Semaphore must be released promptly after cancellation.
        assert server.solve_semaphore.acquire(timeout=2)
        server.solve_semaphore.release()

        # Progress endpoint must report cancelled without error.
        deadline = time.monotonic() + 2.0
        prog_resp: dict[str, Any] = {}
        while time.monotonic() < deadline:
            p_status, prog_resp = _http_get(server, f"/api/v1/ci/progress?job_id={job_id}")
            assert p_status == 200
            if prog_resp.get("status") == "cancelled":
                break
            time.sleep(0.02)
        assert prog_resp["status"] == "cancelled"
        assert prog_resp["error"] is None
        assert "cancel_event" not in prog_resp
    finally:
        server.shutdown()
        loop.join(timeout=3)
        server.server_close()


@pytest.mark.integration
def test_gate_collision_cancel_by_request_id_is_scoped_and_releases_semaphore(
    tmp_path, monkeypatch
):
    started = threading.Event()

    def slow_collision(self, data):
        with self.server.solve_semaphore:
            started.set()
            ev = jobs.current_cancel.get()
            assert ev is not None, "current_cancel not bound for /api/v1/gate/collision"
            assert ev.wait(5), "cancel event not signaled for /api/v1/gate/collision"
            check_solver_cancelled()

    monkeypatch.setattr(handlers_gates._GateHandlersMixin, "_handle_gate_collision", slow_collision)
    server, loop = _make_bridge(tmp_path, monkeypatch)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            active = pool.submit(
                _http_post,
                server,
                "/api/v1/gate/collision",
                {"strict": False},
                client="panel-a",
                request_id="solve-c3d-123",
            )
            assert started.wait(4)
            # Another client cannot cancel panel-a's request.
            _, other = _http_post(
                server,
                "/api/v1/jobs/cancel",
                {"request_id": "solve-c3d-123"},
                client="panel-b",
            )
            assert other["matched"] is False
            assert not active.done()

            _, mine = _http_post(
                server,
                "/api/v1/jobs/cancel",
                {"request_id": "solve-c3d-123"},
                client="panel-a",
            )
            assert mine["matched"] is True
            resp_status, resp_body = active.result(timeout=3)
            assert resp_status == 409
            assert resp_body.get("error_code") == "CANCELLED"

        assert server.solve_semaphore.acquire(timeout=1)
        server.solve_semaphore.release()
    finally:
        server.shutdown()
        loop.join(timeout=3)
        server.server_close()


@pytest.mark.integration
def test_vcs_diff_cancel_by_request_id_is_scoped_and_releases_semaphore(tmp_path, monkeypatch):
    started = threading.Event()

    def slow_diff(self, body):
        with self.server.solve_semaphore:
            started.set()
            ev = jobs.current_cancel.get()
            assert ev is not None, "current_cancel not bound for /api/v1/vcs/diff"
            assert ev.wait(5), "cancel event not signaled for /api/v1/vcs/diff"
            check_solver_cancelled()

    monkeypatch.setattr(handlers_vcs._VcsHandlersMixin, "_handle_vcs_diff", slow_diff)
    server, loop = _make_bridge(tmp_path, monkeypatch)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            active = pool.submit(
                _http_post,
                server,
                "/api/v1/vcs/diff",
                {"base_ref": "HEAD~1", "head_ref": "HEAD"},
                client="panel-a",
                request_id="solve-diff-456",
            )
            assert started.wait(4)
            _, other = _http_post(
                server,
                "/api/v1/jobs/cancel",
                {"request_id": "solve-diff-456"},
                client="panel-b",
            )
            assert other["matched"] is False
            assert not active.done()

            _, mine = _http_post(
                server,
                "/api/v1/jobs/cancel",
                {"request_id": "solve-diff-456"},
                client="panel-a",
            )
            assert mine["matched"] is True
            resp_status, resp_body = active.result(timeout=3)
            assert resp_status == 409
            assert resp_body.get("error_code") == "CANCELLED"

        assert server.solve_semaphore.acquire(timeout=1)
        server.solve_semaphore.release()
    finally:
        server.shutdown()
        loop.join(timeout=3)
        server.server_close()
