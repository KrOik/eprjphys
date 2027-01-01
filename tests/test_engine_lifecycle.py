import http.client
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.server.jobs import JobRejectedError, Scheduler
from eprjphys.server.lifecycle import Lifecycle


def test_shared_lifetime(monkeypatch):
    now = [0]

    class Host:
        proc = type("Proc", (), {"pid": 23})()
        alive = True
        closed = False

        def close(self):
            self.closed = True

    host = Host()
    host.alive = lambda: now[0] < 120
    monkeypatch.setattr("eprjphys.server.lifecycle.identify_host", lambda *_: host)
    life = Lifecycle(True, lambda: now[0])
    life.touch("panel", "eda", (2, 4))
    life.touch("panel", "eda", release=True)
    now[0] = 100
    assert not life.retire(False)
    life.touch("agent", "mcp")
    now[0] = 121
    assert not life.retire(False)
    assert host.closed
    life.touch("agent", "mcp", release=True)
    assert not life.retire(False)
    now[0] += 12
    assert not life.retire(True)
    assert not life.retire(False)
    now[0] += 10
    assert life.retire(False)


def test_lease_expiry_and_manual():
    now = [0]
    manual = Lifecycle(False, lambda: now[0])
    life = Lifecycle(True, lambda: now[0])
    life.touch("panel", "eda")
    now[0] = 61
    assert not life.retire(False)
    now[0] = 70
    life.touch("agent", "mcp")
    now[0] = 100
    assert not life.retire(False)
    now[0] = 131
    assert not life.retire(False)
    now[0] = 142
    assert life.retire(False)
    assert not manual.retire(False)


def wait_for(fn):
    end = time.monotonic() + 8
    while not fn():
        assert time.monotonic() < end
        time.sleep(0.01)


def test_coalesce_cancel_and_fairness():
    # A single permit makes the order in which queued readers start observable.
    s = Scheduler(capacity=1)
    gate = threading.Event()
    seen = []
    with ThreadPoolExecutor(10) as pool:
        first = pool.submit(s.run, "a", "analysis", lambda: gate.wait(10), "interactive", "share")
        wait_for(lambda: s.running)
        other = pool.submit(
            s.run, "b", "analysis", lambda: pytest.fail("duplicate"), "interactive", "share"
        )
        wait_for(lambda: s.snapshot()["items"][0]["subscribers"] == 2)
        assert not s.cancel("unknown", s.running.id)
        assert s.cancel("a", s.running.id)
        assert not s.running.cancelled.is_set()
        futures = []
        for i in range(6):
            lane = "normal" if i == 0 else "interactive"
            futures.append(pool.submit(s.run, str(i), "job", lambda i=i: seen.append(i), lane))
            wait_for(lambda i=i: len(s.waiting) == i + 1)
        gate.set()
        with pytest.raises(JobRejectedError):
            first.result()
        assert other.result()
        for f in futures:
            f.result()
    assert seen == [1, 2, 3, 0, 4, 5]


def test_parallel_readers_respect_write_barrier_and_cancel_one_job():
    from eprjphys.core.performance_mode import performance_budget_scope
    from eprjphys.solvers.worker_runner import current_cancel

    scheduler = Scheduler(capacity=3)
    release = threading.Event()
    seen = []

    def submit(label, lane="interactive"):
        def read():
            seen.append(label)
            if label in ("a", "b", "c"):
                assert release.wait(8)
                return current_cancel.get().is_set()

        with performance_budget_scope(True):
            return scheduler.run("user", label, read, lane)

    with ThreadPoolExecutor(5) as pool:
        readers = [pool.submit(submit, name) for name in "abc"]
        try:
            wait_for(lambda: scheduler.snapshot()["running"] == 3)
            write = pool.submit(submit, "clear", "write")
            wait_for(lambda: scheduler.snapshot()["queued"] == 1)
            final = pool.submit(submit, "late")
            wait_for(lambda: scheduler.snapshot()["queued"] == 2)
            snapshot = scheduler.snapshot("user")
            assert all(j["mine"] for j in snapshot["items"])
            b = next(j for j in snapshot["items"] if j["label"] == "b")
            assert scheduler.cancel("user", b["id"])
        finally:
            release.set()
        with pytest.raises(JobRejectedError, match="CANCELLED"):
            readers[1].result()
        assert not readers[0].result() and not readers[2].result()
        write.result()
        final.result()
    assert seen[-2:] == ["clear", "late"]
    assert not scheduler.snapshot()["items"]


@pytest.mark.integration
def test_lifecycle_http(monkeypatch):
    monkeypatch.setenv("EPRJPHYS_MANAGED", "1")
    server = create_bridge_server(port=0)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()

    def call(path, body=None, client="test"):
        conn = http.client.HTTPConnection(*server.server_address, timeout=4)
        try:
            conn.request(
                "GET" if body is None else "POST",
                path,
                None if body is None else json.dumps(body),
                {"X-EprjPhys-Client-Id": client, "Content-Type": "application/json"},
            )
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            conn.close()

    try:
        status, health = call("/health")
        assert status == 200 and health["ownership"] == "managed"
        assert health["instance_id"] == call("/status")[1]["instance_id"]
        for action in ("register", "heartbeat", "release"):
            status, data = call("/api/v1/lifecycle/" + action, {"kind": "mcp"})
            assert status == 200
            assert data["clients"].get("mcp", 0) == int(action != "release")
        assert call("/api/v1/jobs/list", {}, "")[0] == 403
        post_status, post_jobs = call("/api/v1/jobs/list", {})
        assert post_status == 200
        assert post_jobs["ok"] is True
        assert post_jobs["items"] == post_jobs["jobs"]["items"]
        assert post_jobs["recent"] == post_jobs["jobs"]["recent"]
        server.life.draining = True
        assert call("/api/v1/analyze", {})[0] == 503
        assert call("/health")[1]["lifecycle_state"] == "DRAINING"
        get_status, get_jobs = call("/api/v1/jobs/list")
        assert get_status == 200
        assert get_jobs["ok"] is True
        assert get_jobs["lifecycle_state"] == "DRAINING"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(3)


@pytest.mark.integration
def test_get_jobs_list_returns_active_recent_and_cors():
    server = create_bridge_server(port=0)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()

    def get_jobs(headers=None):
        conn = http.client.HTTPConnection(*server.server_address, timeout=4)
        try:
            conn.request("GET", "/api/v1/jobs/list", headers=headers or {})
            resp = conn.getresponse()
            return resp.status, dict(resp.getheaders()), json.loads(resp.read())
        finally:
            conn.close()

    try:
        # Empty queue, including Origin CORS check.
        status, headers, data = get_jobs(
            {
                "Origin": "https://pro.lceda.cn",
                "X-EprjPhys-Client-Id": "panel-1",
            }
        )
        assert status == 200
        assert headers.get("Access-Control-Allow-Origin") == "https://pro.lceda.cn"
        assert "GET" in headers.get("Access-Control-Allow-Methods", "")
        assert data["ok"] is True
        assert data["running"] == 0
        assert data["queued"] == 0
        assert data["items"] == []
        assert data["recent"] == []
        assert data["jobs"] == {"queued": 0, "running": 0, "items": [], "recent": []}

        # Complete one job so it appears in recent, and hold another job running.
        assert server.scheduler.run("panel-1", "quick-job", lambda: "ok", "interactive") == "ok"
        gate = threading.Event()
        with ThreadPoolExecutor(2) as pool:
            fut = pool.submit(
                server.scheduler.run,
                "panel-1",
                "active-solve",
                lambda: gate.wait(10),
                "interactive",
            )
            wait_for(lambda: server.scheduler.running is not None)
            try:
                status, _, own_data = get_jobs({"X-EprjPhys-Client-Id": "panel-1"})
                assert status == 200
                assert own_data["running"] == 1
                assert len(own_data["items"]) == 1
                assert own_data["items"][0]["label"] == "active-solve"
                assert own_data["items"][0]["state"] == "RUNNING"
                assert own_data["items"][0]["mine"] is True
                assert len(own_data["recent"]) == 1
                assert own_data["recent"][0]["label"] == "quick-job"
                assert own_data["recent"][0]["state"] == "SUCCEEDED"
                assert own_data["jobs"]["items"] == own_data["items"]
                assert own_data["jobs"]["recent"] == own_data["recent"]

                status, _, other_data = get_jobs({"X-EprjPhys-Client-Id": "panel-2"})
                assert status == 200
                assert other_data["items"][0]["mine"] is False
            finally:
                gate.set()
            assert fut.result() is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(3)


@pytest.mark.integration
def test_bridge_serve_forever_poll_interval_defaults(monkeypatch):
    from http.server import ThreadingHTTPServer
    from types import SimpleNamespace

    from eprjphys.server.bridge.server import BridgeServer

    recorded: list[float] = []
    monkeypatch.setattr(
        ThreadingHTTPServer,
        "serve_forever",
        lambda self, poll_interval=0.5: recorded.append(poll_interval),
    )

    def _make_stub(loopback: bool) -> BridgeServer:
        stub = object.__new__(BridgeServer)
        stub.is_loopback_bound = loopback
        stub.telemetry_tracker = SimpleNamespace(start_background_worker=lambda: None)
        stub.ota_scheduler = SimpleNamespace(enabled=False, start=lambda: None)
        return stub

    serve_fn = BridgeServer.serve_forever
    serve_fn(_make_stub(True))
    serve_fn(_make_stub(False))
    serve_fn(_make_stub(True), 0.25)
    serve_fn(_make_stub(False), poll_interval=0.02)

    assert recorded == [0.01, 0.5, 0.25, 0.02]
