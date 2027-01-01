"""Regression checks for shared bridge cancellation, pool reuse and foil connectivity."""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from shapely import box

from eprjphys.server import jobs
from eprjphys.server.bridge import handlers_board, worker
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.solvers import parallel_pool
from eprjphys.solvers.mesh_25d import _foil_graph
from eprjphys.solvers.progressive_hooks import check_solver_cancelled


@pytest.mark.integration
def test_http_cancel_is_scoped_and_releases_solve_slot(tmp_path, monkeypatch):
    started = threading.Event()

    def solve(self, body):
        with self.server.solve_semaphore:
            started.set()
            assert jobs.current_cancel.get().wait(5)
            check_solver_cancelled()

    monkeypatch.setattr(handlers_board._BoardHandlersMixin, "_handle_integrity", solve)
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    server = create_bridge_server(
        host="127.0.0.1", port=0, quiet=True, cache_dir=tmp_path / "cache"
    )
    loop = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    loop.start()

    def post(path, client, data):
        conn = HTTPConnection(*server.server_address[:2], timeout=8)
        headers = {"Content-Type": "application/json", "X-EprjPhys-Client-Id": client}
        if path == "integrity":
            headers["X-Request-Id"] = "solve-request-123"
        try:
            conn.request("POST", "/api/v1/" + path, json.dumps(data), headers)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            conn.close()

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            active = pool.submit(post, "integrity", "panel-a", {})
            assert started.wait(4)
            data = {"request_id": "solve-request-123"}
            assert not post("jobs/cancel", "panel-b", data)[1]["matched"]
            assert not active.done()
            assert post("jobs/cancel", "panel-a", data)[1]["matched"]
            assert active.result(timeout=2)[0] == 409
        assert server.solve_semaphore.acquire(timeout=1)
        server.solve_semaphore.release()
    finally:
        server.shutdown()
        loop.join(timeout=3)
        server.server_close()


def test_cancel_before_submission_and_same_client_coalescing():
    scheduler = jobs.Scheduler(capacity=1)
    started, finish = threading.Event(), threading.Event()

    def compute():
        started.set()
        assert finish.wait(5)
        check_solver_cancelled()
        return 42

    def run(ticket):
        token = jobs.current_request_id.set(ticket)
        try:
            return scheduler.run("a", "read", compute, key="same")
        finally:
            jobs.current_request_id.reset(token)

    assert not scheduler.cancel_request("a", "solve-early")
    with pytest.raises(jobs.JobRejectedError, match="CANCELLED"):
        run("solve-early")
    assert not started.is_set()
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(run, "solve-first")
        assert started.wait(2)
        second = pool.submit(run, "solve-second")
        try:
            cutoff = time.monotonic() + 2
            while time.monotonic() < cutoff:
                with scheduler.cv:
                    if next(iter(scheduler.active.values())).subscribers["a"] == 2:
                        break
                time.sleep(0.005)
            assert scheduler.cancel_request("a", "solve-second")
            with pytest.raises(jobs.JobRejectedError, match="CANCELLED"):
                second.result(timeout=1)
        finally:
            finish.set()
        assert first.result(timeout=1) == 42


def test_helper_cancel_does_not_strand_next_request(monkeypatch):
    helper = worker._LargeBoardWorker()
    started, finish = threading.Event(), threading.Event()

    def call(op, args, cancel_event, deadline):
        if op == "pinout":
            assert time.monotonic() < deadline <= time.monotonic() + 15
            started.set()
            assert finish.wait(3)
        return op

    monkeypatch.setattr(helper, "_call_sync", call)
    try:
        active = helper.submit("pinout")
        assert started.wait(2)
        assert not active.cancel()
        assert helper.submit("skipped").cancel()
        last = helper.submit("last")
        finish.set()
        assert active.result(timeout=2) == "pinout"
        assert last.result(timeout=2) == "last"
    finally:
        finish.set()
        helper.shutdown()


def test_resize_only_handshakes_new_workers(monkeypatch):
    pool = parallel_pool._ResidentPool()
    context = Mock()
    context.Pipe.side_effect = lambda: (Mock(), Mock())
    context.Process.side_effect = lambda **kw: Mock()
    monkeypatch.setattr(parallel_pool.mp, "get_context", lambda mode: context)
    ready = []
    monkeypatch.setattr(pool, "_collect", lambda deadline, start_at: ready.append(start_at))
    try:
        for n in (4, 1, 3):
            pool._start(SimpleNamespace(workers=n, blas_threads=1), None)
            if n == 4:
                original = pool.workers[0]
            assert pool.workers[0] is original
        assert context.Process.call_count == 6
        assert ready == [0, 1]
    finally:
        pool.shutdown()


def test_foil_face_with_two_openings_excludes_gap():
    copper = box(0, 0.1, 2, 0.9).difference(box(0.6, 0.3, 1.4, 0.7))
    graph = _foil_graph(
        copper, np.array([[0.64, 0.64]]), np.array([0.5, 1.5]), np.array([0.5]), 1, 1
    )
    np.testing.assert_allclose(graph.width_over_pitch, [0.4])
